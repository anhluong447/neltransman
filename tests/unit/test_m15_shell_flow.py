"""App transitions behind the native continuation and loading controls."""

from dataclasses import replace

from nelmantrans.domain.catalog_models import ChapterInfo, MangaSeries, ReadingProgress
from nelmantrans.presentation.app.effects import DownloadChapterEffect
from nelmantrans.presentation.app.intents import (
    CancelChapterLoadingIntent,
    OpenRemoteChapterIntent,
    RemoteChapterFailedIntent,
    RemoteChapterLoadedIntent,
    UpdateChapterLoadingIntent,
)
from nelmantrans.presentation.app.reducer import reduce_app
from nelmantrans.presentation.app.state import AppScreen, AppSettings, AppState


def test_a_failed_chapter_can_be_retried_at_the_same_page() -> None:
    from nelmantrans.presentation.app.intents import RetryChapterLoadingIntent

    chapter = ChapterInfo("c", "s", "3", pages_count=7)
    series = MangaSeries("s", "Truyện")
    start, _ = reduce_app(AppState(), OpenRemoteChapterIntent(chapter, 4, series))
    failed, _ = reduce_app(
        start, RemoteChapterFailedIntent("Lỗi tải", start.chapter_request_id)
    )
    assert failed.screen is AppScreen.LOADING
    assert failed.loading_phase == "error" and failed.last_error == "Lỗi tải"
    restarted, effects = reduce_app(failed, RetryChapterLoadingIntent())
    assert restarted.chapter_request_id == start.chapter_request_id + 1
    assert restarted.loading_phase == "download"
    assert effects == (DownloadChapterEffect(chapter, 4, series, restarted.chapter_request_id),)
    stale, effects = reduce_app(
        restarted, RemoteChapterFailedIntent("Muộn", start.chapter_request_id)
    )
    assert stale is restarted and effects == ()


def test_resume_matches_exact_saved_chapter_and_ignores_cancelled_metadata() -> None:
    from nelmantrans.application.catalog_use_cases import MangaDetailResult
    from nelmantrans.presentation.app.effects import ResolveReadingProgressEffect
    from nelmantrans.presentation.app.intents import (
        ReadingProgressResolvedIntent,
        ResumeReadingIntent,
    )

    progress = ReadingProgress("s", "Truyện", "en", "Ch. 3", 5, 10)
    series = MangaSeries("s", "Truyện")
    first = ChapterInfo("ja", "s", "3", language="ja", pages_count=10)
    exact = ChapterInfo("en", "s", "3", language="en", pages_count=10)
    initial = AppState(screen=AppScreen.HISTORY)
    pending, effects = reduce_app(initial, ResumeReadingIntent(progress))
    assert pending.loading_phase == "resolve"
    assert effects == (ResolveReadingProgressEffect(progress, pending.chapter_request_id),)
    resolved = ReadingProgressResolvedIntent(
        MangaDetailResult(series, (first, exact), False, progress), "", pending.chapter_request_id,
    )
    ready, effects = reduce_app(pending, resolved)
    assert ready.loading_phase == "download"
    assert effects == (DownloadChapterEffect(exact, 5, series, pending.chapter_request_id),)
    cancelled, _ = reduce_app(pending, CancelChapterLoadingIntent())
    assert reduce_app(cancelled, resolved) == (cancelled, ())
    assert cancelled.screen is AppScreen.HISTORY


def test_reader_direction_preference_matches_loading_handoff() -> None:
    chapter = ChapterInfo("c", "s", "3", pages_count=7)
    series = MangaSeries("s", "Truyện")
    initial = AppState(settings=replace(AppSettings(), default_reading_direction="ltr"))
    active, _ = reduce_app(initial, OpenRemoteChapterIntent(chapter, series=series))
    translating, _ = reduce_app(
        active, UpdateChapterLoadingIntent("Dịch", 0, 5, active.chapter_request_id, "translate"),
    )
    assert translating.loading_phase == "translate"
    _, effects = reduce_app(
        translating,
        RemoteChapterLoadedIntent(chapter, (b"demo",), series=series,
                                  request_id=active.chapter_request_id),
    )
    assert effects[0].reading_direction == "ltr"


def test_cancel_restores_detail_while_metadata_is_pending() -> None:
    from nelmantrans.application.catalog_use_cases import MangaDetailResult
    from nelmantrans.presentation.app.intents import DetailLoadedIntent, OpenMangaDetailIntent

    series = MangaSeries("s", "Truyện")
    chapter = ChapterInfo("c", "s", "1", pages_count=7)
    detail, _ = reduce_app(AppState(), OpenMangaDetailIntent(series.series_id))
    loading, _ = reduce_app(detail, OpenRemoteChapterIntent(chapter, series=series))
    metadata = MangaDetailResult(series, (chapter,), False, None)
    loaded, _ = reduce_app(loading, DetailLoadedIntent(metadata, detail.detail_request_id))
    cancelled, _ = reduce_app(loaded, CancelChapterLoadingIntent())
    assert cancelled.screen is AppScreen.DETAIL
    assert cancelled.selected_detail == metadata


def test_late_detail_from_history_does_not_replace_the_reading_series() -> None:
    from nelmantrans.application.catalog_use_cases import MangaDetailResult
    from nelmantrans.presentation.app.intents import (
        DetailLoadedIntent,
        NavigateScreenIntent,
        OpenMangaDetailIntent,
    )

    series = MangaSeries("reading", "Đang đọc")
    other = MangaSeries("other", "Truyện khác")
    chapter = ChapterInfo("ch", series.series_id, "1", pages_count=3)
    detail, _ = reduce_app(AppState(), OpenMangaDetailIntent(other.series_id))
    history, _ = reduce_app(detail, NavigateScreenIntent(AppScreen.HISTORY))
    loading, _ = reduce_app(history, OpenRemoteChapterIntent(chapter, series=series))
    reading, _ = reduce_app(
        loading, RemoteChapterLoadedIntent(
            chapter, (b"page",), series=series, request_id=loading.chapter_request_id,
        ),
    )
    later, _ = reduce_app(reading, DetailLoadedIntent(
        MangaDetailResult(other, (), False, None), detail.detail_request_id,
    ))
    assert later.screen is AppScreen.READER
    assert later.active_series == series
    assert later.active_chapter == chapter
