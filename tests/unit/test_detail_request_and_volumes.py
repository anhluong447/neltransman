from nelmantrans.application.catalog_use_cases import MangaDetailResult
from nelmantrans.domain.catalog_models import ChapterInfo, MangaSeries
from nelmantrans.domain.chapter_order import group_chapters_with_variants
from nelmantrans.presentation.app.intents import (
    DetailLoadedIntent,
    FilterDetailLanguageIntent,
    OpenMangaDetailIntent,
)
from nelmantrans.presentation.app.reducer import chapter_neighbors, reduce_app
from nelmantrans.presentation.app.state import AppState


def test_filter_during_series_switch_cannot_restore_previous_series() -> None:
    a = MangaDetailResult(MangaSeries("a", "A"), (), False, None)
    b = MangaDetailResult(MangaSeries("b", "B"), (), False, None)
    opened, _ = reduce_app(AppState(selected_detail=a), OpenMangaDetailIntent("b"))
    filtered, effects = reduce_app(opened, FilterDetailLanguageIntent("vi"))
    assert effects[0].series_id == "b"
    stale, _ = reduce_app(filtered, DetailLoadedIntent(b, request_id=opened.detail_request_id))
    assert stale.detail_loading
    final, _ = reduce_app(stale, DetailLoadedIntent(b, request_id=filtered.detail_request_id))
    assert final.selected_detail == b
    assert final.detail_language_filter == "vi"


def test_repeated_numbers_across_volumes_keep_choices_and_navigation() -> None:
    def chapter(key: str, vol: str, num: str):
        return ChapterInfo(key, "s", num, volume=vol, language="en", pages_count=5)

    a, b, variant, c = (
        chapter("a", "2", "1"),
        chapter("b", "10", "1"),
        chapter("b2", "10", "1"),
        chapter("c", "10", "2"),
    )
    feed = (c, b, a, variant)
    groups = group_chapters_with_variants(feed)
    assert [g.variants for g in groups] == [(a,), (b, variant), (c,)]
    assert groups[0].display_label != groups[1].display_label
    assert chapter_neighbors(AppState(active_chapter=a, active_chapter_list=feed)) == (None, b)
    assert chapter_neighbors(AppState(active_chapter=variant, active_chapter_list=feed)) == (a, c)
