"""MangaDex-style series detail interface with chapter list and glossary tab."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QSizePolicy,
    QStackedWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    IndeterminateProgressRing,
    LargeTitleLabel,
    LineEdit,
    Pivot,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    StrongBodyLabel,
    TableWidget,
)

from nelmantrans.domain.catalog_models import ChapterInfo, MangaSeries, ReadingProgress
from nelmantrans.domain.chapter_order import (
    ChapterVariantGroup,
    format_chapter_variant_label,
    group_chapters_with_variants,
)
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
from nelmantrans.presentation.theme import ThemePalette, set_secondary_text, style_with_palette
from nelmantrans.presentation.views.widgets.cover_loader import AsyncCoverLoader

_CHAPTER_PAGE_SIZE = 60
_PREFERRED_LANG_ORDER = (
    "vi",
    "en",
    "ja",
    "zh",
    "zh-hk",
    "ko",
    "fr",
    "es",
    "es-la",
    "pt-br",
    "ru",
    "id",
    "th",
    "de",
    "it",
)
_LANG_LABELS: dict[str, str] = {
    "vi": "Tiếng Việt (vi)",
    "en": "Tiếng Anh (en)",
    "ja": "Raw Nhật (ja)",
    "zh": "Raw Trung (zh)",
    "zh-hk": "Trung phồn thể (zh-hk)",
    "ko": "Raw Hàn (ko)",
    "fr": "Tiếng Pháp (fr)",
    "es": "Tiếng Tây Ban Nha (es)",
    "es-la": "Tây Ban Nha LA (es-la)",
    "pt-br": "Bồ Đào Nha BR (pt-br)",
    "ru": "Tiếng Nga (ru)",
    "id": "Tiếng Indonesia (id)",
    "th": "Tiếng Thái (th)",
    "de": "Tiếng Đức (de)",
    "it": "Tiếng Ý (it)",
}
_GLOSSARY_LABELS = {
    GlossaryCategory.TERM: "Thuật ngữ",
    GlossaryCategory.CHARACTER: "Nhân vật",
    GlossaryCategory.PLACE: "Địa danh",
    GlossaryCategory.OTHER: "Khác",
}


def _surface_style(palette: ThemePalette) -> str:
    return (
        f"#detailInterface, #detailViewport, #detailCanvas {{ "
        f"background: {palette.canvas_bg}; border: 0; }}"
        f"#detailHero {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
        f"stop:0 {palette.card_bg}, stop:1 {palette.elevated_bg}); "
        f"border: 1px solid {palette.border_subtle}; border-radius: 18px; }}"
        f"#chapterRow, #glossaryPanel {{ background: {palette.card_bg}; "
        f"border: 1px solid {palette.border_subtle}; border-radius: 12px; }}"
    )


class _DetailTabs(QStackedWidget):
    """Use the visible tab's scroll height."""

    def sizeHint(self) -> QSize:  # noqa: N802
        page = self.currentWidget()
        return page.sizeHint() if page is not None else super().sizeHint()

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        page = self.currentWidget()
        return page.minimumSizeHint() if page is not None else super().minimumSizeHint()


class MangaDetailInterface(ScrollArea):
    """Displays manga hero metadata, language-filtered chapter list, and series glossary."""

    def __init__(
        self,
        app_store: AppStore,
        cover_loader: AsyncCoverLoader,
        on_add_glossary: Callable[[str, GlossaryEntry], tuple[GlossaryEntry, ...]],
        get_glossary: Callable[[str], tuple[GlossaryEntry, ...]],
        parent=None,
        *,
        on_resume: Callable[[ReadingProgress], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("detailInterface")
        self.viewport().setObjectName("detailViewport")
        self._store = app_store
        self._cover_loader = cover_loader
        self._on_add_glossary = on_add_glossary
        self._get_glossary = get_glossary
        self._on_resume = on_resume
        self._cover_url = ""
        self._chapter_buttons: list[PushButton] = []
        self._chapter_combos: list[ComboBox] = []
        self._last_chapter_sig: tuple[str, tuple[ChapterInfo, ...]] | None = None
        self._last_lang_options: tuple[str, ...] = ()
        self._all_chapters: tuple[ChapterInfo, ...] = ()
        self._all_groups: tuple[ChapterVariantGroup, ...] = ()
        self._rendered_chapter_count: int = 0
        self._current_series = None
        self._current_series_id = ""
        self._progress: ReadingProgress | None = None
        self._chapter_meta_labels: list[CaptionLabel] = []
        self._glossary_entries: tuple[GlossaryEntry, ...] | None = None

        self._container = QWidget(self)
        self._container.setObjectName("detailCanvas")
        self._root = QVBoxLayout(self._container)
        self._root.setContentsMargins(28, 20, 28, 24)
        self._root.setSpacing(14)

        top_bar = QHBoxLayout()
        self.back_btn = PushButton("‹ Khám phá", self._container)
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
        self.detail_status_label = BodyLabel("", self._container)
        self.detail_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_status_label.setWordWrap(True)
        set_secondary_text(self.detail_status_label)
        self.detail_status_label.hide()
        self._root.addWidget(self.detail_status_label)

        # Hero metadata card
        hero = QFrame(self._container)
        self._hero = hero
        hero.setObjectName("detailHero")
        hero_layout = QHBoxLayout(hero)
        hero_layout.setContentsMargins(18, 18, 18, 18)
        hero_layout.setSpacing(18)

        self.cover_label = QLabel("Ảnh bìa", hero)
        self.cover_label.setFixedSize(138, 196)
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        style_with_palette(
            self.cover_label, lambda palette: (
                f"QLabel {{ color: {palette.text_secondary}; background: {palette.elevated_bg}; "
                f"border: 1px solid {palette.border_subtle}; border-radius: 12px; }}"
            ),
        )
        hero_layout.addWidget(self.cover_label)

        info_col = QVBoxLayout()
        info_col.setSpacing(8)
        self.title_label = LargeTitleLabel("Đang mở truyện…", hero)
        self.title_label.setWordWrap(True)
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.meta_label = CaptionLabel("", hero)
        self.meta_label.setWordWrap(True)
        self.meta_label.setTextFormat(Qt.TextFormat.PlainText)
        set_secondary_text(self.meta_label)
        self.tags_label = CaptionLabel("", hero)
        self.tags_label.setWordWrap(True)
        self.tags_label.setTextFormat(Qt.TextFormat.PlainText)
        style_with_palette(
            self.tags_label, lambda palette: f"QLabel {{ color: {palette.accent}; }}",
        )
        self.desc_label = BodyLabel("", hero)
        self.desc_label.setWordWrap(True)
        self.desc_label.setTextFormat(Qt.TextFormat.PlainText)
        set_secondary_text(self.desc_label)

        cta_row = QHBoxLayout()
        self.read_cta_btn = PrimaryPushButton("Đọc từ đầu", hero)
        self.bookmark_btn = PushButton("Lưu tủ truyện", hero)
        self.read_cta_btn.setEnabled(False)
        self.bookmark_btn.setEnabled(False)
        cta_row.addWidget(self.read_cta_btn)
        cta_row.addWidget(self.bookmark_btn)
        cta_row.addStretch(1)

        info_col.addWidget(self.tags_label)
        info_col.addWidget(self.title_label)
        info_col.addWidget(self.meta_label)
        info_col.addWidget(self.desc_label)
        info_col.addLayout(cta_row)
        hero_layout.addLayout(info_col, 1)
        self._root.addWidget(hero)

        # Pivot tabs: Chapters vs Series Glossary
        self.pivot = Pivot(self._container)
        self.tab_stack = _DetailTabs(self._container)
        self.tab_stack.currentChanged.connect(self._sync_chapter_container_geometry)

        # Tab 1: Chapter list
        chapters_tab = QWidget(self.tab_stack)
        ch_layout = QVBoxLayout(chapters_tab)
        ch_layout.setContentsMargins(0, 8, 0, 0)
        ch_layout.setSpacing(8)

        lang_row = QHBoxLayout()
        lang_row.addWidget(StrongBodyLabel("Ngôn ngữ chương", chapters_tab))
        self.lang_filter_combo = ComboBox(chapters_tab)
        self.lang_filter_combo.setAccessibleName("Ngôn ngữ chương")
        lang_row.addWidget(self.lang_filter_combo)
        lang_row.addSpacing(14)
        lang_row.addWidget(StrongBodyLabel("Chiều đọc", chapters_tab))
        self.dir_combo = ComboBox(chapters_tab)
        self.dir_combo.setAccessibleName("Chiều đọc của truyện")
        self.dir_combo.addItem("Theo bộ truyện", userData="")
        self.dir_combo.addItem("RTL (Phải → Trái)", userData="rtl")
        self.dir_combo.addItem("LTR (Trái → Phải)", userData="ltr")
        lang_row.addWidget(self.dir_combo)
        lang_row.addStretch(1)
        ch_layout.addLayout(lang_row)

        self.chapters_status_label = CaptionLabel("", chapters_tab)
        self.chapters_status_label.setWordWrap(True)
        set_secondary_text(self.chapters_status_label)
        ch_layout.addWidget(self.chapters_status_label)

        self.chapters_host = QWidget(chapters_tab)
        self.chapters_list_layout = QVBoxLayout(self.chapters_host)
        self.chapters_list_layout.setContentsMargins(0, 0, 0, 0)
        self.chapters_list_layout.setSpacing(6)
        ch_layout.addWidget(self.chapters_host)

        self.load_more_btn = PushButton("Tải thêm chương", chapters_tab)
        self.load_more_btn.hide()
        self.load_more_btn.clicked.connect(self._on_load_more_chapters)
        ch_layout.addWidget(self.load_more_btn, alignment=Qt.AlignmentFlag.AlignCenter)
        ch_layout.addStretch(1)

        self._sync_language_filter_options((), "")

        # Tab 2: Series Glossary
        glossary_tab = QFrame(self.tab_stack)
        glossary_tab.setObjectName("glossaryPanel")
        gl_layout = QVBoxLayout(glossary_tab)
        gl_layout.setContentsMargins(14, 14, 14, 14)
        gl_layout.setSpacing(8)

        self.glossary_table = TableWidget(glossary_tab)
        self.glossary_table.setColumnCount(3)
        self.glossary_table.setHorizontalHeaderLabels(["Nguyên văn", "Tiếng Việt", "Loại"])
        self.glossary_table.setAccessibleName("Từ điển truyện")
        self.glossary_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        glossary_header = self.glossary_table.horizontalHeader()
        glossary_header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        glossary_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.glossary_table.verticalHeader().hide()
        self.glossary_table.setMinimumHeight(220)
        gl_layout.addWidget(self.glossary_table)
        self.glossary_empty_label = CaptionLabel("Chưa có mục từ.", glossary_tab)
        set_secondary_text(self.glossary_empty_label)
        gl_layout.addWidget(self.glossary_empty_label)

        add_gl_row = QHBoxLayout()
        self.gl_src = LineEdit(glossary_tab)
        self.gl_src.setPlaceholderText("Nguyên văn")
        self.gl_src.setAccessibleName("Nguyên văn")
        self.gl_vi = LineEdit(glossary_tab)
        self.gl_vi.setPlaceholderText("Nghĩa tiếng Việt")
        self.gl_vi.setAccessibleName("Nghĩa tiếng Việt")
        self.gl_kind = ComboBox(glossary_tab)
        self.gl_kind.setAccessibleName("Loại từ")
        for category, label in _GLOSSARY_LABELS.items():
            self.gl_kind.addItem(label, userData=category)
        self.gl_add_btn = PrimaryPushButton("Lưu mục từ", glossary_tab)
        add_gl_row.addWidget(self.gl_src, 1)
        add_gl_row.addWidget(self.gl_vi, 1)
        add_gl_row.addWidget(self.gl_kind)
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
            text="Từ điển",
            onClick=lambda: self.tab_stack.setCurrentWidget(glossary_tab),
        )
        self.pivot.setCurrentItem("chapters")

        self._root.addWidget(self.pivot)
        self._root.addWidget(self.tab_stack, 1)

        self.setWidget(self._container)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        style_with_palette(self, _surface_style)

        self._cover_loader.cover_loaded.connect(self._on_cover_loaded)
        self.lang_filter_combo.currentIndexChanged.connect(self._on_lang_filter_changed)
        self.dir_combo.currentIndexChanged.connect(self._on_dir_changed)
        self.bookmark_btn.clicked.connect(self._on_bookmark_clicked)
        self.read_cta_btn.clicked.connect(self._on_read_cta_clicked)
        self.gl_add_btn.clicked.connect(self._on_add_glossary_clicked)
        self.gl_vi.returnPressed.connect(self._on_add_glossary_clicked)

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
        width, height = self.cover_label.width(), self.cover_label.height()
        x = (scaled.width() - width) // 2
        y = (scaled.height() - height) // 2
        self.cover_label.setPixmap(scaled.copy(x, y, width, height))

    def _on_lang_filter_changed(self, _idx: int) -> None:
        lang = str(self.lang_filter_combo.currentData() or "")
        self._store.dispatch(FilterDetailLanguageIntent(lang))

    def _on_bookmark_clicked(self) -> None:
        detail = self._store.state.selected_detail
        if detail is not None:
            self._store.dispatch(ToggleBookmarkIntent(detail.series))

    def _on_read_cta_clicked(self) -> None:
        detail = self._store.state.selected_detail
        if detail is None or self._store.state.detail_loading:
            return
        readable = [v for group in self._all_groups for v in group.variants if v.is_readable]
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
            if self._on_resume is not None:
                self._on_resume(detail.progress)
                return
            if self._store.state.detail_language_filter:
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
        entries = self._on_add_glossary(
            self._current_series_id,
            GlossaryEntry(
                src=src, vi=vi, category=GlossaryCategory(self.gl_kind.currentData()), origin="user"
            ),
        )
        self.gl_src.clear()
        self.gl_vi.clear()
        self._populate_glossary_table(entries)

    def _populate_glossary_table(self, entries: tuple[GlossaryEntry, ...]) -> None:
        if entries == self._glossary_entries:
            return
        self._glossary_entries = entries
        self.glossary_empty_label.setVisible(not entries)
        self.glossary_table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            self.glossary_table.setItem(row, 0, QTableWidgetItem(entry.src))
            self.glossary_table.setItem(row, 1, QTableWidgetItem(entry.vi))
            self.glossary_table.setItem(row, 2, QTableWidgetItem(_GLOSSARY_LABELS[entry.category]))

    def render_state(self, state: AppState) -> None:
        if state.detail_loading or state.chapter_loading:
            self.progress_ring.show()
        else:
            self.progress_ring.hide()

        detail = state.selected_detail
        self._hero.setVisible(detail is not None)
        self.pivot.setVisible(detail is not None)
        self.tab_stack.setVisible(detail is not None)
        self.detail_status_label.setVisible(detail is None and state.screen == AppScreen.DETAIL)
        if detail is None:
            self.detail_status_label.setText(
                "Đang mở truyện…" if state.detail_loading
                else state.last_error or "Không có thông tin truyện."
            )
            return

        series = detail.series
        changed_series = series.series_id != self._current_series_id
        if changed_series:
            self.pivot.setCurrentItem("chapters")
            self.tab_stack.setCurrentIndex(0)
            self.verticalScrollBar().setValue(0)
            self.gl_src.clear()
            self.gl_vi.clear()
        self._current_series_id = series.series_id
        self.title_label.setText(series.title)
        language = series.original_language
        language_label = _LANG_LABELS.get(language, language.upper())
        facts = (series.author, str(series.year or ""), language_label)
        self.meta_label.setText(
            "  ·  ".join(part for part in facts if part)
        )
        self.tags_label.setText("  ·  ".join(series.tags[:5]))
        self.tags_label.setVisible(bool(series.tags))
        description = series.description.strip()
        self.desc_label.setText(
            description[:320].rstrip() + "…" if len(description) > 320 else description
        )
        self.desc_label.setToolTip(description if len(description) > 320 else "")
        self.desc_label.setVisible(bool(description))
        self.bookmark_btn.setText("♥ Đã lưu" if detail.is_bookmarked else "♡ Lưu tủ truyện")
        self.bookmark_btn.setEnabled(not state.detail_loading)

        progress = detail.progress
        can_resume = progress is not None and (
            any(c.is_readable and c.chapter_id == progress.chapter_id for c in detail.chapters)
            or self._on_resume is not None
            or bool(state.detail_language_filter)
        )
        if can_resume:
            self.read_cta_btn.setText(
                f"Đọc tiếp · Trang {progress.page_index + 1}"
            )
            self.read_cta_btn.setToolTip(progress.chapter_label)
        else:
            self.read_cta_btn.setText("Đọc từ đầu")
            self.read_cta_btn.setToolTip("")

        if series.cover_url != self._cover_url:
            self._cover_url = series.cover_url
            self.cover_label.setText("Ảnh bìa")
            if series.cover_url:
                cached = self._cover_loader.get_or_fetch(series.cover_url)
                if cached is not None:
                    self._set_cover_pixmap(cached)

        self._sync_language_filter_options(
            series.available_languages, state.detail_language_filter
        )
        self.read_cta_btn.setEnabled(
            not state.detail_loading and (can_resume or any(c.is_readable for c in detail.chapters))
        )
        self.chapters_host.setEnabled(not state.detail_loading)
        self.gl_add_btn.setEnabled(not state.detail_loading)

        dir_idx = self.dir_combo.findData(state.series_direction_override)
        if dir_idx >= 0 and self.dir_combo.currentIndex() != dir_idx:
            self.dir_combo.blockSignals(True)
            self.dir_combo.setCurrentIndex(dir_idx)
            self.dir_combo.blockSignals(False)

        if changed_series or state.screen == AppScreen.DETAIL:
            self._populate_glossary_table(self._get_glossary(series.series_id))
        refresh_metadata = progress != self._progress
        self._progress = progress
        self._render_chapters(detail.chapters, series=series)
        if refresh_metadata:
            for combo, label in zip(self._chapter_combos, self._chapter_meta_labels, strict=True):
                self._update_chapter_metadata(combo, label)

    def _sync_language_filter_options(
        self, available_languages: tuple[str, ...], active_filter: str
    ) -> None:
        raw_codes = (
            list(available_languages)
            if available_languages
            else ["vi", "en", "ja", "zh", "ko"]
        )
        active = active_filter.strip().lower()
        if active:
            raw_codes.append(active)

        unique_codes = {c.strip().lower() for c in raw_codes if c and c.strip()}
        order_map = {code: idx for idx, code in enumerate(_PREFERRED_LANG_ORDER)}
        ordered = tuple(
            sorted(unique_codes, key=lambda c: (order_map.get(c, len(order_map)), c))
        )

        if ordered != self._last_lang_options or self.lang_filter_combo.count() == 0:
            self._last_lang_options = ordered
            self.lang_filter_combo.blockSignals(True)
            self.lang_filter_combo.clear()
            self.lang_filter_combo.addItem("Tất cả ngôn ngữ", userData="")
            for code in ordered:
                label = _LANG_LABELS.get(code, f"{code.upper()} ({code})")
                self.lang_filter_combo.addItem(label, userData=code)
            self.lang_filter_combo.blockSignals(False)

        lang_idx = self.lang_filter_combo.findData(active)
        if lang_idx < 0:
            lang_idx = 0
        if self.lang_filter_combo.currentIndex() != lang_idx:
            self.lang_filter_combo.blockSignals(True)
            self.lang_filter_combo.setCurrentIndex(lang_idx)
            self.lang_filter_combo.blockSignals(False)

    def _render_chapters(self, chapters: tuple[ChapterInfo, ...], *, series: MangaSeries) -> None:
        sig = (series.series_id, chapters)
        if sig == self._last_chapter_sig:
            return
        self._last_chapter_sig = sig
        self._all_chapters = chapters
        groups = group_chapters_with_variants(chapters)
        self._all_groups = groups
        self._current_series = series
        self._rendered_chapter_count = 0
        self._chapter_buttons.clear()
        self._chapter_combos.clear()
        self._chapter_meta_labels.clear()

        while self.chapters_list_layout.count():
            item = self.chapters_list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        initial_end = min(_CHAPTER_PAGE_SIZE, len(groups))
        self._append_chapter_cards(0, initial_end)
        self._update_chapter_footer()
        self._sync_chapter_container_geometry()

    def _sync_chapter_container_geometry(self) -> None:
        self.chapters_host.updateGeometry()
        self.tab_stack.updateGeometry()
        self._container.adjustSize()

    def _update_chapter_metadata(self, combo: ComboBox, label: CaptionLabel) -> None:
        variant = combo.currentData()
        if not isinstance(variant, ChapterInfo):
            return
        if variant.external_url:
            pages = "Trang ngoài"
        elif variant.pages_count > 0:
            pages = f"{variant.pages_count} trang"
        else:
            pages = "Chưa có trang"
        variants = f"{combo.count()} phiên bản" if combo.count() > 1 else ""
        position = ""
        if self._progress is not None and self._progress.chapter_id == variant.chapter_id:
            position = f"Đã đọc đến trang {self._progress.page_index + 1}"
        label.setText(" · ".join(part for part in (pages, variants, position) if part))

    @staticmethod
    def _set_chapter_action(button: PushButton, chapter: ChapterInfo) -> None:
        text = "Đọc"
        if not chapter.is_readable:
            text = "Trang ngoài" if chapter.external_url else "Chưa có trang"
        button.setText(text)
        button.setEnabled(chapter.is_readable)
        button.setToolTip(chapter.external_url)

    def _append_chapter_cards(self, start: int, end: int) -> None:
        series = self._current_series
        for group in self._all_groups[start:end]:
            card = QFrame(self.chapters_host)
            card.setObjectName("chapterRow")
            card.setMinimumHeight(64)
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            row = QHBoxLayout(card)
            row.setContentsMargins(14, 10, 14, 10)
            row.setSpacing(10)

            title_lbl = StrongBodyLabel(group.display_label, card)
            title_lbl.setTextFormat(Qt.TextFormat.PlainText)
            title_lbl.setWordWrap(True)
            meta_lbl = CaptionLabel("", card)
            meta_lbl.setWordWrap(True)
            set_secondary_text(meta_lbl)

            variant_combo = ComboBox(card)
            variant_combo.setAccessibleName(f"Phiên bản {group.display_label}")
            variant_combo.setFixedWidth(184)
            for v in group.variants:
                variant_combo.addItem(format_chapter_variant_label(v), userData=v)
            if self._progress is not None:
                for i, variant in enumerate(group.variants):
                    if variant.chapter_id == self._progress.chapter_id:
                        variant_combo.setCurrentIndex(i)
                        break

            initial_ch = variant_combo.currentData()
            btn = PrimaryPushButton("Đọc", card)
            btn.setAccessibleDescription(group.display_label)
            self._set_chapter_action(btn, initial_ch)
            self._update_chapter_metadata(variant_combo, meta_lbl)

            def _on_variant_changed(
                _idx: int,
                combo: ComboBox = variant_combo,
                m_lbl: CaptionLabel = meta_lbl,
                read_btn: PushButton = btn,
            ) -> None:
                chosen = combo.currentData()
                if not isinstance(chosen, ChapterInfo):
                    return
                self._update_chapter_metadata(combo, m_lbl)
                self._set_chapter_action(read_btn, chosen)

            def _on_read_clicked(
                _checked: bool = False,
                combo: ComboBox = variant_combo,
                fallback: ChapterInfo = initial_ch,
                ser=series,
            ) -> None:
                chosen = combo.currentData()
                target = chosen if isinstance(chosen, ChapterInfo) else fallback
                if target.is_readable:
                    self._store.dispatch(OpenRemoteChapterIntent(target, series=ser))

            variant_combo.currentIndexChanged.connect(_on_variant_changed)
            btn.clicked.connect(_on_read_clicked)
            self._chapter_combos.append(variant_combo)
            self._chapter_buttons.append(btn)
            self._chapter_meta_labels.append(meta_lbl)

            col = QVBoxLayout()
            col.setSpacing(2)
            col.addWidget(title_lbl)
            col.addWidget(meta_lbl)
            row.addLayout(col, 1)
            row.addWidget(variant_combo)
            row.addWidget(btn)
            self.chapters_list_layout.addWidget(card)
        self._rendered_chapter_count = end

    def _update_chapter_footer(self) -> None:
        total = len(self._all_groups)
        total_variants = len(self._all_chapters)
        if total == 0:
            self.chapters_status_label.setText(
                "Không có chương đọc trực tiếp cho bộ lọc hiện tại. "
                "Thử chuyển sang 'Tất cả ngôn ngữ'."
            )
            self.load_more_btn.hide()
            return

        self.chapters_status_label.setText(
            f"Hiển thị {self._rendered_chapter_count} / {total} chương · {total_variants} phiên bản"
        )
        remaining = total - self._rendered_chapter_count
        if remaining > 0:
            self.load_more_btn.setText(
                f"Tải thêm chương ({self._rendered_chapter_count}/{total})"
            )
            self.load_more_btn.show()
        else:
            self.load_more_btn.hide()

    def _on_load_more_chapters(self) -> None:
        next_end = min(
            self._rendered_chapter_count + _CHAPTER_PAGE_SIZE, len(self._all_groups)
        )
        if next_end > self._rendered_chapter_count:
            self._append_chapter_cards(self._rendered_chapter_count, next_end)
            self._update_chapter_footer()
            self._sync_chapter_container_geometry()
