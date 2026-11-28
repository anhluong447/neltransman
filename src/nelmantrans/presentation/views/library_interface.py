"""Saved Library (Bookmarks) and Reading History Fluent interfaces."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FlowLayout,
    PrimaryPushButton,
    ScrollArea,
    StrongBodyLabel,
    TitleLabel,
)

from nelmantrans.presentation.app.intents import OpenMangaDetailIntent
from nelmantrans.presentation.app.state import AppState
from nelmantrans.presentation.app.store import AppStore
from nelmantrans.presentation.theme import PALETTE
from nelmantrans.presentation.views.widgets.cover_loader import AsyncCoverLoader
from nelmantrans.presentation.views.widgets.manga_card import MangaCoverCard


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
        self._store = app_store
        self._cover_loader = cover_loader
        self._cards: list[MangaCoverCard] = []
        self._last_ids: tuple[str, ...] = ()

        self._container = QWidget(self)
        self._root = QVBoxLayout(self._container)
        self._root.setContentsMargins(28, 24, 28, 24)
        self._root.setSpacing(14)

        self._root.addWidget(TitleLabel("Tủ truyện đã lưu", self._container))
        self.empty_label = BodyLabel(
            "Chưa có bộ truyện nào được lưu. Bấm 'Lưu tủ truyện' ở trang chi tiết nhé!",
            self._container,
        )
        self.empty_label.setStyleSheet(f"color: {PALETTE.text_secondary};")
        self._root.addWidget(self.empty_label)

        self._grid_host = QWidget(self._container)
        self._flow = FlowLayout(self._grid_host, needAni=False)
        self._flow.setHorizontalSpacing(14)
        self._flow.setVerticalSpacing(14)
        self._root.addWidget(self._grid_host, 1)

        self.setWidget(self._container)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.enableTransparentBackground()

    def render_state(self, state: AppState) -> None:
        self.empty_label.setVisible(not state.bookmarks)
        ids = tuple(s.series_id for s in state.bookmarks)
        if ids == self._last_ids:
            return
        self._last_ids = ids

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

    def __init__(self, app_store: AppStore, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("historyInterface")
        self._store = app_store
        self._last_sig: tuple[object, ...] = ()

        self._container = QWidget(self)
        self._root = QVBoxLayout(self._container)
        self._root.setContentsMargins(28, 24, 28, 24)
        self._root.setSpacing(12)

        self._root.addWidget(TitleLabel("Lịch sử đọc gần đây", self._container))
        self.empty_label = BodyLabel("Chưa có lịch sử đọc.", self._container)
        self.empty_label.setStyleSheet(f"color: {PALETTE.text_secondary};")
        self._root.addWidget(self.empty_label)

        self._list_host = QWidget(self._container)
        self._list_layout = QVBoxLayout(self._list_host)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(8)
        self._root.addWidget(self._list_host)
        self._root.addStretch(1)

        self.setWidget(self._container)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.enableTransparentBackground()

    def render_state(self, state: AppState) -> None:
        self.empty_label.setVisible(not state.history)
        sig = tuple((h.series_id, h.chapter_id, h.page_index) for h in state.history)
        if sig == self._last_sig:
            return
        self._last_sig = sig

        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        for item_prog in state.history:
            card = CardWidget(self._list_host)
            row = QHBoxLayout(card)
            row.setContentsMargins(16, 12, 16, 12)
            col = QVBoxLayout()
            col.addWidget(StrongBodyLabel(item_prog.series_title, card))
            col.addWidget(
                CaptionLabel(
                    f"{item_prog.chapter_label} — Trang {item_prog.page_index + 1}"
                    f"/{max(1, item_prog.total_pages)}",
                    card,
                )
            )
            btn = PrimaryPushButton("Mở truyện", card)
            btn.clicked.connect(
                lambda _c=False, sid=item_prog.series_id: self._store.dispatch(
                    OpenMangaDetailIntent(sid)
                )
            )
            row.addLayout(col, 1)
            row.addWidget(btn)
            self._list_layout.addWidget(card)
