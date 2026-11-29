"""Pure deterministic MVI reducer for the manga reader (zero I/O, zero Qt)."""

from __future__ import annotations

from dataclasses import replace

from nelmantrans.application.dtos import JobPriority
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
from nelmantrans.presentation.reader.intents import (
    DismissToastIntent,
    EditBoxIntent,
    GlossaryLoadedIntent,
    LoadChapterIntent,
    NavigateToPageIntent,
    NextPageIntent,
    PageTranslationCompletedIntent,
    PageTranslationFailedIntent,
    PrevPageIntent,
    ReaderIntent,
    RetranslateCurrentPageIntent,
    RetranslatePageIntent,
    SetBatchSizeIntent,
    SetDisplayDirectionIntent,
    SetPeekOriginalIntent,
    SetPreferHighQualityIntent,
    SwitchModeIntent,
    ToggleFocusModeIntent,
    ToggleFullscreenIntent,
    ToggleOriginalIntent,
    ToggleSidebarIntent,
    UnloadChapterIntent,
    UpsertGlossaryIntent,
)
from nelmantrans.presentation.reader.state import (
    PageStatus,
    PageViewModel,
    ReaderMode,
    ReaderState,
)


def _clamp_index(index: int, total: int) -> int:
    if total <= 0:
        return 0
    return max(0, min(total - 1, index))


def _build_recent_lines(state: ReaderState, page_index: int) -> tuple[str, ...]:
    recent_lines: list[str] = []
    if page_index > 0:
        prev_page = state.pages[page_index - 1]
        for b in prev_page.boxes[-4:]:
            if b.vi.strip():
                recent_lines.append(b.vi.strip())
    return tuple(recent_lines)


def _make_translate_effect(
    state: ReaderState,
    page: PageViewModel,
    *,
    priority: JobPriority,
    force_retranslate: bool = False,
    high_quality: bool | None = None,
) -> TranslatePageEffect:
    use_hq = state.prefer_high_quality if high_quality is None else high_quality
    return TranslatePageEffect(
        page_index=page.page_index,
        page_hash=page.page_hash,
        series_id=state.series_id,
        series_title=state.series_title,
        chapter_id=state.chapter_id,
        chapter_label=state.chapter_label,
        source_language=state.source_language,
        reading_direction=state.reading_direction,
        recent_lines=_build_recent_lines(state, page.page_index),
        priority=priority,
        generation=page.generation,
        force_retranslate=force_retranslate,
        high_quality=use_hq,
        chapter_generation=state.chapter_generation,
    )


BATCH_SIZE = 5


def _make_batch_effect(
    state: ReaderState,
    batch_pages: list[PageViewModel],
    *,
    priority: JobPriority,
    force_retranslate: bool = False,
    high_quality: bool | None = None,
) -> TranslateBatchEffect:
    use_hq = state.prefer_high_quality if high_quality is None else high_quality
    first_idx = batch_pages[0].page_index
    return TranslateBatchEffect(
        pages=tuple((p.page_index, p.page_hash, p.generation) for p in batch_pages),
        series_id=state.series_id,
        series_title=state.series_title,
        chapter_id=state.chapter_id,
        chapter_label=state.chapter_label,
        source_language=state.source_language,
        reading_direction=state.reading_direction,
        recent_lines=_build_recent_lines(state, first_idx),
        priority=priority,
        force_retranslate=force_retranslate,
        high_quality=use_hq,
        chapter_generation=state.chapter_generation,
    )


def _schedule_visible_and_prefetch(
    state: ReaderState,
    *,
    batch_size: int | None = None,
    promote_visible: bool = False,
) -> tuple[ReaderState, tuple[ReaderEffect, ...]]:
    """Keep the current batch HIGH priority and quietly roll the next batch."""
    if not state.pages:
        return state, ()

    effective_batch = max(1, batch_size if batch_size is not None else state.batch_size)
    effects: list[ReaderEffect] = []
    pages = list(state.pages)
    total = len(pages)

    visible_indices = [state.current_index]
    if state.mode == ReaderMode.DOUBLE and state.current_index + 1 < total:
        visible_indices.append(state.current_index + 1)

    if promote_visible:
        queued = tuple(
            (idx, pages[idx].generation)
            for idx in visible_indices if pages[idx].status == PageStatus.TRANSLATING
        )
        if queued:
            effects.append(PromotePagesEffect(state.chapter_id, state.chapter_generation, queued))

    high_batch_ids = sorted({idx // effective_batch for idx in visible_indices})
    for b_idx in high_batch_ids:
        start = b_idx * effective_batch
        end = min(total, start + effective_batch)
        to_run: list[PageViewModel] = []
        for idx in range(start, end):
            p = pages[idx]
            if p.status == PageStatus.IDLE:
                updated = replace(
                    p,
                    status=PageStatus.TRANSLATING,
                    error_message="",
                    generation=p.generation + 1,
                )
                pages[idx] = updated
                to_run.append(updated)
        if to_run:
            effects.append(_make_batch_effect(state, to_run, priority=JobPriority.HIGH))

    # Quietly prefetch the next unfinished batch so user never hits a stall
    start_after = max(high_batch_ids) + 1
    num_batches = (total + effective_batch - 1) // effective_batch
    for b_idx in range(start_after, num_batches):
        start = b_idx * effective_batch
        end = min(total, start + effective_batch)
        batch_slice = pages[start:end]
        if all(p.status == PageStatus.READY for p in batch_slice):
            continue
        if any(p.status == PageStatus.TRANSLATING for p in batch_slice):
            # Already translating this prefetch batch; wait until it finishes before next one
            break
        idle_pages = [p for p in batch_slice if p.status == PageStatus.IDLE]
        if idle_pages:
            updated_batch: list[PageViewModel] = []
            for p in idle_pages:
                upd = replace(p, status=PageStatus.TRANSLATING, generation=p.generation + 1)
                pages[p.page_index] = upd
                updated_batch.append(upd)
            effects.append(
                _make_batch_effect(state, updated_batch, priority=JobPriority.PREFETCH)
            )
            break

    return replace(state, pages=tuple(pages)), tuple(effects)


def _schedule_page_retranslate(
    state: ReaderState, page_index: int
) -> tuple[ReaderState, tuple[ReaderEffect, ...]]:
    if not (0 <= page_index < state.total_pages):
        return state, ()
    page = state.pages[page_index]
    updated = replace(
        page,
        status=PageStatus.TRANSLATING,
        error_message="",
        generation=page.generation + 1,
    )
    next_state = state.with_page(page_index, updated)
    return next_state, (
        _make_translate_effect(
            next_state,
            updated,
            priority=JobPriority.HIGH,
            force_retranslate=True,
            high_quality=True,
        ),
        ShowToastEffect("Đang dịch lại kỹ bằng model Pro..."),
    )


def accepts_page_result(
    state: ReaderState,
    intent: PageTranslationCompletedIntent | PageTranslationFailedIntent,
) -> bool:
    if intent.chapter_id and intent.chapter_id != state.chapter_id:
        return False
    if intent.chapter_generation and intent.chapter_generation != state.chapter_generation:
        return False
    if not 0 <= intent.page_index < state.total_pages:
        return False
    page = state.pages[intent.page_index]
    if (intent.chapter_generation or intent.generation) and intent.generation != page.generation:
        return False
    return (
        isinstance(intent, PageTranslationFailedIntent)
        or page.page_hash == intent.artifact.page_hash
    )


def reduce_reader(
    state: ReaderState,
    intent: ReaderIntent,
) -> tuple[ReaderState, tuple[ReaderEffect, ...]]:
    """Pure state transition function for the manga reader MVI loop."""
    if isinstance(intent, UnloadChapterIntent):
        generation = state.chapter_generation + 1
        return ReaderState(
            chapter_generation=generation, prefer_high_quality=state.prefer_high_quality,
            mode=state.mode, sidebar_open=state.sidebar_open, fullscreen=state.fullscreen,
            batch_size=state.batch_size,
        ), (SwitchChapterSchedulerEffect("", generation),)

    if isinstance(intent, LoadChapterIntent):
        err_map = dict(intent.page_errors)
        pre_map = dict(intent.pre_translated)
        summary = intent.chapter_summary
        raw_pages: list[PageViewModel] = []
        for idx, raw in enumerate(intent.page_images):
            vm = PageViewModel.from_raw(idx, raw)
            art = pre_map.get(idx)
            if raw and art is not None and art.page_hash == vm.page_hash:
                tr = art.translation
                det = art.detection
                has_total_failure = not tr.boxes and bool(tr.warnings)
                if not has_total_failure:
                    summary = tr.summary or summary
                    vm = replace(
                        vm,
                        has_translated=bool(art.rendered_image_bytes),
                        detected_boxes=det.boxes,
                        image_size=(det.image_width, det.image_height),
                        boxes=tr.boxes,
                        status=PageStatus.READY,
                        from_cache=art.from_cache,
                        warnings=tr.warnings,
                    )
                else:
                    vm = replace(
                        vm, status=PageStatus.ERROR, warnings=tr.warnings,
                        error_message="; ".join(tr.warnings),
                    )
            if vm.status != PageStatus.READY and (idx in err_map or not raw):
                vm = replace(
                    vm,
                    status=PageStatus.ERROR,
                    error_message=err_map.get(idx, "Page download failed"),
                )
            raw_pages.append(vm)
        pages = tuple(raw_pages)
        idx = _clamp_index(intent.initial_index, len(pages))
        prefer_hq = (
            state.prefer_high_quality
            if intent.prefer_high_quality is None
            else intent.prefer_high_quality
        )
        resolved_batch_size = (
            max(1, min(5, intent.batch_size))
            if intent.batch_size is not None
            else state.batch_size
        )
        next_state = replace(
            state,
            series_id=intent.series_id,
            series_title=intent.series_title,
            chapter_id=intent.chapter_id,
            chapter_label=intent.chapter_label,
            chapter_generation=state.chapter_generation + 1,
            source_language=intent.source_language,
            reading_direction=intent.reading_direction,
            prefer_high_quality=prefer_hq,
            batch_size=resolved_batch_size,
            pages=pages,
            current_index=idx,
            peek_original=False,
            glossary=intent.glossary,
            chapter_summary=summary,
            toast_message="",
        )
        effects: list[ReaderEffect] = [
            SwitchChapterSchedulerEffect(intent.chapter_id, next_state.chapter_generation),
            LoadGlossaryEffect(intent.series_id, next_state.chapter_generation),
        ]
        scheduled_state, sched_effects = _schedule_visible_and_prefetch(next_state)
        effects.extend(sched_effects)
        return scheduled_state, tuple(effects)

    if isinstance(intent, NavigateToPageIntent):
        if not state.pages:
            return state, ()
        target = _clamp_index(intent.page_index, state.total_pages)
        if target == state.current_index:
            return state, ()
        next_state = replace(state, current_index=target, peek_original=False)
        return _schedule_visible_and_prefetch(next_state, promote_visible=True)

    if isinstance(intent, NextPageIntent):
        if not state.pages:
            return state, ()
        step = 2 if state.mode == ReaderMode.DOUBLE else 1
        target = _clamp_index(state.current_index + step, state.total_pages)
        if target == state.current_index:
            return state, (ShowToastEffect("Đã ở trang cuối của chương"),)
        next_state = replace(state, current_index=target, peek_original=False)
        return _schedule_visible_and_prefetch(next_state, promote_visible=True)

    if isinstance(intent, PrevPageIntent):
        if not state.pages:
            return state, ()
        step = 2 if state.mode == ReaderMode.DOUBLE else 1
        target = _clamp_index(state.current_index - step, state.total_pages)
        if target == state.current_index:
            return state, (ShowToastEffect("Đã ở trang đầu của chương"),)
        next_state = replace(state, current_index=target, peek_original=False)
        return _schedule_visible_and_prefetch(next_state, promote_visible=True)

    if isinstance(intent, SetPeekOriginalIntent):
        if state.peek_original == intent.peeking:
            return state, ()
        return replace(state, peek_original=intent.peeking), ()

    if isinstance(intent, ToggleOriginalIntent):
        return replace(state, original_selected=not state.original_selected), ()

    if isinstance(intent, SetDisplayDirectionIntent):
        if intent.direction not in ("ltr", "rtl") or state.display_direction == intent.direction:
            return state, ()
        return replace(state, display_direction=intent.direction), ()

    if isinstance(intent, ToggleFocusModeIntent):
        return replace(state, focus_mode=not state.focus_mode), ()

    if isinstance(intent, ToggleSidebarIntent):
        return replace(state, sidebar_open=not state.sidebar_open), ()

    if isinstance(intent, ToggleFullscreenIntent):
        return replace(state, fullscreen=not state.fullscreen), ()

    if isinstance(intent, SwitchModeIntent):
        if state.mode == intent.mode:
            return state, ()
        next_state = replace(state, mode=intent.mode)
        return _schedule_visible_and_prefetch(next_state, promote_visible=True)

    if isinstance(intent, SetPreferHighQualityIntent):
        if state.prefer_high_quality == intent.prefer_high_quality:
            return state, ()
        return replace(state, prefer_high_quality=intent.prefer_high_quality), ()

    if isinstance(intent, SetBatchSizeIntent):
        clamped = max(1, min(5, int(intent.batch_size)))
        if state.batch_size == clamped:
            return state, ()
        return replace(state, batch_size=clamped), ()

    if isinstance(intent, RetranslateCurrentPageIntent):
        return _schedule_page_retranslate(state, state.current_index)

    if isinstance(intent, RetranslatePageIntent):
        return _schedule_page_retranslate(state, intent.page_index)

    if isinstance(intent, EditBoxIntent):
        if not (0 <= intent.page_index < state.total_pages):
            return state, ()
        page = state.pages[intent.page_index]
        return state, (
            EditBoxEffect(
                page_index=intent.page_index,
                page_hash=page.page_hash,
                box_id=intent.box_id,
                new_vi_text=intent.new_vi_text,
                reading_direction=state.reading_direction,
                chapter_id=state.chapter_id,
                generation=page.generation,
                chapter_generation=state.chapter_generation,
            ),
        )

    if isinstance(intent, UpsertGlossaryIntent):
        return state, (
            UpsertGlossaryEffect(state.series_id, intent.entry, state.chapter_generation),
        )

    if isinstance(intent, PageTranslationCompletedIntent):
        if not accepts_page_result(state, intent):
            return state, ()
        idx = intent.page_index
        page = state.pages[idx]

        tr = intent.artifact.translation
        det = intent.artifact.detection
        has_total_failure = not tr.boxes and bool(tr.warnings)
        updated = replace(
            page,
            has_translated=bool(intent.artifact.rendered_image_bytes) and not has_total_failure,
            detected_boxes=det.boxes,
            image_size=(det.image_width, det.image_height),
            boxes=tr.boxes,
            status=PageStatus.ERROR if has_total_failure else PageStatus.READY,
            from_cache=intent.artifact.from_cache,
            warnings=tr.warnings,
            error_message="; ".join(tr.warnings) if has_total_failure else "",
        )
        next_state = state.with_page(idx, updated)
        if tr.summary:
            next_state = replace(next_state, chapter_summary=tr.summary)

        effects: list[ReaderEffect] = []
        if tr.glossary_updates and state.series_id:
            effects.append(LoadGlossaryEffect(state.series_id, state.chapter_generation))
        if has_total_failure and idx == state.current_index:
            effects.append(ShowToastEffect(f"Lỗi dịch trang {idx + 1}: {updated.error_message}"))
        next_state, sched_fx = _schedule_visible_and_prefetch(next_state)
        effects.extend(sched_fx)
        return next_state, tuple(effects)

    if isinstance(intent, PageTranslationFailedIntent):
        if not accepts_page_result(state, intent):
            return state, ()
        idx = intent.page_index
        page = state.pages[idx]
        updated = replace(page, status=PageStatus.ERROR, error_message=intent.error)
        next_state, effects = _schedule_visible_and_prefetch(state.with_page(idx, updated))
        if idx == state.current_index:
            effects += (ShowToastEffect(f"Lỗi dịch trang {idx + 1}: {intent.error}"),)
        return next_state, effects

    if isinstance(intent, GlossaryLoadedIntent):
        if intent.chapter_generation and intent.chapter_generation != state.chapter_generation:
            return state, ()
        return replace(state, glossary=intent.entries), ()

    if isinstance(intent, DismissToastIntent):
        if not state.toast_message:
            return state, ()
        return replace(state, toast_message=""), ()

    raise AssertionError(f"Unhandled ReaderIntent: {intent!r}")
