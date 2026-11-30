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

    manhua = MangaSeries(
        series_id="m3",
        title="Sample Manhua",
        original_language="zh",
    )
    assert manhua.default_reading_direction == ReadingDirection.LTR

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


def test_group_chapters_numeric_order_dedup_and_oneshot_last() -> None:
    from nelmantrans.domain.chapter_order import group_chapters

    chapters = (
        ChapterInfo("c_oneshot", "m1", "", language="en", pages_count=30),
        ChapterInfo("c10_5", "m1", "10.5", language="en", pages_count=8),
        ChapterInfo("c10", "m1", "10", language="en", pages_count=15),
        ChapterInfo("c9", "m1", "9", language="en", pages_count=14),
        ChapterInfo("c1_vi", "m1", "1", language="vi", pages_count=20),
        ChapterInfo("c1_g1", "m1", "1", language="en", scanlation_group="GroupA", pages_count=18),
        ChapterInfo("c1_g2", "m1", "1", language="en", scanlation_group="GroupB", pages_count=22),
        ChapterInfo("c2_en", "m1", "2", language="en", scanlation_group="GroupB", pages_count=19),
    )

    en_grouped = group_chapters(chapters, preferred_language="en", preferred_group="GroupA")
    assert [c.chapter_id for c in en_grouped] == [
        "c1_g1",
        "c2_en",
        "c9",
        "c10",
        "c10_5",
        "c_oneshot",
    ]

    # Without preferred_group, highest pages_count wins
    en_auto = group_chapters(chapters, preferred_language="en")
    assert en_auto[0].chapter_id == "c1_g2"


def test_group_chapters_with_variants_keeps_language_and_group_choices() -> None:
    from nelmantrans.domain.chapter_order import (
        format_chapter_variant_label,
        group_chapters_with_variants,
    )

    chapters = (
        ChapterInfo("c2_en", "m1", "2", language="en", scanlation_group="Nhóm B", pages_count=20),
        ChapterInfo("c1_en_b", "m1", "1", language="en", scanlation_group="Nhóm B", pages_count=18),
        ChapterInfo("c1_en_a", "m1", "1", language="en", scanlation_group="Nhóm A", pages_count=16),
        ChapterInfo("c1_vi", "m1", "1", language="vi", scanlation_group="VTrans", pages_count=19),
    )

    groups = group_chapters_with_variants(chapters)
    assert [g.chapter_number for g in groups] == ["1", "2"]
    assert [v.chapter_id for v in groups[0].variants] == ["c1_vi", "c1_en_a", "c1_en_b"]
    assert format_chapter_variant_label(groups[0].variants[1]) == "EN - Nhóm A (16 tr)"
    assert format_chapter_variant_label(groups[0].variants[2]) == "EN - Nhóm B (18 tr)"
