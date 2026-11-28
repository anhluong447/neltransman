"""Pure unit tests for the Qt-free MVI AppStore reducer (no Qt required)."""

from __future__ import annotations

from nelmantrans.application.catalog_use_cases import MangaDetailResult
from nelmantrans.domain.catalog_models import (
    CatalogQuery,
    ChapterInfo,
    MangaSeries,
    ReadingProgress,
)
from nelmantrans.presentation.app.effects import (
    DispatchLoadChapterToReaderEffect,
    DownloadChapterEffect,
    FetchDetailEffect,
    RunSearchEffect,
    ShowInfoBannerEffect,
    ToggleBookmarkEffect,
)
from nelmantrans.presentation.app.intents import (
    BackFromReaderIntent,
    BookmarkUpdatedIntent,
    DetailLoadedIntent,
    ExploreFailedIntent,
    ExploreLoadedIntent,
    FilterDetailLanguageIntent,
    NavigateScreenIntent,
    NextChapterIntent,
    OpenMangaDetailIntent,
    OpenRemoteChapterIntent,
    PrevChapterIntent,
    RemoteChapterLoadedIntent,
    SearchMangaIntent,
    ToggleBookmarkIntent,
)
from nelmantrans.presentation.app.reducer import reduce_app
from nelmantrans.presentation.app.state import AppScreen, AppState


def test_search_detail_bookmark_and_chapter_open_transitions() -> None:
    s0 = AppState()

    # Search switches to EXPLORE, sets loading, emits RunSearchEffect
    q = CatalogQuery(search_text="Frieren")
    s1, fx1 = reduce_app(s0, SearchMangaIntent(q))
    assert s1.screen == AppScreen.EXPLORE
    assert s1.explore_loading is True
    assert any(isinstance(e, RunSearchEffect) and e.query == q for e in fx1)

    series = MangaSeries("m1", "Frieren", original_language="ja", available_languages=("ja", "en"))
    s2, _ = reduce_app(s1, ExploreLoadedIntent((series,)))
    assert s2.explore_loading is False
    assert s2.explore_items == (series,)

    # Open detail -> moves to DETAIL, emits FetchDetailEffect
    s3, fx3 = reduce_app(s2, OpenMangaDetailIntent("m1"))
    assert s3.screen == AppScreen.DETAIL
    assert s3.detail_loading is True
    assert any(isinstance(e, FetchDetailEffect) and e.series_id == "m1" for e in fx3)

    ch1 = ChapterInfo("c1", "m1", "1", language="ja", pages_count=18)
    ch2 = ChapterInfo("c2", "m1", "2", language="en", pages_count=20)
    detail = MangaDetailResult(
        series=series,
        chapters=(ch1, ch2),
        is_bookmarked=False,
        progress=ReadingProgress("m1", "Frieren", "c1", "Ch. 1", 3, 18),
    )
    s4, _ = reduce_app(s3, DetailLoadedIntent(detail))
    assert s4.detail_loading is False
    assert s4.selected_detail == detail

    # Filter language on detail screen
    s4_lang, fx_lang = reduce_app(s4, FilterDetailLanguageIntent("ja"))
    assert s4_lang.detail_language_filter == "ja"
    assert any(
        isinstance(e, FetchDetailEffect) and e.languages == ("ja",)
        for e in fx_lang
    )

    # Toggle bookmark emits ToggleBookmarkEffect
    _, fx_bm = reduce_app(s4, ToggleBookmarkIntent(series))
    assert any(isinstance(e, ToggleBookmarkEffect) for e in fx_bm)
    s5, fx_bm_done = reduce_app(s4, BookmarkUpdatedIntent("m1", True))
    assert s5.selected_detail is not None and s5.selected_detail.is_bookmarked is True
    assert any(isinstance(e, ShowInfoBannerEffect) for e in fx_bm_done)

    # Open remote chapter -> emits DownloadChapterEffect
    s6, fx6 = reduce_app(s5, OpenRemoteChapterIntent(ch1))
    assert s6.chapter_loading is True
    assert any(isinstance(e, DownloadChapterEffect) and e.chapter == ch1 for e in fx6)

    # Chapter downloaded -> switches to READER + dispatches to ReaderStore
    s7, fx7 = reduce_app(s6, RemoteChapterLoadedIntent(ch1, (b"p0", b"p1"), initial_index=3))
    assert s7.chapter_loading is False
    assert s7.screen == AppScreen.READER
    assert s7.previous_screen == AppScreen.DETAIL
    assert any(isinstance(e, DispatchLoadChapterToReaderEffect) for e in fx7)

    # Cross-chapter navigation in active_chapter_list
    _, fx_next_ch = reduce_app(s7, NextChapterIntent())
    assert any(isinstance(e, DownloadChapterEffect) and e.chapter == ch2 for e in fx_next_ch)
    s7_ch2, _ = reduce_app(s7, RemoteChapterLoadedIntent(ch2, (b"c2_p0",)))
    _, fx_prev_ch = reduce_app(s7_ch2, PrevChapterIntent())
    assert any(isinstance(e, DownloadChapterEffect) and e.chapter == ch1 for e in fx_prev_ch)

    # Back from reader returns cleanly to DETAIL
    s8, _ = reduce_app(s7, BackFromReaderIntent())
    assert s8.screen == AppScreen.DETAIL


def test_explore_error_and_navigation_preserve_state() -> None:
    s0 = AppState(explore_loading=True)
    s1, fx1 = reduce_app(s0, ExploreFailedIntent("429 rate limited"))
    assert s1.explore_loading is False
    assert any(isinstance(e, ShowInfoBannerEffect) and e.level == "error" for e in fx1)

    s2, _ = reduce_app(s1, NavigateScreenIntent(AppScreen.LIBRARY))
    assert s2.screen == AppScreen.LIBRARY
