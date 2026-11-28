"""MVI Store connecting pure reader transitions to Application use cases."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from nelmantrans.application.dtos import PageInput
from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.application.use_cases import (
    EditBoxTranslationUseCase,
    UpdateGlossaryUseCase,
)
from nelmantrans.presentation.mvi import Store
from nelmantrans.presentation.reader.effects import (
    EditBoxEffect,
    LoadGlossaryEffect,
    ReaderEffect,
    ShowToastEffect,
    SwitchChapterSchedulerEffect,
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
)
from nelmantrans.presentation.reader.reducer import reduce_reader
from nelmantrans.presentation.reader.state import ReaderState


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
        self.image_store = image_store or PageImageStore()
        self._io_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="reader_io")
        self._closed = False
        self.register_effect_handler(self._handle_effect)

    def get_page_bytes(self, page_hash: str, *, translated: bool = False) -> bytes | None:
        """Retrieve cached original or rendered page bytes by SHA-256 hash."""
        if translated:
            return self.image_store.get_translated(page_hash)
        return self.image_store.get_original(page_hash)

    def dispatch(self, intent: ReaderIntent) -> ReaderState:
        if isinstance(intent, LoadChapterIntent):
            for raw in intent.page_images:
                if raw:
                    self.image_store.put_original(hashlib.sha256(raw).hexdigest(), raw)
        elif isinstance(intent, PageTranslationCompletedIntent):
            if intent.artifact.rendered_image_bytes:
                self.image_store.put_translated(
                    intent.artifact.page_hash, intent.artifact.rendered_image_bytes
                )
        return super().dispatch(intent)

    def _run_on_ui(self, fn: Callable[[], None]) -> None:
        if self._closed:
            return
        self._ui_invoker(fn)

    def _handle_effect(self, effect: ReaderEffect) -> None:
        if self._closed:
            return

        if isinstance(effect, SwitchChapterSchedulerEffect):
            self._scheduler.set_active_chapter(effect.chapter_id)
            return

        if isinstance(effect, TranslatePageEffect):
            orig = self.image_store.get_original(effect.page_hash)
            if not orig:
                self._run_on_ui(
                    lambda: self.dispatch(
                        PageTranslationFailedIntent(
                            effect.page_index,
                            "Original page bytes missing from image store",
                            chapter_id=effect.chapter_id,
                            generation=effect.generation,
                        )
                    )
                )
                return

            page_input = PageInput(
                series_id=effect.series_id,
                series_title=effect.series_title,
                chapter_id=effect.chapter_id,
                chapter_label=effect.chapter_label,
                page_index=effect.page_index,
                image_bytes=orig,
                page_hash=effect.page_hash,
                source_language=effect.source_language,
                reading_direction=effect.reading_direction,
                recent_lines=effect.recent_lines,
            )
            fut = self._scheduler.submit(
                page_input,
                priority=effect.priority,
                force_retranslate=effect.force_retranslate,
                high_quality=effect.high_quality,
            )

            def _on_done(
                done_fut,
                idx: int = effect.page_index,
                cid: str = effect.chapter_id,
                gen: int = effect.generation,
            ) -> None:
                if self._closed or done_fut.cancelled():
                    return
                try:
                    artifact = done_fut.result()
                except Exception as exc:
                    err_msg = str(exc)
                    self._run_on_ui(
                        lambda m=err_msg: self.dispatch(
                            PageTranslationFailedIntent(idx, m, chapter_id=cid, generation=gen)
                        )
                    )
                    return
                self._run_on_ui(
                    lambda a=artifact: self.dispatch(
                        PageTranslationCompletedIntent(idx, a, chapter_id=cid, generation=gen)
                    )
                )

            fut.add_done_callback(_on_done)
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
                    msg = str(exc)
                    self._run_on_ui(
                        lambda m=msg: self.dispatch(
                            PageTranslationFailedIntent(
                                effect.page_index,
                                m,
                                chapter_id=effect.chapter_id,
                                generation=effect.generation,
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
                        )
                    )
                )

            self._io_executor.submit(_work_edit)
            return

        if isinstance(effect, UpsertGlossaryEffect):
            if not effect.series_id:
                return

            def _work_upsert() -> None:
                merged = self._glossary_use_case.upsert_entries(
                    effect.series_id, (effect.entry,)
                )
                self._run_on_ui(lambda e=merged: self.dispatch(GlossaryLoadedIntent(e)))

            self._io_executor.submit(_work_upsert)
            return

        if isinstance(effect, LoadGlossaryEffect):
            if not effect.series_id:
                return

            def _work_load_gl() -> None:
                entries = self._glossary_use_case.get_glossary(effect.series_id)
                self._run_on_ui(lambda e=entries: self.dispatch(GlossaryLoadedIntent(e)))

            self._io_executor.submit(_work_load_gl)
            return

        if isinstance(effect, ShowToastEffect):
            # View effect listeners can display transient toasts directly.
            return

    def shutdown(self, *, wait: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        self._io_executor.shutdown(wait=wait, cancel_futures=True)
