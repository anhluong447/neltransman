"""Pure deterministic MVI reducer for the manga reader (zero I/O, zero Qt)."""

from __future__ import annotations

from dataclasses import replace

from nelmantrans.application.dtos import JobPriority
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
    SetPeekOriginalIntent,
    SetPreferHighQualityIntent,
    SwitchModeIntent,
    ToggleFullscreenIntent,
    ToggleSidebarIntent,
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
    )


def _schedule_visible_and_prefetch(
    state: ReaderState,
    *,
    prefetch_count: int = 2,
) -> tuple[ReaderState, tuple[ReaderEffect, ...]]:
    if not state.pages:
        return state, ()

    effects: list[ReaderEffect] = []
    pages = list(state.pages)

    high_indices = [state.current_index]
    if state.mode == ReaderMode.DOUBLE and state.current_index + 1 < len(pages):
        high_indices.append(state.current_index + 1)

    for idx in high_indices:
        p = pages[idx]
        if p.status in (PageStatus.IDLE, PageStatus.ERROR):
            updated = replace(
                p,
                status=PageStatus.TRANSLATING,
                error_message="",
                generation=p.generation + 1,
            )
            pages[idx] = updated
            effects.append(_make_translate_effect(state, updated, priority=JobPriority.HIGH))
        elif p.status == PageStatus.TRANSLATING:
            # Ensure priority upgrade if already queued as prefetch
            effects.append(_make_translate_effect(state, p, priority=JobPriority.HIGH))

    last_visible = high_indices[-1]
    for offset in range(1, prefetch_count + 1):
        idx = last_visible + offset
        if idx >= len(pages):
            break
        p = pages[idx]
        if p.status == PageStatus.IDLE:
            updated = replace(p, status=PageStatus.TRANSLATING, generation=p.generation + 1)
            pages[idx] = updated
            effects.append(_make_translate_effect(state, updated, priority=JobPriority.PREFETCH))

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


def reduce_reader(
    state: ReaderState,
    intent: ReaderIntent,
) -> tuple[ReaderState, tuple[ReaderEffect, ...]]:
    """Pure state transition function for the manga reader MVI loop."""
    if isinstance(intent, LoadChapterIntent):
        err_map = dict(intent.page_errors)
        raw_pages: list[PageViewModel] = []
        for idx, raw in enumerate(intent.page_images):
            vm = PageViewModel.from_raw(idx, raw)
            if idx in err_map or not raw:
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
            pages=pages,
            current_index=idx,
            peek_original=False,
            glossary=intent.glossary,
            chapter_summary=intent.chapter_summary,
            toast_message="",
        )
        effects: list[ReaderEffect] = [
            SwitchChapterSchedulerEffect(chapter_id=intent.chapter_id),
            LoadGlossaryEffect(series_id=intent.series_id),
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
        return _schedule_visible_and_prefetch(next_state)

    if isinstance(intent, NextPageIntent):
        if not state.pages:
            return state, ()
        step = 2 if state.mode == ReaderMode.DOUBLE else 1
        target = _clamp_index(state.current_index + step, state.total_pages)
        if target == state.current_index:
            return state, (ShowToastEffect("Đã ở trang cuối của chương"),)
        next_state = replace(state, current_index=target, peek_original=False)
        return _schedule_visible_and_prefetch(next_state)

    if isinstance(intent, PrevPageIntent):
        if not state.pages:
            return state, ()
        step = 2 if state.mode == ReaderMode.DOUBLE else 1
        target = _clamp_index(state.current_index - step, state.total_pages)
        if target == state.current_index:
            return state, (ShowToastEffect("Đã ở trang đầu của chương"),)
        next_state = replace(state, current_index=target, peek_original=False)
        return _schedule_visible_and_prefetch(next_state)

    if isinstance(intent, SetPeekOriginalIntent):
        if state.peek_original == intent.peeking:
            return state, ()
        return replace(state, peek_original=intent.peeking), ()

    if isinstance(intent, ToggleSidebarIntent):
        return replace(state, sidebar_open=not state.sidebar_open), ()

    if isinstance(intent, ToggleFullscreenIntent):
        return replace(state, fullscreen=not state.fullscreen), ()

    if isinstance(intent, SwitchModeIntent):
        if state.mode == intent.mode:
            return state, ()
        next_state = replace(state, mode=intent.mode)
        return _schedule_visible_and_prefetch(next_state)

    if isinstance(intent, SetPreferHighQualityIntent):
        if state.prefer_high_quality == intent.prefer_high_quality:
            return state, ()
        return replace(state, prefer_high_quality=intent.prefer_high_quality), ()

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
            ),
        )

    if isinstance(intent, UpsertGlossaryIntent):
        return state, (
            UpsertGlossaryEffect(series_id=state.series_id, entry=intent.entry),
        )

    if isinstance(intent, PageTranslationCompletedIntent):
        if intent.chapter_id and intent.chapter_id != state.chapter_id:
            return state, ()
        idx = intent.page_index
        if not (0 <= idx < state.total_pages):
            return state, ()
        page = state.pages[idx]
        if page.page_hash != intent.artifact.page_hash:
            return state, ()
        if intent.generation and intent.generation != page.generation:
            return state, ()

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
            effects.append(LoadGlossaryEffect(series_id=state.series_id))
        if has_total_failure and idx == state.current_index:
            effects.append(ShowToastEffect(f"Lỗi dịch trang {idx + 1}: {updated.error_message}"))
        return next_state, tuple(effects)

    if isinstance(intent, PageTranslationFailedIntent):
        if intent.chapter_id and intent.chapter_id != state.chapter_id:
            return state, ()
        idx = intent.page_index
        if not (0 <= idx < state.total_pages):
            return state, ()
        page = state.pages[idx]
        if intent.generation and intent.generation != page.generation:
            return state, ()
        updated = replace(page, status=PageStatus.ERROR, error_message=intent.error)
        next_state = state.with_page(idx, updated)
        if idx == state.current_index:
            return next_state, (ShowToastEffect(f"Lỗi dịch trang {idx + 1}: {intent.error}"),)
        return next_state, ()

    if isinstance(intent, GlossaryLoadedIntent):
        return replace(state, glossary=intent.entries), ()

    if isinstance(intent, DismissToastIntent):
        if not state.toast_message:
            return state, ()
        return replace(state, toast_message=""), ()

    raise AssertionError(f"Unhandled ReaderIntent: {intent!r}")
