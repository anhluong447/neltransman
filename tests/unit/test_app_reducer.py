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
    UnloadReaderChapterEffect,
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
    s2, _ = reduce_app(s1, ExploreLoadedIntent((series,), request_id=s1.search_request_id))
    assert s2.explore_loading is False
    assert s2.explore_items == (series,)

    # Open detail -> moves to DETAIL, emits FetchDetailEffect
    s3, fx3 = reduce_app(s2, OpenMangaDetailIntent("m1"))
    assert s3.screen == AppScreen.DETAIL
    assert s3.detail_loading is True
    assert any(isinstance(e, FetchDetailEffect) and e.series_id == "m1" for e in fx3)

    ch1 = ChapterInfo("c1", "m1", "1", language="ja", pages_count=18)
    ch2 = ChapterInfo("c2", "m1", "2", language="ja", pages_count=20)
    detail = MangaDetailResult(
        series=series,
        chapters=(ch1, ch2),
        is_bookmarked=False,
        progress=ReadingProgress("m1", "Frieren", "c1", "Ch. 1", 3, 18),
    )
    s4, _ = reduce_app(s3, DetailLoadedIntent(detail, request_id=s3.detail_request_id))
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
    s7, fx7 = reduce_app(
        s6,
        RemoteChapterLoadedIntent(
            ch1, (b"p0", b"p1"), initial_index=3, request_id=s6.chapter_request_id
        ),
    )
    assert s7.chapter_loading is False
    assert s7.screen == AppScreen.READER
    assert s7.previous_screen == AppScreen.DETAIL
    assert any(isinstance(e, DispatchLoadChapterToReaderEffect) for e in fx7)

    # Cross-chapter navigation in active_chapter_list
    s7_next, fx_next_ch = reduce_app(s7, NextChapterIntent())
    assert any(isinstance(e, DownloadChapterEffect) and e.chapter == ch2 for e in fx_next_ch)
    s7_ch2, _ = reduce_app(
        s7_next,
        RemoteChapterLoadedIntent(ch2, (b"c2_p0",), request_id=s7_next.chapter_request_id),
    )
    _, fx_prev_ch = reduce_app(s7_ch2, PrevChapterIntent())
    assert any(isinstance(e, DownloadChapterEffect) and e.chapter == ch1 for e in fx_prev_ch)

    # Back from reader returns cleanly to DETAIL
    s8, back_effects = reduce_app(s7, BackFromReaderIntent())
    assert any(isinstance(effect, UnloadReaderChapterEffect) for effect in back_effects)
    assert s8.screen == AppScreen.DETAIL

    # Opening a different series resets stale detail_language_filter from the previous series
    s9, fx9 = reduce_app(s8, OpenMangaDetailIntent("m2"))
    assert s9.detail_language_filter == ""
    assert any(
        isinstance(e, FetchDetailEffect) and e.series_id == "m2" and e.languages == ()
        for e in fx9
    )


def test_explore_error_and_navigation_preserve_state() -> None:
    s0 = AppState(explore_loading=True)
    s1, fx1 = reduce_app(s0, ExploreFailedIntent("429 rate limited"))
    assert s1.explore_loading is False
    assert any(isinstance(e, ShowInfoBannerEffect) and e.level == "error" for e in fx1)

    s2, _ = reduce_app(s1, NavigateScreenIntent(AppScreen.LIBRARY))
    assert s2.screen == AppScreen.LIBRARY


def test_stale_request_ids_screen_escape_cross_series_and_grouped_next_chapter() -> None:
    import threading
    import time

    from nelmantrans.application.catalog_use_cases import (
        GetMangaDetailUseCase,
        LoadRemoteChapterUseCase,
        ManageLibraryUseCase,
        SearchMangaUseCase,
    )
    from nelmantrans.application.scheduler import PrefetchScheduler
    from nelmantrans.application.use_cases import UpdateGlossaryUseCase
    from nelmantrans.presentation.app.intents import (
        DetailFailedIntent,
        SaveReadingProgressIntent,
    )
    from nelmantrans.presentation.app.store import AppStore
    from nelmantrans.presentation.reader.store import ReaderStore

    # 1) Pure reducer stale search / detail / chapter / screen leave guards
    s0 = AppState()
    s_a, fx_a = reduce_app(s0, SearchMangaIntent(CatalogQuery(search_text="slow")))
    req_a = next(e.request_id for e in fx_a if isinstance(e, RunSearchEffect))
    s_b, fx_b = reduce_app(s_a, SearchMangaIntent(CatalogQuery(search_text="fast")))
    req_b = next(e.request_id for e in fx_b if isinstance(e, RunSearchEffect))

    # Stale result A arrives after B -> ignored
    series_a = MangaSeries("mA", "Manga A", original_language="ja")
    series_b = MangaSeries("mB", "Manga B", original_language="en")
    s_done, _ = reduce_app(s_b, ExploreLoadedIntent((series_b,), request_id=req_b))
    s_stale, _ = reduce_app(s_done, ExploreLoadedIntent((series_a,), request_id=req_a))
    assert s_stale.explore_items == (series_b,)
    s_stale_err, _ = reduce_app(s_stale, ExploreFailedIntent("late err", request_id=req_a))
    assert s_stale_err.last_error == ""

    # Leave DETAIL for SETTINGS while chapter download is in flight -> stale load must NOT hijack
    ch_a = ChapterInfo("cA1", "mA", "1", language="ja", pages_count=5)
    ch_b1_g1 = ChapterInfo(
        "cB1_g1", "mB", "1", language="en", scanlation_group="G1", pages_count=10
    )
    ch_b1_g2 = ChapterInfo(
        "cB1_g2", "mB", "1", language="en", scanlation_group="G2", pages_count=12
    )
    ch_b1_vi = ChapterInfo("cB1_vi", "mB", "1", language="vi", pages_count=12)
    ch_b2 = ChapterInfo("cB2", "mB", "2", language="en", scanlation_group="G2", pages_count=11)

    detail_b = MangaDetailResult(
        series=series_b,
        chapters=(ch_b1_g1, ch_b1_g2, ch_b1_vi, ch_b2),
        is_bookmarked=True,
        progress=None,
    )
    s_det_b, _ = reduce_app(
        replace_detail := reduce_app(s_done, OpenMangaDetailIntent("mB"))[0],
        DetailLoadedIntent(detail_b, request_id=replace_detail.detail_request_id),
    )
    s_dl, fx_dl = reduce_app(s_det_b, OpenRemoteChapterIntent(ch_a, series=series_a))
    ch_req = next(e.request_id for e in fx_dl if isinstance(e, DownloadChapterEffect))
    s_set, _ = reduce_app(s_dl, NavigateScreenIntent(AppScreen.SETTINGS))
    assert s_set.chapter_loading is False
    s_hijack, _ = reduce_app(
        s_set,
        RemoteChapterLoadedIntent(ch_a, (b"p0",), series=series_a, request_id=ch_req),
    )
    assert s_hijack.screen == AppScreen.SETTINGS

    # Same-language deduplicated NextChapterIntent skips G2/vi duplicate of Ch.1 and jumps to Ch.2
    s_read, _ = reduce_app(s_det_b, OpenRemoteChapterIntent(ch_b1_g1, series=series_b))
    req_b1 = next(
        e.request_id
        for e in reduce_app(s_det_b, OpenRemoteChapterIntent(ch_b1_g1, series=series_b))[1]
        if isinstance(e, DownloadChapterEffect)
    )
    s_in_b1, fx_in_b1 = reduce_app(
        s_read,
        RemoteChapterLoadedIntent(
            ch_b1_g1,
            (b"p0", b"p1"),
            series=series_b,
            request_id=s_read.chapter_request_id,
        ),
    )
    assert req_b1 >= 1
    assert s_in_b1.active_series == series_b
    dl_eff = next(e for e in fx_in_b1 if isinstance(e, DispatchLoadChapterToReaderEffect))
    assert dl_eff.series == series_b

    _, fx_next = reduce_app(s_in_b1, NextChapterIntent())
    assert next(e for e in fx_next if isinstance(e, DownloadChapterEffect)).chapter == ch_b2

    # SaveReadingProgressIntent updates selected_detail.progress immediately
    prog = ReadingProgress("mB", "Manga B", "cB1_g1", "Ch. 1", 3, 2)
    s_prog, _ = reduce_app(s_in_b1, SaveReadingProgressIntent(prog))
    assert s_prog.selected_detail is not None
    assert s_prog.selected_detail.progress == prog

    # Stale detail failure does not clobber detail_loading
    s_det_fail, _ = reduce_app(s_det_b, DetailFailedIntent("old", request_id=9999))
    assert s_det_fail.last_error == ""

    # 2) Async out-of-order search & chapter test on real AppStore
    gate_slow = threading.Event()

    class _RaceCatalog:
        def search_manga(self, query: CatalogQuery):
            if query.search_text == "slow":
                gate_slow.wait(timeout=2.0)
                return (series_a,)
            return (series_b,)

        def get_manga_detail(self, series_id: str):
            return series_b if series_id == "mB" else series_a

        def get_chapter_feed(self, series_id: str, **_kwargs):
            return (ch_b1_g1, ch_b2) if series_id == "mB" else (ch_a,)

        def get_chapter_page_urls(self, chapter_id: str, **_kwargs):
            if chapter_id == ch_a.chapter_id:
                gate_slow.wait(timeout=2.0)
            return (f"https://uploads.mangadex.org/{chapter_id}/1.png",)

        def fetch_image(self, url: str, **_kwargs) -> bytes:
            return url.encode("utf-8")

    class _RaceRepo:
        def __init__(self) -> None:
            self.bm = ()
            self.prog: dict[str, ReadingProgress] = {}

        def get_translation(self, _h):
            return None

        def save_translation(self, _r):
            pass

        def get_glossary(self, _s):
            return ()

        def merge_glossary(self, _s, u):
            return u

        def get_chapter_summary(self, _c):
            return ""

        def save_chapter_summary(self, _c, _s):
            pass

        def save_bookmark(self, _s):
            pass

        def remove_bookmark(self, _s):
            pass

        def list_bookmarks(self):
            return self.bm

        def is_bookmarked(self, _s):
            return False

        def save_reading_progress(self, p):
            self.prog[p.series_id] = p

        def get_reading_progress(self, sid):
            return self.prog.get(sid)

        def list_reading_history(self, limit=50):
            return tuple(self.prog.values())

        def count_cached_pages(self, _h):
            return 0

    class _DummyUC:
        def execute(self, *_a, **_k):
            raise RuntimeError("unused")

    race_repo = _RaceRepo()
    cat = _RaceCatalog()
    sched = PrefetchScheduler(_DummyUC())  # type: ignore[arg-type]
    r_store = ReaderStore(
        scheduler=sched,
        edit_box_use_case=_DummyUC(),  # type: ignore[arg-type]
        glossary_use_case=UpdateGlossaryUseCase(race_repo),  # type: ignore[arg-type]
    )
    app_store = AppStore(
        search_use_case=SearchMangaUseCase(cat),  # type: ignore[arg-type]
        detail_use_case=GetMangaDetailUseCase(cat, race_repo),  # type: ignore[arg-type]
        load_chapter_use_case=LoadRemoteChapterUseCase(cat),  # type: ignore[arg-type]
        library_use_case=ManageLibraryUseCase(race_repo),  # type: ignore[arg-type]
        glossary_use_case=UpdateGlossaryUseCase(race_repo),  # type: ignore[arg-type]
        reader_store=r_store,
    )
    try:
        app_store.dispatch(SearchMangaIntent(CatalogQuery(search_text="slow")))
        time.sleep(0.05)
        app_store.dispatch(SearchMangaIntent(CatalogQuery(search_text="fast")))
        deadline = time.monotonic() + 2.0
        while app_store.state.explore_loading and time.monotonic() < deadline:
            time.sleep(0.02)
        gate_slow.set()
        time.sleep(0.1)
        assert app_store.state.explore_items == (series_b,)

        # Non-blocking dispatch when repository sleeps 300ms
        orig_save = race_repo.save_reading_progress

        def _slow_save(p):
            time.sleep(0.3)
            orig_save(p)

        race_repo.save_reading_progress = _slow_save  # type: ignore[method-assign]
        t0 = time.monotonic()
        app_store.dispatch(SaveReadingProgressIntent(ReadingProgress("mB", "B", "cB2", "Ch.2", 1)))
        elapsed = time.monotonic() - t0
        assert elapsed < 0.08
    finally:
        gate_slow.set()
        app_store.shutdown()
        r_store.shutdown()
        sched.shutdown(wait=True)
def test_theme_update_keeps_other_settings_and_emits_one_save() -> None:
    from nelmantrans.presentation.app import AppSettings, SetThemeModeIntent, ThemeMode
    from nelmantrans.presentation.app.effects import SaveSettingsEffect

    initial = AppState(settings=AppSettings("ko", True, "double"), screen=AppScreen.READER)
    night, effects = reduce_app(initial, SetThemeModeIntent(ThemeMode.NIGHT))
    assert night.screen is AppScreen.READER
    assert night.settings == AppSettings("ko", True, "double", ThemeMode.NIGHT)
    assert effects == (SaveSettingsEffect(night.settings),)
    assert reduce_app(night, SetThemeModeIntent(ThemeMode.NIGHT)) == (night, ())
