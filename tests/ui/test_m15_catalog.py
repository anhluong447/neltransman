from __future__ import annotations

from PySide6.QtCore import Qt

from nelmantrans.domain.catalog_models import (
    CatalogQuery,
    CatalogSort,
    MangaSeries,
    ReadingProgress,
)
from nelmantrans.presentation.app.intents import (
    NavigateScreenIntent,
    OpenMangaDetailIntent,
    SearchMangaIntent,
)
from nelmantrans.presentation.app.state import AppScreen, AppState
from nelmantrans.presentation.views.explore_interface import ExploreInterface
from nelmantrans.presentation.views.widgets.cover_loader import AsyncCoverLoader


class RecordedIntents:
    def __init__(self) -> None:
        self.intents = []

    def dispatch(self, intent) -> None:
        self.intents.append(intent)


def test_explore_submits_search_text_once_with_current_remote_filters(qtbot) -> None:
    store = RecordedIntents()
    loader = AsyncCoverLoader(lambda _: b"")
    explore = ExploreInterface(store, loader)
    qtbot.addWidget(explore)
    explore.show()

    explore.lang_combo.setCurrentIndex(explore.lang_combo.findData("ja"))
    explore.sort_combo.setCurrentIndex(explore.sort_combo.findData(CatalogSort.LATEST_UPLOAD.value))
    store.intents.clear()
    explore.submit_search("  Journey  ")
    assert explore.search_edit.text() == "Journey"
    expected = SearchMangaIntent(CatalogQuery("Journey", ("ja",), sort=CatalogSort.LATEST_UPLOAD))
    assert store.intents == [expected]

    explore.search_edit.setFocus()
    qtbot.keyClick(explore.search_edit, Qt.Key.Key_Return)
    assert store.intents == [expected, expected]
    loader.shutdown()


def test_explore_genres_filter_catalog_without_replacing_feature(qtbot) -> None:
    store = RecordedIntents()
    loader = AsyncCoverLoader(lambda _: b"")
    explore = ExploreInterface(store, loader)
    qtbot.addWidget(explore)
    explore.resize(1050, 820)
    explore.show()
    fantasy = MangaSeries("fantasy", "The Lost Tower", tags=("Fantasy",))
    comedy = MangaSeries("comedy", "Holiday Trouble", tags=("Comedy",))
    state = AppState(explore_items=(fantasy, comedy), search_request_id=1)
    explore.render_state(state)
    assert [card.series_id for card in explore._cards] == ["fantasy", "comedy"]

    qtbot.mouseClick(explore.genre_buttons["fantasy"], Qt.MouseButton.LeftButton)
    assert [card.series_id for card in explore._cards] == ["fantasy"]
    qtbot.mouseClick(explore.genre_buttons["romance"], Qt.MouseButton.LeftButton)
    assert not explore._cards
    assert explore.empty_label.isVisible()

    qtbot.mouseClick(explore.featured_button, Qt.MouseButton.LeftButton)
    assert store.intents == [OpenMangaDetailIntent("fantasy")]

    qtbot.mouseClick(explore.genre_buttons[""], Qt.MouseButton.LeftButton)
    card = explore._cards[1]
    card.setFocus()
    qtbot.keyClick(card, Qt.Key.Key_Return)
    assert store.intents[-1] == OpenMangaDetailIntent("comedy")
    loader.shutdown()


def test_explore_renders_and_resumes_saved_position(qtbot) -> None:
    store = RecordedIntents()
    loader = AsyncCoverLoader(lambda _: b"")
    resumed: list[ReadingProgress] = []
    explore = ExploreInterface(store, loader, on_resume=resumed.append)
    qtbot.addWidget(explore)
    explore.show()

    progress = ReadingProgress("a", "Summer Stories", "chapter-2", "Ch. 2", 5, 20)
    explore.render_state(AppState(history=(progress,)))
    row = explore.resume_buttons[0]
    qtbot.waitUntil(row.isVisible)
    assert row.height() >= 60
    assert "Ch. 2" in row.accessibleName()
    assert "6/20" in row.accessibleName()
    qtbot.mouseClick(row, Qt.MouseButton.LeftButton)
    assert resumed == [progress]

    qtbot.mouseClick(explore.history_button, Qt.MouseButton.LeftButton)
    assert store.intents == [NavigateScreenIntent(AppScreen.HISTORY)]
    loader.shutdown()


def test_explore_adapts_at_narrow_width_and_distinguishes_search_states(qtbot) -> None:
    store = RecordedIntents()
    loader = AsyncCoverLoader(lambda _: b"")
    explore = ExploreInterface(store, loader)
    qtbot.addWidget(explore)
    explore.resize(1100, 900)
    explore.show()

    titles = tuple(MangaSeries(str(index), f"Series {index}") for index in range(6))
    explore.render_state(AppState(explore_items=titles, search_request_id=1))
    qtbot.waitUntil(lambda: explore._cards[-1].y() == explore._cards[0].y())
    assert explore._history_panel.y() == explore._feature_panel.y()

    explore.resize(520, 720)
    qtbot.waitUntil(lambda: explore._cards[-1].y() > explore._cards[0].y())
    assert explore._history_panel.y() > explore._feature_panel.y()
    assert all(card.geometry().right() < explore._grid_host.width() for card in explore._cards)

    query = CatalogQuery(search_text="missing")
    explore.render_state(AppState(query=query, explore_loading=True, search_request_id=2))
    assert explore._feature_panel.isHidden()
    assert explore.progress_ring.isVisible()

    explore.render_state(AppState(query=query, search_request_id=2, explore_error="offline"))
    assert "Không tải được" in explore.empty_label.text()
    explore.render_state(AppState(query=query, search_request_id=3))
    assert "Không tìm thấy" in explore.empty_label.text()
    assert explore.progress_ring.isHidden()
    loader.shutdown()
