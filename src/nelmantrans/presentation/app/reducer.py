"""Pure deterministic MVI reducer for the desktop application shell."""

from __future__ import annotations

from dataclasses import replace

from nelmantrans.domain.chapter_order import group_chapters
from nelmantrans.presentation.app.effects import (
    AppEffect,
    CancelChapterPipelineEffect,
    DispatchLoadChapterToReaderEffect,
    DownloadChapterEffect,
    FetchDetailEffect,
    LoadLibraryAndHistoryEffect,
    RunSearchEffect,
    SaveReadingProgressEffect,
    SaveSeriesDirectionEffect,
    SaveSettingsEffect,
    ShowInfoBannerEffect,
    ToggleBookmarkEffect,
    UnloadReaderChapterEffect,
)
from nelmantrans.presentation.app.intents import (
    AppIntent,
    BackFromReaderIntent,
    BookmarkUpdatedIntent,
    CancelChapterLoadingIntent,
    ClearErrorIntent,
    DetailFailedIntent,
    DetailLoadedIntent,
    ExploreFailedIntent,
    ExploreLoadedIntent,
    FilterDetailLanguageIntent,
    LibraryLoadedIntent,
    NavigateScreenIntent,
    NextChapterIntent,
    OpenMangaDetailIntent,
    OpenRemoteChapterIntent,
    PrevChapterIntent,
    RefreshLibraryIntent,
    RemoteChapterFailedIntent,
    RemoteChapterLoadedIntent,
    SaveReadingProgressIntent,
    SearchMangaIntent,
    SeriesDirectionLoadedIntent,
    SetSeriesReadingDirectionIntent,
    SetThemeModeIntent,
    SyncBridgeChapterIntent,
    ToggleBookmarkIntent,
    UpdateChapterLoadingIntent,
    UpdateSettingsIntent,
)
from nelmantrans.presentation.app.state import AppScreen, AppState


def _resolve_series_for_chapter(state: AppState, chapter, explicit_series):
    if explicit_series is not None and explicit_series.series_id == chapter.series_id:
        return explicit_series
    if (
        state.selected_detail is not None
        and state.selected_detail.series.series_id == chapter.series_id
    ):
        return state.selected_detail.series
    if state.active_series is not None and state.active_series.series_id == chapter.series_id:
        return state.active_series
    return None


def reduce_app(state: AppState, intent: AppIntent) -> tuple[AppState, tuple[AppEffect, ...]]:
    """Pure state transition function for top-level navigation, catalog, detail, and library."""
    if isinstance(intent, NavigateScreenIntent):
        effects: list[AppEffect] = []
        if state.screen == AppScreen.READER and intent.screen != AppScreen.READER:
            effects.append(UnloadReaderChapterEffect())
        if intent.screen in (AppScreen.LIBRARY, AppScreen.HISTORY):
            effects.append(LoadLibraryAndHistoryEffect())
        prev = (
            state.screen
            if state.screen not in (AppScreen.READER, AppScreen.LOADING)
            else state.previous_screen
        )
        ch_req = state.chapter_request_id
        ch_loading = state.chapter_loading
        if intent.screen not in (AppScreen.READER, AppScreen.LOADING) and state.chapter_loading:
            # Invalidate in-flight chapter download/gate so stale load never hijacks navigation.
            ch_req += 1
            ch_loading = False
            effects.append(CancelChapterPipelineEffect())
        return (
            replace(
                state,
                screen=intent.screen,
                previous_screen=prev,
                chapter_request_id=ch_req,
                chapter_loading=ch_loading,
            ),
            tuple(effects),
        )

    if isinstance(intent, SearchMangaIntent):
        next_req = state.search_request_id + 1
        return (
            replace(
                state,
                screen=AppScreen.EXPLORE,
                query=intent.query,
                explore_loading=True,
                search_request_id=next_req,
                last_error="",
            ),
            (RunSearchEffect(query=intent.query, request_id=next_req),),
        )

    if isinstance(intent, ExploreLoadedIntent):
        if intent.request_id != state.search_request_id:
            return state, ()
        return replace(state, explore_items=intent.items, explore_loading=False), ()

    if isinstance(intent, ExploreFailedIntent):
        if intent.request_id != state.search_request_id:
            return state, ()
        return (
            replace(state, explore_loading=False, last_error=intent.error),
            (ShowInfoBannerEffect("error", "Lỗi tải MangaDex", intent.error),),
        )

    if isinstance(intent, OpenMangaDetailIntent):
        next_req = state.detail_request_id + 1
        default_lang = state.settings.default_source_language
        applied_filter = (
            ""
            if default_lang in ("", "all")
            else default_lang
        )
        same_series = (
            state.selected_detail is not None
            and state.selected_detail.series.series_id == intent.series_id
        )
        lang = (state.detail_language_filter or applied_filter) if same_series else applied_filter
        langs = (lang,) if lang else ()
        return (
            replace(
                state,
                screen=AppScreen.DETAIL,
                detail_loading=True,
                detail_request_id=next_req,
                detail_language_filter=lang,
                last_error="",
            ),
            (FetchDetailEffect(series_id=intent.series_id, languages=langs, request_id=next_req),),
        )

    if isinstance(intent, DetailLoadedIntent):
        if intent.request_id != state.detail_request_id:
            return state, ()
        return (
            replace(
                state,
                selected_detail=intent.detail,
                active_series=intent.detail.series,
                active_chapter_list=intent.detail.chapters,
                series_direction_override=intent.direction_override,
                detail_loading=False,
            ),
            (),
        )

    if isinstance(intent, DetailFailedIntent):
        if intent.request_id != state.detail_request_id:
            return state, ()
        return (
            replace(state, detail_loading=False, last_error=intent.error),
            (ShowInfoBannerEffect("error", "Không mở được truyện", intent.error),),
        )

    if isinstance(intent, FilterDetailLanguageIntent):
        if state.selected_detail is None:
            return replace(state, detail_language_filter=intent.language), ()
        next_req = state.detail_request_id + 1
        langs = (intent.language,) if intent.language else ()
        return (
            replace(
                state,
                detail_language_filter=intent.language,
                detail_loading=True,
                detail_request_id=next_req,
            ),
            (
                FetchDetailEffect(
                    series_id=state.selected_detail.series.series_id,
                    languages=langs,
                    request_id=next_req,
                ),
            ),
        )

    if isinstance(intent, ToggleBookmarkIntent):
        return state, (ToggleBookmarkEffect(series=intent.series),)

    if isinstance(intent, BookmarkUpdatedIntent):
        next_detail = state.selected_detail
        if next_detail is not None and next_detail.series.series_id == intent.series_id:
            next_detail = replace(next_detail, is_bookmarked=intent.bookmarked)
        msg = "Đã lưu vào Tủ truyện" if intent.bookmarked else "Đã bỏ khỏi Tủ truyện"
        return (
            replace(state, selected_detail=next_detail),
            (
                LoadLibraryAndHistoryEffect(),
                ShowInfoBannerEffect("success", "Tủ truyện", msg),
            ),
        )

    if isinstance(intent, RefreshLibraryIntent):
        return state, (LoadLibraryAndHistoryEffect(),)

    if isinstance(intent, LibraryLoadedIntent):
        return replace(state, bookmarks=intent.bookmarks, history=intent.history), ()

    if isinstance(intent, OpenRemoteChapterIntent):
        if not intent.chapter.is_readable and intent.chapter.external_url:
            return (
                state,
                (
                    ShowInfoBannerEffect(
                        "warning",
                        "Chương ngoài MangaDex",
                        f"Chương này đọc tại: {intent.chapter.external_url}",
                    ),
                ),
            )
        next_req = state.chapter_request_id + 1
        owning_series = _resolve_series_for_chapter(state, intent.chapter, intent.series)
        prev = (
            state.screen
            if state.screen not in (AppScreen.READER, AppScreen.LOADING)
            else state.previous_screen
        )
        ser_title = owning_series.title if owning_series else "MangaDex"
        return (
            replace(
                state,
                screen=AppScreen.LOADING,
                previous_screen=prev,
                chapter_loading=True,
                chapter_request_id=next_req,
                loading_title=f"{ser_title} — {intent.chapter.display_label}",
                loading_stage="Đang tải trang truyện từ MangaDex...",
                loading_done=0,
                loading_total=max(1, min(5, intent.chapter.pages_count or 5)),
                last_error="",
            ),
            (
                DownloadChapterEffect(
                    chapter=intent.chapter,
                    initial_index=intent.initial_index,
                    series=owning_series,
                    request_id=next_req,
                ),
            ),
        )

    if isinstance(intent, UpdateChapterLoadingIntent):
        if not state.chapter_loading or (
            intent.request_id and intent.request_id != state.chapter_request_id
        ):
            return state, ()
        return (
            replace(
                state,
                loading_stage=intent.stage,
                loading_done=max(0, intent.done),
                loading_total=max(1, intent.total) if intent.total else state.loading_total,
            ),
            (),
        )

    if isinstance(intent, CancelChapterLoadingIntent):
        target = (
            state.previous_screen
            if state.previous_screen not in (AppScreen.READER, AppScreen.LOADING)
            else AppScreen.DETAIL
        )
        if target == AppScreen.DETAIL and state.selected_detail is None:
            target = AppScreen.EXPLORE
        next_req = (
            state.chapter_request_id + 1
            if state.chapter_loading
            else state.chapter_request_id
        )
        return (
            replace(
                state,
                screen=target,
                chapter_loading=False,
                chapter_request_id=next_req,
                loading_stage="",
                loading_done=0,
            ),
            (CancelChapterPipelineEffect(), LoadLibraryAndHistoryEffect()),
        )

    if isinstance(intent, RemoteChapterLoadedIntent):
        if intent.request_id != state.chapter_request_id:
            return state, ()
        prev = (
            state.screen
            if state.screen not in (AppScreen.READER, AppScreen.LOADING)
            else state.previous_screen
        )
        series = _resolve_series_for_chapter(state, intent.chapter, intent.series)
        ch_list = (
            state.selected_detail.chapters
            if state.selected_detail is not None
            and state.selected_detail.series.series_id == intent.chapter.series_id
            else (
                state.active_chapter_list
                if state.active_series is not None
                and state.active_series.series_id == intent.chapter.series_id
                else ()
            )
        )
        dir_override = (
            state.series_direction_override
            if state.active_series is not None
            and state.active_series.series_id == intent.chapter.series_id
            else ""
        )
        direction = dir_override or (
            series.default_reading_direction.value
            if series is not None
            else ("rtl" if intent.chapter.language == "ja" else "ltr")
        )
        fallback_lang = (
            state.settings.default_source_language
            if state.settings.default_source_language not in ("", "all")
            else "auto"
        )
        return (
            replace(
                state,
                screen=AppScreen.READER,
                previous_screen=prev,
                chapter_loading=False,
                loading_stage="",
                active_series=series,
                active_chapter=intent.chapter,
                active_chapter_list=ch_list,
                series_direction_override=dir_override,
            ),
            (
                DispatchLoadChapterToReaderEffect(
                    series=series,
                    chapter=intent.chapter,
                    page_images=intent.page_images,
                    initial_index=intent.initial_index,
                    reading_direction=direction,
                    prefer_high_quality=state.settings.prefer_high_quality,
                    fallback_source_language=fallback_lang,
                    page_errors=intent.page_errors,
                    pre_translated=intent.pre_translated,
                ),
            ),
        )

    if isinstance(intent, RemoteChapterFailedIntent):
        if intent.request_id != state.chapter_request_id:
            return state, ()
        target = (
            state.previous_screen
            if state.screen == AppScreen.LOADING
            and state.previous_screen not in (AppScreen.READER, AppScreen.LOADING)
            else state.screen
        )
        if target == AppScreen.LOADING:
            target = AppScreen.DETAIL if state.selected_detail is not None else AppScreen.EXPLORE
        return (
            replace(
                state,
                screen=target,
                chapter_loading=False,
                loading_stage="",
                last_error=intent.error,
            ),
            (ShowInfoBannerEffect("error", "Không tải được chương", intent.error),),
        )

    if isinstance(intent, SaveReadingProgressIntent):
        next_detail = state.selected_detail
        if next_detail is not None and next_detail.series.series_id == intent.progress.series_id:
            next_detail = replace(next_detail, progress=intent.progress)
        return (
            replace(state, selected_detail=next_detail),
            (SaveReadingProgressEffect(progress=intent.progress),),
        )

    if isinstance(intent, SetThemeModeIntent):
        if state.settings.theme_mode == intent.theme_mode:
            return state, ()
        settings = replace(state.settings, theme_mode=intent.theme_mode)
        return replace(state, settings=settings), (SaveSettingsEffect(settings),)

    if isinstance(intent, UpdateSettingsIntent):
        return (
            replace(state, settings=intent.settings),
            (
                SaveSettingsEffect(settings=intent.settings),
                ShowInfoBannerEffect("success", "Cài đặt", "Đã áp dụng cài đặt mới"),
            ),
        )

    if isinstance(intent, SetSeriesReadingDirectionIntent):
        norm = intent.direction.strip().lower()
        return (
            replace(state, series_direction_override=norm),
            (SaveSeriesDirectionEffect(series_id=intent.series_id, direction=norm),),
        )

    if isinstance(intent, SeriesDirectionLoadedIntent):
        if (
            state.active_series is not None
            and state.active_series.series_id == intent.series_id
        ):
            return replace(state, series_direction_override=intent.direction), ()
        return state, ()

    if isinstance(intent, BackFromReaderIntent):
        target = (
            state.previous_screen
            if state.previous_screen != AppScreen.READER
            else AppScreen.DETAIL
        )
        if target == AppScreen.DETAIL and state.selected_detail is None:
            target = AppScreen.EXPLORE
        next_ch_req = (
            state.chapter_request_id + 1 if state.chapter_loading else state.chapter_request_id
        )
        return (
            replace(
                state,
                screen=target,
                chapter_loading=False,
                chapter_request_id=next_ch_req,
            ),
            (UnloadReaderChapterEffect(), LoadLibraryAndHistoryEffect()),
        )

    if isinstance(intent, (NextChapterIntent, PrevChapterIntent)):
        if state.active_chapter is None or not state.active_chapter_list:
            return state, ()
        grouped = group_chapters(
            state.active_chapter_list,
            preferred_language=state.active_chapter.language,
            preferred_group=state.active_chapter.scanlation_group,
            readable_only=True,
        )
        cur_idx = next(
            (i for i, c in enumerate(grouped) if c.chapter_id == state.active_chapter.chapter_id),
            -1,
        )
        if cur_idx == -1:
            # Match by chapter number when the active chapter came from another scanlation group
            cur_num = state.active_chapter.chapter_number.strip()
            if cur_num:
                cur_idx = next(
                    (i for i, c in enumerate(grouped) if c.chapter_number.strip() == cur_num),
                    -1,
                )
        if cur_idx == -1:
            return state, ()
        delta = 1 if isinstance(intent, NextChapterIntent) else -1
        target_idx = cur_idx + delta
        if not (0 <= target_idx < len(grouped)):
            edge = "cuối" if delta > 0 else "đầu"
            return state, (
                ShowInfoBannerEffect("info", "Chương truyện", f"Đã ở chương {edge} danh sách"),
            )
        next_ch = grouped[target_idx]
        next_req = state.chapter_request_id + 1
        return (
            replace(
                state,
                screen=AppScreen.LOADING,
                chapter_loading=True,
                chapter_request_id=next_req,
                loading_title=(
                    f"{state.active_series.title if state.active_series else 'MangaDex'} — "
                    f"{next_ch.display_label}"
                ),
                loading_stage="Đang tải chương tiếp theo...",
                loading_done=0,
                loading_total=max(1, min(5, next_ch.pages_count or 5)),
                last_error="",
            ),
            (
                DownloadChapterEffect(
                    chapter=next_ch,
                    initial_index=0,
                    series=state.active_series,
                    request_id=next_req,
                ),
            ),
        )

    if isinstance(intent, SyncBridgeChapterIntent):
        prev = state.screen if state.screen != AppScreen.READER else state.previous_screen
        ch_list = intent.chapters or state.active_chapter_list
        fallback_lang = (
            state.settings.default_source_language
            if state.settings.default_source_language not in ("", "all")
            else "auto"
        )
        direction = intent.series.default_reading_direction.value
        return (
            replace(
                state,
                screen=AppScreen.READER,
                previous_screen=prev,
                chapter_loading=False,
                chapter_request_id=state.chapter_request_id + 1,
                active_series=intent.series,
                active_chapter=intent.chapter,
                active_chapter_list=ch_list,
            ),
            (
                DispatchLoadChapterToReaderEffect(
                    series=intent.series,
                    chapter=intent.chapter,
                    page_images=intent.page_images,
                    initial_index=intent.initial_index,
                    reading_direction=direction,
                    prefer_high_quality=state.settings.prefer_high_quality,
                    fallback_source_language=fallback_lang,
                ),
            ),
        )

    if isinstance(intent, ClearErrorIntent):
        return replace(state, last_error=""), ()

    raise AssertionError(f"Unhandled AppIntent: {intent!r}")
