"""Main FluentWindow shell coordinating Explore, Detail, Library, History, and Reader."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import QWidget
from qfluentwidgets import (
    FluentIcon,
    FluentWindow,
    InfoBar,
    InfoBarPosition,
    NavigationItemPosition,
)

from nelmantrans.domain.catalog_models import CatalogQuery, ReadingProgress
from nelmantrans.domain.models import GlossaryEntry
from nelmantrans.presentation.app.effects import AppEffect, ShowInfoBannerEffect
from nelmantrans.presentation.app.intents import (
    BackFromReaderIntent,
    NavigateScreenIntent,
    NextChapterIntent,
    PrevChapterIntent,
    RefreshLibraryIntent,
    SaveReadingProgressIntent,
    SearchMangaIntent,
    SetThemeModeIntent,
)
from nelmantrans.presentation.app.state import AppScreen, AppState, ThemeMode
from nelmantrans.presentation.app.store import AppStore
from nelmantrans.presentation.reader.store import ReaderStore
from nelmantrans.presentation.theme import (
    DREAM_PALETTE,
    NIGHT_PALETTE,
    apply_fluent_theme,
    build_global_qss,
)
from nelmantrans.presentation.views.detail_interface import MangaDetailInterface
from nelmantrans.presentation.views.diagnostics_dialog import DiagnosticsDialog
from nelmantrans.presentation.views.explore_interface import ExploreInterface
from nelmantrans.presentation.views.library_interface import HistoryInterface, LibraryInterface
from nelmantrans.presentation.views.loading_interface import LoadingInterface
from nelmantrans.presentation.views.settings_interface import SettingsInterface
from nelmantrans.presentation.views.widgets.cover_loader import AsyncCoverLoader
from nelmantrans.presentation.views.zen_reader_interface import ZenReaderInterface


class MainWindow(FluentWindow):
    """Top-level WinUI 3 Fluent desktop window for NelManTrans MangaDex Client."""

    def __init__(
        self,
        *,
        app_store: AppStore,
        reader_store: ReaderStore,
        cover_fetcher: Callable[[str], bytes],
        auto_load_initial: bool = True,
        progress_debounce_ms: int = 500,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setMicaEffectEnabled(False)
        self.setCustomBackgroundColor(
            QColor(DREAM_PALETTE.canvas_bg), QColor(NIGHT_PALETTE.canvas_bg),
        )
        self.setWindowTitle("NelManTrans — MangaDex AI Reader")
        self.resize(1360, 880)

        self._app_store = app_store
        self._theme_mode: ThemeMode | None = None
        self._rendered_state: AppState | None = None
        self._apply_theme(app_store.state.settings.theme_mode)
        self._reader_store = reader_store
        self._cover_loader = AsyncCoverLoader(cover_fetcher, self)
        self._last_progress_key: tuple[str, str, int] | None = None
        self._pending_progress: ReadingProgress | None = None
        self._progress_timer = QTimer(self)
        self._progress_timer.setSingleShot(True)
        self._progress_timer.setInterval(max(10, progress_debounce_ms))
        self._progress_timer.timeout.connect(self._flush_pending_progress)

        self.explore_interface = ExploreInterface(app_store, self._cover_loader, self)
        self.library_interface = LibraryInterface(app_store, self._cover_loader, self)
        self.history_interface = HistoryInterface(app_store, self)
        self.detail_interface = MangaDetailInterface(
            app_store,
            self._cover_loader,
            on_add_glossary=app_store.upsert_glossary,
            get_glossary=app_store.get_glossary,
            parent=self,
        )
        self.loading_interface = LoadingInterface(app_store, self)
        self.settings_interface = SettingsInterface(app_store, self)

        self.reader_view = ZenReaderInterface(
            reader_store,
            on_back=lambda: self._app_store.dispatch(BackFromReaderIntent()),
            on_next_chapter=lambda: self._app_store.dispatch(NextChapterIntent()),
            on_prev_chapter=lambda: self._app_store.dispatch(PrevChapterIntent()),
            on_toggle_theme=self._toggle_theme,
            parent=self,
        )
        self.reader_host = self.reader_view
        self.reader_back_btn = self.reader_view.back_btn

        self._screen_widgets: dict[AppScreen, QWidget] = {
            AppScreen.EXPLORE: self.explore_interface,
            AppScreen.LIBRARY: self.library_interface,
            AppScreen.HISTORY: self.history_interface,
            AppScreen.READER: self.reader_host,
            AppScreen.SETTINGS: self.settings_interface,
        }

        self.addSubInterface(self.explore_interface, FluentIcon.SEARCH, "Khám phá")
        self.addSubInterface(self.library_interface, FluentIcon.BOOK_SHELF, "Tủ truyện")
        self.addSubInterface(self.history_interface, FluentIcon.HISTORY, "Lịch sử")
        self.addSubInterface(self.reader_host, FluentIcon.VIEW, "Đang đọc")
        self.addSubInterface(
            self.settings_interface,
            FluentIcon.SETTING,
            "Cài đặt",
            position=NavigationItemPosition.BOTTOM,
        )

        self.stackedWidget.addWidget(self.detail_interface)
        self._screen_widgets[AppScreen.DETAIL] = self.detail_interface
        self.stackedWidget.addWidget(self.loading_interface)
        self._screen_widgets[AppScreen.LOADING] = self.loading_interface

        # Keep AppStore synchronized when user clicks left navigation items directly
        self.stackedWidget.currentChanged.connect(self._on_stack_changed)

        self._unsub_app = self._app_store.subscribe(self.render_state, emit_current=True)
        self._unsub_app_fx = self._app_store.register_effect_handler(self._on_app_effect)
        self._unsub_reader_progress = self._reader_store.subscribe(self._on_reader_state_changed)

        if auto_load_initial:
            self._app_store.dispatch(RefreshLibraryIntent())
            self._app_store.dispatch(SearchMangaIntent(CatalogQuery()))

    def _on_stack_changed(self, idx: int) -> None:
        widget = self.stackedWidget.widget(idx)
        for screen, w in self._screen_widgets.items():
            if w is widget and self._app_store.state.screen != screen:
                self._app_store.dispatch(NavigateScreenIntent(screen))
                break

    def _on_reader_state_changed(self, r_state) -> None:
        if not r_state.series_id or not r_state.chapter_id or not r_state.total_pages:
            return
        key = (r_state.series_id, r_state.chapter_id, r_state.current_index)
        if key == self._last_progress_key:
            return
        self._last_progress_key = key
        series = self._app_store.state.active_series
        cover_url = series.cover_url if series and series.series_id == r_state.series_id else ""
        self._pending_progress = ReadingProgress(
            series_id=r_state.series_id,
            series_title=r_state.series_title,
            chapter_id=r_state.chapter_id,
            chapter_label=r_state.chapter_label,
            page_index=r_state.current_index,
            total_pages=r_state.total_pages,
            cover_url=cover_url,
        )
        self._progress_timer.start()

    def _flush_pending_progress(self) -> None:
        if self._progress_timer.isActive():
            self._progress_timer.stop()
        pending = self._pending_progress
        if pending is not None:
            self._pending_progress = None
            self._app_store.dispatch(SaveReadingProgressIntent(pending))

    def _on_app_effect(self, effect: AppEffect) -> None:
        if isinstance(effect, ShowInfoBannerEffect):
            self.show_banner(effect.level, effect.title, effect.message)

    def show_banner(self, level: str, title: str, message: str) -> None:
        fn = {
            "success": InfoBar.success,
            "warning": InfoBar.warning,
            "error": InfoBar.error,
        }.get(level, InfoBar.info)
        fn(
            title=title,
            content=message,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4500,
            parent=self,
        )

    def _apply_theme(self, mode: ThemeMode) -> None:
        if self._theme_mode == mode:
            return
        self._theme_mode = mode
        palette = apply_fluent_theme(mode, self)
        self.setStyleSheet(build_global_qss(palette))

    def _toggle_theme(self) -> None:
        current = self._app_store.state.settings.theme_mode
        self._app_store.dispatch(
            SetThemeModeIntent(ThemeMode.DREAM if current == ThemeMode.NIGHT else ThemeMode.NIGHT)
        )

    def render_state(self, state: AppState) -> None:
        previous = self._rendered_state
        self._rendered_state = state
        mode = state.settings.theme_mode
        if previous is None or previous.settings.theme_mode != mode:
            self._apply_theme(mode)
            self.reader_view.render_theme(mode)
            if previous is not None and state == replace(
                previous, settings=replace(previous.settings, theme_mode=mode),
            ):
                self.settings_interface.render_state(state)
                return
        target = self._screen_widgets.get(state.screen, self.explore_interface)
        was_reader = self.stackedWidget.currentWidget() is self.reader_host
        if self.stackedWidget.currentWidget() is not target:
            self.stackedWidget.setCurrentWidget(target, popOut=False)

        # Hide navigation rail inside Loading & Reader for distraction-free focus
        self.navigationInterface.setVisible(
            state.screen not in (AppScreen.READER, AppScreen.LOADING)
        )

        self.explore_interface.render_state(state)
        self.detail_interface.render_state(state)
        self.loading_interface.render_state(state)
        self.library_interface.render_state(state)
        self.history_interface.render_state(state)
        self.settings_interface.render_state(state)

        if state.screen == AppScreen.READER and not was_reader:
            QTimer.singleShot(0, self.reader_view.focus_reader)

    def upsert_glossary_entry(self, series_id: str, entry: GlossaryEntry) -> None:
        self._app_store.upsert_glossary(series_id, entry)

    def attach_diagnostics(self, dialog: DiagnosticsDialog) -> None:
        dialog.setParent(self, dialog.windowFlags())

        def show_diagnostics() -> None:
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()

        self.settings_interface.add_diagnostics_action(show_diagnostics)
        shortcut = QShortcut(QKeySequence("Ctrl+Shift+L"), self)
        shortcut.setObjectName("openDiagnostics")
        shortcut.activated.connect(show_diagnostics)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._flush_pending_progress()
        self._unsub_app()
        self._unsub_app_fx()
        self._unsub_reader_progress()
        self.reader_view.close()
        self._cover_loader.shutdown()
        super().closeEvent(event)
