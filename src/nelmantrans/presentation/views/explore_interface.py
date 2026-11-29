"""Native Browse and Search screen for the MangaDex catalog."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QBoxLayout,
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    ComboBox,
    IndeterminateProgressRing,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    ScrollArea,
    SearchLineEdit,
    SubtitleLabel,
    TitleLabel,
)

from nelmantrans.domain.catalog_models import (
    CatalogQuery,
    CatalogSort,
    MangaSeries,
    ReadingProgress,
)
from nelmantrans.presentation.app.intents import (
    NavigateScreenIntent,
    OpenMangaDetailIntent,
    SearchMangaIntent,
)
from nelmantrans.presentation.app.state import AppScreen, AppState
from nelmantrans.presentation.app.store import AppStore
from nelmantrans.presentation.theme import set_secondary_text, style_with_palette
from nelmantrans.presentation.views.widgets.cover_loader import AsyncCoverLoader
from nelmantrans.presentation.views.widgets.manga_card import (
    GENRE_LABELS,
    ElidedLabel,
    MangaArtwork,
    MangaCoverCard,
)

_GENRES = ("", "fantasy", "slice of life", "romance")
_CARD_GAP = 14
_MIN_CARD_WIDTH = 138


class ExploreInterface(ScrollArea):
    """Browse titles, open detail, and resume the most recent saved chapters."""

    def __init__(
        self,
        app_store: AppStore,
        cover_loader: AsyncCoverLoader,
        parent: QWidget | None = None,
        *,
        on_resume: Callable[[ReadingProgress], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("exploreInterface")
        self._store = app_store
        self._cover_loader = cover_loader
        self._on_resume = on_resume
        self._state = AppState()
        self._cards: list[MangaCoverCard] = []
        self._catalog_items: tuple[MangaSeries, ...] = ()
        self._recent_history: tuple[ReadingProgress, ...] = ()
        self._featured_series: MangaSeries | None = None
        self._featured_progress: ReadingProgress | None = None
        self._genre = ""

        self._container = QWidget(self)
        self._root = QVBoxLayout(self._container)
        self._root.setContentsMargins(28, 22, 28, 27)
        self._root.setSpacing(18)
        self._build_header()
        self._feature_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._feature_row.setSpacing(16)
        self._build_featured()
        self._build_history()
        self._root.addLayout(self._feature_row)
        self._build_catalog()
        self._root.addStretch(1)

        self.setWidget(self._container)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.enableTransparentBackground()
        self._render_catalog()

    def _build_header(self) -> None:
        header = QVBoxLayout()
        header.setSpacing(3)
        heading = TitleLabel("Khám phá", self._container)
        style_with_palette(
            heading,
            lambda palette: (
                f"QLabel {{ color: {palette.text_primary}; font-size: 34px; font-weight: 700; }}"
            ),
        )
        header.addWidget(heading)
        lead = BodyLabel("Duyệt truyện và nối lại chương đang đọc.", self._container)
        set_secondary_text(lead)
        header.addWidget(lead)
        self._root.addLayout(header)

    def _build_featured(self) -> None:
        self._feature_panel = QWidget(self._container)
        self._feature_panel.setMinimumHeight(282)
        self._feature_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        stack = QStackedLayout(self._feature_panel)
        stack.setStackingMode(QStackedLayout.StackingMode.StackAll)
        stack.setContentsMargins(0, 0, 0, 0)
        self._feature_art = MangaArtwork(self._cover_loader, self._feature_panel, featured=True)
        stack.addWidget(self._feature_art)

        content = QWidget(self._feature_panel)
        content.setObjectName("featuredCopy")
        style_with_palette(
            content,
            lambda palette: (
                f"QLabel#featuredTitle {{ color: {palette.text_primary}; font-family: 'Georgia'; "
                "font-size: 39px; font-weight: 700; background: transparent; }"
                f"QLabel#featuredBadge {{ color: {palette.accent}; "
                f"background: {palette.card_bg}; padding: 4px 9px; border-radius: 10px; "
                "font-size: 11px; font-weight: 700; }"
            ),
        )
        row = QHBoxLayout(content)
        row.setContentsMargins(24, 19, 20, 19)
        row.setSpacing(0)
        column = QVBoxLayout()
        column.setSpacing(10)
        column.addStretch(1)
        badge = QLabel("✦  Truyện nổi bật", content)
        badge.setObjectName("featuredBadge")
        column.addWidget(badge, alignment=Qt.AlignmentFlag.AlignLeft)
        self._feature_title = QLabel(content)
        self._feature_title.setObjectName("featuredTitle")
        self._feature_title.setTextFormat(Qt.TextFormat.PlainText)
        self._feature_title.setWordWrap(True)
        self._feature_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._feature_title.setMaximumHeight(132)
        column.addWidget(self._feature_title)
        self._feature_description = BodyLabel(content)
        self._feature_description.setTextFormat(Qt.TextFormat.PlainText)
        self._feature_description.setWordWrap(True)
        self._feature_description.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self._feature_description.setMaximumHeight(54)
        set_secondary_text(self._feature_description)
        column.addWidget(self._feature_description)
        actions = QHBoxLayout()
        self.featured_button = PrimaryPushButton("Xem truyện  ›", content)
        self.featured_button.setObjectName("featuredDetailButton")
        self.featured_button.clicked.connect(self._open_featured)
        self._featured_resume_button = PushButton("Đọc tiếp", content)
        self._featured_resume_button.clicked.connect(self._resume_featured)
        actions.addWidget(self.featured_button)
        actions.addWidget(self._featured_resume_button)
        actions.addStretch(1)
        column.addLayout(actions)
        column.addStretch(1)
        row.addLayout(column, 62)
        row.addStretch(38)
        stack.addWidget(content)
        stack.setCurrentWidget(content)
        self._feature_row.addWidget(self._feature_panel, 7)

    def _build_history(self) -> None:
        self._history_panel = QFrame(self._container)
        self._history_panel.setObjectName("exploreHistoryPanel")
        self._history_panel.setMinimumWidth(237)
        style_with_palette(
            self._history_panel,
            lambda palette: (
                f"QFrame#exploreHistoryPanel {{ background: {palette.card_bg}; "
                f"border: 1px solid {palette.border_subtle}; border-radius: 20px; }}"
                f"QPushButton#recentChapter {{ background: transparent; "
                f"border: 1px solid transparent; border-bottom-color: {palette.border_subtle}; "
                "border-radius: 6px; }"
                "QPushButton#recentChapter:hover, QPushButton#recentChapter:focus {"
                f"background: {palette.elevated_bg}; border-color: {palette.accent}; }}"
                f"QLabel#recentTitle {{ color: {palette.text_primary}; "
                "font-size: 13px; font-weight: 650; }"
                f"QLabel#recentPosition {{ color: {palette.text_secondary}; font-size: 11px; }}"
            ),
        )
        panel = QVBoxLayout(self._history_panel)
        panel.setContentsMargins(14, 13, 14, 13)
        panel.setSpacing(7)
        heading = QHBoxLayout()
        heading.addWidget(SubtitleLabel("Đọc tiếp", self._history_panel), 1)
        self.history_button = PushButton("Lịch sử  ›", self._history_panel)
        self.history_button.setObjectName("exploreHistoryButton")
        self.history_button.clicked.connect(
            lambda: self._store.dispatch(NavigateScreenIntent(AppScreen.HISTORY))
        )
        heading.addWidget(self.history_button)
        panel.addLayout(heading)
        self._history_empty = BodyLabel("Chưa có chương đang đọc.", self._history_panel)
        self._history_empty.setWordWrap(True)
        set_secondary_text(self._history_empty)
        panel.addWidget(self._history_empty)
        self._resume_list = QVBoxLayout()
        self._resume_list.setSpacing(1)
        panel.addLayout(self._resume_list)
        panel.addStretch(1)
        self.resume_buttons: list[QPushButton] = []
        self._feature_row.addWidget(self._history_panel, 3)

    def _build_catalog(self) -> None:
        self._catalog_header = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._catalog_header.setSpacing(9)
        self._catalog_heading = SubtitleLabel("Đang được đọc", self._container)
        self._catalog_header.addWidget(self._catalog_heading, 1)
        self.progress_ring = IndeterminateProgressRing(self._container)
        self.progress_ring.setFixedSize(20, 20)
        self._catalog_header.addWidget(self.progress_ring)

        self._genre_group = QButtonGroup(self)
        self.genre_buttons: dict[str, QPushButton] = {}
        genres = QHBoxLayout()
        genres.setSpacing(6)
        for name in _GENRES:
            button = QPushButton(GENRE_LABELS.get(name, "Tất cả"), self._container)
            button.setCheckable(True)
            button.setChecked(not name)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setObjectName("catalogGenreChip")
            style_with_palette(
                button,
                lambda palette: (
                    f"QPushButton#catalogGenreChip {{ background: {palette.card_bg}; "
                    f"border: 1px solid {palette.border_subtle}; border-radius: 13px; "
                    f"color: {palette.text_secondary}; padding: 5px 10px; font-size: 12px; }}"
                    "QPushButton#catalogGenreChip:hover, QPushButton#catalogGenreChip:focus {"
                    f"border-color: {palette.accent}; }}"
                    f"QPushButton#catalogGenreChip:checked {{ color: {palette.accent}; "
                    f"background: {palette.elevated_bg}; font-weight: 650; }}"
                ),
            )
            button.clicked.connect(lambda _checked, genre=name: self._select_genre(genre))
            self._genre_group.addButton(button)
            genres.addWidget(button)
            self.genre_buttons[name] = button
        genres.addStretch(1)
        self._catalog_header.addLayout(genres)
        self._root.addLayout(self._catalog_header)

        self._filter_bar = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._filter_bar.setSpacing(8)
        search = QHBoxLayout()
        search.setSpacing(8)
        self.search_edit = SearchLineEdit(self._container)
        self.search_edit.setObjectName("exploreSearch")
        self.search_edit.setPlaceholderText("Tìm tên truyện trên MangaDex…")
        self.search_btn = PushButton("Tìm kiếm", self._container)
        search.addWidget(self.search_edit, 1)
        search.addWidget(self.search_btn)
        self._filter_bar.addLayout(search, 1)

        options = QHBoxLayout()
        options.setSpacing(8)
        self.lang_combo = ComboBox(self._container)
        self.lang_combo.setAccessibleName("Ngôn ngữ gốc")
        self.lang_combo.addItem("Mọi ngôn ngữ gốc", userData="")
        self.lang_combo.addItem("Nhật (JA)", userData="ja")
        self.lang_combo.addItem("Hàn (KO)", userData="ko")
        self.lang_combo.addItem("Trung (ZH)", userData="zh")
        self.lang_combo.addItem("Anh (EN)", userData="en")
        self.sort_combo = ComboBox(self._container)
        self.sort_combo.setAccessibleName("Thứ tự sắp xếp")
        self.sort_combo.addItem("Phổ biến nhất", userData=CatalogSort.FOLLOWED_DESC.value)
        self.sort_combo.addItem("Mới cập nhật", userData=CatalogSort.LATEST_UPLOAD.value)
        self.sort_combo.addItem("Phù hợp nhất", userData=CatalogSort.RELEVANCE.value)
        options.addWidget(self.lang_combo, 1)
        options.addWidget(self.sort_combo, 1)
        self._filter_bar.addLayout(options)
        self._root.addLayout(self._filter_bar)

        self.search_btn.clicked.connect(lambda: self.submit_search())
        self.search_edit.searchSignal.connect(self.submit_search)
        self.search_edit.clearSignal.connect(lambda: self.submit_search(""))
        self.search_edit.returnPressed.connect(self.submit_search)
        self.lang_combo.currentIndexChanged.connect(lambda: self.submit_search())
        self.sort_combo.currentIndexChanged.connect(lambda: self.submit_search())

        self.empty_label = BodyLabel(self._container)
        self.empty_label.setObjectName("exploreEmpty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setMinimumHeight(84)
        style_with_palette(
            self.empty_label,
            lambda palette: (
                f"QLabel#exploreEmpty {{ color: {palette.text_secondary}; "
                f"background: {palette.card_bg}; border: 1px dashed {palette.border_subtle}; "
                "border-radius: 14px; padding: 12px; }"
            ),
        )
        self._root.addWidget(self.empty_label)
        self._grid_host = QWidget(self._container)
        self._grid = QGridLayout(self._grid_host)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(_CARD_GAP)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._root.addWidget(self._grid_host)

    def submit_search(self, text: str | None = None) -> None:
        """Submit the supplied title or the local search field, retaining remote filters."""
        if text is not None:
            self.search_edit.setText(text.strip())
        lang = self.lang_combo.currentData()
        sort = self.sort_combo.currentData()
        current = self._state.query
        query = CatalogQuery(
            search_text=self.search_edit.text().strip(),
            original_languages=(lang,) if lang else (),
            status=current.status,
            sort=CatalogSort(sort) if sort else CatalogSort.FOLLOWED_DESC,
            limit=current.limit,
        )
        self._store.dispatch(SearchMangaIntent(query))

    def render_state(self, state: AppState) -> None:
        if state.query != self._state.query:
            self._sync_query(state.query)
        if state.query.search_text != self._state.query.search_text:
            self.verticalScrollBar().setValue(0)
        self._state = state
        self._render_catalog()
        self._render_feature()
        self._render_history(state.history[:3])

    def _sync_query(self, query: CatalogQuery) -> None:
        self.search_edit.setText(query.search_text)
        lang = query.original_languages[0] if query.original_languages else ""
        for combo, value in ((self.lang_combo, lang), (self.sort_combo, query.sort.value)):
            index = combo.findData(value)
            if index >= 0 and index != combo.currentIndex():
                with QSignalBlocker(combo):
                    combo.setCurrentIndex(index)

    def _select_genre(self, genre: str) -> None:
        self._genre = genre
        self._render_catalog()

    def _render_catalog(self) -> None:
        state = self._state
        has_search = bool(state.query.search_text)
        self._catalog_heading.setText("Kết quả tìm kiếm" if has_search else "Đang được đọc")
        self._feature_panel.setVisible(not has_search)
        self._history_panel.setVisible(not has_search)
        self.progress_ring.setVisible(state.explore_loading)
        self.search_btn.setText("Thử lại" if state.explore_error else "Tìm kiếm")
        if state.explore_loading:
            message = "Đang tải truyện từ MangaDex…"
        elif state.explore_error:
            message = "Không tải được truyện từ MangaDex. Hãy thử tìm lại."
        else:
            items = state.explore_items
            if self._genre:
                items = tuple(
                    series for series in items
                    if any(tag.casefold() == self._genre for tag in series.tags)
                )
            self._replace_cards(items)
            if not state.search_request_id and not state.explore_items:
                message = "Nhập tên truyện hoặc nhấn Tìm kiếm để tải catalog."
            elif self._genre:
                message = "Không có truyện thuộc thể loại này trong kết quả hiện tại."
            else:
                message = "Không tìm thấy truyện. Thử đổi từ khóa hoặc bộ lọc."
        show_cards = bool(self._cards) and not state.explore_loading and not state.explore_error
        self._grid_host.setVisible(show_cards)
        self.empty_label.setVisible(not show_cards)
        if not show_cards:
            self.empty_label.setText(message)

    def _replace_cards(self, items: tuple[MangaSeries, ...]) -> None:
        if items == self._catalog_items:
            return
        self._catalog_items = items
        for card in self._cards:
            self._grid.removeWidget(card)
            card.hide()
            card.deleteLater()
        self._cards = []
        for series in items:
            card = MangaCoverCard(series, self._cover_loader, self._grid_host)
            card.series_selected.connect(self._open_series)
            self._cards.append(card)
        self._arrange_cards(self.viewport().width())

    def _arrange_cards(self, viewport_width: int) -> None:
        margins = self._root.contentsMargins()
        width = max(_MIN_CARD_WIDTH, viewport_width - margins.left() - margins.right())
        columns = min(6, (width + _CARD_GAP) // (_MIN_CARD_WIDTH + _CARD_GAP))
        card_width = min(230, (width - (columns - 1) * _CARD_GAP) // columns)
        for index, card in enumerate(self._cards):
            card.set_card_width(card_width)
            row, column = divmod(index, columns)
            self._grid.addWidget(card, row, column)

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        width = self.viewport().width()
        self._root.setContentsMargins(17 if width < 664 else 28, 22, 17 if width < 664 else 28, 27)
        self._feature_row.setDirection(
            QBoxLayout.Direction.LeftToRight if width >= 720 else QBoxLayout.Direction.TopToBottom
        )
        self._catalog_header.setDirection(
            QBoxLayout.Direction.LeftToRight if width >= 670 else QBoxLayout.Direction.TopToBottom
        )
        self._filter_bar.setDirection(
            QBoxLayout.Direction.LeftToRight if width >= 660 else QBoxLayout.Direction.TopToBottom
        )
        self._arrange_cards(width)

    def _render_feature(self) -> None:
        state = self._state
        show = (
            not state.explore_loading and not state.explore_error and not state.query.search_text
        )
        items = state.explore_items if show else ()
        featured = next(
            (series for series in items if series.cover_url), items[0] if items else None
        )
        self._featured_series = featured
        self._featured_progress = next(
            (
                entry for entry in state.history
                if featured and entry.series_id == featured.series_id
            ),
            None,
        )
        self.featured_button.setVisible(featured is not None)
        self._featured_resume_button.setVisible(self._featured_progress is not None)
        if featured is None:
            self._feature_title.setText("Catalog MangaDex")
            self._feature_title.setToolTip("")
            self._feature_description.setText(
                "Đang tải truyện nổi bật…" if state.explore_loading
                else "Tìm theo tên truyện để bắt đầu."
            )
            self._feature_description.setToolTip("")
            self._feature_art.set_cover("", "")
            return
        self._feature_title.setText(featured.title)
        self._feature_title.setToolTip(featured.title)
        self._feature_art.set_cover(featured.cover_url, featured.title)
        description = " ".join(featured.description.split())
        if len(description) > 128:
            description = description[:128].rstrip().rsplit(" ", 1)[0] + "…"
        self._feature_description.setText(description or featured.author)
        self._feature_description.setToolTip(featured.description)

    def _render_history(self, history: tuple[ReadingProgress, ...]) -> None:
        self._history_empty.setVisible(not history)
        if history == self._recent_history:
            return
        self._recent_history = history
        for item in self.resume_buttons:
            self._resume_list.removeWidget(item)
            item.hide()
            item.deleteLater()
        self.resume_buttons.clear()
        for progress in history:
            self._add_history_entry(progress)

    def _add_history_entry(self, progress: ReadingProgress) -> None:
        button = QPushButton(self._history_panel)
        button.setObjectName("recentChapter")
        button.setMinimumHeight(62)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda: self._resume(progress))
        row = QHBoxLayout(button)
        row.setContentsMargins(5, 4, 5, 4)
        row.setSpacing(9)
        cover = MangaArtwork(self._cover_loader, button)
        cover.setFixedSize(40, 52)
        cover.set_cover(progress.cover_url, progress.series_title)
        row.addWidget(cover)
        labels = QVBoxLayout()
        labels.setSpacing(3)
        title = ElidedLabel(progress.series_title, button)
        title.setObjectName("recentTitle")
        labels.addWidget(title)
        current = max(1, progress.page_index + 1)
        page = f"{current}/{progress.total_pages}" if progress.total_pages else str(current)
        position = f"{progress.chapter_label}  ·  Trang {page}"
        meta = ElidedLabel(position, button)
        meta.setObjectName("recentPosition")
        labels.addWidget(meta)
        if progress.total_pages > 0:
            bar = ProgressBar(button, useAni=False)
            bar.setRange(0, progress.total_pages)
            bar.setValue(min(current, progress.total_pages))
            bar.setFixedHeight(4)
            bar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            labels.addWidget(bar)
        row.addLayout(labels, 1)
        button.setAccessibleName(f"Đọc tiếp {progress.series_title}, {position}")
        button.setToolTip(button.accessibleName())
        self._resume_list.addWidget(button)
        self.resume_buttons.append(button)

    def _open_series(self, series_id: str) -> None:
        self._store.dispatch(OpenMangaDetailIntent(series_id))

    def _open_featured(self) -> None:
        if self._featured_series is not None:
            self._open_series(self._featured_series.series_id)

    def _resume_featured(self) -> None:
        if self._featured_progress is not None:
            self._resume(self._featured_progress)

    def _resume(self, progress: ReadingProgress) -> None:
        if self._on_resume is not None:
            self._on_resume(progress)
        else:
            self._open_series(progress.series_id)
