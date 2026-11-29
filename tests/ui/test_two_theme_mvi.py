"""Regression coverage for the shared desktop appearance preference."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from threading import Event

from PIL import Image
from PySide6.QtCore import Qt

from nelmantrans.application.catalog_use_cases import MangaDetailResult
from nelmantrans.application.dtos import TranslatedPageArtifact
from nelmantrans.composition.container import AppConfig, AppContainer
from nelmantrans.domain.catalog_models import MangaSeries
from nelmantrans.domain.models import PageTranslationResult
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.presentation import theme
from nelmantrans.presentation.app import AppScreen, DetailLoadedIntent, NavigateScreenIntent
from nelmantrans.presentation.reader.intents import (
    LoadChapterIntent,
    NavigateToPageIntent,
    SwitchModeIntent,
)
from nelmantrans.presentation.reader.state import ReaderMode
from nelmantrans.presentation.views.main_window import MainWindow
from nelmantrans.presentation.views.reader_window import QtUiInvoker


def _config(tmp_path):
    return AppConfig(
        db_path=tmp_path / "settings.db",
        work_dir=tmp_path / "work",
        cover_cache_dir=tmp_path / "covers",
        detector_model_path=tmp_path / "unused.onnx",
    )


def test_settings_and_reader_switch_palette_without_resetting_the_page(
    qtbot, tmp_path, monkeypatch,
):
    monkeypatch.setattr(theme, "_animations_enabled", lambda: True)
    invoker = QtUiInvoker()
    container = AppContainer(_config(tmp_path), ui_invoker=invoker.invoke)
    app = container.app_store
    reader = container.reader_store
    win = MainWindow(
        app_store=app, reader_store=reader, cover_fetcher=lambda _: b"", auto_load_initial=False,
    )
    qtbot.addWidget(win)
    win.show()
    try:
        empty = win.explore_interface.empty_label
        empty.ensurePolished()
        assert empty.palette().color(empty.foregroundRole()).name() == "#655e76"
        app.dispatch(NavigateScreenIntent(AppScreen.SETTINGS))
        assert getattr(win.settings_interface, "dream_theme_btn", None) is not None
        settings = win.settings_interface
        assert settings.dream_theme_btn.isChecked()
        qtbot.mouseClick(settings.night_theme_btn, Qt.MouseButton.LeftButton)
        assert app.state.settings.theme_mode == "night"
        assert settings.night_theme_btn.isChecked()
        assert win.backgroundColorAni.duration() == 170
        assert empty.palette().color(empty.foregroundRole()).name() == "#c2b8d4"

        img = BytesIO()
        Image.new("RGB", (40, 60), (255, 255, 255)).save(img, format="PNG")
        original = img.getvalue()
        page_hash = sha256(original).hexdigest()
        artifact = TranslatedPageArtifact(
            page_hash, original, DetectionOutput(boxes=()), PageTranslationResult(page_hash),
        )
        reader.dispatch(
            LoadChapterIntent(
                "s", "Tiệm sách của phù thủy", "c", "Chương 1", (original,) * 4,
                pre_translated=tuple((i, artifact) for i in range(4)),
            )
        )
        app.dispatch(NavigateScreenIntent(AppScreen.READER))
        qtbot.waitUntil(win.reader_view.hasFocus, timeout=1500)
        reader.dispatch(SwitchModeIntent(ReaderMode.LONG_STRIP))
        reader.dispatch(NavigateToPageIntent(2))
        qtbot.waitUntil(lambda: win.reader_view.scroll_area.verticalScrollBar().value() > 0)

        zen = win.reader_view
        win.resize(650, 600)
        zen.focus_reader()
        qtbot.wait(30)
        assert zen.title_label.width() >= 90
        unfocused = zen.theme_btn.grab().toImage()
        dark_style = zen.styleSheet()
        canvas = zen._canvases[2]
        scroll = zen.scroll_area.verticalScrollBar().value()
        assert zen.theme_btn.isChecked()
        zen._hide_hud(force=True)
        qtbot.keyClick(zen, Qt.Key.Key_Tab)
        assert zen.theme_btn.hasFocus() and zen.theme_btn.isVisible()
        assert zen.theme_btn.grab().toImage() != unfocused
        assert zen.theme_btn.geometry().right() < zen.top_hud.width()
        monkeypatch.setattr(theme, "_animations_enabled", lambda: False)
        qtbot.keyClick(zen.theme_btn, Qt.Key.Key_Return)
        assert app.state.settings.theme_mode == "dream"
        assert win.backgroundColorAni.duration() == 0
        assert zen.theme_btn.hasFocus()
        assert zen.styleSheet() != dark_style
        assert zen._canvases[2] is canvas
        assert zen.scroll_area.verticalScrollBar().value() == scroll
        assert reader.state.current_index == 2 and reader.state.mode is ReaderMode.LONG_STRIP
        assert reader.get_page_bytes(page_hash) == original

        light_style = zen.styleSheet()
        for _ in range(4):
            zen.theme_btn.click()
            assert zen.styleSheet() == dark_style
            zen.theme_btn.click()
            assert zen.styleSheet() == light_style

        zen.focus_reader()
        qtbot.keyPress(zen, Qt.Key.Key_Space)
        assert reader.state.peek_original
        qtbot.keyRelease(zen, Qt.Key.Key_Space)
        assert not reader.state.peek_original

        app.dispatch(NavigateScreenIntent(AppScreen.SETTINGS))
        assert settings.dream_theme_btn.isChecked()
        qtbot.mouseClick(settings.night_theme_btn, Qt.MouseButton.LeftButton)
        settings.lang_combo.setCurrentIndex(settings.lang_combo.findData("ko"))
        qtbot.mouseClick(settings.save_btn, Qt.MouseButton.LeftButton)
        assert app.state.settings.theme_mode == "night"
        assert app.state.settings.default_source_language == "ko"
    finally:
        win.close()
        container.close()


def test_theme_toggle_does_not_reload_the_hidden_detail(qtbot, tmp_path, monkeypatch):
    container = AppContainer(_config(tmp_path))
    app = container.app_store
    queries = []

    def read_glossary(series_id):
        queries.append(series_id)
        return ()

    monkeypatch.setattr(app, "get_glossary", read_glossary)
    win = MainWindow(
        app_store=app,
        reader_store=container.reader_store,
        cover_fetcher=lambda _: b"",
        auto_load_initial=False,
    )
    qtbot.addWidget(win)
    try:
        detail = MangaDetailResult(MangaSeries("s", "Truyện"), (), False, None)
        app.dispatch(DetailLoadedIntent(detail))
        app.dispatch(NavigateScreenIntent(AppScreen.READER))
        assert queries
        queries.clear()
        win.reader_view.theme_btn.click()
        assert app.state.settings.theme_mode == "night"
        assert queries == []
    finally:
        win.close()
        container.close()


def test_theme_writes_are_ordered_and_flushed_before_reopen(tmp_path, monkeypatch):
    from nelmantrans.presentation.app import SetThemeModeIntent, ThemeMode

    cfg = _config(tmp_path)
    container = AppContainer(cfg)
    entered, release = Event(), Event()
    saves = []
    write = container.repository.save_app_settings

    def slow_first_write(values):
        if not entered.is_set():
            entered.set()
            assert release.wait(3)
        write(values)
        saves.append(values["theme_mode"])

    monkeypatch.setattr(container.repository, "save_app_settings", slow_first_write)
    try:
        assert container.app_store.state.settings.theme_mode is ThemeMode.DREAM
        container.app_store.dispatch(SetThemeModeIntent(ThemeMode.NIGHT))
        assert entered.wait(3)
        container.app_store.dispatch(SetThemeModeIntent(ThemeMode.DREAM))
    finally:
        release.set()
        container.close()
    assert saves == ["night", "dream"]

    reopened = AppContainer(cfg)
    try:
        assert reopened.app_store.state.settings.theme_mode is ThemeMode.DREAM
        reopened.app_store.dispatch(SetThemeModeIntent(ThemeMode.NIGHT))
    finally:
        reopened.close()
    reopened = AppContainer(cfg)
    try:
        assert reopened.app_store.state.settings.theme_mode is ThemeMode.NIGHT
        reopened.repository.save_app_settings({"theme_mode": "cat"})
    finally:
        reopened.close()
    legacy = AppContainer(cfg)
    try:
        assert legacy.app_store.state.settings.theme_mode is ThemeMode.DREAM
    finally:
        legacy.close()
