"""Pure deterministic MVI reducer for the desktop application shell."""

from __future__ import annotations

from dataclasses import replace

from nelmantrans.presentation.app.effects import (
    AppEffect,
    DispatchLoadChapterToReaderEffect,
    DownloadChapterEffect,
    FetchDetailEffect,
    LoadLibraryAndHistoryEffect,
    RunSearchEffect,
    SaveReadingProgressEffect,
    ShowInfoBannerEffect,
    ToggleBookmarkEffect,
)
from nelmantrans.presentation.app.intents import (
    AppIntent,
    BackFromReaderIntent,
    BookmarkUpdatedIntent,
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
    ToggleBookmarkIntent,
    UpdateSettingsIntent,
)
from nelmantrans.presentation.app.state import AppScreen, AppState


def reduce_app(state: AppState, intent: AppIntent) -> tuple[AppState, tuple[AppEffect, ...]]:
    """Pure state transition function for top-level navigation, catalog, detail, and library."""
    if isinstance(intent, NavigateScreenIntent):
        effects: list[AppEffect] = []
        if intent.screen in (AppScreen.LIBRARY, AppScreen.HISTORY):
            effects.append(LoadLibraryAndHistoryEffect())
        prev = state.screen if state.screen != AppScreen.READER else state.previous_screen
        return replace(state, screen=intent.screen, previous_screen=prev), tuple(effects)

    if isinstance(intent, SearchMangaIntent):
        return (
            replace(
                state,
                screen=AppScreen.EXPLORE,
                query=intent.query,
                explore_loading=True,
                last_error="",
            ),
            (RunSearchEffect(query=intent.query),),
        )

    if isinstance(intent, ExploreLoadedIntent):
        return replace(state, explore_items=intent.items, explore_loading=False), ()

    if isinstance(intent, ExploreFailedIntent):
        return (
            replace(state, explore_loading=False, last_error=intent.error),
            (ShowInfoBannerEffect("error", "Lỗi tải MangaDex", intent.error),),
        )

    if isinstance(intent, OpenMangaDetailIntent):
        lang = state.detail_language_filter
        langs = (lang,) if lang else ()
        return (
            replace(
                state,
                screen=AppScreen.DETAIL,
                detail_loading=True,
                last_error="",
            ),
            (FetchDetailEffect(series_id=intent.series_id, languages=langs),),
        )

    if isinstance(intent, DetailLoadedIntent):
        return (
            replace(
                state,
                selected_detail=intent.detail,
                active_series=intent.detail.series,
                active_chapter_list=intent.detail.chapters,
                detail_loading=False,
            ),
            (),
        )

    if isinstance(intent, DetailFailedIntent):
        return (
            replace(state, detail_loading=False, last_error=intent.error),
            (ShowInfoBannerEffect("error", "Không mở được truyện", intent.error),),
        )

    if isinstance(intent, FilterDetailLanguageIntent):
        if state.selected_detail is None:
            return replace(state, detail_language_filter=intent.language), ()
        langs = (intent.language,) if intent.language else ()
        return (
            replace(
                state,
                detail_language_filter=intent.language,
                detail_loading=True,
            ),
            (FetchDetailEffect(series_id=state.selected_detail.series.series_id, languages=langs),),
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
        return (
            replace(state, chapter_loading=True, last_error=""),
            (DownloadChapterEffect(chapter=intent.chapter, initial_index=intent.initial_index),),
        )

    if isinstance(intent, RemoteChapterLoadedIntent):
        prev = state.screen if state.screen != AppScreen.READER else state.previous_screen
        series = (
            state.selected_detail.series
            if state.selected_detail is not None
            and state.selected_detail.series.series_id == intent.chapter.series_id
            else state.active_series
        )
        return (
            replace(
                state,
                screen=AppScreen.READER,
                previous_screen=prev,
                chapter_loading=False,
                active_series=series,
                active_chapter=intent.chapter,
            ),
            (
                DispatchLoadChapterToReaderEffect(
                    series=series,
                    chapter=intent.chapter,
                    page_images=intent.page_images,
                    initial_index=intent.initial_index,
                ),
            ),
        )

    if isinstance(intent, RemoteChapterFailedIntent):
        return (
            replace(state, chapter_loading=False, last_error=intent.error),
            (ShowInfoBannerEffect("error", "Không tải được chương", intent.error),),
        )

    if isinstance(intent, SaveReadingProgressIntent):
        return state, (SaveReadingProgressEffect(progress=intent.progress),)

    if isinstance(intent, UpdateSettingsIntent):
        return (
            replace(state, settings=intent.settings),
            (ShowInfoBannerEffect("success", "Cài đặt", "Đã áp dụng cài đặt mới"),),
        )

    if isinstance(intent, BackFromReaderIntent):
        target = (
            state.previous_screen
            if state.previous_screen != AppScreen.READER
            else AppScreen.DETAIL
        )
        if target == AppScreen.DETAIL and state.selected_detail is None:
            target = AppScreen.EXPLORE
        return replace(state, screen=target), (LoadLibraryAndHistoryEffect(),)

    if isinstance(intent, (NextChapterIntent, PrevChapterIntent)):
        if state.active_chapter is None or not state.active_chapter_list:
            return state, ()
        readable = [c for c in state.active_chapter_list if c.is_readable]
        cur_idx = next(
            (i for i, c in enumerate(readable) if c.chapter_id == state.active_chapter.chapter_id),
            -1,
        )
        if cur_idx == -1:
            return state, ()
        delta = 1 if isinstance(intent, NextChapterIntent) else -1
        target_idx = cur_idx + delta
        if not (0 <= target_idx < len(readable)):
            edge = "cuối" if delta > 0 else "đầu"
            return state, (
                ShowInfoBannerEffect("info", "Chương truyện", f"Đã ở chương {edge} danh sách"),
            )
        next_ch = readable[target_idx]
        return (
            replace(state, chapter_loading=True, last_error=""),
            (DownloadChapterEffect(chapter=next_ch, initial_index=0),),
        )

    if isinstance(intent, ClearErrorIntent):
        return replace(state, last_error=""), ()

    raise AssertionError(f"Unhandled AppIntent: {intent!r}")
