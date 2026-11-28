"""Explore & Search MangaDex interface with responsive FlowLayout cover grid."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    ComboBox,
    FlowLayout,
    IndeterminateProgressRing,
    PrimaryPushButton,
    ScrollArea,
    SearchLineEdit,
    TitleLabel,
)

from nelmantrans.domain.catalog_models import CatalogQuery, CatalogSort
from nelmantrans.presentation.app.intents import OpenMangaDetailIntent, SearchMangaIntent
from nelmantrans.presentation.app.state import AppState
from nelmantrans.presentation.app.store import AppStore
from nelmantrans.presentation.theme import PALETTE
from nelmantrans.presentation.views.widgets.cover_loader import AsyncCoverLoader
from nelmantrans.presentation.views.widgets.manga_card import MangaCoverCard


class ExploreInterface(ScrollArea):
    """Browse and search MangaDex titles directly inside the Fluent shell."""

    def __init__(
        self,
        app_store: AppStore,
        cover_loader: AsyncCoverLoader,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("exploreInterface")
        self._store = app_store
        self._cover_loader = cover_loader
        self._cards: list[MangaCoverCard] = []
        self._last_items_ids: tuple[str, ...] = ()

        self._container = QWidget(self)
        self._root = QVBoxLayout(self._container)
        self._root.setContentsMargins(28, 24, 28, 24)
        self._root.setSpacing(16)

        header_row = QHBoxLayout()
        header_row.addWidget(TitleLabel("Khám phá MangaDex", self._container))
        header_row.addStretch(1)
        self.progress_ring = IndeterminateProgressRing(self._container)
        self.progress_ring.setFixedSize(24, 24)
        self.progress_ring.hide()
        header_row.addWidget(self.progress_ring)
        self._root.addLayout(header_row)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)
        self.search_edit = SearchLineEdit(self._container)
        self.search_edit.setPlaceholderText("Tìm tên truyện (vd: Frieren, Solo Leveling)...")
        self.search_edit.setClearButtonEnabled(True)

        self.lang_combo = ComboBox(self._container)
        self.lang_combo.addItem("Mọi ngôn ngữ gốc", userData="")
        self.lang_combo.addItem("Nhật (JA)", userData="ja")
        self.lang_combo.addItem("Hàn (KO)", userData="ko")
        self.lang_combo.addItem("Trung (ZH)", userData="zh")
        self.lang_combo.addItem("Anh (EN)", userData="en")

        self.sort_combo = ComboBox(self._container)
        self.sort_combo.addItem("Theo độ hot", userData=CatalogSort.FOLLOWED_DESC.value)
        self.sort_combo.addItem("Mới cập nhật", userData=CatalogSort.LATEST_UPLOAD.value)
        self.sort_combo.addItem("Phù hợp nhất", userData=CatalogSort.RELEVANCE.value)

        self.search_btn = PrimaryPushButton("Tìm kiếm", self._container)

        filter_row.addWidget(self.search_edit, 1)
        filter_row.addWidget(self.lang_combo)
        filter_row.addWidget(self.sort_combo)
        filter_row.addWidget(self.search_btn)
        self._root.addLayout(filter_row)

        self.empty_label = BodyLabel(
            "Nhập từ khóa hoặc nhấn Tìm kiếm để tải truyện từ MangaDex.", self._container
        )
        self.empty_label.setStyleSheet(f"color: {PALETTE.text_secondary};")
        self._root.addWidget(self.empty_label)

        self._grid_host = QWidget(self._container)
        self._flow = FlowLayout(self._grid_host, needAni=False)
        self._flow.setContentsMargins(0, 4, 0, 12)
        self._flow.setHorizontalSpacing(14)
        self._flow.setVerticalSpacing(14)
        self._root.addWidget(self._grid_host, 1)

        self.setWidget(self._container)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.enableTransparentBackground()

        self.search_btn.clicked.connect(self._emit_search)
        self.search_edit.searchSignal.connect(lambda _txt: self._emit_search())
        self.search_edit.returnPressed.connect(self._emit_search)
        self.lang_combo.currentIndexChanged.connect(lambda _i: self._emit_search())
        self.sort_combo.currentIndexChanged.connect(lambda _i: self._emit_search())

    def _emit_search(self) -> None:
        raw_lang = self.lang_combo.currentData()
        langs = (str(raw_lang),) if isinstance(raw_lang, str) and raw_lang else ()
        raw_sort = self.sort_combo.currentData()
        sort_val = (
            CatalogSort(str(raw_sort))
            if isinstance(raw_sort, str)
            else CatalogSort.FOLLOWED_DESC
        )
        q = CatalogQuery(
            search_text=self.search_edit.text().strip(),
            original_languages=langs,
            sort=sort_val,
        )
        self._store.dispatch(SearchMangaIntent(q))

    def render_state(self, state: AppState) -> None:
        if state.explore_loading:
            self.progress_ring.show()
        else:
            self.progress_ring.hide()

        self.empty_label.setVisible(not state.explore_items and not state.explore_loading)

        ids = tuple(s.series_id for s in state.explore_items)
        if ids == self._last_items_ids:
            return
        self._last_items_ids = ids

        for card in self._cards:
            self._flow.removeWidget(card)
            card.setParent(None)
            card.deleteLater()
        self._cards.clear()

        for series in state.explore_items:
            card = MangaCoverCard(series, self._cover_loader, self._grid_host)
            card.series_selected.connect(
                lambda sid: self._store.dispatch(OpenMangaDetailIntent(sid))
            )
            self._flow.addWidget(card)
            self._cards.append(card)
