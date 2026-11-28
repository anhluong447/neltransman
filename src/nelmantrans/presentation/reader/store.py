"""MVI Store connecting pure reader transitions to Application use cases."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from uuid import uuid4

from nelmantrans.application.diagnostic_context import (
    bind_diagnostic_context,
    get_diagnostic_context,
    log_event,
)
from nelmantrans.application.dtos import JobPriority, PageInput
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
)
from nelmantrans.presentation.reader.reducer import reduce_reader
from nelmantrans.presentation.reader.state import ReaderState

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
        self.image_store = image_store or PageImageStore()
        self._io_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="reader_io")
        self._closed = False
        self._chapter_trace = ""
        self.register_effect_handler(self._handle_effect)

    def cancel_pending(self, active_chapter_id: str = "") -> int:
        """Cancel queued translation jobs outside the given chapter id."""
        return self._scheduler.set_active_chapter(active_chapter_id)

    def submit_gate_batch(
        self,
        pages: tuple[PageInput, ...],
        *,
        high_quality: bool = False,
        on_page_done: Callable[[int, object], None] | None = None,
    ):
        """Synchronously obtain a Future for preparing an initial 5-page gate batch."""
        for p in pages:
            if p.image_bytes:
                self.image_store.put_original(p.resolved_hash(), p.image_bytes)
        self._scheduler.set_active_chapter(pages[0].chapter_id if pages else "")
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
        if isinstance(intent, LoadChapterIntent):
            trace = get_diagnostic_context().get("trace_id")
            self._chapter_trace = str(trace or f"reader-{uuid4().hex}")
            log_event(
                _LOG, "reader.chapter.opened", level=logging.INFO, trace_id=self._chapter_trace,
                chapter_id=intent.chapter_id, page_count=len(intent.page_images),
                page_index=intent.initial_index, reading_direction=intent.reading_direction,
            )
            for raw in intent.page_images:
                if raw:
                    self.image_store.put_original(hashlib.sha256(raw).hexdigest(), raw)
            for _idx, art in intent.pre_translated:
                if art.rendered_image_bytes:
                    self.image_store.put_translated(art.page_hash, art.rendered_image_bytes)
        elif isinstance(intent, PageTranslationCompletedIntent):
            if intent.artifact.rendered_image_bytes:
                self.image_store.put_translated(
                    intent.artifact.page_hash, intent.artifact.rendered_image_bytes
                )
        previous = self.state
        result = super().dispatch(intent)
        if isinstance(intent, (PageTranslationCompletedIntent, PageTranslationFailedIntent)):
            log_event(
                _LOG, "reader.page.result", chapter_id=intent.chapter_id,
                page_index=intent.page_index, generation=intent.generation,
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

    def _handle_effect(self, effect: ReaderEffect) -> None:
        if self._closed:
            return

        if isinstance(effect, SwitchChapterSchedulerEffect):
            self._scheduler.set_active_chapter(effect.chapter_id)
            return

        if isinstance(effect, TranslatePageEffect):
            orig = self.image_store.get_original(effect.page_hash)
            if not orig:
                log_event(
                    _LOG, "reader.page.unavailable", level=logging.WARNING,
                    trace_id=self._chapter_trace, chapter_id=effect.chapter_id,
                    page_index=effect.page_index, reason="original_missing",
                )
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
                trace_id=self._chapter_trace,
                generation=effect.generation,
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
                with bind_diagnostic_context(trace_id=page_input.trace_id):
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

        if isinstance(effect, TranslateBatchEffect):
            batch_inputs: list[PageInput] = []
            gen_map: dict[int, int] = {}
            missing_entries: list[tuple[int, int]] = []
            for p_idx, p_hash, p_gen in effect.pages:
                orig = self.image_store.get_original(p_hash)
                if not orig:
                    missing_entries.append((p_idx, p_gen))
                    continue
                gen_map[p_idx] = p_gen
                batch_inputs.append(
                    PageInput(
                        series_id=effect.series_id,
                        series_title=effect.series_title,
                        chapter_id=effect.chapter_id,
                        chapter_label=effect.chapter_label,
                        page_index=p_idx,
                        image_bytes=orig,
                        page_hash=p_hash,
                        source_language=effect.source_language,
                        reading_direction=effect.reading_direction,
                        recent_lines=effect.recent_lines,
                        trace_id=self._chapter_trace,
                        generation=p_gen,
                    )
                )

            for m_idx, m_gen in missing_entries:
                self._run_on_ui(
                    lambda idx=m_idx, gen=m_gen: self.dispatch(
                        PageTranslationFailedIntent(
                            idx,
                            "Original page bytes missing from image store",
                            chapter_id=effect.chapter_id,
                            generation=gen,
                        )
                    )
                )

            if not batch_inputs:
                return

            cid = effect.chapter_id
            trace = self._chapter_trace

            def _on_page_done(
                p_idx: int,
                artifact,
                chap_id: str = cid,
                g_map: dict[int, int] = gen_map,
                tr_id: str = trace,
            ) -> None:
                if self._closed:
                    return
                p_gen = g_map.get(p_idx, 0)
                with bind_diagnostic_context(trace_id=tr_id):
                    self._run_on_ui(
                        lambda a=artifact, idx=p_idx, gen=p_gen: self.dispatch(
                            PageTranslationCompletedIntent(
                                idx, a, chapter_id=chap_id, generation=gen
                            )
                        )
                    )

            submit_batch_fn = getattr(self._scheduler, "submit_batch", None)
            if callable(submit_batch_fn):
                fut = submit_batch_fn(
                    tuple(batch_inputs),
                    priority=effect.priority,
                    force_retranslate=effect.force_retranslate,
                    high_quality=effect.high_quality,
                    on_page_done=_on_page_done,
                )

                def _on_batch_done(
                    done_fut,
                    chap_id: str = cid,
                    g_map: dict[int, int] = gen_map,
                    tr_id: str = trace,
                ) -> None:
                    if self._closed or done_fut.cancelled():
                        return
                    with bind_diagnostic_context(trace_id=tr_id):
                        try:
                            done_fut.result()
                        except Exception as exc:
                            err_msg = str(exc)
                            for p_idx, p_gen in g_map.items():
                                self._run_on_ui(
                                    lambda m=err_msg, idx=p_idx, gen=p_gen: self.dispatch(
                                        PageTranslationFailedIntent(
                                            idx, m, chapter_id=chap_id, generation=gen
                                        )
                                    )
                                )

                fut.add_done_callback(_on_batch_done)
            else:
                for p_in in batch_inputs:
                    sfut = self._scheduler.submit(
                        p_in,
                        priority=effect.priority,
                        force_retranslate=effect.force_retranslate,
                        high_quality=effect.high_quality,
                    )

                    def _on_single_done(
                        done_fut,
                        idx: int = p_in.page_index,
                        chap_id: str = cid,
                        gen: int = p_in.generation,
                        tr_id: str = trace,
                    ) -> None:
                        if self._closed or done_fut.cancelled():
                            return
                        with bind_diagnostic_context(trace_id=tr_id):
                            try:
                                art = done_fut.result()
                            except Exception as exc:
                                err_msg = str(exc)
                                self._run_on_ui(
                                    lambda m=err_msg: self.dispatch(
                                        PageTranslationFailedIntent(
                                            idx, m, chapter_id=chap_id, generation=gen
                                        )
                                    )
                                )
                                return
                            self._run_on_ui(
                                lambda a=art: self.dispatch(
                                    PageTranslationCompletedIntent(
                                        idx, a, chapter_id=chap_id, generation=gen
                                    )
                                )
                            )

                    sfut.add_done_callback(_on_single_done)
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
                self._run_on_ui(lambda e=merged: self.dispatch(GlossaryLoadedIntent(e)))

            self._submit(_work_upsert, "upsert_glossary")
            return

        if isinstance(effect, LoadGlossaryEffect):
            if not effect.series_id:
                return

            def _work_load_gl() -> None:
                entries = self._glossary_use_case.get_glossary(effect.series_id)
                self._run_on_ui(lambda e=entries: self.dispatch(GlossaryLoadedIntent(e)))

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
