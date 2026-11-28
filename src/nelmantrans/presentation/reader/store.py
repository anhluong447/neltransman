"""MVI Store connecting pure reader transitions to Application use cases."""

from __future__ import annotations

from collections.abc import Callable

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
from nelmantrans.presentation.reader.intents import (
    GlossaryLoadedIntent,
    PageTranslationCompletedIntent,
    PageTranslationFailedIntent,
    ReaderIntent,
)
from nelmantrans.presentation.reader.reducer import reduce_reader
from nelmantrans.presentation.reader.state import ReaderState


class ReaderStore(Store[ReaderState, ReaderIntent, ReaderEffect]):
    """Concrete MVI Store wiring reader side-effects to application use cases."""

    def __init__(
        self,
        *,
        scheduler: PrefetchScheduler,
        edit_box_use_case: EditBoxTranslationUseCase,
        glossary_use_case: UpdateGlossaryUseCase,
        ui_invoker: Callable[[Callable[[], None]], None] | None = None,
        initial_state: ReaderState | None = None,
    ) -> None:
        super().__init__(
            initial_state=initial_state or ReaderState(),
            reducer=reduce_reader,
        )
        self._scheduler = scheduler
        self._edit_box_use_case = edit_box_use_case
        self._glossary_use_case = glossary_use_case
        self._ui_invoker = ui_invoker or (lambda fn: fn())
        self.register_effect_handler(self._handle_effect)

    def _run_on_ui(self, fn: Callable[[], None]) -> None:
        self._ui_invoker(fn)

    def _handle_effect(self, effect: ReaderEffect) -> None:
        if isinstance(effect, SwitchChapterSchedulerEffect):
            self._scheduler.set_active_chapter(effect.chapter_id)
            return

        if isinstance(effect, TranslatePageEffect):
            fut = self._scheduler.submit(
                effect.page,
                priority=effect.priority,
                force_retranslate=effect.force_retranslate,
                high_quality=effect.high_quality,
            )

            def _on_done(done_fut, idx=effect.page_index) -> None:
                if done_fut.cancelled():
                    return
                try:
                    artifact = done_fut.result()
                except Exception as exc:
                    err_msg = str(exc)
                    self._run_on_ui(
                        lambda m=err_msg: self.dispatch(PageTranslationFailedIntent(idx, m))
                    )
                    return
                self._run_on_ui(
                    lambda a=artifact: self.dispatch(PageTranslationCompletedIntent(idx, a))
                )

            fut.add_done_callback(_on_done)
            return

        if isinstance(effect, EditBoxEffect):
            try:
                artifact = self._edit_box_use_case.execute(
                    page_hash=effect.page_hash,
                    original_image_bytes=effect.original_bytes,
                    box_id=effect.box_id,
                    new_vi_text=effect.new_vi_text,
                )
            except Exception as exc:
                self.dispatch(PageTranslationFailedIntent(effect.page_index, str(exc)))
                return
            self.dispatch(PageTranslationCompletedIntent(effect.page_index, artifact))
            return

        if isinstance(effect, UpsertGlossaryEffect):
            if not effect.series_id:
                return
            merged = self._glossary_use_case.upsert_entries(effect.series_id, (effect.entry,))
            self.dispatch(GlossaryLoadedIntent(merged))
            return

        if isinstance(effect, LoadGlossaryEffect):
            if not effect.series_id:
                return
            entries = self._glossary_use_case.get_glossary(effect.series_id)
            self.dispatch(GlossaryLoadedIntent(entries))
            return

        if isinstance(effect, ShowToastEffect):
            # View effect listeners can display transient toasts directly.
            return
