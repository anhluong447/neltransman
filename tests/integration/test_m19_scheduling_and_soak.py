"""Integration & soak tests for M19 Reader-first handoff, local prewarm, and cancel_all."""

from __future__ import annotations

import threading
import time
from concurrent.futures import CancelledError, Future
from types import SimpleNamespace

from nelmantrans.application.catalog_use_cases import LoadedRemoteChapter
from nelmantrans.application.dtos import JobPriority, PageInput, TranslatedPageArtifact
from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.domain.catalog_models import ChapterInfo
from nelmantrans.domain.models import PageTranslationResult
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.presentation.app.intents import (
    OpenRemoteChapterIntent,
    UpdateSettingsIntent,
)
from nelmantrans.presentation.app.state import AppScreen, AppSettings, AppState
from nelmantrans.presentation.app.store import AppStore
from nelmantrans.presentation.reader.intents import LoadChapterIntent


def _artifact(page_hash: str) -> TranslatedPageArtifact:
    return TranslatedPageArtifact(
        page_hash=page_hash,
        rendered_image_bytes=b"rendered",
        detection=DetectionOutput(boxes=()),
        translation=PageTranslationResult(page_hash=page_hash, model_used="stub"),
    )


def test_reader_first_gate_zero_opens_immediately_without_blocking() -> None:
    gate_called = False
    opened: list[LoadChapterIntent] = []
    opened_evt = threading.Event()

    def _submit(pages, *, on_page_done, **kwargs):
        nonlocal gate_called
        gate_called = True
        fut: Future = Future()
        fut.set_result(())
        return fut

    def _dispatch_reader(intent):
        if isinstance(intent, LoadChapterIntent):
            opened.append(intent)
            opened_evt.set()

    reader = SimpleNamespace(
        submit_gate_batch=_submit, cancel_pending=lambda _: 0, dispatch=_dispatch_reader
    )
    chapter = ChapterInfo("ch-instant", "s1", "1", language="ja", pages_count=6)
    app = AppStore(
        search_use_case=None,
        detail_use_case=None,
        load_chapter_use_case=SimpleNamespace(
            execute=lambda ch: LoadedRemoteChapter(ch, tuple(f"img{i}".encode() for i in range(6)))
        ),
        library_use_case=SimpleNamespace(list_bookmarks=tuple, list_history=tuple),
        glossary_use_case=SimpleNamespace(get_glossary=lambda _: ()),
        reader_store=reader,
        initial_state=AppState(settings=AppSettings(reader_gate_size=0)),
    )
    try:
        app.dispatch(OpenRemoteChapterIntent(chapter))
        assert opened_evt.wait(3.0)
        assert app.state.screen == AppScreen.READER
        assert gate_called is False
        assert len(opened) == 1
        assert opened[0].pre_translated == ()
    finally:
        app.shutdown()


def test_fast_gate_size_one_waits_for_only_first_page_on_ten_page_chapter() -> None:
    seen_batch_sizes: list[int] = []
    opened_evt = threading.Event()

    def _submit(pages, *, on_page_done, **kwargs):
        seen_batch_sizes.append(len(pages))
        fut: Future = Future()
        fut.set_result(tuple(_artifact(p.resolved_hash()) for p in pages))
        return fut

    def _dispatch_reader(intent):
        if isinstance(intent, LoadChapterIntent):
            opened_evt.set()

    reader = SimpleNamespace(
        submit_gate_batch=_submit, cancel_pending=lambda _: 0, dispatch=_dispatch_reader
    )
    chapter = ChapterInfo("ch-10", "s1", "10", language="ja", pages_count=10)
    app = AppStore(
        search_use_case=None,
        detail_use_case=None,
        load_chapter_use_case=SimpleNamespace(
            execute=lambda ch: LoadedRemoteChapter(
                ch, tuple(f"page-{i}".encode() for i in range(10))
            )
        ),
        library_use_case=SimpleNamespace(list_bookmarks=tuple, list_history=tuple),
        glossary_use_case=SimpleNamespace(get_glossary=lambda _: ()),
        reader_store=reader,
        initial_state=AppState(settings=AppSettings(reader_gate_size=1)),
    )
    try:
        app.dispatch(OpenRemoteChapterIntent(chapter))
        assert opened_evt.wait(3.0)
        assert seen_batch_sizes == [1]
    finally:
        app.shutdown()


def test_scheduler_cancel_all_and_separate_local_prewarm_soak() -> None:
    started_inflight = threading.Event()
    warmed_hashes: list[str] = []
    warmed_evt = threading.Event()
    warm_thread_names: set[str] = set()

    class _FakeUseCase:
        def _detect(self, page: PageInput) -> DetectionOutput:
            warm_thread_names.add(threading.current_thread().name)
            warmed_hashes.append(page.resolved_hash())
            if len(warmed_hashes) >= 2:
                warmed_evt.set()
            return DetectionOutput(boxes=())

        def execute(
            self, page: PageInput, *, force_retranslate: bool = False, high_quality: bool = False
        ) -> TranslatedPageArtifact:
            if page.page_index == 0 and page.chapter_id == "ch_old":
                started_inflight.set()
                for _ in range(50):
                    if page.is_cancelled is not None and page.is_cancelled():
                        raise CancelledError()
                    time.sleep(0.01)
            return _artifact(page.resolved_hash())

    sched = PrefetchScheduler(_FakeUseCase())
    try:
        p_old_0 = PageInput(
            series_id="s", series_title="S", chapter_id="ch_old", chapter_label="1",
            page_index=0, image_bytes=b"old0",
        )
        p_old_1 = PageInput(
            series_id="s", series_title="S", chapter_id="ch_old", chapter_label="1",
            page_index=1, image_bytes=b"old1",
        )
        f0 = sched.submit(p_old_0, priority=JobPriority.HIGH)
        f1 = sched.submit(p_old_1, priority=JobPriority.PREFETCH)
        assert started_inflight.wait(2.0)

        # Prewarm runs on separate local thread even while network worker is busy!
        sched.prewarm_detection(p_old_0)
        sched.prewarm_detection(p_old_1)
        assert warmed_evt.wait(2.0)
        assert any("local_detect_prewarm" in name for name in warm_thread_names)

        # cancel_all simulates switching translation backend mid-session
        cancelled_count = sched.cancel_all(reason="backend_switch")
        assert cancelled_count >= 1
        assert f1.cancelled()
        try:
            f0.result(timeout=2.0)
        except CancelledError:
            pass

        # Rapid chapter & backend soak: 12 fresh jobs after cancel_all all succeed with 0 ghosts
        for idx in range(12):
            p_new = PageInput(
                series_id="s", series_title="S", chapter_id=f"ch_new_{idx}",
                chapter_label=str(idx), page_index=0, image_bytes=f"new-{idx}".encode(),
            )
            fut = sched.submit(p_new, priority=JobPriority.HIGH)
            art = fut.result(timeout=3.0)
            assert art.page_hash == p_new.resolved_hash()
    finally:
        sched.shutdown()


def test_app_store_backend_switch_invokes_on_backend_changed_callback() -> None:
    switches: list[str] = []
    reader = SimpleNamespace(
        submit_gate_batch=lambda *a, **kw: Future(),
        cancel_pending=lambda _: 0,
        dispatch=lambda _: None,
    )
    app = AppStore(
        search_use_case=None,
        detail_use_case=None,
        load_chapter_use_case=None,
        library_use_case=SimpleNamespace(list_bookmarks=tuple, list_history=tuple),
        glossary_use_case=SimpleNamespace(get_glossary=lambda _: ()),
        reader_store=reader,
        on_backend_changed=switches.append,
    )
    try:
        app.dispatch(
            UpdateSettingsIntent(AppSettings(translation_backend="ocr_gemini_api"))
        )
        assert switches == ["ocr_gemini_api"]
        # Re-saving the same backend does not spuriously cancel active work
        app.dispatch(
            UpdateSettingsIntent(AppSettings(translation_backend="ocr_gemini_api"))
        )
        assert switches == ["ocr_gemini_api"]
        app.dispatch(UpdateSettingsIntent(AppSettings(translation_backend="agy_cli")))
        assert switches == ["ocr_gemini_api", "agy_cli"]
    finally:
        app.shutdown()
