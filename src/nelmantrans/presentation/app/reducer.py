"""Pure deterministic MVI reducer for the desktop application shell."""

from __future__ import annotations

from dataclasses import replace

from nelmantrans.domain.catalog_models import ChapterInfo, MangaSeries
from nelmantrans.domain.chapter_order import group_chapters
from nelmantrans.presentation.app.effects import (
    AppEffect,
    CancelChapterPipelineEffect,
    DispatchLoadChapterToReaderEffect,
    DownloadChapterEffect,
    FetchDetailEffect,
    LoadLibraryAndHistoryEffect,
    ResolveReadingProgressEffect,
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
    ReadingProgressResolvedIntent,
    RefreshLibraryIntent,
    RemoteChapterFailedIntent,
    RemoteChapterLoadedIntent,
    ResumeReadingIntent,
    RetryChapterLoadingIntent,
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
from nelmantrans.presentation.app.state import AppScreen, AppState, ChapterRequest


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


def resolve_reading_direction(
    state: AppState, chapter: ChapterInfo, series: MangaSeries | None,
) -> str:
    if (
        state.active_series is not None
        and state.active_series.series_id == chapter.series_id
        and state.series_direction_override in ("rtl", "ltr")
    ):
        return state.series_direction_override
    preference = state.settings.default_reading_direction
    if preference in ("rtl", "ltr"):
        return preference
    if series is not None:
        return series.default_reading_direction.value
    return "rtl" if chapter.language == "ja" else "ltr"


def chapter_neighbors(state: AppState) -> tuple[ChapterInfo | None, ChapterInfo | None]:
    chapter = state.active_chapter
    if chapter is None:
        return None, None
    ordered = group_chapters(
        tuple(item for item in state.active_chapter_list if item.series_id == chapter.series_id),
        preferred_language=chapter.language,
        preferred_group=chapter.scanlation_group, readable_only=True,
    )
    for i, candidate in enumerate(ordered):
        if candidate.chapter_id == chapter.chapter_id or (
            chapter.chapter_number.strip()
            and candidate.chapter_number.strip() == chapter.chapter_number.strip()
        ):
            previous = ordered[i - 1] if i else None
            following = ordered[i + 1] if i + 1 < len(ordered) else None
            return previous, following
    return None, None


def _chapter_back_screen(state: AppState) -> AppScreen:
    return (
        state.previous_screen
        if state.screen in (AppScreen.READER, AppScreen.LOADING)
        else state.screen
    )


def _begin_download(
    state: AppState, request: ChapterRequest, request_id: int,
) -> tuple[AppState, tuple[AppEffect, ...]]:
    chapter, index, series = request.chapter, request.initial_index, request.series
    title = series.title if series is not None else "MangaDex"
    return replace(
        state, screen=AppScreen.LOADING, previous_screen=_chapter_back_screen(state),
        chapter_loading=True, chapter_request_id=request_id, loading_request=request,
        loading_resume=None, loading_phase="download", loading_error="",
        loading_title=f"{title} — {chapter.display_label}",
        loading_stage="Đang tải ảnh truyện từ MangaDex…", loading_done=0,
        loading_total=max(1, min(5, chapter.pages_count or 5)), last_error="",
    ), (DownloadChapterEffect(chapter, index, series, request_id),)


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
                explore_error="",
                search_request_id=next_req,
                last_error="",
            ),
            (RunSearchEffect(query=intent.query, request_id=next_req),),
        )

    if isinstance(intent, ExploreLoadedIntent):
        if intent.request_id != state.search_request_id:
            return state, ()
        return replace(
            state, explore_items=intent.items, explore_loading=False, explore_error="",
        ), ()

    if isinstance(intent, ExploreFailedIntent):
        if intent.request_id != state.search_request_id:
            return state, ()
        return (
            replace(
                state, explore_loading=False, explore_error=intent.error, last_error=intent.error,
            ),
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
        if state.screen != AppScreen.DETAIL and intent.request_id:
            chapter = (
                state.loading_request.chapter if state.loading_request else state.active_chapter
            )
            if (
                state.screen in (AppScreen.LOADING, AppScreen.READER)
                and state.previous_screen == AppScreen.DETAIL
                and chapter is not None
                and chapter.series_id == intent.detail.series.series_id
            ):
                return replace(state, selected_detail=intent.detail, detail_loading=False), ()
            return replace(state, detail_loading=False), ()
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
        series = _resolve_series_for_chapter(state, intent.chapter, intent.series)
        return _begin_download(
            state, ChapterRequest(intent.chapter, intent.initial_index, series),
            state.chapter_request_id + 1,
        )

    if isinstance(intent, ResumeReadingIntent):
        request_id = state.chapter_request_id + 1
        progress = intent.progress
        return replace(
            state, screen=AppScreen.LOADING, previous_screen=_chapter_back_screen(state),
            chapter_loading=True, chapter_request_id=request_id, loading_phase="resolve",
            loading_error="",
            loading_request=None, loading_resume=progress,
            loading_title=f"{progress.series_title} — {progress.chapter_label}",
            loading_stage="Đang tìm bản dịch của chương đã lưu…",
            loading_done=0, loading_total=5, last_error="",
        ), (ResolveReadingProgressEffect(progress, request_id),)

    if isinstance(intent, ReadingProgressResolvedIntent):
        saved = state.loading_resume
        if (
            saved is None or not state.chapter_loading
            or state.chapter_request_id != intent.request_id
        ):
            return state, ()
        chapter = next(
            (item for item in intent.detail.chapters if item.chapter_id == saved.chapter_id), None,
        )
        if chapter is None or not chapter.is_readable:
            return reduce_app(
                state, RemoteChapterFailedIntent(
                    "Không tìm thấy bản chương đã lưu trên MangaDex.", intent.request_id,
                ),
            )
        detail = intent.detail
        return _begin_download(
            replace(
                state, selected_detail=detail, active_series=detail.series,
                active_chapter_list=detail.chapters,
                series_direction_override=intent.direction_override,
            ),
            ChapterRequest(chapter, saved.page_index, detail.series), intent.request_id,
        )

    if isinstance(intent, RetryChapterLoadingIntent):
        if state.screen != AppScreen.LOADING or state.loading_phase != "error":
            return state, ()
        if state.loading_request is not None:
            return _begin_download(state, state.loading_request, state.chapter_request_id + 1)
        if state.loading_resume is not None:
            return reduce_app(state, ResumeReadingIntent(state.loading_resume))
        return state, ()

    if isinstance(intent, UpdateChapterLoadingIntent):
        if not state.chapter_loading or (
            intent.request_id and intent.request_id != state.chapter_request_id
        ):
            return state, ()
        return (
            replace(
                state,
                loading_stage=intent.stage,
                loading_phase=intent.phase or state.loading_phase,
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
        if (
            target == AppScreen.DETAIL
            and state.previous_screen != AppScreen.DETAIL
            and state.selected_detail is None
        ):
            target = AppScreen.EXPLORE
        next_req = state.chapter_request_id + 1
        return (
            replace(
                state,
                screen=target,
                chapter_loading=False,
                chapter_request_id=next_req,
                loading_stage="",
                loading_phase="", loading_request=None, loading_resume=None, loading_error="",
                loading_done=0,
                last_error="",
            ),
            (CancelChapterPipelineEffect(), LoadLibraryAndHistoryEffect()),
        )

    if isinstance(intent, RemoteChapterLoadedIntent):
        if intent.request_id != state.chapter_request_id or not state.chapter_loading:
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
        direction = resolve_reading_direction(state, intent.chapter, series)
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
                loading_phase="", loading_request=None, loading_resume=None,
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
        if intent.request_id != state.chapter_request_id or not state.chapter_loading:
            return state, ()
        return replace(
            state, chapter_loading=False, loading_phase="error",
            loading_stage="Tải chương thất bại", loading_error=intent.error,
            last_error=intent.error,
        ), ()

    if isinstance(intent, SaveReadingProgressIntent):
        next_detail = state.selected_detail
        if next_detail is not None and next_detail.series.series_id == intent.progress.series_id:
            next_detail = replace(next_detail, progress=intent.progress)
        history = (intent.progress, *(
            item for item in state.history if item.series_id != intent.progress.series_id
        ))
        return (
            replace(state, selected_detail=next_detail, history=history[:50]),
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
        previous, following = chapter_neighbors(state)
        forward = isinstance(intent, NextChapterIntent)
        target = following if forward else previous
        if target is None:
            edge = "cuối" if forward else "đầu"
            return state, (
                ShowInfoBannerEffect("info", "Chương truyện", f"Đã ở chương {edge} danh sách"),
            )
        return _begin_download(
            state, ChapterRequest(target, 0, state.active_series), state.chapter_request_id + 1,
        )

    if isinstance(intent, SyncBridgeChapterIntent):
        prev = _chapter_back_screen(state)
        same_series = (
            state.active_series is not None
            and state.active_series.series_id == intent.series.series_id
        )
        ch_list = intent.chapters or (state.active_chapter_list if same_series else ())
        fallback_lang = (
            state.settings.default_source_language
            if state.settings.default_source_language not in ("", "all")
            else "auto"
        )
        direction = resolve_reading_direction(state, intent.chapter, intent.series)
        return (
            replace(
                state,
                screen=AppScreen.READER,
                previous_screen=prev,
                chapter_loading=False,
                chapter_request_id=state.chapter_request_id + 1,
                loading_phase="", loading_request=None, loading_resume=None,
                active_series=intent.series,
                active_chapter=intent.chapter,
                active_chapter_list=ch_list,
                series_direction_override=state.series_direction_override if same_series else "",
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
