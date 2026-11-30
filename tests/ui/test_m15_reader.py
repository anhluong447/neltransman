"""Regression tests for the native Reader controls and canvas layout."""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor

from nelmantrans.presentation.app.state import ThemeMode
from nelmantrans.presentation.mvi import Store
from nelmantrans.presentation.reader.effects import ReaderEffect, TranslatePageEffect
from nelmantrans.presentation.reader.intents import (
    NavigateToPageIntent,
    ReaderIntent,
    SwitchModeIntent,
)
from nelmantrans.presentation.reader.reducer import reduce_reader
from nelmantrans.presentation.reader.state import PageStatus, PageViewModel, ReaderMode, ReaderState
from nelmantrans.presentation.theme import palette_for
from nelmantrans.presentation.views.reader_window import ReaderWindow
from nelmantrans.presentation.views.zen_reader_interface import ZenReaderInterface


class _ReaderModel(Store[ReaderState, ReaderIntent, ReaderEffect]):
    """Run the Reader reducer with local page images and record its outgoing effects."""

    def __init__(self, state: ReaderState, *, page_size: tuple[int, int] = (240, 360)) -> None:
        super().__init__(state, reduce_reader)
        self.effects: list[ReaderEffect] = []
        self.register_effect_handler(self.effects.append)
        self.asset_reads: list[tuple[str, bool]] = []
        image = BytesIO()
        Image.new("RGB", page_size, "white").save(image, format="PNG")
        self._png = image.getvalue()

    def get_page_bytes(self, page_hash: str, *, translated: bool = False) -> bytes:
        self.asset_reads.append((page_hash, translated))
        return self._png


@pytest.fixture
def ready_state() -> ReaderState:
    return ReaderState(
        series_title="Manga",
        chapter_id="chapter-1",
        chapter_label="Chương 1",
        reading_direction="ltr",
        pages=tuple(
            PageViewModel(i, f"page-{i}", has_translated=True, status=PageStatus.READY)
            for i in range(5)
        ),
    )


def _show(qtbot, store, **callbacks) -> ZenReaderInterface:
    reader = ZenReaderInterface(
        store,
        on_back=lambda: None,
        on_next_chapter=lambda: None,
        on_prev_chapter=lambda: None,
        hud_idle_ms=20_000,
        **callbacks,
    )
    qtbot.addWidget(reader)
    reader.resize(960, 680)
    reader.show()
    return reader


def test_strip_decodes_only_near_viewport_and_jumps_to_requested_page(qtbot, ready_state):
    pages = tuple(
        replace(ready_state.pages[0], page_index=i, page_hash=str(i), original_size=(400, 200))
        for i in range(30)
    )
    store = _ReaderModel(
        replace(ready_state, pages=pages, mode=ReaderMode.LONG_STRIP), page_size=(400, 200),
    )
    reader = _show(qtbot, store)
    bar = reader.scroll_area.verticalScrollBar()
    qtbot.waitUntil(lambda: reader._canvases[0].height() > 400)
    assert not reader._canvases[0]._orig_pixmap.isNull()
    heights = [canvas.height() for canvas in reader._canvases]
    assert len(set(store.asset_reads)) < 20

    reader.page_slider.setValue(25)
    qtbot.waitUntil(lambda: bar.value() == reader._canvases[25].y())
    assert not reader._canvases[25]._orig_pixmap.isNull()
    assert reader._canvases[0]._orig_pixmap.isNull()
    assert reader._canvases[0].base_label.pixmap().isNull()
    assert [canvas.height() for canvas in reader._canvases] == heights

    for index in (4, 13, 19):
        bar.setValue(reader._canvases[index].y())
    qtbot.waitUntil(lambda: not reader._canvases[19]._orig_pixmap.isNull())
    assert len([canvas for canvas in reader._canvases if not canvas._orig_pixmap.isNull()]) < 10
    assert [canvas.height() for canvas in reader._canvases] == heights

    qtbot.keyPress(reader, Qt.Key.Key_Space)
    assert store.state.viewing_original
    assert not reader._canvases[19].overlay_label.isVisible()
    qtbot.keyRelease(reader, Qt.Key.Key_Space)

    anchor_index = store.state.current_index
    store.dispatch(SwitchModeIntent(ReaderMode.SINGLE))
    store.dispatch(SwitchModeIntent(ReaderMode.LONG_STRIP))
    qtbot.waitUntil(lambda: not reader._canvases[anchor_index]._orig_pixmap.isNull())


def test_reader_window_strip_releases_images_after_page_jump(qtbot, ready_state):
    pages = tuple(replace(ready_state.pages[0], page_index=i, page_hash=str(i)) for i in range(30))
    store = _ReaderModel(replace(ready_state, pages=pages, mode=ReaderMode.LONG_STRIP))
    window = ReaderWindow(store)
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: not window._canvases[0]._orig_pixmap.isNull())
    assert len(set(store.asset_reads)) < 20

    store.dispatch(NavigateToPageIntent(25))
    qtbot.waitUntil(lambda: not window._canvases[25]._orig_pixmap.isNull())
    assert window._canvases[0]._orig_pixmap.isNull()
    assert window._canvases[0].base_label.pixmap().isNull()


@pytest.mark.parametrize("page_count", [4, 5])
@pytest.mark.parametrize("zen", [True, False])
def test_last_double_spread_disables_and_ignores_next(qtbot, ready_state, page_count, zen):
    final_index = (page_count - 1) // 2 * 2
    pages = ready_state.pages[:page_count]
    store = _ReaderModel(
        replace(ready_state, pages=pages, mode=ReaderMode.DOUBLE, current_index=final_index),
    )
    if zen:
        reader = _show(qtbot, store)
        next_button = reader.next_page_btn
    else:
        reader = ReaderWindow(store)
        qtbot.addWidget(reader)
        reader.show()
        next_button = reader.next_btn
    assert not next_button.isEnabled()
    qtbot.keyClick(reader, Qt.Key.Key_PageDown)
    assert store.state.current_index == final_index
    qtbot.keyClick(reader, Qt.Key.Key_PageUp)
    assert store.state.current_index == final_index - 2
    assert next_button.isEnabled()


def test_original_button_and_space_peek_keep_the_same_page_assets(qtbot, ready_state) -> None:
    store = _ReaderModel(ready_state)
    reader = _show(qtbot, store)
    canvas = reader._canvases[0]
    reads = store.asset_reads.copy()

    reader.original_btn.click()
    assert not canvas.overlay_label.isVisible()
    reader.focus_reader()
    qtbot.keyPress(reader, Qt.Key.Key_Space)
    qtbot.keyRelease(reader, Qt.Key.Key_Space)
    assert reader.original_btn.isChecked()
    assert not canvas.overlay_label.isVisible()

    reader.original_btn.click()
    assert canvas.overlay_label.isVisible()
    qtbot.keyPress(reader, Qt.Key.Key_Space)
    assert not canvas.overlay_label.isVisible()
    qtbot.keyRelease(reader, Qt.Key.Key_Space)
    assert canvas.overlay_label.isVisible()
    assert reader._canvases[0] is canvas
    assert store.asset_reads == reads
    assert store.effects == []


def test_direction_reorders_the_spread_and_reverses_arrow_navigation(qtbot, ready_state) -> None:
    store = _ReaderModel(replace(ready_state, mode=ReaderMode.DOUBLE))
    reader = _show(qtbot, store)
    left, right = reader._canvases
    reads = store.asset_reads.copy()

    reader.direction_btn.click()
    assert reader._canvases == [right, left]
    assert store.state.current_index == 0
    assert store.state.reading_direction == "ltr"
    assert store.asset_reads == reads
    assert store.effects == []

    qtbot.keyClick(reader, Qt.Key.Key_Left)
    assert store.state.current_index == 2


def test_focus_layout_uses_the_existing_aspect_ratio_canvas(qtbot, ready_state) -> None:
    store = _ReaderModel(ready_state)
    reader = _show(qtbot, store)
    canvas = reader._canvases[0]

    qtbot.waitUntil(lambda: abs(canvas.height() / canvas.width() - 1.5) < 0.02)
    normal_height = canvas.height()
    with qtbot.waitSignal(reader.focus_mode_changed) as signal:
        reader.focus_btn.click()
    assert signal.args == [True]
    qtbot.waitUntil(lambda: canvas.height() > normal_height)
    assert abs(canvas.height() / canvas.width() - 1.5) < 0.02

    qtbot.keyClick(reader, Qt.Key.Key_Escape)
    assert not reader.focus_mode
    assert reader._canvases[0] is canvas
    assert store.effects == []


def test_theme_transition_resumes_after_reduced_motion_is_disabled(qtbot, ready_state) -> None:
    reader = _show(qtbot, _ReaderModel(ready_state))
    dream = QColor(palette_for(ThemeMode.DREAM).zen_bg)
    night = QColor(palette_for(ThemeMode.NIGHT).zen_bg)
    reader.set_reduce_motion(True)
    reader.render_theme(ThemeMode.DREAM)
    assert reader.canvas_panel.backgroundColor == dream

    reader.set_reduce_motion(False)
    reader.render_theme(ThemeMode.NIGHT)
    qtbot.waitUntil(lambda: reader.canvas_panel.backgroundColor == night)
    reader.set_reduce_motion(True)
    reader.render_theme(ThemeMode.DREAM)
    assert reader.canvas_panel.backgroundColor == dream

    reader.set_reduce_motion(False)
    reader.render_theme(ThemeMode.NIGHT)
    qtbot.waitUntil(lambda: reader.canvas_panel.backgroundColor == night, timeout=1000)


def test_landscape_scan_uses_extra_viewport_width_without_distortion(qtbot, ready_state) -> None:
    reader = _show(qtbot, _ReaderModel(ready_state, page_size=(600, 300)))
    canvas = reader._canvases[0]
    qtbot.waitUntil(lambda: canvas.width() > 590, timeout=1000)
    assert abs(canvas.width() / canvas.height() - 2) < 0.02


def test_retry_targets_the_failed_page_in_the_visible_spread(qtbot, ready_state) -> None:
    first, second, third, *rest = ready_state.pages
    failed = replace(second, status=PageStatus.ERROR, has_translated=False, error_message="Failed")
    pending = replace(third, status=PageStatus.TRANSLATING, has_translated=False)
    store = _ReaderModel(replace(ready_state, pages=(first, failed, pending, *rest)))
    reader = _show(qtbot, store)
    store.dispatch(SwitchModeIntent(ReaderMode.DOUBLE))

    assert reader.retry_btn.isVisible()
    assert reader.prefetch_status.isVisible()
    reader.retry_btn.click()
    retry_indices = [
        effect.page_index for effect in store.effects if isinstance(effect, TranslatePageEffect)
    ]
    assert retry_indices == [1]
    assert not reader.retry_btn.isVisible()
    assert reader.corner_loading_pill.isVisible()


def test_reader_full_scales_to_window_and_supports_zoom_in_out_reset(qtbot, ready_state) -> None:
    store = _ReaderModel(ready_state, page_size=(800, 1200))
    reader = _show(qtbot, store)
    reader.resize(1440, 1080)
    canvas = reader._canvases[0]

    # Default 100% scales to full window viewport (no legacy 620px cap!)
    qtbot.waitUntil(lambda: canvas.height() > 820, timeout=1500)
    full_fit_h = canvas.height()
    assert reader.zoom_factor == 1.0
    assert reader.zoom_reset_btn.text() == "100%"
    assert (
        reader.scroll_area.horizontalScrollBarPolicy()
        == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    )

    # Zoom in via button increases canvas size proportionally and enables horizontal scrolling
    reader.zoom_in_btn.click()
    assert reader.zoom_factor == 1.15
    assert reader.zoom_reset_btn.text() == "115%"
    qtbot.waitUntil(lambda: canvas.height() > full_fit_h + 80, timeout=1500)
    assert (
        reader.scroll_area.horizontalScrollBarPolicy()
        == Qt.ScrollBarPolicy.ScrollBarAsNeeded
    )

    # Ctrl+0 resets cleanly back to full-window fit (100%)
    reader.focus_reader()
    qtbot.keyClick(reader, Qt.Key.Key_0, modifier=Qt.KeyboardModifier.ControlModifier)
    assert reader.zoom_factor == 1.0
    assert reader.zoom_reset_btn.text() == "100%"
    qtbot.waitUntil(lambda: abs(canvas.height() - full_fit_h) <= 4, timeout=1500)

    # Zoom out via button shrinks canvas proportionally
    reader.zoom_out_btn.click()
    assert reader.zoom_factor == 0.80
    assert reader.zoom_reset_btn.text() == "80%"
    qtbot.waitUntil(lambda: canvas.height() < full_fit_h - 100, timeout=1500)

    # Ctrl++ zooms back in via keyboard shortcut
    reader.focus_reader()
    qtbot.keyClick(reader, Qt.Key.Key_Plus, modifier=Qt.KeyboardModifier.ControlModifier)
    assert reader.zoom_factor == 1.0

    # Long strip mode also scales to full viewport width without legacy 570px cap
    store.dispatch(SwitchModeIntent(ReaderMode.LONG_STRIP))
    qtbot.waitUntil(lambda: reader._canvases[0].width() > 900, timeout=1500)


def test_reader_font_dropdown_switches_active_font_and_refreshes_canvas(
    qtbot, ready_state
) -> None:
    store = _ReaderModel(ready_state)
    reader = _show(qtbot, store)
    selected: list[str] = []
    options = (
        ("patrick_hand", "Patrick Hand"),
        ("mali_bold", "Mali Bold"),
        ("playpen_bold", "Playpen Sans Bold"),
    )
    reader.set_font_selector(
        options,
        "patrick_hand",
        lambda fid: (selected.append(fid), reader.refresh_rendered_pages()),
    )
    assert reader.font_combo.isVisible()
    assert reader.font_combo.count() == 3
    assert reader.font_combo.currentData() == "patrick_hand"

    idx = reader.font_combo.findData("mali_bold")
    assert idx >= 0
    reader.font_combo.setCurrentIndex(idx)
    assert selected == ["mali_bold"]
    assert reader.font_combo.currentData() == "mali_bold"
