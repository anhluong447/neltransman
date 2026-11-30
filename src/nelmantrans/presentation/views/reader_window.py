"""Thin PySide6 MVI reader window: renders ReaderState and dispatches ReaderIntents."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QObject,
    QPropertyAnimation,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QKeyEvent, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedLayout,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from nelmantrans.domain.models import GlossaryCategory, GlossaryEntry
from nelmantrans.presentation.reader.effects import ReaderEffect, ShowToastEffect
from nelmantrans.presentation.reader.intents import (
    EditBoxIntent,
    NextPageIntent,
    PrevPageIntent,
    RetranslateCurrentPageIntent,
    SetPeekOriginalIntent,
    SwitchModeIntent,
    ToggleFullscreenIntent,
    ToggleSidebarIntent,
    UpsertGlossaryIntent,
)
from nelmantrans.presentation.reader.state import PageStatus, PageViewModel, ReaderMode, ReaderState
from nelmantrans.presentation.reader.store import ReaderStore


class QtUiInvoker(QObject):
    """Marshals background worker callbacks cleanly onto the Qt main UI thread."""

    _invoke_signal = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._invoke_signal.connect(self._execute, Qt.ConnectionType.QueuedConnection)

    def invoke(self, fn: Callable[[], None]) -> None:
        self._invoke_signal.emit(fn)

    def _execute(self, fn: Callable[[], None]) -> None:
        fn()


class FadePageCanvas(QWidget):
    """Displays an original manga page immediately and fades in its translated overlay."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        image_resolver: Callable[[str, bool], bytes | None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._image_resolver = image_resolver
        self._orig_hash = ""
        self._orig_pixmap = QPixmap()
        self._trans_pixmap = QPixmap()
        self._has_translation = False
        self._translated_page: PageViewModel | None = None
        self._last_pixmap_target: tuple[QSize, int, int] | None = None
        self._reduce_motion = False

        layout = QStackedLayout(self)
        layout.setStackingMode(QStackedLayout.StackingMode.StackAll)
        layout.setContentsMargins(0, 0, 0, 0)
        self._stack = layout

        self.base_label = QLabel(self)
        self.base_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.base_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.base_label.setStyleSheet("background-color: #111115;")
        self.base_label.setMouseTracking(True)
        self.base_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self.overlay_label = QLabel(self)
        self.overlay_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.overlay_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.overlay_label.setStyleSheet("background-color: transparent;")
        self.overlay_label.setMouseTracking(True)
        self.overlay_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._opacity = QGraphicsOpacityEffect(self.overlay_label)
        self._opacity.setOpacity(0.0)
        self._opacity.setEnabled(False)
        self.overlay_label.setGraphicsEffect(self._opacity)

        self._fade_anim = QPropertyAnimation(self._opacity, b"opacity", self)
        self._fade_anim.setDuration(240)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_anim.finished.connect(self._on_fade_finished)

        layout.addWidget(self.base_label)
        layout.addWidget(self.overlay_label)
        layout.setCurrentWidget(self.overlay_label)
        self.overlay_label.raise_()

    def _on_fade_finished(self) -> None:
        if self._opacity.opacity() >= 0.99:
            self._opacity.setEnabled(False)

    def set_reduce_motion(self, reduced: bool) -> None:
        self._reduce_motion = reduced
        if reduced and self._fade_anim.state() == QAbstractAnimation.State.Running:
            self._fade_anim.stop()
            self._opacity.setOpacity(1.0)
            self._opacity.setEnabled(False)

    def release_images(self) -> None:
        if not self._orig_hash:
            return
        self._fade_anim.stop()
        self._orig_hash = ""
        self._orig_pixmap = QPixmap()
        self._trans_pixmap = QPixmap()
        self._translated_page = None
        self._has_translation = False
        self._last_pixmap_target = None
        self.base_label.clear()
        self.overlay_label.clear()

    def set_page(self, page: PageViewModel, *, peek_original: bool) -> None:
        page_changed = page.page_hash != self._orig_hash
        if page_changed:
            self._orig_hash = page.page_hash
            self._orig_pixmap = QPixmap()
            raw_orig = (
                self._image_resolver(page.page_hash, False)
                if self._image_resolver is not None
                else None
            )
            if raw_orig:
                self._orig_pixmap.loadFromData(raw_orig)
            self._trans_pixmap = QPixmap()
            self._has_translation = False
            self._translated_page = None

        had_translation = self._has_translation
        ready = page.has_translated and page.status == PageStatus.READY
        if ready and page is not self._translated_page:
            self._has_translation = False
            self._trans_pixmap = QPixmap()
            raw_trans = (
                self._image_resolver(page.page_hash, True)
                if self._image_resolver is not None
                else None
            )
            if raw_trans:
                new_trans = QPixmap()
                if new_trans.loadFromData(raw_trans):
                    self._trans_pixmap = new_trans
                    self._has_translation = True
                    self._translated_page = page
        elif not ready:
            self._has_translation = False
            self._translated_page = None

        self._refresh_pixmaps()

        if peek_original or not self._has_translation:
            self._fade_anim.stop()
            self._opacity.setOpacity(0.0)
            self._opacity.setEnabled(False)
            self.overlay_label.hide()
        elif page_changed or self._reduce_motion:
            # Already translated before becoming visible (e.g., Loading gate or prefetch):
            # display immediately without flashing the untranslated original first.
            self._fade_anim.stop()
            self._opacity.setOpacity(1.0)
            self._opacity.setEnabled(False)
            self.overlay_label.show()
            self._stack.setCurrentWidget(self.overlay_label)
            self.overlay_label.raise_()
        elif not had_translation and self._has_translation:
            self._fade_anim.stop()
            self._opacity.setEnabled(True)
            self.overlay_label.show()
            self._stack.setCurrentWidget(self.overlay_label)
            self.overlay_label.raise_()
            self._fade_anim.setStartValue(0.0)
            self._fade_anim.setEndValue(1.0)
            self._fade_anim.start()
        elif self._fade_anim.state() != QAbstractAnimation.State.Running:
            self._fade_anim.stop()
            self._opacity.setOpacity(1.0)
            self._opacity.setEnabled(False)
            self.overlay_label.show()
            self._stack.setCurrentWidget(self.overlay_label)
            self.overlay_label.raise_()

    def _refresh_pixmaps(self) -> None:
        target = self.size()
        key = (target, self._orig_pixmap.cacheKey(), self._trans_pixmap.cacheKey())
        if self._last_pixmap_target == key:
            return
        self._last_pixmap_target = key
        if target.isEmpty():
            target_w, target_h = 1, 1
        else:
            target_w, target_h = target.width(), target.height()

        if not self._orig_pixmap.isNull():
            self.base_label.setPixmap(
                self._orig_pixmap.scaled(
                    target_w,
                    target_h,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        else:
            self.base_label.clear()
        if not self._trans_pixmap.isNull():
            self.overlay_label.setPixmap(
                self._trans_pixmap.scaled(
                    target_w,
                    target_h,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        else:
            self.overlay_label.clear()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._refresh_pixmaps()


class ReaderWindow(QMainWindow):
    """Fullscreen MVI manga reader window with peek-original, modes, and edit/glossary sidebar."""

    def __init__(self, store: ReaderStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._store = store
        self._last_box_signature: tuple[object, ...] = ()
        self._last_glossary: tuple[GlossaryEntry, ...] = ()
        self._canvas_mode: ReaderMode | None = None
        self._strip_target: int | None = None
        self._strip_position: tuple[int, int] | None = None

        self.setWindowTitle("NelManTrans Reader")
        self.resize(1280, 860)
        self.setStyleSheet("background-color: #111115; color: #f4f4f5;")

        central = QWidget(self)
        root_layout = QHBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # Left reading viewport + compact HUD bar
        viewer_col = QWidget(central)
        viewer_layout = QVBoxLayout(viewer_col)
        viewer_layout.setContentsMargins(8, 6, 8, 6)
        viewer_layout.setSpacing(6)

        hud = QHBoxLayout()
        self.title_label = QLabel("NelManTrans", viewer_col)
        self.status_label = QLabel("0 / 0", viewer_col)
        self.toast_label = QLabel("", viewer_col)
        self.toast_label.setStyleSheet("color: #facc15; font-weight: bold;")

        self.prev_btn = QPushButton("◀ Trước", viewer_col)
        self.next_btn = QPushButton("Sau ▶", viewer_col)
        self.retranslate_btn = QPushButton("Dịch lại kỹ (Pro)", viewer_col)
        self.sidebar_btn = QPushButton("Sidebar (Tab)", viewer_col)
        self.mode_combo = QComboBox(viewer_col)
        self.mode_combo.addItem("Single", ReaderMode.SINGLE.value)
        self.mode_combo.addItem("Double", ReaderMode.DOUBLE.value)
        self.mode_combo.addItem("Long Strip", ReaderMode.LONG_STRIP.value)

        for btn in (self.prev_btn, self.next_btn, self.retranslate_btn, self.sidebar_btn):
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setStyleSheet(
                "QPushButton { background: #27272a; padding: 5px 10px; border-radius: 4px; }"
                "QPushButton:hover { background: #3f3f46; }"
            )
        self.mode_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        hud.addWidget(self.title_label)
        hud.addStretch(1)
        hud.addWidget(self.toast_label)
        hud.addStretch(1)
        hud.addWidget(self.status_label)
        hud.addWidget(self.mode_combo)
        hud.addWidget(self.prev_btn)
        hud.addWidget(self.next_btn)
        hud.addWidget(self.retranslate_btn)
        hud.addWidget(self.sidebar_btn)
        viewer_layout.addLayout(hud)

        self.scroll_area = QScrollArea(viewer_col)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.viewport_container = QWidget(self.scroll_area)
        self.viewport_layout = QVBoxLayout(self.viewport_container)
        self.viewport_layout.setContentsMargins(0, 0, 0, 0)
        self.viewport_layout.setSpacing(6)
        self.scroll_area.setWidget(self.viewport_container)
        viewer_layout.addWidget(self.scroll_area, 1)

        self._canvases: list[FadePageCanvas] = []
        self._page_row_widget = QWidget(self.viewport_container)
        self._page_row_layout = QHBoxLayout(self._page_row_widget)
        self._page_row_layout.setContentsMargins(0, 0, 0, 0)
        self._page_row_layout.setSpacing(6)
        self.viewport_layout.addWidget(self._page_row_widget, 1)

        # Collapsible right sidebar for box edits & series glossary
        self.sidebar_panel = QFrame(central)
        self.sidebar_panel.setFixedWidth(360)
        self.sidebar_panel.setStyleSheet(
            "background-color: #18181b; border-left: 1px solid #27272a;"
        )
        sb_layout = QVBoxLayout(self.sidebar_panel)
        sb_layout.setContentsMargins(10, 10, 10, 10)
        sb_layout.setSpacing(8)

        sb_layout.addWidget(QLabel("Sửa nhanh khung thoại", self.sidebar_panel))
        self.boxes_scroll = QScrollArea(self.sidebar_panel)
        self.boxes_scroll.setWidgetResizable(True)
        self.boxes_host = QWidget(self.boxes_scroll)
        self.boxes_layout = QVBoxLayout(self.boxes_host)
        self.boxes_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.boxes_scroll.setWidget(self.boxes_host)
        sb_layout.addWidget(self.boxes_scroll, 2)

        sb_layout.addWidget(QLabel("Glossary bộ truyện", self.sidebar_panel))
        self.glossary_table = QTableWidget(0, 3, self.sidebar_panel)
        self.glossary_table.setHorizontalHeaderLabels(["Gốc", "Tiếng Việt", "Loại"])
        sb_layout.addWidget(self.glossary_table, 1)

        add_row = QHBoxLayout()
        self.gloss_src_input = QLineEdit(self.sidebar_panel)
        self.gloss_src_input.setPlaceholderText("Từ gốc...")
        self.gloss_vi_input = QLineEdit(self.sidebar_panel)
        self.gloss_vi_input.setPlaceholderText("Nghĩa Việt...")
        self.gloss_add_btn = QPushButton("Thêm", self.sidebar_panel)
        add_row.addWidget(self.gloss_src_input)
        add_row.addWidget(self.gloss_vi_input)
        add_row.addWidget(self.gloss_add_btn)
        sb_layout.addLayout(add_row)

        root_layout.addWidget(viewer_col, 1)
        root_layout.addWidget(self.sidebar_panel)
        self.setCentralWidget(central)

        # Connect user interactions -> MVI Intents
        self.prev_btn.clicked.connect(lambda: self._store.dispatch(PrevPageIntent()))
        self.next_btn.clicked.connect(lambda: self._store.dispatch(NextPageIntent()))
        self.retranslate_btn.clicked.connect(
            lambda: self._store.dispatch(RetranslateCurrentPageIntent())
        )
        self.sidebar_btn.clicked.connect(lambda: self._store.dispatch(ToggleSidebarIntent()))
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.gloss_add_btn.clicked.connect(self._on_add_glossary)

        self._strip_timer = QTimer(self)
        self._strip_timer.setSingleShot(True)
        self._strip_timer.timeout.connect(self._update_strip)
        bar = self.scroll_area.verticalScrollBar()
        bar.valueChanged.connect(lambda _: self._strip_timer.start(0))
        bar.rangeChanged.connect(lambda *_: self._strip_timer.start(0))

        self._unsub_state = self._store.subscribe(self.render_state, emit_current=True)
        self._unsub_effect = self._store.register_effect_handler(self._on_effect)

    def _on_mode_changed(self, idx: int) -> None:
        raw = self.mode_combo.itemData(idx)
        if isinstance(raw, str):
            try:
                self._store.dispatch(SwitchModeIntent(ReaderMode(raw)))
            except ValueError:
                pass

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

    def _on_effect(self, effect: ReaderEffect) -> None:
        if isinstance(effect, ShowToastEffect):
            self.toast_label.setText(effect.message)

    def _ensure_canvas_count(self, count: int, *, vertical: bool) -> None:
        while len(self._canvases) < count:
            canvas = FadePageCanvas(
                self._page_row_widget,
                image_resolver=lambda h, tr: self._store.get_page_bytes(h, translated=tr),
            )
            self._canvases.append(canvas)
        while len(self._canvases) > count:
            c = self._canvases.pop()
            c.setParent(None)
            c.deleteLater()

        # Re-parent into row or vertical strip layout
        while self._page_row_layout.count():
            self._page_row_layout.takeAt(0)
        while self.viewport_layout.count() > 1:
            self.viewport_layout.takeAt(1)

        if vertical:
            self._page_row_widget.hide()
            for canvas in self._canvases:
                canvas.setMinimumHeight(720)
                self.viewport_layout.addWidget(canvas)
                canvas.show()
        else:
            self._page_row_widget.show()
            for canvas in self._canvases:
                canvas.setMinimumHeight(0)
                self._page_row_layout.addWidget(canvas, 1)
                canvas.show()

    def _update_strip(self) -> None:
        state = self._store.state
        if state.mode != ReaderMode.LONG_STRIP:
            return
        self.viewport_layout.activate()
        if self._strip_target is not None:
            self.scroll_area.ensureWidgetVisible(self._canvases[self._strip_target], 0, 0)
            self._strip_target = None
        top = self.scroll_area.verticalScrollBar().value()
        height = self.scroll_area.viewport().height()
        for canvas, page in zip(self._canvases, state.pages, strict=True):
            if canvas.y() + canvas.height() < top - height or canvas.y() > top + 2 * height:
                canvas.release_images()
            else:
                canvas.set_page(page, peek_original=state.viewing_original)

    def render_state(self, state: ReaderState) -> None:
        """Render the immutable ReaderState snapshot onto Qt widgets."""
        self.title_label.setText(f"{state.series_title} — {state.chapter_label}".strip(" —"))
        cur = state.current_page
        status_txt = cur.status.value if cur is not None else "idle"
        peek_txt = " [GỐC]" if state.peek_original else ""
        self.status_label.setText(
            f"Trang {state.current_index + 1 if state.total_pages else 0}/{state.total_pages}"
            f" ({status_txt}){peek_txt}"
        )
        if state.toast_message:
            self.toast_label.setText(state.toast_message)

        self.sidebar_panel.setVisible(state.sidebar_open)
        mode_idx = self.mode_combo.findData(state.mode.value)
        if mode_idx >= 0 and self.mode_combo.currentIndex() != mode_idx:
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentIndex(mode_idx)
            self.mode_combo.blockSignals(False)

        self.prev_btn.setEnabled(state.current_index > 0)
        self.next_btn.setEnabled(state.can_advance)
        visible = state.visible_pages
        if state.mode == ReaderMode.LONG_STRIP:
            if self._canvas_mode != state.mode or len(self._canvases) != len(visible):
                self._ensure_canvas_count(len(visible), vertical=True)
            position = (state.chapter_generation, state.current_index)
            if visible and position != self._strip_position:
                self._strip_target = state.current_index
            elif not visible:
                self._strip_target = None
            self._strip_position = position
            self._strip_timer.start(0)
        elif state.mode == ReaderMode.DOUBLE:
            # Manga RTL puts [N+1, N]; LTR puts [N, N+1]
            ordered = (
                tuple(reversed(visible))
                if state.page_direction == "rtl"
                else visible
            )
            self._ensure_canvas_count(len(ordered), vertical=False)
            for canvas, page in zip(self._canvases, ordered, strict=True):
                canvas.set_page(page, peek_original=state.viewing_original)
        else:
            self._ensure_canvas_count(len(visible), vertical=False)
            for canvas, page in zip(self._canvases, visible, strict=True):
                canvas.set_page(page, peek_original=state.viewing_original)

        if state.mode != ReaderMode.LONG_STRIP:
            self._strip_position = None
            self._strip_target = None
        self._canvas_mode = state.mode
        self._render_sidebar_boxes(state)
        self._render_glossary(state)

    def _render_sidebar_boxes(self, state: ReaderState) -> None:
        cur = state.current_page
        sig = (
            cur.page_hash if cur else "",
            tuple((b.id, b.vi) for b in cur.boxes) if cur else (),
        )
        if sig == self._last_box_signature:
            return
        self._last_box_signature = sig

        while self.boxes_layout.count():
            item = self.boxes_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if cur is None:
            return

        for box in cur.boxes:
            row_w = QWidget(self.boxes_host)
            row_l = QHBoxLayout(row_w)
            row_l.setContentsMargins(0, 2, 0, 2)
            lbl = QLabel(f"[{box.id}]", row_w)
            edit = QLineEdit(box.vi, row_w)
            save_btn = QPushButton("Lưu", row_w)
            save_btn.clicked.connect(
                lambda _checked=False, p_idx=cur.page_index, b_id=box.id, ed=edit: (
                    self._store.dispatch(EditBoxIntent(p_idx, b_id, ed.text()))
                )
            )
            row_l.addWidget(lbl)
            row_l.addWidget(edit, 1)
            row_l.addWidget(save_btn)
            self.boxes_layout.addWidget(row_w)

    def _render_glossary(self, state: ReaderState) -> None:
        if state.glossary == self._last_glossary and self.glossary_table.rowCount() == len(
            state.glossary
        ):
            return
        self._last_glossary = state.glossary
        self.glossary_table.setRowCount(len(state.glossary))
        for row, entry in enumerate(state.glossary):
            self.glossary_table.setItem(row, 0, QTableWidgetItem(entry.src))
            self.glossary_table.setItem(row, 1, QTableWidgetItem(entry.vi))
            self.glossary_table.setItem(row, 2, QTableWidgetItem(entry.category.value))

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
            self._store.dispatch(ToggleSidebarIntent())
            return
        if key == Qt.Key.Key_F11:
            self._store.dispatch(ToggleFullscreenIntent())
            if self.isFullScreen():
                self.showNormal()
            else:
                self.showFullScreen()
            return
        if key == Qt.Key.Key_R:
            self._store.dispatch(RetranslateCurrentPageIntent())
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._store.dispatch(SetPeekOriginalIntent(False))
            return
        super().keyReleaseEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._unsub_state()
        self._unsub_effect()
        super().closeEvent(event)
