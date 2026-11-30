"""Regression coverage for chapter identity, batch progress and reader bytes."""

from concurrent.futures import CancelledError, Future
from dataclasses import replace
from threading import Event
from types import SimpleNamespace

import pytest

from nelmantrans.application.catalog_use_cases import LoadedRemoteChapter
from nelmantrans.application.dtos import JobPriority, PageInput, TranslatedPageArtifact
from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.domain.catalog_models import ChapterInfo
from nelmantrans.domain.models import PageTranslationResult
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.presentation.app import (
    AppScreen,
    AppStore,
    CancelChapterLoadingIntent,
    OpenRemoteChapterIntent,
)
from nelmantrans.presentation.reader.effects import TranslateBatchEffect, TranslatePageEffect
from nelmantrans.presentation.reader.image_store import PageImageStore
from nelmantrans.presentation.reader.intents import (
    LoadChapterIntent,
    NavigateToPageIntent,
    PageTranslationCompletedIntent,
    PageTranslationFailedIntent,
    RetranslateCurrentPageIntent,
    UnloadChapterIntent,
)
from nelmantrans.presentation.reader.reducer import reduce_reader
from nelmantrans.presentation.reader.state import PageStatus, ReaderState
from nelmantrans.presentation.reader.store import ReaderStore


def _chapter(*pages: bytes, direction: str = "rtl") -> LoadChapterIntent:
    return LoadChapterIntent("", "Manga", "chapter", "1", pages, reading_direction=direction)


def _artifact(page_hash: str, *warnings: str) -> TranslatedPageArtifact:
    return TranslatedPageArtifact(
        page_hash, b"rendered", DetectionOutput(boxes=()),
        PageTranslationResult(page_hash=page_hash, boxes=(), warnings=warnings),
    )


class _ControlledScheduler:
    def __init__(self) -> None:
        self.jobs = []
        self.singles = []
        self.active = ""

    def set_active_chapter(self, chapter_id: str, **kwargs) -> int:
        self.active = chapter_id
        return 0

    def promote_pages(self, *args) -> None:
        return None

    def submit_batch(self, pages, *, on_page_done, **kwargs):
        future = Future()
        self.jobs.append((pages, on_page_done, future))
        return future

    def submit(self, page, **kwargs):
        future = Future()
        self.singles.append(future)
        return future


def test_warning_only_does_not_retry_until_requested() -> None:
    state, _ = reduce_reader(ReaderState(), _chapter(b"p0"))
    first = state.pages[0]
    failed, effects = reduce_reader(
        state, PageTranslationCompletedIntent(0, _artifact(first.page_hash, "engine error"))
    )
    assert failed.pages[0].status == PageStatus.ERROR
    assert not any(isinstance(effect, TranslateBatchEffect) for effect in effects)
    retried, effects = reduce_reader(failed, RetranslateCurrentPageIntent())
    assert retried.pages[0].generation == first.generation + 1
    assert sum(isinstance(effect, TranslatePageEffect) for effect in effects) == 1


def test_reopening_same_chapter_rejects_prior_success_and_failure() -> None:
    scheduler = _ControlledScheduler()
    reader = ReaderStore(scheduler=scheduler, edit_box_use_case=None, glossary_use_case=None)
    try:
        reader.dispatch(_chapter(b"p0", b"p1"))
        old_pages, emit_old, fail_old = scheduler.jobs[0]
        newer = reader.dispatch(_chapter(b"p0", b"p1", direction="ltr"))
        emit_old(0, _artifact(old_pages[0].resolved_hash()))
        fail_old.set_exception(RuntimeError("old error"))
        assert reader.state == newer
        assert reader.get_page_bytes(newer.pages[0].page_hash, translated=True) is None
    finally:
        reader.shutdown()


def test_gate_page_zero_generation_edit_cannot_overwrite_retranslation() -> None:
    scheduler = _ControlledScheduler()
    reader = ReaderStore(scheduler=scheduler, edit_box_use_case=None, glossary_use_case=None)
    try:
        chapter = _chapter(b"p0")
        initial, _ = reduce_reader(ReaderState(), chapter)
        page_hash = initial.pages[0].page_hash
        artifact = _artifact(page_hash)
        gate_loaded = reader.dispatch(replace(chapter, pre_translated=((0, artifact),)))
        assert gate_loaded.pages[0].generation == 0
        reader.dispatch(RetranslateCurrentPageIntent())
        scheduler.singles[0].set_result(replace(artifact, rendered_image_bytes=b"new"))
        reader.dispatch(
            PageTranslationCompletedIntent(
                0, replace(artifact, rendered_image_bytes=b"old edit"), gate_loaded.chapter_id,
                0, gate_loaded.chapter_generation,
            )
        )
        assert reader.get_page_bytes(page_hash, translated=True) == b"new"
    finally:
        reader.shutdown()


def test_batch_failure_preserves_streamed_success() -> None:
    scheduler = _ControlledScheduler()
    reader = ReaderStore(scheduler=scheduler, edit_box_use_case=None, glossary_use_case=None)
    try:
        reader.dispatch(_chapter(b"p0", b"p1"))
        pages, emit, future = scheduler.jobs[0]
        emit(0, _artifact(pages[0].resolved_hash()))
        future.set_exception(RuntimeError("late failure"))
        assert tuple(page.status for page in reader.state.pages) == (
            PageStatus.READY, PageStatus.ERROR,
        )
    finally:
        reader.shutdown()


def test_navigation_does_not_submit_subset_of_queued_batch() -> None:
    state, _ = reduce_reader(ReaderState(), _chapter(*(bytes([i]) for i in range(10))))
    state, effects = reduce_reader(state, NavigateToPageIntent(5))
    assert state.current_index == 5
    assert not any(isinstance(effect, TranslateBatchEffect) for effect in effects)


def test_active_chapter_keeps_evicted_and_oversized_images() -> None:
    images = PageImageStore(max_bytes=70_000, spill=True)
    scheduler = _ControlledScheduler()
    reader = ReaderStore(
        scheduler=scheduler, edit_box_use_case=None, glossary_use_case=None,
        image_store=images,
    )
    try:
        raw = (b"a" * 60_000, b"b" * 60_000, b"c" * 80_000)
        state = reader.dispatch(_chapter(*raw))
        hashes = tuple(page.page_hash for page in state.pages)
        assert tuple(reader.get_page_bytes(key) for key in hashes) == raw
        reader.dispatch(UnloadChapterIntent())
        assert reader.state.total_pages == 0
        assert scheduler.active == ""
        assert all(reader.get_page_bytes(key) is None for key in hashes)
        reader.dispatch(_chapter(*raw))
        reader.dispatch(_chapter(b"new"))
        assert all(reader.get_page_bytes(key) is None for key in hashes)
        current_hash = reader.state.pages[0].page_hash
    finally:
        reader.shutdown()
    assert reader.get_page_bytes(current_hash) is None


def test_font_artifacts_do_not_keep_a_second_copy_of_rendered_images() -> None:
    images = PageImageStore(max_bytes=70_000, spill=True)
    reader = ReaderStore(
        scheduler=_ControlledScheduler(), edit_box_use_case=None,
        glossary_use_case=None, image_store=images,
    )
    try:
        result = replace(_artifact("page"), rendered_image_bytes=b"x" * 80_000)
        reader._store_render(result)
        assert images.get_translated("page") == result.rendered_image_bytes
        assert reader._page_artifacts["page"].rendered_image_bytes == b""
    finally:
        reader.shutdown()


def test_deduplicated_batch_replays_and_streams_to_both_subscribers() -> None:
    emitted = Event()
    finish = Event()

    class Batch:
        def execute(self, pages, *, on_page_done, **kwargs):
            artifacts = tuple(_artifact(page.resolved_hash()) for page in pages)
            on_page_done(pages[0].page_index, artifacts[0])
            emitted.set()
            assert finish.wait(3)
            on_page_done(pages[1].page_index, artifacts[1])
            return artifacts

    scheduler = PrefetchScheduler(None, batch_use_case=Batch())
    try:
        pages = tuple(PageInput("s", "M", "c", "1", i, bytes([i])) for i in range(2))
        first, second = [], []
        a = scheduler.submit_batch(pages, on_page_done=lambda index, _: first.append(index))
        assert emitted.wait(3)
        b = scheduler.submit_batch(pages, on_page_done=lambda index, _: second.append(index))
        assert b is a
        finish.set()
        a.result(timeout=3)
        assert first == second == [0, 1]
    finally:
        finish.set()
        scheduler.shutdown()


def test_failed_page_does_not_prevent_prefetch_continuation() -> None:
    state, _ = reduce_reader(ReaderState(), _chapter(*(bytes([i]) for i in range(11))))
    for index in range(5, 10):
        state, effects = reduce_reader(state, PageTranslationFailedIntent(index, "bad page"))
    assert state.pages[10].status == PageStatus.TRANSLATING
    assert any(
        isinstance(effect, TranslateBatchEffect) and effect.priority == JobPriority.PREFETCH
        for effect in effects
    )


def test_promoting_queued_batch_preserves_future_and_runs_once() -> None:
    start, release = Event(), Event()
    calls = []

    class Batch:
        def execute(self, pages, **kwargs):
            group = tuple(page.page_index for page in pages)
            calls.append(group)
            if group == (0,):
                start.set()
                assert release.wait(3)
            return tuple(_artifact(page.resolved_hash()) for page in pages)

    def inputs(*indices):
        return tuple(
            PageInput("s", "M", "c", "1", index, b"identical", generation=1, chapter_generation=2)
            for index in indices
        )

    scheduler = PrefetchScheduler(None, batch_use_case=Batch())
    try:
        blocker = scheduler.submit_batch(inputs(0))
        assert start.wait(3)
        earlier = scheduler.submit_batch(inputs(1), priority=JobPriority.PREFETCH)
        visible = scheduler.submit_batch(inputs(2, 3), priority=JobPriority.PREFETCH)
        other_epoch = (replace(inputs(1)[0], chapter_generation=3),)
        separate = scheduler.submit_batch(other_epoch, priority=JobPriority.PREFETCH)
        assert separate is not earlier
        scheduler.promote_pages("c", 2, ((3, 1),))
        assert scheduler.submit_batch(inputs(2, 3)) is visible
        release.set()
        for future in (blocker, earlier, visible, separate):
            future.result(timeout=3)
        assert calls == [(0,), (2, 3), (1,), (1,)]
    finally:
        release.set()
        scheduler.shutdown()


def test_chapter_switch_signals_running_work_and_discards_late_progress() -> None:
    entered, release = Event(), Event()
    emitted = []

    class Batch:
        def execute(self, pages, *, on_page_done, **kwargs):
            page = pages[0]
            entered.set()
            assert release.wait(3)
            assert page.is_cancelled()
            artifact = _artifact(page.resolved_hash())
            on_page_done(page.page_index, artifact)
            return (artifact,)

    scheduler = PrefetchScheduler(None, batch_use_case=Batch())
    try:
        page = PageInput("s", "M", "c", "1", 0, b"page", chapter_generation=1)
        scheduler.set_active_chapter("c", chapter_generation=1)
        future = scheduler.submit_batch((page,), on_page_done=lambda *args: emitted.append(args))
        assert entered.wait(3)
        assert scheduler.set_active_chapter("c", chapter_generation=2) == 1
        release.set()
        with pytest.raises(CancelledError):
            future.result(timeout=3)
        assert emitted == []
    finally:
        release.set()
        scheduler.shutdown()


def test_cancelled_gates_release_app_executor_and_cannot_open_old_chapters() -> None:
    old = ChapterInfo("old", "series", "1", language="ja", pages_count=1)
    new = ChapterInfo("new", "series", "2", language="ja", pages_count=1)
    gate_starts = [Event() for _ in range(4)]
    old_gates = [Future() for _ in range(3)]
    reader_opened = Event()
    opened = []
    count = 0

    def submit(pages, *, on_page_done, **kwargs):
        nonlocal count
        index = count
        count += 1
        gate_starts[index].set()
        if index < 3:
            return old_gates[index]
        completed = Future()
        completed.set_result((_artifact(pages[0].resolved_hash()),))
        return completed

    def dispatch_to_reader(intent):
        if isinstance(intent, LoadChapterIntent):
            opened.append(intent)
            reader_opened.set()

    reader = SimpleNamespace(
        submit_gate_batch=submit, cancel_pending=lambda _: 0, dispatch=dispatch_to_reader,
    )
    app = AppStore(
        search_use_case=None, detail_use_case=None,
        load_chapter_use_case=SimpleNamespace(
            execute=lambda chapter, **_: LoadedRemoteChapter(chapter, (b"raw",))
        ),
        library_use_case=SimpleNamespace(list_bookmarks=tuple, list_history=tuple),
        glossary_use_case=SimpleNamespace(get_glossary=lambda _: ()), reader_store=reader,
    )
    try:
        for index in range(3):
            app.dispatch(OpenRemoteChapterIntent(old))
            assert gate_starts[index].wait(3)
            app.dispatch(CancelChapterLoadingIntent())
        app.dispatch(OpenRemoteChapterIntent(new))
        assert reader_opened.wait(3)
        for future in old_gates:
            future.set_result(())
        assert app.state.screen == AppScreen.READER
        assert [intent.chapter_id for intent in opened] == ["new"]
        assert [index for index, _ in opened[0].pre_translated] == [0]
    finally:
        for future in old_gates:
            if not future.done():
                future.set_result(())
        app.shutdown()
