"""Saved Library (Bookmarks) and Reading History Fluent interfaces."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FlowLayout,
    LargeTitleLabel,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    ScrollArea,
    StrongBodyLabel,
)

from nelmantrans.domain.catalog_models import ReadingProgress
from nelmantrans.presentation.app.intents import NavigateScreenIntent, OpenMangaDetailIntent
from nelmantrans.presentation.app.state import AppScreen, AppState
from nelmantrans.presentation.app.store import AppStore
from nelmantrans.presentation.theme import ThemePalette, set_secondary_text, style_with_palette
from nelmantrans.presentation.views.widgets.cover_loader import AsyncCoverLoader
from nelmantrans.presentation.views.widgets.manga_card import MangaCoverCard


def _library_surfaces(palette: ThemePalette) -> str:
    return (
        f"#libraryInterface, #historyInterface, #libraryViewport, #historyViewport, "
        f"#libraryCanvas, #historyCanvas {{ background: {palette.canvas_bg}; border: 0; }}"
        f"#libraryEmpty, #historyEmpty, #historyCard {{ background: {palette.card_bg}; "
        f"border: 1px solid {palette.border_subtle}; border-radius: 14px; }}"
        f"#historyCover {{ background: {palette.elevated_bg}; border-radius: 6px; }}"
    )


def _empty_panel(parent: QWidget, name: str, message: str) -> tuple[QFrame, BodyLabel]:
    panel = QFrame(parent)
    panel.setObjectName(name)
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(20, 24, 20, 24)
    label = BodyLabel(message, panel)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setWordWrap(True)
    set_secondary_text(label)
    layout.addWidget(label)
    return panel, label


class _HistoryCover(QLabel):
    def __init__(self, url: str, cover_loader: AsyncCoverLoader, parent: QWidget) -> None:
        super().__init__(parent)
        self._url = url
        self.setObjectName("historyCover")
        self.setFixedSize(44, 59)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cover_loader.cover_loaded.connect(self._set_cover)
        cached = cover_loader.get_or_fetch(url)
        if cached is not None:
            self._set_cover(url, cached)

    def _set_cover(self, url: str, pixmap: QPixmap) -> None:
        if url != self._url:
            return
        scaled = pixmap.scaled(
            self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        x = (scaled.width() - self.width()) // 2
        y = (scaled.height() - self.height()) // 2
        self.setPixmap(scaled.copy(x, y, self.width(), self.height()))


class LibraryInterface(ScrollArea):
    """Displays bookmarked manga series saved locally in SQLite."""

    def __init__(
        self,
        app_store: AppStore,
        cover_loader: AsyncCoverLoader,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("libraryInterface")
        self.viewport().setObjectName("libraryViewport")
        self._store = app_store
        self._cover_loader = cover_loader
        self._cards: list[MangaCoverCard] = []
        self._last_bookmarks = ()

        self._container = QWidget(self)
        self._container.setObjectName("libraryCanvas")
        self._root = QVBoxLayout(self._container)
        self._root.setContentsMargins(28, 24, 28, 24)
        self._root.setSpacing(14)

        heading = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(3)
        titles.addWidget(LargeTitleLabel("Tủ truyện", self._container))
        self.count_label = BodyLabel("0 truyện đã lưu", self._container)
        set_secondary_text(self.count_label)
        titles.addWidget(self.count_label)
        heading.addLayout(titles, 1)
        self.explore_btn = PrimaryPushButton("Khám phá thêm", self._container)
        self.explore_btn.clicked.connect(
            lambda: self._store.dispatch(NavigateScreenIntent(AppScreen.EXPLORE))
        )
        heading.addWidget(self.explore_btn)
        self._root.addLayout(heading)
        self._empty_panel, self.empty_label = _empty_panel(
            self._container, "libraryEmpty", "Lưu một truyện ở trang chi tiết để thêm vào tủ."
        )
        self._root.addWidget(self._empty_panel)

        self._grid_host = QWidget(self._container)
        self._flow = FlowLayout(self._grid_host, needAni=False)
        self._flow.setHorizontalSpacing(14)
        self._flow.setVerticalSpacing(14)
        self._root.addWidget(self._grid_host, 1)

        self.setWidget(self._container)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        style_with_palette(self, _library_surfaces)

    def render_state(self, state: AppState) -> None:
        self._empty_panel.setVisible(not state.bookmarks)
        self.count_label.setText(f"{len(state.bookmarks)} truyện đã lưu")
        if state.bookmarks == self._last_bookmarks:
            return
        self._last_bookmarks = state.bookmarks

        for card in self._cards:
            self._flow.removeWidget(card)
            card.setParent(None)
            card.deleteLater()
        self._cards.clear()

        for series in state.bookmarks:
            card = MangaCoverCard(series, self._cover_loader, self._grid_host)
            card.series_selected.connect(
                lambda sid: self._store.dispatch(OpenMangaDetailIntent(sid))
            )
            self._flow.addWidget(card)
            self._cards.append(card)


class HistoryInterface(ScrollArea):
    """Displays recent reading history with quick resume links."""

    def __init__(
        self,
        app_store: AppStore,
        parent=None,
        *,
        on_resume: Callable[[ReadingProgress], None] | None = None,
        cover_loader: AsyncCoverLoader | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("historyInterface")
        self.viewport().setObjectName("historyViewport")
        self._store = app_store
        self._on_resume = on_resume
        self._cover_loader = cover_loader
        self._last_history: tuple[ReadingProgress, ...] = ()

        self._container = QWidget(self)
        self._container.setObjectName("historyCanvas")
        self._root = QVBoxLayout(self._container)
        self._root.setContentsMargins(28, 24, 28, 24)
        self._root.setSpacing(12)

        self._root.addWidget(LargeTitleLabel("Lịch sử", self._container))
        intro = BodyLabel("Tiếp tục từ trang đã lưu gần nhất.", self._container)
        set_secondary_text(intro)
        self._root.addWidget(intro)
        self._empty_panel, self.empty_label = _empty_panel(
            self._container, "historyEmpty", "Chưa có lịch sử đọc."
        )
        self._root.addWidget(self._empty_panel)

        self._list_host = QWidget(self._container)
        self._list_layout = QVBoxLayout(self._list_host)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(8)
        self._root.addWidget(self._list_host)
        self._root.addStretch(1)

        self.setWidget(self._container)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        style_with_palette(self, _library_surfaces)

    def render_state(self, state: AppState) -> None:
        self._empty_panel.setVisible(not state.history)
        if state.history == self._last_history:
            return
        self._last_history = state.history

        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        for item_prog in state.history:
            card = QFrame(self._list_host)
            card.setObjectName("historyCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(16, 12, 16, 12)
            row.setSpacing(12)
            if self._cover_loader is not None and item_prog.cover_url:
                row.addWidget(_HistoryCover(item_prog.cover_url, self._cover_loader, card))

            col = QVBoxLayout()
            col.setSpacing(4)
            title = StrongBodyLabel(item_prog.series_title, card)
            title.setTextFormat(Qt.TextFormat.PlainText)
            title.setWordWrap(True)
            col.addWidget(title)
            page = item_prog.page_index + 1
            position = f"{page}/{item_prog.total_pages}" if item_prog.total_pages > 0 else str(page)
            chapter = CaptionLabel(f"{item_prog.chapter_label} · Trang {position}", card)
            chapter.setTextFormat(Qt.TextFormat.PlainText)
            chapter.setWordWrap(True)
            set_secondary_text(chapter)
            col.addWidget(chapter)
            if item_prog.total_pages > 0:
                meter = ProgressBar(card)
                meter.setRange(0, item_prog.total_pages)
                meter.setValue(min(page, item_prog.total_pages))
                meter.setMaximumWidth(180)
                meter.setAccessibleName(f"Tiến độ đọc {item_prog.series_title}")
                col.addWidget(meter)

            btn = PushButton("Mở truyện", card)
            btn.clicked.connect(
                lambda _c=False, sid=item_prog.series_id: self._store.dispatch(
                    OpenMangaDetailIntent(sid)
                )
            )
            row.addLayout(col, 1)
            row.addWidget(btn)
            if self._on_resume is not None:
                resume = PrimaryPushButton("Đọc tiếp", card)
                resume.clicked.connect(lambda _=False, p=item_prog: self._on_resume(p))
                row.addWidget(resume)
            self._list_layout.addWidget(card)
