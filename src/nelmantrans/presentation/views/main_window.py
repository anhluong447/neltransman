"""Main FluentWindow shell coordinating Explore, Detail, Library, History, and Reader."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    FluentIcon,
    FluentWindow,
    InfoBar,
    InfoBarPosition,
    NavigationItemPosition,
    PushButton,
)

from nelmantrans.domain.catalog_models import CatalogQuery, ReadingProgress
from nelmantrans.domain.models import GlossaryEntry
from nelmantrans.presentation.app.effects import AppEffect, ShowInfoBannerEffect
from nelmantrans.presentation.app.intents import (
    AppIntent,
    BackFromReaderIntent,
    NavigateScreenIntent,
    NextChapterIntent,
    OpenRemoteChapterIntent,
    PrevChapterIntent,
    RefreshLibraryIntent,
    ResumeReadingIntent,
    RetryChapterLoadingIntent,
    SaveReadingProgressIntent,
    SearchMangaIntent,
    SetThemeModeIntent,
)
from nelmantrans.presentation.app.reducer import chapter_neighbors
from nelmantrans.presentation.app.state import AppScreen, AppState, ThemeMode
from nelmantrans.presentation.app.store import AppStore
from nelmantrans.presentation.reader.store import ReaderStore
from nelmantrans.presentation.theme import (
    DREAM_PALETTE,
    NIGHT_PALETTE,
    apply_fluent_theme,
    build_global_qss,
    style_with_palette,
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
        self._diagnostics: DiagnosticsDialog | None = None
        self._apply_theme(app_store.state.settings.theme_mode)
        self._reader_store = reader_store
        self._cover_loader = AsyncCoverLoader(cover_fetcher, self)
        self._last_progress_key: tuple[str, str, int] | None = None
        self._pending_progress: ReadingProgress | None = None
        self._progress_timer = QTimer(self)
        self._progress_timer.setSingleShot(True)
        self._progress_timer.setInterval(max(10, progress_debounce_ms))
        self._progress_timer.timeout.connect(self._flush_pending_progress)

        self.explore_interface = ExploreInterface(
            app_store, self._cover_loader, self, on_resume=self._resume_reading,
        )
        self.library_interface = LibraryInterface(app_store, self._cover_loader, self)
        self.history_interface = HistoryInterface(
            app_store, self, on_resume=self._resume_reading, cover_loader=self._cover_loader,
        )
        self.detail_interface = MangaDetailInterface(
            app_store,
            self._cover_loader,
            on_add_glossary=app_store.upsert_glossary,
            get_glossary=app_store.get_glossary,
            parent=self,
            on_resume=self._resume_reading,
        )
        self.loading_interface = LoadingInterface(
            app_store, self,
            on_retry=lambda: self._app_store.dispatch(RetryChapterLoadingIntent()),
        )
        self.settings_interface = SettingsInterface(app_store, self)

        self.reader_view = ZenReaderInterface(
            reader_store,
            on_back=lambda: self._leave_reader(BackFromReaderIntent()),
            on_next_chapter=lambda: self._leave_reader(NextChapterIntent()),
            on_prev_chapter=lambda: self._leave_reader(PrevChapterIntent()),
            on_toggle_theme=self._toggle_theme,
            on_open_diagnostics=self._show_diagnostics,
            on_retry_chapter=self._retry_reader_chapter,
            parent=self,
        )
        self.reader_host = self.reader_view
        self.reader_back_btn = self.reader_view.back_btn
        self.reader_view.focus_mode_changed.connect(self._render_chrome)
        self._build_top_bar()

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
        self.navigationInterface.setExpandWidth(202)
        self.navigationInterface.setMinimumExpandWidth(1100)
        self.navigationInterface.expand(useAni=False)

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

    def _build_top_bar(self) -> None:
        content = QWidget(self)
        column = QVBoxLayout(content)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self.top_bar = QFrame(content)
        self.top_bar.setObjectName("appTopBar")
        style_with_palette(
            self.top_bar, lambda palette: (
                f"QFrame#appTopBar {{ background: {palette.card_bg}; "
                f"border-bottom: 1px solid {palette.border_subtle}; }}"
            ),
        )
        row = QHBoxLayout(self.top_bar)
        row.setContentsMargins(24, 8, 21, 8)
        row.setSpacing(10)
        self.top_bar_title = BodyLabel("Khám phá", self.top_bar)
        row.addWidget(self.top_bar_title)
        row.addStretch(1)
        self.global_search = self.explore_interface.search_edit
        self.global_search.setAccessibleName("Tìm truyện")
        self.global_search.setPlaceholderText("Tìm truyện…")
        self.global_search.setMaximumWidth(345)
        row.addWidget(self.global_search, 1)
        self.global_search_btn = self.explore_interface.search_btn
        row.addWidget(self.global_search_btn)
        self.top_diagnostics_btn = PushButton("Chẩn đoán", self.top_bar)
        self.top_diagnostics_btn.clicked.connect(self._show_diagnostics)
        self.top_diagnostics_btn.setEnabled(False)
        row.addWidget(self.top_diagnostics_btn)
        column.addWidget(self.top_bar)
        self.widgetLayout.removeWidget(self.stackedWidget)
        column.addWidget(self.stackedWidget, 1)
        self.widgetLayout.addWidget(content)
        self._global_search_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self._global_search_shortcut.activated.connect(self._focus_global_search)

    def _focus_global_search(self) -> None:
        self.global_search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.global_search.selectAll()

    def _resume_reading(self, progress: ReadingProgress) -> None:
        self._app_store.dispatch(ResumeReadingIntent(progress))

    def _retry_reader_chapter(self) -> None:
        state = self._app_store.state
        if state.active_chapter is not None:
            self._leave_reader(OpenRemoteChapterIntent(
                state.active_chapter, self._reader_store.state.current_index, state.active_series,
            ))

    def _leave_reader(self, intent: AppIntent) -> None:
        self._flush_pending_progress()
        self._app_store.dispatch(intent)

    def _render_chrome(self, focused: bool | None = None) -> None:
        screen = self._app_store.state.screen
        is_reader = screen == AppScreen.READER
        if focused is None:
            focused = self.reader_view.focus_mode
        immersive = is_reader and focused
        normal_catalog = screen not in (AppScreen.READER, AppScreen.LOADING)
        self.navigationInterface.setVisible(normal_catalog)
        self.top_bar.setVisible(normal_catalog or (is_reader and not immersive))
        self.global_search.setVisible(normal_catalog)
        self.global_search_btn.setVisible(normal_catalog)
        self._global_search_shortcut.setEnabled(normal_catalog)
        self.titleBar.setVisible(not immersive)
        self.widgetLayout.setContentsMargins(0, 0 if immersive else 48, 0, 0)
        labels = {
            AppScreen.EXPLORE: "Khám phá", AppScreen.DETAIL: "Chi tiết truyện",
            AppScreen.LIBRARY: "Tủ truyện", AppScreen.HISTORY: "Lịch sử",
            AppScreen.READER: "Đang đọc", AppScreen.SETTINGS: "Cài đặt",
        }
        self.top_bar_title.setText(labels.get(screen, ""))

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
        if self._pending_progress is not None and (
            self._pending_progress.series_id, self._pending_progress.chapter_id
        ) != key[:2]:
            self._flush_pending_progress()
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
        palette = apply_fluent_theme(mode, self, self._app_store.state.settings.reduce_motion)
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
        if previous is None or previous.settings.reduce_motion != state.settings.reduce_motion:
            self.reader_view.set_reduce_motion(state.settings.reduce_motion)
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

        self._render_chrome()
        self.reader_view.set_chapter_navigation(
            *(chapter is not None for chapter in chapter_neighbors(state))
        )

        self.explore_interface.render_state(state)
        if (
            previous is None or state.screen == AppScreen.DETAIL
            or previous.selected_detail != state.selected_detail
        ):
            self.detail_interface.render_state(state)
        self.loading_interface.render_state(state)
        self.library_interface.render_state(state)
        self.history_interface.render_state(state)
        self.settings_interface.render_state(state)

        if state.screen == AppScreen.READER and not was_reader:
            QTimer.singleShot(0, self.reader_view.focus_reader)

    def upsert_glossary_entry(self, series_id: str, entry: GlossaryEntry) -> None:
        self._app_store.upsert_glossary(series_id, entry)

    def _show_diagnostics(self) -> None:
        if self._diagnostics is not None:
            self._diagnostics.show()
            self._diagnostics.raise_()
            self._diagnostics.activateWindow()

    def set_bridge_status(self, address: str | None) -> None:
        self.settings_interface.set_bridge_status(address)

    def attach_diagnostics(self, dialog: DiagnosticsDialog) -> None:
        dialog.setParent(self, dialog.windowFlags())
        self._diagnostics = dialog
        self.top_diagnostics_btn.setEnabled(True)
        self.navigationInterface.addItem(
            routeKey="diagnosticsAction", icon=FluentIcon.INFO, text="Chẩn đoán",
            onClick=self._show_diagnostics, selectable=False,
            position=NavigationItemPosition.BOTTOM,
        )
        self.settings_interface.add_diagnostics_action(self._show_diagnostics)
        shortcut = QShortcut(QKeySequence("Ctrl+Shift+L"), self)
        shortcut.setObjectName("openDiagnostics")
        shortcut.activated.connect(self._show_diagnostics)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._flush_pending_progress()
        self._unsub_app()
        self._unsub_app_fx()
        self._unsub_reader_progress()
        self.reader_view.close()
        self._cover_loader.shutdown()
        super().closeEvent(event)
