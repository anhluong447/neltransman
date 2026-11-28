"""MangaDex-style series detail interface with chapter list and glossary tab."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QStackedWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    ComboBox,
    IndeterminateProgressRing,
    LineEdit,
    Pivot,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    StrongBodyLabel,
    TableWidget,
    TitleLabel,
)

from nelmantrans.domain.catalog_models import ChapterInfo
from nelmantrans.domain.models import GlossaryCategory, GlossaryEntry
from nelmantrans.presentation.app.intents import (
    FilterDetailLanguageIntent,
    NavigateScreenIntent,
    OpenRemoteChapterIntent,
    SetSeriesReadingDirectionIntent,
    ToggleBookmarkIntent,
)
from nelmantrans.presentation.app.state import AppScreen, AppState
from nelmantrans.presentation.app.store import AppStore
from nelmantrans.presentation.theme import PALETTE
from nelmantrans.presentation.views.widgets.cover_loader import AsyncCoverLoader


class MangaDetailInterface(ScrollArea):
    """Displays manga hero metadata, language-filtered chapter list, and series glossary."""

    def __init__(
        self,
        app_store: AppStore,
        cover_loader: AsyncCoverLoader,
        on_add_glossary: Callable[[str, GlossaryEntry], tuple[GlossaryEntry, ...]],
        get_glossary: Callable[[str], tuple[GlossaryEntry, ...]],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("detailInterface")
        self._store = app_store
        self._cover_loader = cover_loader
        self._on_add_glossary = on_add_glossary
        self._get_glossary = get_glossary
        self._cover_url = ""
        self._chapter_buttons: list[PushButton] = []
        self._last_chapter_sig: tuple[object, ...] = ()
        self._current_series_id = ""

        self._container = QWidget(self)
        self._root = QVBoxLayout(self._container)
        self._root.setContentsMargins(28, 20, 28, 24)
        self._root.setSpacing(14)

        top_bar = QHBoxLayout()
        self.back_btn = PushButton("◀ Quay lại", self._container)
        self.back_btn.clicked.connect(
            lambda: self._store.dispatch(NavigateScreenIntent(AppScreen.EXPLORE))
        )
        top_bar.addWidget(self.back_btn)
        top_bar.addStretch(1)
        self.progress_ring = IndeterminateProgressRing(self._container)
        self.progress_ring.setFixedSize(22, 22)
        self.progress_ring.hide()
        top_bar.addWidget(self.progress_ring)
        self._root.addLayout(top_bar)

        # Hero metadata card
        hero = CardWidget(self._container)
        hero_layout = QHBoxLayout(hero)
        hero_layout.setContentsMargins(18, 18, 18, 18)
        hero_layout.setSpacing(18)

        self.cover_label = QLabel(hero)
        self.cover_label.setFixedSize(160, 226)
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_label.setStyleSheet(
            f"background-color: {PALETTE.elevated_bg}; border-radius: 8px;"
        )
        hero_layout.addWidget(self.cover_label)

        info_col = QVBoxLayout()
        info_col.setSpacing(8)
        self.title_label = TitleLabel("Chọn một bộ truyện", hero)
        self.title_label.setWordWrap(True)
        self.meta_label = CaptionLabel("", hero)
        self.meta_label.setStyleSheet(f"color: {PALETTE.text_secondary};")
        self.tags_label = CaptionLabel("", hero)
        self.tags_label.setWordWrap(True)
        self.tags_label.setStyleSheet(f"color: {PALETTE.accent};")
        self.desc_label = BodyLabel("", hero)
        self.desc_label.setWordWrap(True)

        cta_row = QHBoxLayout()
        self.read_cta_btn = PrimaryPushButton("Đọc từ đầu", hero)
        self.bookmark_btn = PushButton("Lưu tủ truyện", hero)
        cta_row.addWidget(self.read_cta_btn)
        cta_row.addWidget(self.bookmark_btn)
        cta_row.addStretch(1)

        info_col.addWidget(self.title_label)
        info_col.addWidget(self.meta_label)
        info_col.addWidget(self.tags_label)
        info_col.addWidget(self.desc_label, 1)
        info_col.addLayout(cta_row)
        hero_layout.addLayout(info_col, 1)
        self._root.addWidget(hero)

        # Pivot tabs: Chapters vs Series Glossary
        self.pivot = Pivot(self._container)
        self.tab_stack = QStackedWidget(self._container)

        # Tab 1: Chapter list
        chapters_tab = QWidget(self.tab_stack)
        ch_layout = QVBoxLayout(chapters_tab)
        ch_layout.setContentsMargins(0, 8, 0, 0)
        ch_layout.setSpacing(8)

        lang_row = QHBoxLayout()
        lang_row.addWidget(StrongBodyLabel("Ngôn ngữ chương:", chapters_tab))
        self.lang_filter_combo = ComboBox(chapters_tab)
        self.lang_filter_combo.addItem("Tất cả ngôn ngữ", userData="")
        self.lang_filter_combo.addItem("Raw Nhật (ja)", userData="ja")
        self.lang_filter_combo.addItem("Tiếng Anh (en)", userData="en")
        self.lang_filter_combo.addItem("Raw Trung (zh)", userData="zh")
        self.lang_filter_combo.addItem("Raw Hàn (ko)", userData="ko")
        lang_row.addWidget(self.lang_filter_combo)
        lang_row.addSpacing(14)
        lang_row.addWidget(StrongBodyLabel("Chiều đọc:", chapters_tab))
        self.dir_combo = ComboBox(chapters_tab)
        self.dir_combo.addItem("Theo bộ truyện", userData="")
        self.dir_combo.addItem("RTL (Phải → Trái)", userData="rtl")
        self.dir_combo.addItem("LTR (Trái → Phải)", userData="ltr")
        lang_row.addWidget(self.dir_combo)
        lang_row.addStretch(1)
        ch_layout.addLayout(lang_row)

        self.chapters_host = QWidget(chapters_tab)
        self.chapters_list_layout = QVBoxLayout(self.chapters_host)
        self.chapters_list_layout.setContentsMargins(0, 0, 0, 0)
        self.chapters_list_layout.setSpacing(6)
        ch_layout.addWidget(self.chapters_host)
        ch_layout.addStretch(1)

        # Tab 2: Series Glossary
        glossary_tab = QWidget(self.tab_stack)
        gl_layout = QVBoxLayout(glossary_tab)
        gl_layout.setContentsMargins(0, 8, 0, 0)
        gl_layout.setSpacing(8)

        self.glossary_table = TableWidget(glossary_tab)
        self.glossary_table.setColumnCount(3)
        self.glossary_table.setHorizontalHeaderLabels(["Thuật ngữ gốc", "Tiếng Việt", "Loại"])
        self.glossary_table.setMinimumHeight(220)
        gl_layout.addWidget(self.glossary_table)

        add_gl_row = QHBoxLayout()
        self.gl_src = LineEdit(glossary_tab)
        self.gl_src.setPlaceholderText("Tên/thuật ngữ gốc...")
        self.gl_vi = LineEdit(glossary_tab)
        self.gl_vi.setPlaceholderText("Dịch sang tiếng Việt...")
        self.gl_add_btn = PrimaryPushButton("Thêm Glossary", glossary_tab)
        add_gl_row.addWidget(self.gl_src, 1)
        add_gl_row.addWidget(self.gl_vi, 1)
        add_gl_row.addWidget(self.gl_add_btn)
        gl_layout.addLayout(add_gl_row)

        self.tab_stack.addWidget(chapters_tab)
        self.tab_stack.addWidget(glossary_tab)
        self.pivot.addItem(
            routeKey="chapters",
            text="Danh sách chương",
            onClick=lambda: self.tab_stack.setCurrentWidget(chapters_tab),
        )
        self.pivot.addItem(
            routeKey="glossary",
            text="Glossary bộ truyện",
            onClick=lambda: self.tab_stack.setCurrentWidget(glossary_tab),
        )
        self.pivot.setCurrentItem("chapters")

        self._root.addWidget(self.pivot)
        self._root.addWidget(self.tab_stack, 1)

        self.setWidget(self._container)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._cover_loader.cover_loaded.connect(self._on_cover_loaded)
        self.lang_filter_combo.currentIndexChanged.connect(self._on_lang_filter_changed)
        self.dir_combo.currentIndexChanged.connect(self._on_dir_changed)
        self.bookmark_btn.clicked.connect(self._on_bookmark_clicked)
        self.read_cta_btn.clicked.connect(self._on_read_cta_clicked)
        self.gl_add_btn.clicked.connect(self._on_add_glossary_clicked)

    def _on_dir_changed(self, _idx: int) -> None:
        if not self._current_series_id:
            return
        direction = str(self.dir_combo.currentData() or "")
        self._store.dispatch(
            SetSeriesReadingDirectionIntent(self._current_series_id, direction)
        )

    def _on_cover_loaded(self, url: str, pixmap: QPixmap) -> None:
        if url == self._cover_url:
            self._set_cover_pixmap(pixmap)

    def _set_cover_pixmap(self, pixmap: QPixmap) -> None:
        scaled = pixmap.scaled(
            self.cover_label.size(),
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.cover_label.setPixmap(scaled)

    def _on_lang_filter_changed(self, _idx: int) -> None:
        lang = str(self.lang_filter_combo.currentData() or "")
        self._store.dispatch(FilterDetailLanguageIntent(lang))

    def _on_bookmark_clicked(self) -> None:
        detail = self._store.state.selected_detail
        if detail is not None:
            self._store.dispatch(ToggleBookmarkIntent(detail.series))

    def _on_read_cta_clicked(self) -> None:
        detail = self._store.state.selected_detail
        if detail is None:
            return
        readable = [c for c in detail.chapters if c.is_readable]
        if detail.progress is not None:
            for ch in readable:
                if ch.chapter_id == detail.progress.chapter_id:
                    self._store.dispatch(
                        OpenRemoteChapterIntent(
                            ch,
                            initial_index=detail.progress.page_index,
                            series=detail.series,
                        )
                    )
                    return
            if self._store.state.detail_language_filter:
                # Progress chapter hidden by language filter: clear filter so user sees it clearly.
                self._store.dispatch(FilterDetailLanguageIntent(""))
                return
        if not readable:
            return
        self._store.dispatch(
            OpenRemoteChapterIntent(readable[0], initial_index=0, series=detail.series)
        )

    def _on_add_glossary_clicked(self) -> None:
        if not self._current_series_id:
            return
        src = self.gl_src.text().strip()
        vi = self.gl_vi.text().strip()
        if not src or not vi:
            return
        self.gl_src.clear()
        self.gl_vi.clear()
        entries = self._on_add_glossary(
            self._current_series_id,
            GlossaryEntry(
                src=src, vi=vi, category=GlossaryCategory.TERM, origin="user"
            ),
        )
        self._populate_glossary_table(entries)

    def _populate_glossary_table(self, entries: tuple[GlossaryEntry, ...]) -> None:
        self.glossary_table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            self.glossary_table.setItem(row, 0, QTableWidgetItem(entry.src))
            self.glossary_table.setItem(row, 1, QTableWidgetItem(entry.vi))
            self.glossary_table.setItem(row, 2, QTableWidgetItem(entry.category.value))

    def render_state(self, state: AppState) -> None:
        if state.detail_loading or state.chapter_loading:
            self.progress_ring.show()
        else:
            self.progress_ring.hide()

        detail = state.selected_detail
        if detail is None:
            return

        series = detail.series
        self._current_series_id = series.series_id
        self.title_label.setText(series.title)
        author_txt = series.author or "Không rõ tác giả"
        status_txt = series.status.capitalize() if series.status else ""
        langs_txt = ", ".join(series.available_languages[:8])
        self.meta_label.setText(
            f"{author_txt} • {series.original_language.upper()} • {status_txt} • "
            f"Ngôn ngữ: {langs_txt}"
        )
        self.tags_label.setText("  |  ".join(series.tags[:8]))
        self.desc_label.setText(series.description[:420] if series.description else "")
        self.bookmark_btn.setText("Đã lưu ★" if detail.is_bookmarked else "Lưu tủ truyện")

        if detail.progress is not None:
            self.read_cta_btn.setText(
                f"Đọc tiếp {detail.progress.chapter_label} (Trang {detail.progress.page_index + 1})"
            )
        else:
            self.read_cta_btn.setText("Đọc từ đầu")

        if series.cover_url != self._cover_url:
            self._cover_url = series.cover_url
            self.cover_label.clear()
            if series.cover_url:
                cached = self._cover_loader.get_or_fetch(series.cover_url)
                if cached is not None:
                    self._set_cover_pixmap(cached)

        lang_idx = self.lang_filter_combo.findData(state.detail_language_filter)
        if lang_idx >= 0 and self.lang_filter_combo.currentIndex() != lang_idx:
            self.lang_filter_combo.blockSignals(True)
            self.lang_filter_combo.setCurrentIndex(lang_idx)
            self.lang_filter_combo.blockSignals(False)

        dir_idx = self.dir_combo.findData(state.series_direction_override)
        if dir_idx >= 0 and self.dir_combo.currentIndex() != dir_idx:
            self.dir_combo.blockSignals(True)
            self.dir_combo.setCurrentIndex(dir_idx)
            self.dir_combo.blockSignals(False)

        self._populate_glossary_table(self._get_glossary(series.series_id))
        self._render_chapters(detail.chapters, series=series)

    def _render_chapters(self, chapters: tuple[ChapterInfo, ...], *, series=None) -> None:
        sig = tuple((c.chapter_id, c.is_readable) for c in chapters)
        if sig == self._last_chapter_sig:
            return
        self._last_chapter_sig = sig
        self._chapter_buttons.clear()

        while self.chapters_list_layout.count():
            item = self.chapters_list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        for ch in chapters:
            card = CardWidget(self.chapters_host)
            row = QHBoxLayout(card)
            row.setContentsMargins(14, 10, 14, 10)
            row.setSpacing(10)

            title_lbl = StrongBodyLabel(ch.display_label, card)
            group_txt = ch.scanlation_group or "MangaDex"
            meta_lbl = CaptionLabel(
                f"[{ch.language.upper()}] • {group_txt} • {ch.pages_count} trang", card
            )
            meta_lbl.setStyleSheet(f"color: {PALETTE.text_secondary};")

            btn = PushButton("Đọc" if ch.is_readable else "Ngoài MangaDex", card)
            btn.setEnabled(ch.is_readable)
            if ch.is_readable:
                btn.clicked.connect(
                    lambda _checked=False, chapter=ch, ser=series: self._store.dispatch(
                        OpenRemoteChapterIntent(chapter, series=ser)
                    )
                )
            self._chapter_buttons.append(btn)

            col = QVBoxLayout()
            col.setSpacing(2)
            col.addWidget(title_lbl)
            col.addWidget(meta_lbl)
            row.addLayout(col, 1)
            row.addWidget(btn)
            self.chapters_list_layout.addWidget(card)
