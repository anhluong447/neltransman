"""Main FluentWindow shell coordinating Explore, Detail, Library, History, and Reader."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout, QWidget
from qfluentwidgets import (
    FluentIcon,
    FluentWindow,
    InfoBar,
    InfoBarPosition,
    NavigationItemPosition,
    Theme,
    setTheme,
    setThemeColor,
)

from nelmantrans.domain.catalog_models import CatalogQuery, ReadingProgress
from nelmantrans.domain.models import GlossaryEntry
from nelmantrans.presentation.app.effects import AppEffect, ShowInfoBannerEffect
from nelmantrans.presentation.app.intents import (
    BackFromReaderIntent,
    NavigateScreenIntent,
    RefreshLibraryIntent,
    SaveReadingProgressIntent,
    SearchMangaIntent,
)
from nelmantrans.presentation.app.state import AppScreen, AppState
from nelmantrans.presentation.app.store import AppStore
from nelmantrans.presentation.reader.store import ReaderStore
from nelmantrans.presentation.theme import PALETTE, build_global_qss
from nelmantrans.presentation.views.detail_interface import MangaDetailInterface
from nelmantrans.presentation.views.explore_interface import ExploreInterface
from nelmantrans.presentation.views.library_interface import HistoryInterface, LibraryInterface
from nelmantrans.presentation.views.reader_window import ReaderWindow
from nelmantrans.presentation.views.settings_interface import SettingsInterface
from nelmantrans.presentation.views.widgets.cover_loader import AsyncCoverLoader


class MainWindow(FluentWindow):
    """Top-level WinUI 3 Fluent desktop window for NelManTrans MangaDex Client."""

    def __init__(
        self,
        *,
        app_store: AppStore,
        reader_store: ReaderStore,
        cover_fetcher: Callable[[str], bytes],
        auto_load_initial: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        setTheme(Theme.DARK)
        setThemeColor(PALETTE.accent)
        self.setWindowTitle("NelManTrans — MangaDex AI Reader")
        self.resize(1360, 880)
        self.setStyleSheet(build_global_qss())

        self._app_store = app_store
        self._reader_store = reader_store
        self._cover_loader = AsyncCoverLoader(cover_fetcher, self)

        self.explore_interface = ExploreInterface(app_store, self._cover_loader, self)
        self.library_interface = LibraryInterface(app_store, self._cover_loader, self)
        self.history_interface = HistoryInterface(app_store, self)
        self.detail_interface = MangaDetailInterface(
            app_store,
            self._cover_loader,
            on_add_glossary=lambda sid, entry: app_store._glossary_uc.upsert_entries(
                sid, (entry,)
            ),
            get_glossary=lambda sid: app_store._glossary_uc.get_glossary(sid),
            parent=self,
        )
        self.settings_interface = SettingsInterface(app_store, self)

        # Embedded reader wrapper (upgraded to ZenReaderInterface in M9)
        self.reader_host = QWidget(self)
        self.reader_host.setObjectName("readerHostInterface")
        reader_vbox = QVBoxLayout(self.reader_host)
        reader_vbox.setContentsMargins(0, 0, 0, 0)
        reader_vbox.setSpacing(0)

        back_strip = QHBoxLayout()
        back_strip.setContentsMargins(10, 6, 10, 4)
        self.reader_back_btn = QPushButton("◀ Quay lại chi tiết truyện", self.reader_host)
        self.reader_back_btn.setStyleSheet(
            f"background: {PALETTE.elevated_bg}; padding: 5px 12px; border-radius: 5px;"
        )
        self.reader_back_btn.clicked.connect(
            lambda: self._app_store.dispatch(BackFromReaderIntent())
        )
        back_strip.addWidget(self.reader_back_btn)
        back_strip.addStretch(1)
        reader_vbox.addLayout(back_strip)

        self.reader_view = ReaderWindow(reader_store, self.reader_host)
        self.reader_view.setWindowFlags(Qt.WindowType.Widget)
        reader_vbox.addWidget(self.reader_view, 1)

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
        series = self._app_store.state.active_series
        cover_url = series.cover_url if series and series.series_id == r_state.series_id else ""
        self._app_store.dispatch(
            SaveReadingProgressIntent(
                ReadingProgress(
                    series_id=r_state.series_id,
                    series_title=r_state.series_title,
                    chapter_id=r_state.chapter_id,
                    chapter_label=r_state.chapter_label,
                    page_index=r_state.current_index,
                    total_pages=r_state.total_pages,
                    cover_url=cover_url,
                )
            )
        )

    def _on_app_effect(self, effect: AppEffect) -> None:
        if isinstance(effect, ShowInfoBannerEffect):
            fn = {
                "success": InfoBar.success,
                "warning": InfoBar.warning,
                "error": InfoBar.error,
            }.get(effect.level, InfoBar.info)
            fn(
                title=effect.title,
                content=effect.message,
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self,
            )

    def render_state(self, state: AppState) -> None:
        target = self._screen_widgets.get(state.screen, self.explore_interface)
        if self.stackedWidget.currentWidget() is not target:
            self.stackedWidget.setCurrentWidget(target)

        # Hide navigation rail inside Reader for distraction-free viewing
        self.navigationInterface.setVisible(state.screen != AppScreen.READER)

        self.explore_interface.render_state(state)
        self.detail_interface.render_state(state)
        self.library_interface.render_state(state)
        self.history_interface.render_state(state)
        self.settings_interface.render_state(state)

    def upsert_glossary_entry(self, series_id: str, entry: GlossaryEntry) -> None:
        self._app_store._glossary_uc.upsert_entries(series_id, (entry,))

    def closeEvent(self, event) -> None:  # noqa: N802
        self._unsub_app()
        self._unsub_app_fx()
        self._unsub_reader_progress()
        self.reader_view.close()
        self._cover_loader.shutdown()
        super().closeEvent(event)
