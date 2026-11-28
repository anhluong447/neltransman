"""MangaDex-style series detail interface with chapter list and glossary tab."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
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
from nelmantrans.presentation.theme import set_secondary_text, style_with_palette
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
        self._chapter_combos: list[ComboBox] = []
        self._last_chapter_sig: tuple[object, ...] | None = None
        self._last_lang_options: tuple[str, ...] = ()
        self._all_chapters: tuple[ChapterInfo, ...] = ()
        self._all_groups: tuple[ChapterVariantGroup, ...] = ()
        self._rendered_chapter_count: int = 0
        self._current_series = None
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
        style_with_palette(
            self.cover_label, lambda palette: (
                f"QLabel {{ background-color: {palette.elevated_bg}; border-radius: 8px; }}"
            ),
        )
        hero_layout.addWidget(self.cover_label)

        info_col = QVBoxLayout()
        info_col.setSpacing(8)
        self.title_label = TitleLabel("Chọn một bộ truyện", hero)
        self.title_label.setWordWrap(True)
        self.meta_label = CaptionLabel("", hero)
        set_secondary_text(self.meta_label)
        self.tags_label = CaptionLabel("", hero)
        self.tags_label.setWordWrap(True)
        style_with_palette(
            self.tags_label, lambda palette: f"QLabel {{ color: {palette.accent}; }}",
        )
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
        self.enableTransparentBackground()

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

        self._sync_language_filter_options(
            series.available_languages, state.detail_language_filter
        )
        self.read_cta_btn.setEnabled(any(c.is_readable for c in detail.chapters))

        dir_idx = self.dir_combo.findData(state.series_direction_override)
        if dir_idx >= 0 and self.dir_combo.currentIndex() != dir_idx:
            self.dir_combo.blockSignals(True)
            self.dir_combo.setCurrentIndex(dir_idx)
            self.dir_combo.blockSignals(False)

        self._populate_glossary_table(self._get_glossary(series.series_id))
        self._render_chapters(detail.chapters, series=series)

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

    def _render_chapters(self, chapters: tuple[ChapterInfo, ...], *, series=None) -> None:
        groups = group_chapters_with_variants(chapters)
        sig = tuple(
            (g.chapter_number, tuple((v.chapter_id, v.is_readable) for v in g.variants))
            for g in groups
        )
        if sig == self._last_chapter_sig:
            return
        self._last_chapter_sig = sig
        self._all_chapters = chapters
        self._all_groups = groups
        self._current_series = series
        self._rendered_chapter_count = 0
        self._chapter_buttons.clear()
        self._chapter_combos.clear()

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

    def _append_chapter_cards(self, start: int, end: int) -> None:
        series = self._current_series
        for group in self._all_groups[start:end]:
            card = CardWidget(self.chapters_host)
            card.setMinimumHeight(60)
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            row = QHBoxLayout(card)
            row.setContentsMargins(14, 10, 14, 10)
            row.setSpacing(10)

            title_lbl = StrongBodyLabel(group.display_label, card)
            variant_count = len(group.variants)
            initial_ch = group.variants[0]

            def _meta_text(ch: ChapterInfo, total_v: int = variant_count) -> str:
                grp = ch.scanlation_group or "MangaDex"
                return (
                    f"[{ch.language.upper()}] • {grp} • {ch.pages_count} trang"
                    f" • {total_v} bản dịch"
                )

            meta_lbl = CaptionLabel(_meta_text(initial_ch), card)
            set_secondary_text(meta_lbl)

            variant_combo = ComboBox(card)
            variant_combo.setMinimumWidth(210)
            for v in group.variants:
                variant_combo.addItem(format_chapter_variant_label(v), userData=v)

            btn = PushButton("Đọc" if initial_ch.is_readable else "Ngoài MangaDex", card)
            btn.setEnabled(initial_ch.is_readable)

            def _on_variant_changed(
                _idx: int,
                combo: ComboBox = variant_combo,
                m_lbl: CaptionLabel = meta_lbl,
                read_btn: PushButton = btn,
            ) -> None:
                chosen = combo.currentData()
                if not isinstance(chosen, ChapterInfo):
                    return
                m_lbl.setText(_meta_text(chosen))
                read_btn.setText("Đọc" if chosen.is_readable else "Ngoài MangaDex")
                read_btn.setEnabled(chosen.is_readable)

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
                "Không có chương đọc trực tiếp trên MangaDex cho bộ lọc hiện tại. "
                "Thử chuyển sang 'Tất cả ngôn ngữ'."
            )
            self.load_more_btn.hide()
            return

        self.chapters_status_label.setText(
            f"Hiển thị {self._rendered_chapter_count} / {total} tập ({total_variants} bản dịch)"
        )
        remaining = total - self._rendered_chapter_count
        if remaining > 0:
            self.load_more_btn.setText(
                f"Tải thêm tập ({self._rendered_chapter_count}/{total})"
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
