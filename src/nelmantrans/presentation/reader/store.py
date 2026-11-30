"""MVI Store connecting pure reader transitions to Application use cases."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import replace
from uuid import uuid4

from nelmantrans.application.diagnostic_context import (
    bind_diagnostic_context,
    get_diagnostic_context,
    log_event,
)
from nelmantrans.application.dtos import JobPriority, PageInput, TranslatedPageArtifact
from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.application.use_cases import (
    EditBoxTranslationUseCase,
    UpdateGlossaryUseCase,
)
from nelmantrans.presentation.mvi import Store
from nelmantrans.presentation.reader.effects import (
    EditBoxEffect,
    LoadGlossaryEffect,
    PromotePagesEffect,
    ReaderEffect,
    ShowToastEffect,
    SwitchChapterSchedulerEffect,
    TranslateBatchEffect,
    TranslatePageEffect,
    UpsertGlossaryEffect,
)
from nelmantrans.presentation.reader.image_store import PageImageStore
from nelmantrans.presentation.reader.intents import (
    GlossaryLoadedIntent,
    LoadChapterIntent,
    PageTranslationCompletedIntent,
    PageTranslationFailedIntent,
    ReaderIntent,
    UnloadChapterIntent,
)
from nelmantrans.presentation.reader.reducer import accepts_page_result, reduce_reader
from nelmantrans.presentation.reader.state import ReaderMode, ReaderState

_LOG = logging.getLogger(__name__)


class ReaderStore(Store[ReaderState, ReaderIntent, ReaderEffect]):
    """Concrete MVI Store wiring reader side-effects and off-state image store."""

    def __init__(
        self,
        *,
        scheduler: PrefetchScheduler,
        edit_box_use_case: EditBoxTranslationUseCase,
        glossary_use_case: UpdateGlossaryUseCase,
        ui_invoker: Callable[[Callable[[], None]], None] | None = None,
        initial_state: ReaderState | None = None,
        image_store: PageImageStore | None = None,
    ) -> None:
        super().__init__(
            initial_state=initial_state or ReaderState(),
            reducer=reduce_reader,
        )
        self._scheduler = scheduler
        self._edit_box_use_case = edit_box_use_case
        self._glossary_use_case = glossary_use_case
        self._ui_invoker = ui_invoker or (lambda fn: fn())
        self.image_store = image_store or PageImageStore(spill=True)
        self._io_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="reader_io")
        self._closed = False
        self._font_generation = 0
        self._chapter_trace = ""
        self._page_artifacts: dict[str, TranslatedPageArtifact] = {}
        self.register_effect_handler(self._handle_effect)

    def cancel_pending(self, active_chapter_id: str = "") -> int:
        """Cancel translation work outside the given chapter id."""
        return self._scheduler.set_active_chapter(active_chapter_id)

    def submit_gate_batch(
        self,
        pages: tuple[PageInput, ...],
        *,
        high_quality: bool = False,
        on_page_done: Callable[[int, TranslatedPageArtifact], None] | None = None,
    ) -> Future[tuple[TranslatedPageArtifact, ...]]:
        """Synchronously obtain a Future for preparing an initial 5-page gate batch."""
        if pages:
            self._scheduler.set_active_chapter(
                pages[0].chapter_id, chapter_generation=pages[0].chapter_generation,
            )
        return self._scheduler.submit_batch(
            pages,
            priority=JobPriority.HIGH,
            high_quality=high_quality,
            on_page_done=on_page_done,
        )

    def get_page_bytes(self, page_hash: str, *, translated: bool = False) -> bytes | None:
        """Retrieve cached original or rendered page bytes by SHA-256 hash."""
        if translated:
            return self.image_store.get_translated(page_hash)
        return self.image_store.get_original(page_hash)

    def dispatch(self, intent: ReaderIntent) -> ReaderState:
        if self._closed:
            return self.state
        if isinstance(intent, UnloadChapterIntent):
            self.image_store.clear()
            self._page_artifacts.clear()
            if self.state.chapter_id:
                log_event(
                    _LOG, "reader.chapter.closed", level=logging.INFO,
                    trace_id=self._chapter_trace, chapter_id=self.state.chapter_id,
                    chapter_generation=self.state.chapter_generation,
                )
            self._chapter_trace = ""
        elif isinstance(intent, LoadChapterIntent):
            self.image_store.clear()
            self._page_artifacts.clear()
            trace = get_diagnostic_context().get("trace_id")
            self._chapter_trace = str(trace or f"reader-{uuid4().hex}")
            log_event(
                _LOG, "reader.chapter.opened", level=logging.INFO, trace_id=self._chapter_trace,
                chapter_id=intent.chapter_id, page_count=len(intent.page_images),
                page_index=intent.initial_index, reading_direction=intent.reading_direction,
                chapter_generation=self.state.chapter_generation + 1,
            )
            hashes = tuple(
                hashlib.sha256(raw).hexdigest() if raw else "" for raw in intent.page_images
            )
            for page_hash, raw in zip(hashes, intent.page_images, strict=True):
                self.image_store.put_original(page_hash, raw)
            for idx, artifact in intent.pre_translated:
                if 0 <= idx < len(hashes) and artifact.page_hash == hashes[idx]:
                    self._store_render(artifact)
        elif isinstance(intent, PageTranslationCompletedIntent) and accepts_page_result(
            self.state, intent,
        ):
            self._store_render(intent.artifact)
        previous = self.state
        result = super().dispatch(intent)
        if isinstance(intent, (PageTranslationCompletedIntent, PageTranslationFailedIntent)):
            log_event(
                _LOG, "reader.page.result", chapter_id=intent.chapter_id,
                page_index=intent.page_index, generation=intent.generation,
                chapter_generation=intent.chapter_generation,
                outcome="ignored" if result is previous else (
                    "failed" if isinstance(intent, PageTranslationFailedIntent) else "applied"
                ),
            )
        elif previous.current_index != result.current_index:
            log_event(
                _LOG, "reader.page.navigated", trace_id=self._chapter_trace,
                chapter_id=result.chapter_id, page_index=result.current_index,
            )
        return result

    def _run_on_ui(self, fn: Callable[[], None]) -> None:
        if self._closed:
            return
        context = copy_context()
        self._ui_invoker(lambda: context.run(fn))

    def _submit(self, fn: Callable[[], None], operation: str) -> None:
        context = copy_context()

        def work() -> None:
            try:
                fn()
            except Exception:
                log_event(
                    _LOG, "reader.operation.failed", level=logging.ERROR, exc_info=True,
                    operation=operation,
                )
                raise

        self._io_executor.submit(context.run, work)

    def _store_render(self, artifact: TranslatedPageArtifact) -> None:
        if artifact.translation.boxes or not artifact.translation.warnings:
            self.image_store.put_translated(artifact.page_hash, artifact.rendered_image_bytes)
            self._page_artifacts[artifact.page_hash] = replace(artifact, rendered_image_bytes=b"")

    def rerender_loaded_pages(
        self,
        render_page_fn: Callable[[bytes, tuple, tuple, bytes | None], bytes],
        *,
        on_updated: Callable[[], None] | None = None,
    ) -> int:
        """Re-render cached pages with the active renderer font without re-running OCR/LLM."""
        if self._closed:
            return 0
        self._font_generation += 1
        font_generation = self._font_generation
        state = self.state
        chapter_generation = state.chapter_generation
        visible = (
            (state.current_page,) if state.mode == ReaderMode.LONG_STRIP else state.visible_pages
        )
        visible_hashes = {page.page_hash for page in visible if page is not None}
        artifacts = [
            artifact
            for artifact in self._page_artifacts.values()
            if artifact.detection.boxes and artifact.translation.boxes
        ]
        artifacts.sort(key=lambda artifact: artifact.page_hash not in visible_hashes)

        def is_current() -> bool:
            return (
                not self._closed
                and self._font_generation == font_generation
                and self.state.chapter_generation == chapter_generation
            )

        def publish(artifact: TranslatedPageArtifact, rendered: bytes) -> None:
            if not is_current() or self._page_artifacts.get(artifact.page_hash) is not artifact:
                return
            self.image_store.put_translated(artifact.page_hash, rendered)
            if artifact.page_hash in visible_hashes:
                notify()

        def notify() -> None:
            if on_updated is not None and is_current():
                on_updated()

        def render() -> None:
            rendered_background = False
            for artifact in artifacts:
                if not is_current():
                    return
                original = self.image_store.get_original(artifact.page_hash)
                if not original:
                    continue
                rendered = render_page_fn(
                    original,
                    artifact.detection.boxes,
                    artifact.translation.boxes,
                    artifact.detection.mask_png_bytes,
                )
                if is_current():
                    self._run_on_ui(lambda a=artifact, data=rendered: publish(a, data))
                    rendered_background |= artifact.page_hash not in visible_hashes
            if rendered_background:
                self._run_on_ui(notify)

        if artifacts:
            self._submit(render, "rerender_font")
        return len(artifacts)

    def _page_input(
        self, effect: TranslatePageEffect | TranslateBatchEffect,
        index: int, page_hash: str, generation: int,
    ) -> PageInput | None:
        page = PageInput(
            series_id=effect.series_id,
            series_title=effect.series_title,
            chapter_id=effect.chapter_id,
            chapter_label=effect.chapter_label,
            page_index=index,
            image_bytes=self.image_store.get_original(page_hash) or b"",
            page_hash=page_hash,
            source_language=effect.source_language,
            reading_direction=effect.reading_direction,
            recent_lines=effect.recent_lines,
            trace_id=self._chapter_trace,
            generation=generation,
            chapter_generation=effect.chapter_generation,
        )
        if not page.image_bytes:
            self._report_page(page, RuntimeError("Original page bytes missing from image store"))
            return None
        return page

    def _report_page(
        self, page: PageInput, result: TranslatedPageArtifact | Exception,
    ) -> None:
        if isinstance(result, TranslatedPageArtifact) and result.page_hash != page.page_hash:
            result = ValueError("Translation returned a different page hash")
        intent = (
            PageTranslationFailedIntent(
                page.page_index, str(result), page.chapter_id, page.generation,
                page.chapter_generation,
            )
            if isinstance(result, Exception)
            else PageTranslationCompletedIntent(
                page.page_index, result, page.chapter_id, page.generation, page.chapter_generation,
            )
        )
        with bind_diagnostic_context(trace_id=page.trace_id):
            self._run_on_ui(lambda: self.dispatch(intent))

    def _submit_page(
        self, page: PageInput, effect: TranslatePageEffect | TranslateBatchEffect,
    ) -> None:
        future = self._scheduler.submit(
            page, priority=effect.priority, force_retranslate=effect.force_retranslate,
            high_quality=effect.high_quality,
        )

        def complete(done: Future[TranslatedPageArtifact]) -> None:
            try:
                artifact = done.result()
            except CancelledError:
                return
            except Exception as exc:
                self._report_page(page, exc)
            else:
                self._report_page(page, artifact)

        future.add_done_callback(complete)

    def _submit_batch(self, pages: tuple[PageInput, ...], effect: TranslateBatchEffect) -> None:
        submit = getattr(self._scheduler, "submit_batch", None)
        if not callable(submit):
            for page in pages:
                self._submit_page(page, effect)
            return
        unresolved = {page.page_index: page for page in pages}

        def on_page(index: int, artifact: TranslatedPageArtifact) -> None:
            page = unresolved.pop(index, None)
            if page is not None:
                self._report_page(page, artifact)

        def complete(done: Future[tuple[TranslatedPageArtifact, ...]]) -> None:
            error: Exception = RuntimeError("Batch returned no result for this page")
            try:
                artifacts = done.result()
            except CancelledError:
                return
            except Exception as exc:
                error = exc
            else:
                for page, artifact in zip(pages, artifacts, strict=False):
                    on_page(page.page_index, artifact)
            for page in tuple(unresolved.values()):
                self._report_page(page, error)

        future = submit(
            pages, priority=effect.priority, force_retranslate=effect.force_retranslate,
            high_quality=effect.high_quality, on_page_done=on_page,
        )
        future.add_done_callback(complete)

    def _handle_effect(self, effect: ReaderEffect) -> None:
        if self._closed:
            return

        if isinstance(effect, SwitchChapterSchedulerEffect):
            self._scheduler.set_active_chapter(
                effect.chapter_id, chapter_generation=effect.chapter_generation,
            )
            return

        if isinstance(effect, PromotePagesEffect):
            self._scheduler.promote_pages(
                effect.chapter_id, effect.chapter_generation, effect.pages,
            )
            return

        if isinstance(effect, TranslatePageEffect):
            page = self._page_input(effect, effect.page_index, effect.page_hash, effect.generation)
            if page is not None:
                self._submit_page(page, effect)
            return

        if isinstance(effect, TranslateBatchEffect):
            pages = tuple(
                page for index, page_hash, generation in effect.pages
                if (page := self._page_input(effect, index, page_hash, generation)) is not None
            )
            if pages:
                self._submit_batch(pages, effect)
            return

        if isinstance(effect, EditBoxEffect):
            orig = self.image_store.get_original(effect.page_hash)
            if not orig:
                self._run_on_ui(
                    lambda: self.dispatch(
                        PageTranslationFailedIntent(
                            effect.page_index,
                            "Original page bytes missing for box edit",
                            chapter_id=effect.chapter_id,
                            generation=effect.generation,
                            chapter_generation=effect.chapter_generation,
                        )
                    )
                )
                return

            def _work_edit() -> None:
                try:
                    artifact = self._edit_box_use_case.execute(
                        page_hash=effect.page_hash,
                        original_image_bytes=orig,
                        box_id=effect.box_id,
                        new_vi_text=effect.new_vi_text,
                        reading_direction=effect.reading_direction,
                    )
                except Exception as exc:
                    log_event(
                        _LOG, "reader.operation.failed", level=logging.ERROR,
                        operation="edit_box", chapter_id=effect.chapter_id,
                        page_index=effect.page_index, generation=effect.generation,
                        exc_info=True,
                    )
                    msg = str(exc)
                    self._run_on_ui(
                        lambda m=msg: self.dispatch(
                            PageTranslationFailedIntent(
                                effect.page_index,
                                m,
                                chapter_id=effect.chapter_id,
                                generation=effect.generation,
                                chapter_generation=effect.chapter_generation,
                            )
                        )
                    )
                    return
                self._run_on_ui(
                    lambda a=artifact: self.dispatch(
                        PageTranslationCompletedIntent(
                            effect.page_index,
                            a,
                            chapter_id=effect.chapter_id,
                            generation=effect.generation,
                            chapter_generation=effect.chapter_generation,
                        )
                    )
                )

            with bind_diagnostic_context(trace_id=self._chapter_trace):
                self._submit(_work_edit, "edit_box")
            return

        if isinstance(effect, UpsertGlossaryEffect):
            if not effect.series_id:
                return

            def _work_upsert() -> None:
                merged = self._glossary_use_case.upsert_entries(
                    effect.series_id, (effect.entry,)
                )
                self._run_on_ui(
                    lambda: self.dispatch(GlossaryLoadedIntent(merged, effect.chapter_generation))
                )

            self._submit(_work_upsert, "upsert_glossary")
            return

        if isinstance(effect, LoadGlossaryEffect):
            if not effect.series_id:
                return

            def _work_load_gl() -> None:
                entries = self._glossary_use_case.get_glossary(effect.series_id)
                self._run_on_ui(
                    lambda: self.dispatch(GlossaryLoadedIntent(entries, effect.chapter_generation))
                )

            self._submit(_work_load_gl, "load_glossary")
            return

        if isinstance(effect, ShowToastEffect):
            # View effect listeners can display transient toasts directly.
            return

    def shutdown(self, *, wait: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        self._io_executor.shutdown(wait=wait, cancel_futures=True)
        self.image_store.clear()
