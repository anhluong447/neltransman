"""Unit tests for catalog use cases (search, detail, remote chapter loading, library)."""

from __future__ import annotations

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
    ) -> tuple[ChapterInfo, ...]:
        if languages:
            return tuple(c for c in self.chapters if c.language in languages)
        return self.chapters

    def get_chapter_page_urls(self, chapter_id: str) -> tuple[str, ...]:
        if chapter_id == "c1":
            return ("https://cdn.example/1.jpg", "https://cdn.example/2.jpg")
        return ()

    def fetch_image(self, url: str) -> bytes:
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
