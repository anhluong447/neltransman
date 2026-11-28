"""Unit tests for MangaDex catalog domain models and reading direction."""

from __future__ import annotations

from nelmantrans.domain.catalog_models import (
    CatalogQuery,
    CatalogSort,
    ChapterInfo,
    MangaSeries,
    ReadingDirection,
    ReadingProgress,
)


def test_manga_series_and_chapter_info_external_flag() -> None:
    series = MangaSeries(
        series_id="m1",
        title="Sample Manga",
        original_language="ja",
        available_languages=("ja", "en"),
        cover_url="https://uploads.mangadex.org/covers/m1/c.jpg.512.jpg",
        tags=("Romance", "Comedy"),
    )
    assert series.default_reading_direction == ReadingDirection.RTL

    manhwa = MangaSeries(
        series_id="m2",
        title="Sample Manhwa",
        original_language="ko",
    )
    assert manhwa.default_reading_direction == ReadingDirection.LTR

    internal_ch = ChapterInfo(
        chapter_id="c1",
        series_id="m1",
        chapter_number="1",
        title="First",
        language="ja",
        pages_count=20,
    )
    assert internal_ch.is_readable is True

    external_ch = ChapterInfo(
        chapter_id="c2",
        series_id="m1",
        chapter_number="2",
        title="Licensed",
        language="en",
        pages_count=0,
        external_url="https://mangaplus.shueisha.co.jp/viewer/1",
    )
    assert external_ch.is_readable is False


def test_catalog_query_and_reading_progress_defaults() -> None:
    q = CatalogQuery(search_text="frieren")
    assert q.sort == CatalogSort.FOLLOWED_DESC
    assert q.limit == 24
    assert q.offset == 0

    prog = ReadingProgress(
        series_id="m1",
        series_title="Sample Manga",
        chapter_id="c1",
        chapter_label="Ch. 1",
        page_index=4,
        total_pages=20,
    )
    assert prog.page_index == 4
