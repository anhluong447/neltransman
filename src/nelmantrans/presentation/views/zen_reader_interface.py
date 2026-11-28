"""Zen Manga Reader interface with easy-to-wake HUD, arrow key navigation, and corner loader."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QFocusEvent, QKeyEvent, QKeySequence, QMouseEvent, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    IndeterminateProgressRing,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    TableWidget,
)

from nelmantrans.domain.models import GlossaryCategory, GlossaryEntry
from nelmantrans.presentation.app.state import ThemeMode
from nelmantrans.presentation.reader.effects import ReaderEffect, ShowToastEffect
from nelmantrans.presentation.reader.intents import (
    NavigateToPageIntent,
    NextPageIntent,
    PrevPageIntent,
    RetranslateCurrentPageIntent,
    SetPeekOriginalIntent,
    SwitchModeIntent,
    UpsertGlossaryIntent,
)
from nelmantrans.presentation.reader.state import (
    PageStatus,
    PageViewModel,
    ReaderMode,
    ReaderState,
)
from nelmantrans.presentation.reader.store import ReaderStore
from nelmantrans.presentation.theme import ThemePalette, style_with_palette
from nelmantrans.presentation.views.reader_window import FadePageCanvas


def _hud_style(palette: ThemePalette) -> str:
    return (
        f"QFrame {{ background-color: {palette.card_bg}; "
        f"border: 1px solid {palette.border_subtle}; border-radius: 10px; }}"
    )


class ZenFadeCanvas(FadePageCanvas):
    """FadePageCanvas configured with full mouse tracking for parent HUD wake."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        image_resolver: Callable[[str, bool], bytes | None] | None = None,
    ) -> None:
        super().__init__(parent, image_resolver=image_resolver)
        style_with_palette(
            self.base_label, lambda palette: f"QLabel {{ background: {palette.zen_bg}; }}",
        )
        self._page_vm: PageViewModel | None = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def set_page(self, page: PageViewModel, *, peek_original: bool) -> None:
        self._page_vm = page
        super().set_page(page, peek_original=peek_original)


class _ReaderScrollArea(QScrollArea):
    """Scroll area that never steals Left/Right/PageUp/PageDown/Space from the reader."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.viewport().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (
            Qt.Key.Key_Left,
            Qt.Key.Key_Right,
            Qt.Key.Key_PageUp,
            Qt.Key.Key_PageDown,
            Qt.Key.Key_Space,
            Qt.Key.Key_Home,
            Qt.Key.Key_End,
        ):
            event.ignore()
            return
        super().keyPressEvent(event)


class ZenReaderInterface(QWidget):
    """Distraction-free Zen Manga Reader with responsive HUD, arrow nav, and corner loader."""

    def __init__(
        self,
        store: ReaderStore,
        *,
        on_back: Callable[[], None],
        on_next_chapter: Callable[[], None],
        on_prev_chapter: Callable[[], None],
        on_toggle_theme: Callable[[], None] | None = None,
        hud_idle_ms: int = 3200,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("zenReaderInterface")
        self._store = store
        self._on_back = on_back
        self._on_next_chapter = on_next_chapter
        self._on_prev_chapter = on_prev_chapter
        self._hud_idle_ms = hud_idle_ms
        self._drawer_open = False
        self._last_glossary: tuple[GlossaryEntry, ...] = ()
        self._syncing_scroll = False
        self._scrolling_from_user = False
        self._last_rendered_index = -1
        self._last_rendered_mode: ReaderMode | None = None
        self._compact_hud: bool | None = None

        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        style_with_palette(
            self, lambda palette: (
                "#zenReaderInterface, #zenReaderViewport, #zenReaderPages "
                f"{{ background-color: {palette.zen_bg}; }}"
            ),
        )

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Scrollable manga viewport
        self.scroll_area = _ReaderScrollArea(self)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.viewport().setObjectName("zenReaderViewport")

        self.viewport_container = QWidget(self.scroll_area)
        self.viewport_container.setObjectName("zenReaderPages")
        self.viewport_container.setMouseTracking(True)
        self.viewport_container.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.viewport_layout = QVBoxLayout(self.viewport_container)
        self.viewport_layout.setContentsMargins(0, 0, 0, 0)
        self.viewport_layout.setSpacing(6)

        self._canvases: list[ZenFadeCanvas] = []
        self._page_row_widget = QWidget(self.viewport_container)
        self._page_row_widget.setMouseTracking(True)
        self._page_row_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._page_row_layout = QHBoxLayout(self._page_row_widget)
        self._page_row_layout.setContentsMargins(0, 0, 0, 0)
        self._page_row_layout.setSpacing(6)
        self.viewport_layout.addWidget(self._page_row_widget, 1)

        self.scroll_area.setWidget(self.viewport_container)
        outer.addWidget(self.scroll_area, 1)

        # Install eventFilter on viewport & containers so mouse/click/key events never get lost
        for watched in (
            self.scroll_area,
            self.scroll_area.viewport(),
            self.viewport_container,
            self._page_row_widget,
        ):
            watched.installEventFilter(self)

        # Optional collapsible Glossary / Info Drawer
        self.drawer_panel = QFrame(self)
        self.drawer_panel.setFixedWidth(340)
        style_with_palette(
            self.drawer_panel, lambda palette: (
                f"QFrame {{ background-color: {palette.card_bg}; "
                f"border-left: 1px solid {palette.border_subtle}; }}"
            ),
        )
        dr_layout = QVBoxLayout(self.drawer_panel)
        dr_layout.setContentsMargins(12, 56, 12, 12)
        dr_layout.setSpacing(8)
        dr_layout.addWidget(StrongBodyLabel("Glossary bộ truyện", self.drawer_panel))
        self.glossary_table = TableWidget(self.drawer_panel)
        self.glossary_table.setColumnCount(3)
        self.glossary_table.setHorizontalHeaderLabels(["Gốc", "Tiếng Việt", "Loại"])
        dr_layout.addWidget(self.glossary_table, 1)

        add_row = QHBoxLayout()
        self.gloss_src_input = LineEdit(self.drawer_panel)
        self.gloss_src_input.setPlaceholderText("Từ gốc...")
        self.gloss_vi_input = LineEdit(self.drawer_panel)
        self.gloss_vi_input.setPlaceholderText("Nghĩa Việt...")
        self.gloss_add_btn = PrimaryPushButton("Thêm", self.drawer_panel)
        self.gloss_add_btn.clicked.connect(self._on_add_glossary)
        add_row.addWidget(self.gloss_src_input)
        add_row.addWidget(self.gloss_vi_input)
        add_row.addWidget(self.gloss_add_btn)
        dr_layout.addLayout(add_row)
        self.drawer_panel.hide()
        outer.addWidget(self.drawer_panel)

        # Floating Top HUD Overlay (parented directly to self)
        self.top_hud = QFrame(self)
        self.top_hud.setMouseTracking(True)
        style_with_palette(self.top_hud, _hud_style)
        top_l = QHBoxLayout(self.top_hud)
        top_l.setContentsMargins(12, 8, 12, 8)
        top_l.setSpacing(8)

        self.back_btn = PushButton("◀ Quay lại", self.top_hud)
        self.back_btn.setToolTip("Quay lại")
        self.title_label = BodyLabel("NelManTrans", self.top_hud)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.title_label.setMinimumWidth(96)
        self.theme_btn = PushButton("☀", self.top_hud)
        self.theme_btn.setFixedWidth(38)
        self.theme_btn.setCheckable(True)
        style_with_palette(
            self.theme_btn, lambda palette: (
                f"QPushButton:focus {{ border: 2px solid {palette.accent}; }}"
            ),
        )
        self.theme_btn.setAccessibleName("Chế độ Đêm Sao")
        self.theme_btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.theme_btn.setVisible(on_toggle_theme is not None)
        if on_toggle_theme is not None:
            self.theme_btn.clicked.connect(on_toggle_theme)
            self._theme_enter = QShortcut(QKeySequence(Qt.Key.Key_Return), self.theme_btn)
            self._theme_enter.setKeys([
                QKeySequence(Qt.Key.Key_Return), QKeySequence(Qt.Key.Key_Enter),
            ])
            self._theme_enter.setContext(Qt.ShortcutContext.WidgetShortcut)
            self._theme_enter.activated.connect(self.theme_btn.click)
        self.prev_chapter_btn = PushButton("◀ Ch. trước", self.top_hud)
        self.next_chapter_btn = PushButton("Ch. sau ▶", self.top_hud)
        self.prev_chapter_btn.setToolTip("Chương trước")
        self.next_chapter_btn.setToolTip("Chương sau")
        self.mode_combo = ComboBox(self.top_hud)
        self.mode_combo.addItem("Single", userData=ReaderMode.SINGLE.value)
        self.mode_combo.addItem("Double", userData=ReaderMode.DOUBLE.value)
        self.mode_combo.addItem("Long Strip", userData=ReaderMode.LONG_STRIP.value)
        self.retranslate_btn = PushButton("Dịch lại Pro (R)", self.top_hud)
        self.retranslate_btn.setToolTip("Dịch lại bằng Pro (R)")
        self.drawer_btn = PushButton("Glossary", self.top_hud)
        self.drawer_btn.setToolTip("Mở từ điển (G)")

        for w in (
            self.back_btn,
            self.prev_chapter_btn,
            self.next_chapter_btn,
            self.mode_combo,
            self.retranslate_btn,
            self.drawer_btn,
        ):
            w.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        top_l.addWidget(self.back_btn)
        top_l.addWidget(self.theme_btn)
        top_l.addWidget(self.title_label, 1)
        top_l.addWidget(self.prev_chapter_btn)
        top_l.addWidget(self.next_chapter_btn)
        top_l.addWidget(self.mode_combo)
        top_l.addWidget(self.retranslate_btn)
        top_l.addWidget(self.drawer_btn)

        # Floating Bottom HUD Overlay
        self.bottom_hud = QFrame(self)
        self.bottom_hud.setMouseTracking(True)
        style_with_palette(self.bottom_hud, _hud_style)
        bot_l = QHBoxLayout(self.bottom_hud)
        bot_l.setContentsMargins(14, 8, 14, 8)
        bot_l.setSpacing(10)

        self.prev_page_btn = PushButton("◀", self.bottom_hud)
        self.page_slider = QSlider(Qt.Orientation.Horizontal, self.bottom_hud)
        self.page_slider.setMinimum(0)
        self.page_slider.setMaximum(0)
        self.next_page_btn = PushButton("▶", self.bottom_hud)
        self.status_label = CaptionLabel("0 / 0", self.bottom_hud)
        for w in (self.prev_page_btn, self.page_slider, self.next_page_btn):
            w.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        bot_l.addWidget(self.prev_page_btn)
        bot_l.addWidget(self.page_slider, 1)
        bot_l.addWidget(self.next_page_btn)
        bot_l.addWidget(self.status_label)

        # Corner Loading Pill (shown when user flips ahead to an untranslated page)
        self.corner_loading_pill = QFrame(self)
        self.corner_loading_pill.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        style_with_palette(
            self.corner_loading_pill, lambda palette: (
                f"QFrame {{ background-color: {palette.card_bg}; "
                f"border: 1px solid {palette.accent}; border-radius: 16px; }}"
            ),
        )
        pill_l = QHBoxLayout(self.corner_loading_pill)
        pill_l.setContentsMargins(12, 6, 14, 6)
        pill_l.setSpacing(8)
        self._corner_spinner = IndeterminateProgressRing(self.corner_loading_pill)
        self._corner_spinner.setFixedSize(16, 16)
        self.corner_loading_label = CaptionLabel("Đang dịch trang...", self.corner_loading_pill)
        pill_l.addWidget(self._corner_spinner)
        pill_l.addWidget(self.corner_loading_label)
        self.corner_loading_pill.hide()

        # Idle timer for auto-hiding floating HUD
        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.timeout.connect(self._hide_hud)

        # Connect signals -> MVI Intents
        self.back_btn.clicked.connect(self._on_back)
        self.prev_chapter_btn.clicked.connect(self._on_prev_chapter)
        self.next_chapter_btn.clicked.connect(self._on_next_chapter)
        self.prev_page_btn.clicked.connect(lambda: self._store.dispatch(PrevPageIntent()))
        self.next_page_btn.clicked.connect(lambda: self._store.dispatch(NextPageIntent()))
        self.retranslate_btn.clicked.connect(
            lambda: self._store.dispatch(RetranslateCurrentPageIntent())
        )
        self.drawer_btn.clicked.connect(self._toggle_drawer)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.page_slider.valueChanged.connect(self._on_slider_changed)
        self.scroll_area.verticalScrollBar().valueChanged.connect(self._on_long_strip_scrolled)

        self._unsub_state = self._store.subscribe(self.render_state, emit_current=True)
        self._unsub_effect = self._store.register_effect_handler(self._on_effect)
        self.show_hud()

    def render_theme(self, mode: ThemeMode) -> None:
        night = mode == ThemeMode.NIGHT
        self.theme_btn.setChecked(night)
        self.theme_btn.setText("☾" if night else "☀")
        self.theme_btn.setToolTip("Chuyển sang Vườn Mơ" if night else "Chuyển sang Đêm Sao")

    def focusNextPrevChild(self, next: bool) -> bool:  # noqa: A002, N802
        if next and self.hasFocus() and not self.theme_btn.isHidden():
            self.show_hud()
            self.theme_btn.setFocus(Qt.FocusReason.TabFocusReason)
            return True
        if not next and self.theme_btn.hasFocus():
            self.focus_reader()
            return True
        return super().focusNextPrevChild(next)

    def focus_reader(self) -> None:
        """Restore keyboard focus onto ZenReaderInterface so arrow keys and Space always work."""
        self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    def show_hud(self) -> None:
        self.top_hud.show()
        self.bottom_hud.show()
        self.top_hud.raise_()
        self.bottom_hud.raise_()
        if self.corner_loading_pill.isVisible():
            self.corner_loading_pill.raise_()
        self._position_huds()
        self._idle_timer.start(self._hud_idle_ms)

    def _hide_hud(self, *, force: bool = False) -> None:
        if not force and (
            self.top_hud.underMouse()
            or self.bottom_hud.underMouse()
            or self.theme_btn.hasFocus()
            or self._drawer_open
        ):
            self._idle_timer.start(self._hud_idle_ms)
            return
        self._idle_timer.stop()
        self.top_hud.hide()
        self.bottom_hud.hide()
        self._position_huds()

    def _toggle_hud(self) -> None:
        if self.top_hud.isVisible():
            self._hide_hud(force=True)
        else:
            self.show_hud()

    def _position_huds(self) -> None:
        avail_w = max(420, self.width() - (self.drawer_panel.width() if self._drawer_open else 0))
        margin = 18
        top_w = max(360, avail_w - 2 * margin)
        compact = top_w < 780
        if compact != self._compact_hud:
            self._compact_hud = compact
            self.back_btn.setText("←" if compact else "◀ Quay lại")
            self.prev_chapter_btn.setText("‹" if compact else "◀ Ch. trước")
            self.next_chapter_btn.setText("›" if compact else "Ch. sau ▶")
            self.retranslate_btn.setText("R" if compact else "Dịch lại Pro (R)")
            self.drawer_btn.setText("≡" if compact else "Glossary")
        self.top_hud.setGeometry(margin, 12, top_w, 48)
        bot_w = min(760, top_w)
        bot_x = max(margin, (avail_w - bot_w) // 2)
        self.bottom_hud.setGeometry(bot_x, max(64, self.height() - 56), bot_w, 44)
        self.corner_loading_pill.adjustSize()
        pill_w = max(160, self.corner_loading_pill.sizeHint().width())
        pill_h = max(32, self.corner_loading_pill.sizeHint().height())
        pill_y = 68 if self.top_hud.isVisible() else 16
        self.corner_loading_pill.setGeometry(
            max(margin, avail_w - pill_w - margin), pill_y, pill_w, pill_h
        )

    def _toggle_drawer(self) -> None:
        self._drawer_open = not self._drawer_open
        self.drawer_panel.setVisible(self._drawer_open)
        self._position_huds()
        if not self._drawer_open:
            self.focus_reader()

    def _on_mode_changed(self, idx: int) -> None:
        raw = self.mode_combo.itemData(idx)
        if isinstance(raw, str):
            try:
                self._store.dispatch(SwitchModeIntent(ReaderMode(raw)))
            except ValueError:
                pass
        self.focus_reader()

    def _on_slider_changed(self, value: int) -> None:
        if value != self._store.state.current_index:
            self._store.dispatch(NavigateToPageIntent(value))

    def _on_add_glossary(self) -> None:
        src = self.gloss_src_input.text().strip()
        vi = self.gloss_vi_input.text().strip()
        if not src or not vi:
            return
        self.gloss_src_input.clear()
        self.gloss_vi_input.clear()
        self._store.dispatch(
            UpsertGlossaryIntent(
                GlossaryEntry(
                    src=src, vi=vi, category=GlossaryCategory.TERM, origin="user"
                )
            )
        )

    def _on_long_strip_scrolled(self, value: int) -> None:
        if self._syncing_scroll or self._store.state.mode != ReaderMode.LONG_STRIP:
            return
        if not self._canvases:
            return
        mid_y = value + max(1, self.scroll_area.viewport().height()) // 2
        best_idx = self._store.state.current_index
        best_dist: float | None = None
        for canvas in self._canvases:
            vm = canvas._page_vm
            if vm is None:
                continue
            top = canvas.y()
            bot = top + canvas.height()
            if top <= mid_y <= bot:
                best_idx = vm.page_index
                break
            dist = abs(mid_y - (top + canvas.height() / 2.0))
            if best_dist is None or dist < best_dist:
                best_dist = dist
                best_idx = vm.page_index
        if best_idx != self._store.state.current_index:
            self._scrolling_from_user = True
            try:
                self._store.dispatch(NavigateToPageIntent(best_idx))
            finally:
                self._scrolling_from_user = False

    def _on_effect(self, effect: ReaderEffect) -> None:
        if isinstance(effect, ShowToastEffect):
            InfoBar.info(
                title="Trình đọc",
                content=effect.message,
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2600,
                parent=self,
            )

    def _ensure_canvas_count(self, count: int, *, vertical: bool) -> None:
        while len(self._canvases) < count:
            canvas = ZenFadeCanvas(
                self._page_row_widget,
                image_resolver=lambda h, tr: self._store.get_page_bytes(h, translated=tr),
            )
            canvas.installEventFilter(self)
            self._canvases.append(canvas)
        while len(self._canvases) > count:
            c = self._canvases.pop()
            c.removeEventFilter(self)
            c.setParent(None)
            c.deleteLater()

        while self._page_row_layout.count():
            self._page_row_layout.takeAt(0)
        while self.viewport_layout.count() > 1:
            self.viewport_layout.takeAt(1)

        if vertical:
            self._page_row_widget.hide()
            for canvas in self._canvases:
                canvas.setMinimumHeight(760)
                self.viewport_layout.addWidget(canvas)
                canvas.show()
            self.viewport_container.adjustSize()
        else:
            self._page_row_widget.show()
            for canvas in self._canvases:
                canvas.setMinimumHeight(0)
                self._page_row_layout.addWidget(canvas, 1)
                canvas.show()

    def render_state(self, state: ReaderState) -> None:
        title = f"{state.series_title} — {state.chapter_label}".strip(" —")
        self.title_label.setText(title)
        self.title_label.setToolTip(title)
        cur = state.current_page
        status_txt = cur.status.value if cur is not None else "idle"
        peek_txt = " [GỐC]" if state.peek_original else ""
        bg_translating = any(
            p.status == PageStatus.TRANSLATING for p in state.pages
        )
        bg_suffix = " • Đang nạp ngầm..." if bg_translating and status_txt == "ready" else ""
        self.status_label.setText(
            f"Trang {state.current_index + 1 if state.total_pages else 0}/{state.total_pages}"
            f" ({status_txt}){peek_txt}{bg_suffix}"
        )

        # Corner loading indicator whenever visible page is still translating
        pending_visible = next(
            (
                p
                for p in state.visible_pages
                if p.status in (PageStatus.IDLE, PageStatus.TRANSLATING)
            ),
            None,
        )
        if pending_visible is not None:
            self.corner_loading_label.setText(
                f"Đang dịch trang {pending_visible.page_index + 1}..."
            )
            self.corner_loading_pill.show()
            self.corner_loading_pill.raise_()
            self._position_huds()
        else:
            self.corner_loading_pill.hide()

        self.page_slider.blockSignals(True)
        self.page_slider.setMaximum(max(0, state.total_pages - 1))
        self.page_slider.setValue(state.current_index)
        self.page_slider.blockSignals(False)

        mode_idx = self.mode_combo.findData(state.mode.value)
        if mode_idx >= 0 and self.mode_combo.currentIndex() != mode_idx:
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentIndex(mode_idx)
            self.mode_combo.blockSignals(False)

        visible = state.visible_pages
        if state.mode == ReaderMode.LONG_STRIP:
            self._ensure_canvas_count(len(visible), vertical=True)
            for canvas, page in zip(self._canvases, visible, strict=True):
                canvas.set_page(page, peek_original=state.peek_original)
            if (
                not self._scrolling_from_user
                and (
                    state.current_index != self._last_rendered_index
                    or self._last_rendered_mode != ReaderMode.LONG_STRIP
                )
                and 0 <= state.current_index < len(self._canvases)
            ):
                self._syncing_scroll = True
                try:
                    target_canvas = self._canvases[state.current_index]
                    self.scroll_area.verticalScrollBar().setValue(max(0, target_canvas.y()))
                finally:
                    self._syncing_scroll = False
        elif state.mode == ReaderMode.DOUBLE:
            ordered = (
                tuple(reversed(visible))
                if state.reading_direction.strip().lower() == "rtl"
                else visible
            )
            self._ensure_canvas_count(len(ordered), vertical=False)
            for canvas, page in zip(self._canvases, ordered, strict=True):
                canvas.set_page(page, peek_original=state.peek_original)
        else:
            self._ensure_canvas_count(len(visible), vertical=False)
            for canvas, page in zip(self._canvases, visible, strict=True):
                canvas.set_page(page, peek_original=state.peek_original)

        self._last_rendered_index = state.current_index
        self._last_rendered_mode = state.mode

        if state.glossary != self._last_glossary:
            self._last_glossary = state.glossary
            self.glossary_table.setRowCount(len(state.glossary))
            for row, entry in enumerate(state.glossary):
                self.glossary_table.setItem(row, 0, QTableWidgetItem(entry.src))
                self.glossary_table.setItem(row, 1, QTableWidgetItem(entry.vi))
                self.glossary_table.setItem(row, 2, QTableWidgetItem(entry.category.value))

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        etype = event.type()
        if etype in (QEvent.Type.MouseMove, QEvent.Type.HoverMove):
            self.show_hud()
            return False
        if etype == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
            if event.button() == Qt.MouseButton.LeftButton:
                self.focus_reader()
                self._toggle_hud()
                return True
        if etype == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            if not isinstance(self.window().focusWidget(), QLineEdit):
                if self._handle_reader_key_press(event):
                    return True
        if etype == QEvent.Type.KeyRelease and isinstance(event, QKeyEvent):
            if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
                if not isinstance(self.window().focusWidget(), QLineEdit):
                    self._store.dispatch(SetPeekOriginalIntent(False))
                    event.accept()
                    return True
        return super().eventFilter(obj, event)

    def _handle_reader_key_press(self, event: QKeyEvent) -> bool:
        key = event.key()
        if key == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._store.dispatch(SetPeekOriginalIntent(True))
            event.accept()
            return True
        if key in (Qt.Key.Key_Right, Qt.Key.Key_PageDown):
            self._store.dispatch(NextPageIntent())
            event.accept()
            return True
        if key in (Qt.Key.Key_Left, Qt.Key.Key_PageUp):
            self._store.dispatch(PrevPageIntent())
            event.accept()
            return True
        if key == Qt.Key.Key_Home:
            self._store.dispatch(NavigateToPageIntent(0))
            event.accept()
            return True
        if key == Qt.Key.Key_End and self._store.state.total_pages > 0:
            self._store.dispatch(NavigateToPageIntent(self._store.state.total_pages - 1))
            event.accept()
            return True
        if key in (Qt.Key.Key_Tab, Qt.Key.Key_G):
            if key == Qt.Key.Key_Tab and self.hasFocus() and not self.theme_btn.isHidden():
                self.focusNextPrevChild(True)
                event.accept()
                return True
            self._toggle_drawer()
            event.accept()
            return True
        if key == Qt.Key.Key_R:
            self._store.dispatch(RetranslateCurrentPageIntent())
            event.accept()
            return True
        if key == Qt.Key.Key_Escape:
            if self._drawer_open:
                self._toggle_drawer()
                event.accept()
                return True
            self._on_back()
            event.accept()
            return True
        if key == Qt.Key.Key_F11:
            win = self.window()
            if win.isFullScreen():
                win.showNormal()
            else:
                win.showFullScreen()
            event.accept()
            return True
        return False

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.show_hud()
        self.focus_reader()
        self._position_huds()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self.show_hud()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.focus_reader()
            self._toggle_hud()
            event.accept()
            return
        super().mousePressEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._position_huds()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._idle_timer.stop()
        super().hideEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self._handle_reader_key_press(event):
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._store.dispatch(SetPeekOriginalIntent(False))
            event.accept()
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:  # noqa: N802
        if self._store.state.peek_original:
            self._store.dispatch(SetPeekOriginalIntent(False))
        super().focusOutEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._idle_timer.stop()
        self._unsub_state()
        self._unsub_effect()
        super().closeEvent(event)
