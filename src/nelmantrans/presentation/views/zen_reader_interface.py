"""Zen Manga Reader interface with auto-hiding floating HUD and click-on-bubble Flyout."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QFocusEvent, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QScrollArea,
    QSlider,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    Flyout,
    FlyoutAnimationType,
    FlyoutViewBase,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    TableWidget,
)

from nelmantrans.domain.geometry import find_box_at_point, widget_point_to_image_point
from nelmantrans.domain.models import GlossaryCategory, GlossaryEntry
from nelmantrans.presentation.reader.effects import ReaderEffect, ShowToastEffect
from nelmantrans.presentation.reader.intents import (
    EditBoxIntent,
    NavigateToPageIntent,
    NextPageIntent,
    PrevPageIntent,
    RetranslateCurrentPageIntent,
    RetranslatePageIntent,
    SetPeekOriginalIntent,
    SwitchModeIntent,
    UpsertGlossaryIntent,
)
from nelmantrans.presentation.reader.state import PageViewModel, ReaderMode, ReaderState
from nelmantrans.presentation.reader.store import ReaderStore
from nelmantrans.presentation.theme import PALETTE
from nelmantrans.presentation.views.reader_window import FadePageCanvas


class ZenFadeCanvas(FadePageCanvas):
    """FadePageCanvas with accurate letterboxed click-to-bubble hit-testing."""

    bubble_clicked = Signal(int, int, QPoint)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        image_resolver: Callable[[str, bool], bytes | None] | None = None,
    ) -> None:
        super().__init__(parent, image_resolver=image_resolver)
        self._page_vm: PageViewModel | None = None
        self.setMouseTracking(True)

    def set_page(self, page: PageViewModel, *, peek_original: bool) -> None:
        self._page_vm = page
        super().set_page(page, peek_original=peek_original)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._page_vm is not None
            and self._page_vm.detected_boxes
        ):
            img_w, img_h = self._page_vm.image_size
            if img_w <= 0 or img_h <= 0:
                if not self._orig_pixmap.isNull():
                    img_w = self._orig_pixmap.width()
                    img_h = self._orig_pixmap.height()
            pos = event.position()
            mapped = widget_point_to_image_point(
                pos.x(), pos.y(), self.width(), self.height(), img_w, img_h
            )
            if mapped is not None:
                hit = find_box_at_point(self._page_vm.detected_boxes, mapped[0], mapped[1])
                if hit is not None:
                    self.bubble_clicked.emit(
                        self._page_vm.page_index,
                        hit.id,
                        event.globalPosition().toPoint(),
                    )
                    event.accept()
                    return
        super().mousePressEvent(event)


class _BubbleEditFlyoutView(FlyoutViewBase):
    """Lightweight Fluent flyout content for editing a clicked bubble inline."""

    def __init__(
        self,
        *,
        box_id: int,
        src_text: str,
        vi_text: str,
        on_save: Callable[[str], None],
        on_retranslate: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setFixedWidth(320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        layout.addWidget(StrongBodyLabel(f"Chỉnh sửa khung [{box_id}]", self))
        if src_text:
            src_lbl = CaptionLabel(f"Gốc: {src_text}", self)
            src_lbl.setWordWrap(True)
            src_lbl.setStyleSheet(f"color: {PALETTE.text_secondary};")
            layout.addWidget(src_lbl)

        self.edit_input = LineEdit(self)
        self.edit_input.setText(vi_text)
        self.edit_input.setPlaceholderText("Nhập bản dịch tiếng Việt...")
        layout.addWidget(self.edit_input)

        btn_row = QHBoxLayout()
        self.retranslate_btn = PushButton("Dịch lại Pro", self)
        self.save_btn = PrimaryPushButton("Lưu & Render", self)
        self.save_btn.clicked.connect(lambda: on_save(self.edit_input.text()))
        self.edit_input.returnPressed.connect(lambda: on_save(self.edit_input.text()))
        self.retranslate_btn.clicked.connect(on_retranslate)
        btn_row.addWidget(self.retranslate_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.save_btn)
        layout.addLayout(btn_row)


class ZenReaderInterface(QWidget):
    """Distraction-free Zen Manga Reader with floating auto-hide HUD and bubble Flyout."""

    def __init__(
        self,
        store: ReaderStore,
        *,
        on_back: Callable[[], None],
        on_next_chapter: Callable[[], None],
        on_prev_chapter: Callable[[], None],
        hud_idle_ms: int = 2200,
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
        self._active_flyout: Flyout | None = None
        self._active_edit_input: LineEdit | None = None
        self._active_save_btn: PrimaryPushButton | None = None
        self._active_retranslate_btn: PushButton | None = None
        self._syncing_scroll = False
        self._scrolling_from_user = False
        self._last_rendered_index = -1
        self._last_rendered_mode: ReaderMode | None = None

        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet(f"background-color: {PALETTE.zen_bg};")

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Scrollable manga viewport
        self.scroll_area = QScrollArea(self)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setMouseTracking(True)

        self.viewport_container = QWidget(self.scroll_area)
        self.viewport_container.setMouseTracking(True)
        self.viewport_layout = QVBoxLayout(self.viewport_container)
        self.viewport_layout.setContentsMargins(0, 0, 0, 0)
        self.viewport_layout.setSpacing(6)

        self._canvases: list[ZenFadeCanvas] = []
        self._page_row_widget = QWidget(self.viewport_container)
        self._page_row_widget.setMouseTracking(True)
        self._page_row_layout = QHBoxLayout(self._page_row_widget)
        self._page_row_layout.setContentsMargins(0, 0, 0, 0)
        self._page_row_layout.setSpacing(6)
        self.viewport_layout.addWidget(self._page_row_widget, 1)

        self.scroll_area.setWidget(self.viewport_container)
        outer.addWidget(self.scroll_area, 1)

        # Optional collapsible Glossary / Info Drawer
        self.drawer_panel = QFrame(self)
        self.drawer_panel.setFixedWidth(340)
        self.drawer_panel.setStyleSheet(
            f"background-color: {PALETTE.card_bg}; border-left: 1px solid {PALETTE.border_subtle};"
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
        self.top_hud.setStyleSheet(
            "QFrame { background-color: rgba(24, 26, 32, 232); "
            f"border: 1px solid {PALETTE.border_subtle}; border-radius: 10px; }}"
        )
        top_l = QHBoxLayout(self.top_hud)
        top_l.setContentsMargins(12, 8, 12, 8)
        top_l.setSpacing(8)

        self.back_btn = PushButton("◀ Quay lại", self.top_hud)
        self.title_label = BodyLabel("NelManTrans", self.top_hud)
        self.prev_chapter_btn = PushButton("◀ Ch. trước", self.top_hud)
        self.next_chapter_btn = PushButton("Ch. sau ▶", self.top_hud)
        self.mode_combo = ComboBox(self.top_hud)
        self.mode_combo.addItem("Single", userData=ReaderMode.SINGLE.value)
        self.mode_combo.addItem("Double", userData=ReaderMode.DOUBLE.value)
        self.mode_combo.addItem("Long Strip", userData=ReaderMode.LONG_STRIP.value)
        self.retranslate_btn = PushButton("Dịch lại Pro (R)", self.top_hud)
        self.drawer_btn = PushButton("Glossary", self.top_hud)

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
        top_l.addWidget(self.title_label, 1)
        top_l.addWidget(self.prev_chapter_btn)
        top_l.addWidget(self.next_chapter_btn)
        top_l.addWidget(self.mode_combo)
        top_l.addWidget(self.retranslate_btn)
        top_l.addWidget(self.drawer_btn)

        # Floating Bottom HUD Overlay
        self.bottom_hud = QFrame(self)
        self.bottom_hud.setStyleSheet(
            "QFrame { background-color: rgba(24, 26, 32, 232); "
            f"border: 1px solid {PALETTE.border_subtle}; border-radius: 10px; }}"
        )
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

    def show_hud(self) -> None:
        self.top_hud.show()
        self.bottom_hud.show()
        self.top_hud.raise_()
        self.bottom_hud.raise_()
        self._position_huds()
        self._idle_timer.start(self._hud_idle_ms)

    def _hide_hud(self) -> None:
        if self._active_flyout is not None:
            return
        self.top_hud.hide()
        self.bottom_hud.hide()

    def _position_huds(self) -> None:
        avail_w = max(420, self.width() - (self.drawer_panel.width() if self._drawer_open else 0))
        margin = 18
        top_w = max(360, avail_w - 2 * margin)
        self.top_hud.setGeometry(margin, 12, top_w, 48)
        bot_w = min(680, top_w)
        bot_x = max(margin, (avail_w - bot_w) // 2)
        self.bottom_hud.setGeometry(bot_x, max(64, self.height() - 56), bot_w, 44)

    def _toggle_drawer(self) -> None:
        self._drawer_open = not self._drawer_open
        self.drawer_panel.setVisible(self._drawer_open)
        self._position_huds()

    def _on_mode_changed(self, idx: int) -> None:
        raw = self.mode_combo.itemData(idx)
        if isinstance(raw, str):
            try:
                self._store.dispatch(SwitchModeIntent(ReaderMode(raw)))
            except ValueError:
                pass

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
            canvas.bubble_clicked.connect(self._on_bubble_clicked)
            self._canvases.append(canvas)
        while len(self._canvases) > count:
            c = self._canvases.pop()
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

    def _on_bubble_clicked(self, page_index: int, box_id: int, global_pos: QPoint) -> None:
        state = self._store.state
        if not (0 <= page_index < state.total_pages):
            return
        opened_chapter_id = state.chapter_id
        page = state.pages[page_index]
        tr_box = next((b for b in page.boxes if b.id == box_id), None)
        src_txt = tr_box.src if tr_box else ""
        vi_txt = tr_box.vi if tr_box else ""

        if self._active_flyout is not None:
            self._active_flyout.close()
            self._active_flyout = None

        def _save(new_vi: str) -> None:
            if self._store.state.chapter_id == opened_chapter_id:
                self._store.dispatch(EditBoxIntent(page_index, box_id, new_vi))
            if self._active_flyout is not None:
                self._active_flyout.close()
                self._active_flyout = None

        def _retranslate() -> None:
            if self._store.state.chapter_id == opened_chapter_id:
                self._store.dispatch(RetranslatePageIntent(page_index))
            if self._active_flyout is not None:
                self._active_flyout.close()
                self._active_flyout = None

        view = _BubbleEditFlyoutView(
            box_id=box_id,
            src_text=src_txt,
            vi_text=vi_txt,
            on_save=_save,
            on_retranslate=_retranslate,
        )
        self._active_edit_input = view.edit_input
        self._active_save_btn = view.save_btn
        self._active_retranslate_btn = view.retranslate_btn

        sender = self.sender()
        target: QWidget = (
            sender
            if isinstance(sender, QWidget)
            else (self._canvases[0] if self._canvases else self)
        )
        flyout = Flyout.make(
            view=view,
            target=target,
            parent=self,
            aniType=FlyoutAnimationType.NONE,
            isDeleteOnClose=True,
        )
        self._active_flyout = flyout
        flyout.closed.connect(self._on_flyout_closed)

    def _on_flyout_closed(self) -> None:
        self._active_flyout = None
        self._active_edit_input = None
        self._active_save_btn = None
        self._active_retranslate_btn = None
        self._idle_timer.start(self._hud_idle_ms)

    def render_state(self, state: ReaderState) -> None:
        self.title_label.setText(f"{state.series_title} — {state.chapter_label}".strip(" —"))
        cur = state.current_page
        status_txt = cur.status.value if cur is not None else "idle"
        peek_txt = " [GỐC]" if state.peek_original else ""
        self.status_label.setText(
            f"Trang {state.current_index + 1 if state.total_pages else 0}/{state.total_pages}"
            f" ({status_txt}){peek_txt}"
        )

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

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self.show_hud()
        super().mouseMoveEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._position_huds()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        if key == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._store.dispatch(SetPeekOriginalIntent(True))
            return
        if key in (Qt.Key.Key_Right, Qt.Key.Key_PageDown):
            self._store.dispatch(NextPageIntent())
            return
        if key in (Qt.Key.Key_Left, Qt.Key.Key_PageUp):
            self._store.dispatch(PrevPageIntent())
            return
        if key == Qt.Key.Key_Tab:
            self._toggle_drawer()
            return
        if key == Qt.Key.Key_R:
            self._store.dispatch(RetranslateCurrentPageIntent())
            return
        if key == Qt.Key.Key_Escape:
            if self._active_flyout is not None:
                self._active_flyout.close()
                return
            if self._drawer_open:
                self._toggle_drawer()
                return
            self._on_back()
            return
        if key == Qt.Key.Key_F11:
            win = self.window()
            if win.isFullScreen():
                win.showNormal()
            else:
                win.showFullScreen()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._store.dispatch(SetPeekOriginalIntent(False))
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:  # noqa: N802
        if self._store.state.peek_original:
            self._store.dispatch(SetPeekOriginalIntent(False))
        super().focusOutEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._idle_timer.stop()
        if self._active_flyout is not None:
            self._active_flyout.close()
            self._active_flyout = None
        self._unsub_state()
        self._unsub_effect()
        super().closeEvent(event)
