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
from nelmantrans.presentation.reader.intents import ReaderIntent, SwitchModeIntent
from nelmantrans.presentation.reader.reducer import reduce_reader
from nelmantrans.presentation.reader.state import PageStatus, PageViewModel, ReaderMode, ReaderState
from nelmantrans.presentation.theme import palette_for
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
