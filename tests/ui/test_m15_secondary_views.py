from __future__ import annotations

from dataclasses import replace

from qfluentwidgets import PrimaryPushButton

from nelmantrans.application.catalog_use_cases import MangaDetailResult
from nelmantrans.domain.catalog_models import MangaSeries, ReadingProgress
from nelmantrans.domain.models import GlossaryCategory
from nelmantrans.presentation.app.reducer import reduce_app
from nelmantrans.presentation.app.state import AppScreen, AppState
from nelmantrans.presentation.mvi import Store
from nelmantrans.presentation.views.detail_interface import MangaDetailInterface
from nelmantrans.presentation.views.library_interface import HistoryInterface, LibraryInterface
from nelmantrans.presentation.views.loading_interface import LoadingInterface
from nelmantrans.presentation.views.settings_interface import SettingsInterface
from nelmantrans.presentation.views.widgets.cover_loader import AsyncCoverLoader


def test_detail_adds_a_glossary_entry_with_selected_category(qtbot):
    series = MangaSeries("manga", "Tên truyện")
    detail = MangaDetailResult(series, (), False, None)
    store = Store(AppState(selected_detail=detail), reduce_app)
    cover_loader = AsyncCoverLoader(lambda _: b"")
    added = []

    def add_entry(series_id, entry):
        added.append((series_id, entry))
        return (entry,)

    view = MangaDetailInterface(store, cover_loader, add_entry, lambda _: ())
    qtbot.addWidget(view)
    view.render_state(store.state)
    view.gl_src.setText("東京")
    view.gl_vi.setText("Tokyo")
    view.gl_kind.setCurrentIndex(view.gl_kind.findData(GlossaryCategory.PLACE))
    view.gl_add_btn.click()

    assert [(series_id, entry.src, entry.vi, entry.category) for series_id, entry in added] == [
        ("manga", "東京", "Tokyo", GlossaryCategory.PLACE),
    ]
    assert view.glossary_table.rowCount() == 1
    cover_loader.shutdown()


def test_detail_shows_status_without_stale_actions_when_series_is_missing(qtbot):
    state = AppState(screen=AppScreen.DETAIL, detail_loading=True)
    store = Store(state, reduce_app)
    cover_loader = AsyncCoverLoader(lambda _: b"")
    view = MangaDetailInterface(store, cover_loader, lambda *_: (), lambda _: ())
    qtbot.addWidget(view)
    try:
        view.show()
        view.render_state(state)
        assert view.detail_status_label.isVisible()
        assert "Đang mở" in view.detail_status_label.text()
        assert not view.read_cta_btn.isVisible()

        view.render_state(replace(state, detail_loading=False, last_error="HTTP 503"))
        assert view.detail_status_label.isVisible()
        assert "HTTP 503" in view.detail_status_label.text()
    finally:
        cover_loader.shutdown()


def test_loading_passes_real_progress_through_and_offers_retry_after_failure(qtbot):
    state = AppState(screen=AppScreen.LOADING, chapter_loading=True)
    store = Store(state, reduce_app)
    retry_requests = []
    view = LoadingInterface(store, on_retry=lambda: retry_requests.append(True))
    qtbot.addWidget(view)
    view.show()

    view.render_state(replace(state, loading_phase="translate", loading_done=2, loading_total=3))
    assert view.progress_bar.value() == 2
    assert view.progress_bar.maximum() == 3
    assert not view.retry_btn.isVisible()

    failed = replace(
        state, chapter_loading=False, loading_phase="error",
        loading_error="HTTP 503", last_error="Lỗi từ màn khác",
    )
    view.render_state(failed)
    assert "HTTP 503" in view.stage_label.text()
    assert view.retry_btn.isVisible()
    view.retry_btn.click()
    assert retry_requests == [True]
    view.cancel_btn.click()
    assert store.state.screen == AppScreen.EXPLORE


def test_history_primary_action_resumes_the_exact_saved_position(qtbot):
    progress = ReadingProgress("series", "Tên truyện", "chapter", "Ch. 8", 5, 17)
    store = Store(AppState(history=(progress,)), reduce_app)
    requests = []
    view = HistoryInterface(store, on_resume=requests.append)
    qtbot.addWidget(view)
    view.render_state(store.state)

    card = view._list_layout.itemAt(0).widget()
    card.findChild(PrimaryPushButton).click()
    assert requests == [progress]


def test_empty_library_can_navigate_directly_to_explore(qtbot):
    store = Store(AppState(screen=AppScreen.LIBRARY), reduce_app)
    cover_loader = AsyncCoverLoader(lambda _: b"")
    view = LibraryInterface(store, cover_loader)
    qtbot.addWidget(view)
    view.explore_btn.click()

    assert store.state.screen == AppScreen.EXPLORE
    cover_loader.shutdown()


def test_settings_persists_default_direction_and_motion(qtbot):
    store = Store(AppState(), reduce_app)
    view = SettingsInterface(store)
    qtbot.addWidget(view)
    view.direction_combo.setCurrentIndex(view.direction_combo.findData("ltr"))
    view.reduce_motion_switch.setChecked(True)
    view.save_btn.click()

    assert store.state.settings.default_reading_direction == "ltr"
    assert store.state.settings.reduce_motion is True
