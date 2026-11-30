"""Unit tests for catalog use cases (search, detail, remote chapter loading, library)."""

from __future__ import annotations

from concurrent.futures import CancelledError, ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from nelmantrans.application.catalog_use_cases import (
    GetMangaDetailUseCase,
    LoadRemoteChapterUseCase,
    ManageLibraryUseCase,
    SearchMangaUseCase,
)
from nelmantrans.domain.catalog_models import (
    CatalogQuery,
    ChapterInfo,
    MangaSeries,
    ReadingProgress,
)
from nelmantrans.presentation.app.intents import CancelChapterLoadingIntent, OpenRemoteChapterIntent
from nelmantrans.presentation.app.state import AppSettings, AppState
from nelmantrans.presentation.app.store import AppStore
from nelmantrans.presentation.reader.intents import LoadChapterIntent


def test_cancelled_load_releases_caller_while_active_read_is_still_pending() -> None:
    started = Event()
    stalled = Event()
    cancelled = Event()
    calls: list[str] = []

    class Catalog(_FakeCatalog):
        def get_chapter_page_urls(self, chapter_id: str, **_kwargs) -> tuple[str, ...]:
            return ("active", "queued")

        def fetch_image(self, url: str, **_kwargs) -> bytes:
            calls.append(url)
            started.set()
            stalled.wait(timeout=5.0)
            return b"data"

    loader = LoadRemoteChapterUseCase(Catalog(), max_workers=1)
    chapter = ChapterInfo("id", "series", "1", pages_count=2)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(loader.execute, chapter, is_cancelled=cancelled.is_set)
        try:
            assert started.wait(timeout=1.0)
            cancelled.set()
            with pytest.raises(CancelledError):
                future.result(timeout=1.0)
            assert calls == ["active"]
        finally:
            stalled.set()


def test_app_can_open_another_chapter_after_three_stalled_downloads_are_cancelled() -> None:
    started = [Event(), Event(), Event()]
    stalled = Event()
    handed_off = Event()

    class Catalog(_FakeCatalog):
        def get_chapter_page_urls(self, chapter_id: str, **_kwargs) -> tuple[str, ...]:
            return (chapter_id,)

        def fetch_image(self, url: str, **_kwargs) -> bytes:
            if url != "available":
                started[int(url)].set()
                stalled.wait(timeout=5.0)
            return b"data"

    def deliver(intent: object) -> None:
        if isinstance(intent, LoadChapterIntent):
            assert intent.chapter_id == "available"
            handed_off.set()

    catalog = Catalog()
    store = AppStore(
        search_use_case=SearchMangaUseCase(catalog),
        detail_use_case=GetMangaDetailUseCase(catalog, _FakeLibraryRepo()),
        load_chapter_use_case=LoadRemoteChapterUseCase(catalog, max_workers=1),
        library_use_case=ManageLibraryUseCase(_FakeLibraryRepo()),
        glossary_use_case=SimpleNamespace(get_glossary=lambda _: ()),
        reader_store=SimpleNamespace(dispatch=deliver, cancel_pending=lambda _: None),
        initial_state=AppState(settings=AppSettings(reader_gate_size=0)),
    )
    try:
        for index, event in enumerate(started):
            chapter = ChapterInfo(str(index), "series", str(index), pages_count=1)
            store.dispatch(OpenRemoteChapterIntent(chapter))
            assert event.wait(timeout=1.0)
            store.dispatch(CancelChapterLoadingIntent())
        store.dispatch(OpenRemoteChapterIntent(
            ChapterInfo("available", "series", "4", pages_count=1),
        ))
        assert handed_off.wait(timeout=1.0)
        assert not stalled.is_set()
    finally:
        stalled.set()
        store.shutdown()


class _FakeCatalog:
    def __init__(self) -> None:
        self.series = MangaSeries(
            series_id="m1",
            title="Test Series",
            original_language="ja",
            available_languages=("ja", "en"),
        )
        self.chapters = (
            ChapterInfo("c1", "m1", "1", language="ja", pages_count=2),
            ChapterInfo(
                "c2",
                "m1",
                "2",
                language="en",
                pages_count=0,
                external_url="https://external.example/2",
            ),
        )

    def search_manga(self, query: CatalogQuery) -> tuple[MangaSeries, ...]:
        return (self.series,)

    def get_manga_detail(self, series_id: str) -> MangaSeries:
        return self.series

    def get_chapter_feed(
        self,
        series_id: str,
        *,
        languages: tuple[str, ...] = (),
        limit: int = 100,
        offset: int = 0,
        include_external: bool = False,
    ) -> tuple[ChapterInfo, ...]:
        return tuple(
            chapter for chapter in self.chapters
            if (not languages or chapter.language in languages)
            and (include_external or not chapter.external_url)
        )

    def get_chapter_page_urls(self, chapter_id: str, **_kwargs) -> tuple[str, ...]:
        if chapter_id == "c1":
            return ("https://cdn.example/1.jpg", "https://cdn.example/2.jpg")
        return ()

    def fetch_image(self, url: str, **_kwargs) -> bytes:
        return f"img:{url}".encode()


class _FakeLibraryRepo:
    def __init__(self) -> None:
        self.bookmarks: dict[str, MangaSeries] = {}
        self.progress: dict[str, ReadingProgress] = {}

    def save_bookmark(self, series: MangaSeries) -> None:
        self.bookmarks[series.series_id] = series

    def remove_bookmark(self, series_id: str) -> None:
        self.bookmarks.pop(series_id, None)

    def list_bookmarks(self) -> tuple[MangaSeries, ...]:
        return tuple(self.bookmarks.values())

    def is_bookmarked(self, series_id: str) -> bool:
        return series_id in self.bookmarks

    def save_reading_progress(self, progress: ReadingProgress) -> None:
        self.progress[progress.series_id] = progress

    def get_reading_progress(self, series_id: str) -> ReadingProgress | None:
        return self.progress.get(series_id)

    def list_reading_history(self, limit: int = 50) -> tuple[ReadingProgress, ...]:
        return tuple(self.progress.values())[:limit]

    def count_cached_pages(self, page_hashes: tuple[str, ...]) -> int:
        return 0


def test_catalog_use_cases_search_detail_load_and_external_guard() -> None:
    catalog = _FakeCatalog()
    lib = _FakeLibraryRepo()

    results = SearchMangaUseCase(catalog).execute(CatalogQuery(search_text="test"))
    assert len(results) == 1

    detail_uc = GetMangaDetailUseCase(catalog, lib)
    detail = detail_uc.execute("m1", languages=("ja",))
    assert detail.series.series_id == "m1"
    assert len(detail.chapters) == 1
    assert detail.is_bookmarked is False
    assert detail_uc.execute("m1").chapters[1].external_url == "https://external.example/2"

    load_uc = LoadRemoteChapterUseCase(catalog)
    loaded = load_uc.execute(catalog.chapters[0])
    assert loaded.page_images == (b"img:https://cdn.example/1.jpg", b"img:https://cdn.example/2.jpg")

    with pytest.raises(ValueError, match="external"):
        load_uc.execute(catalog.chapters[1])

    manage = ManageLibraryUseCase(lib)
    assert manage.toggle_bookmark(catalog.series) is True
    assert manage.is_bookmarked("m1") is True
    assert manage.toggle_bookmark(catalog.series) is False
    manage.save_progress(ReadingProgress("m1", "Test", "c1", "Ch. 1", 1, 2))
    assert manage.get_progress("m1") is not None


def test_resume_loads_exact_saved_variant_missing_from_feed() -> None:
    exact = ChapterInfo("saved-en", "m1", "1", language="en", pages_count=2)
    lookups = []

    class _CappedCatalog(_FakeCatalog):
        def get_chapter_info(self, series_id: str, chapter_id: str) -> ChapterInfo:
            lookups.append((series_id, chapter_id))
            return exact

    detail_uc = GetMangaDetailUseCase(_CappedCatalog(), _FakeLibraryRepo())
    progress = ReadingProgress("m1", "Test", "c1", "Ch. 1", 1, 2)
    assert detail_uc.execute_for_resume(progress).chapters[0].chapter_id == "c1"
    assert not lookups

    missing = ReadingProgress("m1", "Test", exact.chapter_id, "Ch. 1", 1, 2)
    assert detail_uc.execute_for_resume(missing).chapters[-1] == exact
    assert lookups == [("m1", exact.chapter_id)]


def test_load_remote_chapter_retries_at_home_fallback_and_isolates_page_error() -> None:
    class _FallbackCatalog(_FakeCatalog):
        def __init__(self) -> None:
            super().__init__()
            self.at_home_calls = 0

        def get_chapter_page_urls(self, chapter_id: str, **_kwargs) -> tuple[str, ...]:
            self.at_home_calls += 1
            host = "node1.bad" if self.at_home_calls == 1 else "node2.good"
            return (
                f"https://{host}/1.jpg",
                f"https://{host}/2.jpg",
                f"https://{host}/3.jpg",
            )

        def fetch_image(self, url: str, **_kwargs) -> bytes:
            if "node1.bad/2.jpg" in url or url.endswith("/3.jpg"):
                raise RuntimeError("500 node error")
            return f"ok:{url}".encode()

    cat = _FallbackCatalog()
    loaded = LoadRemoteChapterUseCase(cat, max_workers=3).execute(
        ChapterInfo("c1", "m1", "1", language="ja", pages_count=3)
    )
    assert cat.at_home_calls >= 2
    assert loaded.page_images[0].startswith(b"ok:")
    assert loaded.page_images[1] == b"ok:https://node2.good/2.jpg"
    assert loaded.page_images[2] == b""
    assert 2 in loaded.page_errors
