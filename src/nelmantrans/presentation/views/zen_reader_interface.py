"""Native manga reader with responsive controls and a distraction-free canvas."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import (
    Property,
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFocusEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QShortcut,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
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
    Slider,
    StrongBodyLabel,
    TableWidget,
    isDarkTheme,
)

from nelmantrans.domain.models import GlossaryCategory, GlossaryEntry
from nelmantrans.presentation.app.state import ThemeMode
from nelmantrans.presentation.reader.effects import ReaderEffect, ShowToastEffect
from nelmantrans.presentation.reader.intents import (
    NavigateToPageIntent,
    NextPageIntent,
    PrevPageIntent,
    RetranslateCurrentPageIntent,
    RetranslatePageIntent,
    SetDisplayDirectionIntent,
    SetPeekOriginalIntent,
    SwitchModeIntent,
    ToggleFocusModeIntent,
    ToggleOriginalIntent,
    ToggleSidebarIntent,
    UpsertGlossaryIntent,
)
from nelmantrans.presentation.reader.state import (
    PageStatus,
    PageViewModel,
    ReaderMode,
    ReaderState,
)
from nelmantrans.presentation.reader.store import ReaderStore
from nelmantrans.presentation.theme import ThemePalette, palette_for, style_with_palette
from nelmantrans.presentation.views.reader_window import FadePageCanvas


def _reader_style(palette: ThemePalette) -> str:
    return (
        f"#zenReaderInterface {{ background: {palette.canvas_bg}; }}"
        "#zenReaderViewport, #zenReaderPages, #readerPageRow { background: transparent; }"
        f"#readerTitle {{ color: {palette.text_primary}; "
        "font-family: Georgia; font-size: 21px; font-weight: 700; }"
        "QLabel { border: none; }"
        "#readerChapter, #readerHint { "
        f"color: {palette.text_secondary}; font-size: 12px; }}"
        "#readerTools QPushButton, #readerPaging QPushButton, #readerHeader QPushButton { "
        f"background: {palette.card_bg}; color: {palette.text_primary}; "
        f"border: 1px solid {palette.border_subtle}; border-radius: 8px; padding: 5px 9px; }}"
        "#readerTools QPushButton:hover, #readerPaging QPushButton:hover, "
        "#readerHeader QPushButton:hover, QPushButton:checked { "
        f"background: {palette.elevated_bg}; color: {palette.text_primary}; }}"
        "QPushButton:focus { "
        f"border: 2px solid {palette.accent}; padding: 4px 8px; }}"
        f"QPushButton:disabled {{ color: {palette.text_muted}; }}"
        "#readerStatusPill, #readerPrefetch, #readerWarning, #readerGlossary { "
        f"background: {palette.card_bg}; border: 1px solid {palette.border_subtle}; "
        "border-radius: 11px; }"
        "#readerPrefetch { padding: 3px 8px; "
        f"color: {palette.text_secondary}; }}"
        "#readerWarning { border-color: #B46950; }"
    )


class _ReaderBackdrop(QWidget):
    """Rounded reader surface that transitions between the shared palettes."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        mode = ThemeMode.NIGHT if isDarkTheme() else ThemeMode.DREAM
        self._background = QColor(palette_for(mode).zen_bg)

    @Property(QColor)
    def backgroundColor(self) -> QColor:  # noqa: N802
        return self._background

    @backgroundColor.setter
    def backgroundColor(self, color: QColor) -> None:  # noqa: N802
        self._background = color
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._background)
        painter.drawRoundedRect(QRectF(self.rect()), 18, 18)


class ZenFadeCanvas(FadePageCanvas):
    """FadePageCanvas configured with full mouse tracking for parent HUD wake."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        image_resolver: Callable[[str, bool], bytes | None] | None = None,
    ) -> None:
        super().__init__(parent, image_resolver=image_resolver)
        self.base_label.setStyleSheet("background: transparent;")
        self._page_vm: PageViewModel | None = None
        self._natural_size = QSize()
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def set_page(self, page: PageViewModel, *, peek_original: bool) -> None:
        self._page_vm = page
        super().set_page(page, peek_original=peek_original)
        if not self._orig_pixmap.isNull():
            self._natural_size = self._orig_pixmap.size()
        else:
            self.base_label.setText(f"Không có ảnh cho trang {page.page_index + 1}")

    def refresh_translated(self, *, peek_original: bool) -> None:
        """Reload translated pixmap in-place (e.g. after switching typesetting font)."""
        if not self._orig_hash or self._page_vm is None or not self._page_vm.has_translated:
            return
        self._translated_page = None
        self._last_pixmap_target = None
        prev_reduced = self._reduce_motion
        self._reduce_motion = True
        try:
            super().set_page(self._page_vm, peek_original=peek_original)
        finally:
            self._reduce_motion = prev_reduced

    def fit_page(self, width: int, height: int | None) -> bool:
        natural = self._natural_size
        if self._page_vm is not None:
            original = QSize(*self._page_vm.original_size)
            if not original.isEmpty():
                natural = original
            elif natural.isEmpty():
                natural = QSize(*self._page_vm.image_size)
        if natural.isEmpty():
            natural = QSize(2, 3)
        width = max(1, width)
        if height is None:
            target = QSize(width, max(1, round(width * natural.height() / natural.width())))
        else:
            target = natural.scaled(width, max(1, height), Qt.AspectRatioMode.KeepAspectRatio)
        target = target.expandedTo(QSize(1, 1))
        if self.minimumSize() != target or self.maximumSize() != target:
            self.setFixedSize(target)
            return True
        return False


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

    focus_mode_changed = Signal(bool)
    zoom_changed = Signal(float)

    _ZOOM_LEVELS: tuple[float, ...] = (
        0.50,
        0.65,
        0.80,
        1.00,
        1.15,
        1.30,
        1.50,
        1.75,
        2.00,
        2.50,
        3.00,
    )
    _ZOOM_MIN: float = 0.50
    _ZOOM_MAX: float = 3.00

    def __init__(
        self,
        store: ReaderStore,
        *,
        on_back: Callable[[], None],
        on_next_chapter: Callable[[], None],
        on_prev_chapter: Callable[[], None],
        on_toggle_theme: Callable[[], None] | None = None,
        on_open_diagnostics: Callable[[], None] | None = None,
        on_retry_chapter: Callable[[], None] | None = None,
        hud_idle_ms: int = 3200,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("zenReaderInterface")
        self._store = store
        self._on_back = on_back
        self._on_next_chapter = on_next_chapter
        self._on_prev_chapter = on_prev_chapter
        self._on_retry_chapter = on_retry_chapter
        self._hud_idle_ms = hud_idle_ms
        self._drawer_open = False
        self._focus_mode = False
        self._reduce_motion = False
        self._failed_page: PageViewModel | None = None
        self._chapter_navigation = (True, True)
        self._last_glossary: tuple[GlossaryEntry, ...] = ()
        self._syncing_scroll = False
        self._scrolling_from_user = False
        self._last_rendered_index = -1
        self._last_rendered_mode: ReaderMode | None = None
        self._compact_hud: tuple[bool, bool] | None = None
        self._last_chapter_generation = -1
        self._strip_anchor: tuple[int, float] | None = None
        self._zoom_factor: float = 1.0
        self._on_font_changed: Callable[[str], None] | None = None

        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        style_with_palette(self, _reader_style)

        self._outer_layout = QHBoxLayout(self)
        self._outer_layout.setContentsMargins(12, 58, 12, 26)
        self._outer_layout.setSpacing(12)
        self.canvas_panel = _ReaderBackdrop(self)
        self._outer_layout.addWidget(self.canvas_panel, 1)
        self._canvas_layout = QVBoxLayout(self.canvas_panel)
        self._canvas_layout.setContentsMargins(8, 44, 8, 46)
        self._canvas_layout.setSpacing(0)
        self._background_anim = QPropertyAnimation(self.canvas_panel, b"backgroundColor", self)
        self._background_anim.setDuration(170)
        self._background_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.scroll_area = _ReaderScrollArea(self.canvas_panel)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.viewport().setObjectName("zenReaderViewport")
        self.scroll_area.viewport().setAutoFillBackground(False)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self.viewport_container = QWidget(self.scroll_area)
        self.viewport_container.setObjectName("zenReaderPages")
        self.viewport_container.setMouseTracking(True)
        self.viewport_container.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.viewport_container.setAutoFillBackground(False)
        self.viewport_layout = QVBoxLayout(self.viewport_container)
        self.viewport_layout.setContentsMargins(6, 5, 6, 5)
        self.viewport_layout.setSpacing(11)

        self._canvases: list[ZenFadeCanvas] = []
        self._page_row_widget = QWidget(self.viewport_container)
        self._page_row_widget.setObjectName("readerPageRow")
        self._page_row_widget.setMouseTracking(True)
        self._page_row_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._page_row_layout = QHBoxLayout(self._page_row_widget)
        self._page_row_layout.setContentsMargins(0, 0, 0, 0)
        self._page_row_layout.setSpacing(11)
        self._page_row_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.viewport_layout.addWidget(self._page_row_widget, 1)

        self.scroll_area.setWidget(self.viewport_container)
        self._canvas_layout.addWidget(self.scroll_area)
        self._canvas_fit_timer = QTimer(self)
        self._canvas_fit_timer.setSingleShot(True)
        self._canvas_fit_timer.timeout.connect(self._fit_canvases)
        self._scroll_sync_timer = QTimer(self)
        self._scroll_sync_timer.setSingleShot(True)
        self._scroll_sync_timer.timeout.connect(self._settle_scroll)
        self._pending_scroll: tuple[int, float] | None = None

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
        self.drawer_panel.setObjectName("readerGlossary")
        self.drawer_panel.setFixedWidth(316)
        dr_layout = QVBoxLayout(self.drawer_panel)
        dr_layout.setContentsMargins(12, 12, 12, 12)
        dr_layout.setSpacing(10)
        drawer_header = QHBoxLayout()
        drawer_header.addWidget(StrongBodyLabel("Từ điển truyện", self.drawer_panel), 1)
        drawer_close = PushButton("×", self.drawer_panel)
        drawer_close.setAccessibleName("Đóng từ điển")
        drawer_close.setFixedWidth(32)
        drawer_close.clicked.connect(self._toggle_drawer)
        drawer_header.addWidget(drawer_close)
        dr_layout.addLayout(drawer_header)
        self.glossary_empty_label = CaptionLabel("Chưa có mục từ.", self.drawer_panel)
        dr_layout.addWidget(self.glossary_empty_label)
        self.glossary_table = TableWidget(self.drawer_panel)
        self.glossary_table.setColumnCount(3)
        self.glossary_table.setHorizontalHeaderLabels(["Gốc", "Tiếng Việt", "Loại"])
        self.glossary_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.glossary_table.verticalHeader().hide()
        dr_layout.addWidget(self.glossary_table, 1)

        add_row = QHBoxLayout()
        self.gloss_src_input = LineEdit(self.drawer_panel)
        self.gloss_src_input.setMinimumWidth(0)
        self.gloss_src_input.setPlaceholderText("Từ gốc...")
        self.gloss_vi_input = LineEdit(self.drawer_panel)
        self.gloss_vi_input.setMinimumWidth(0)
        self.gloss_vi_input.setPlaceholderText("Nghĩa Việt...")
        self.gloss_add_btn = PrimaryPushButton("Thêm", self.drawer_panel)
        self.gloss_add_btn.clicked.connect(self._on_add_glossary)
        add_row.addWidget(self.gloss_src_input)
        add_row.addWidget(self.gloss_vi_input)
        add_row.addWidget(self.gloss_add_btn)
        dr_layout.addLayout(add_row)
        self.drawer_panel.hide()

        # Chapter heading, canvas controls, and paging share the auto-hiding HUD.
        self.top_hud = QFrame(self)
        self.top_hud.setObjectName("readerHeader")
        self.top_hud.setMouseTracking(True)
        top_l = QHBoxLayout(self.top_hud)
        top_l.setContentsMargins(0, 0, 0, 0)
        top_l.setSpacing(9)

        self.back_btn = PushButton("‹ Truyện", self.top_hud)
        self.back_btn.setToolTip("Quay lại trang truyện")
        self.back_btn.setAccessibleName("Quay lại trang truyện")
        heading = QVBoxLayout()
        heading.setSpacing(1)
        self.title_label = QLabel("NelManTrans", self.top_hud)
        self.title_label.setObjectName("readerTitle")
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.chapter_label = QLabel(self.top_hud)
        self.chapter_label.setObjectName("readerChapter")
        self.chapter_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        heading.addWidget(self.title_label)
        heading.addWidget(self.chapter_label)
        self.focus_btn = PushButton("Tập trung", self.top_hud)
        self.focus_btn.setCheckable(True)
        self.focus_btn.setAccessibleName("Chế độ tập trung")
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
        self.diagnostics_btn = PushButton("≋", self.top_hud)
        self.diagnostics_btn.setFixedWidth(38)
        self.diagnostics_btn.setAccessibleName("Chẩn đoán")
        self.diagnostics_btn.setToolTip("Chẩn đoán (Ctrl+Shift+L)")
        self.diagnostics_btn.setVisible(on_open_diagnostics is not None)
        if on_open_diagnostics is not None:
            self.diagnostics_btn.clicked.connect(on_open_diagnostics)
        top_l.addWidget(self.back_btn)
        top_l.addLayout(heading, 1)
        top_l.addWidget(self.focus_btn)
        top_l.addWidget(self.theme_btn)
        top_l.addWidget(self.diagnostics_btn)

        self.canvas_hud = QFrame(self.canvas_panel)
        self.canvas_hud.setObjectName("readerTools")
        self.canvas_hud.setMouseTracking(True)
        tools = QHBoxLayout(self.canvas_hud)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(7)
        self.mode_combo = ComboBox(self.canvas_hud)
        self.mode_combo.setAccessibleName("Bố cục đọc")
        self.mode_combo.addItem("Một trang", userData=ReaderMode.SINGLE.value)
        self.mode_combo.addItem("Hai trang", userData=ReaderMode.DOUBLE.value)
        self.mode_combo.addItem("Cuộn dọc", userData=ReaderMode.LONG_STRIP.value)
        self.direction_btn = PushButton("Phải → trái", self.canvas_hud)
        self.direction_btn.setAccessibleName("Đổi hướng đọc")
        self.original_btn = PushButton("Ảnh gốc", self.canvas_hud)
        self.original_btn.setAccessibleName("Hiện ảnh gốc")
        self.original_btn.setToolTip("Bật hoặc tắt ảnh gốc · giữ Space để xem tạm")
        self.original_btn.setCheckable(True)
        self.font_combo = ComboBox(self.canvas_hud)
        self.font_combo.setAccessibleName("Font chữ dịch")
        self.font_combo.setToolTip("Chọn phông chữ dịch truyện (áp dụng ngay lập tức)")
        self.font_combo.setMaximumWidth(175)
        self.font_combo.hide()
        self.zoom_out_btn = PushButton("−", self.canvas_hud)
        self.zoom_out_btn.setFixedWidth(32)
        self.zoom_out_btn.setAccessibleName("Thu nhỏ")
        self.zoom_out_btn.setToolTip("Thu nhỏ (Ctrl+-)")
        self.zoom_reset_btn = PushButton("100%", self.canvas_hud)
        self.zoom_reset_btn.setMinimumWidth(56)
        self.zoom_reset_btn.setAccessibleName("Vừa cửa sổ")
        self.zoom_reset_btn.setToolTip("Đặt lại vừa khít cửa sổ (Ctrl+0)")
        self.zoom_in_btn = PushButton("+", self.canvas_hud)
        self.zoom_in_btn.setFixedWidth(32)
        self.zoom_in_btn.setAccessibleName("Phóng to")
        self.zoom_in_btn.setToolTip("Phóng to (Ctrl++)")
        self.drawer_btn = PushButton("Từ điển", self.canvas_hud)
        self.drawer_btn.setAccessibleName("Từ điển truyện")
        self.drawer_btn.setToolTip("Từ điển truyện (G)")
        self.drawer_btn.setCheckable(True)
        self.retranslate_btn = PushButton("Dịch lại", self.canvas_hud)
        self.retranslate_btn.setAccessibleName("Dịch lại trang")
        self.retranslate_btn.setToolTip("Dịch lại bằng chế độ chất lượng cao (R)")
        tools.addWidget(self.mode_combo)
        tools.addWidget(self.direction_btn)
        tools.addWidget(self.original_btn)
        tools.addWidget(self.font_combo)
        tools.addStretch(1)
        tools.addWidget(self.zoom_out_btn)
        tools.addWidget(self.zoom_reset_btn)
        tools.addWidget(self.zoom_in_btn)
        tools.addWidget(self.drawer_btn)
        tools.addWidget(self.retranslate_btn)

        self.bottom_hud = QFrame(self.canvas_panel)
        self.bottom_hud.setObjectName("readerPaging")
        self.bottom_hud.setMouseTracking(True)
        bot_l = QHBoxLayout(self.bottom_hud)
        bot_l.setContentsMargins(0, 0, 0, 0)
        bot_l.setSpacing(7)

        self.prev_chapter_btn = PushButton("‹ Chương", self.bottom_hud)
        self.next_chapter_btn = PushButton("Chương ›", self.bottom_hud)
        self.prev_chapter_btn.setToolTip("Chương trước")
        self.prev_chapter_btn.setAccessibleName("Chương trước")
        self.next_chapter_btn.setToolTip("Chương sau")
        self.next_chapter_btn.setAccessibleName("Chương sau")
        self.prev_page_btn = PushButton("‹ Trang", self.bottom_hud)
        self.prev_page_btn.setToolTip("Trang trước")
        self.prev_page_btn.setAccessibleName("Trang trước")
        self.page_slider = Slider(Qt.Orientation.Horizontal, self.bottom_hud)
        self.page_slider.setThemeColor(
            palette_for(ThemeMode.DREAM).accent, palette_for(ThemeMode.NIGHT).accent,
        )
        self.page_slider.setAccessibleName("Tới trang")
        self.page_slider.setMinimum(0)
        self.page_slider.setMaximum(0)
        self.next_page_btn = PushButton("Trang ›", self.bottom_hud)
        self.next_page_btn.setToolTip("Trang sau")
        self.next_page_btn.setAccessibleName("Trang sau")
        self.status_label = CaptionLabel("0 / 0", self.bottom_hud)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setMinimumWidth(62)
        bot_l.addWidget(self.prev_chapter_btn)
        bot_l.addWidget(self.prev_page_btn)
        bot_l.addWidget(self.page_slider, 1)
        bot_l.addWidget(self.status_label)
        bot_l.addWidget(self.next_page_btn)
        bot_l.addWidget(self.next_chapter_btn)

        hint = (
            "Giữ Space để xem ảnh gốc  ·  ← → Lật trang  ·  "
            "Ctrl+± / Ctrl+Lăn chuột Thu phóng  ·  R Dịch lại  ·  G Từ điển"
        )
        if on_open_diagnostics is not None:
            hint += "  ·  Ctrl+Shift+L Chẩn đoán"
        self.hint_label = QLabel(hint, self)
        self.hint_label.setObjectName("readerHint")
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.corner_loading_pill = QFrame(self.canvas_panel)
        self.corner_loading_pill.setObjectName("readerStatusPill")
        self.corner_loading_pill.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        pill_l = QHBoxLayout(self.corner_loading_pill)
        pill_l.setContentsMargins(12, 6, 14, 6)
        pill_l.setSpacing(8)
        self._corner_spinner = IndeterminateProgressRing(self.corner_loading_pill, start=False)
        self._corner_spinner.setFixedSize(16, 16)
        self.corner_loading_label = CaptionLabel("Đang dịch trang...", self.corner_loading_pill)
        pill_l.addWidget(self._corner_spinner)
        pill_l.addWidget(self.corner_loading_label)
        self.corner_loading_pill.hide()

        self.prefetch_status = QLabel(self.canvas_panel)
        self.prefetch_status.setObjectName("readerPrefetch")
        self.prefetch_status.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.prefetch_status.hide()

        self.error_notice = QFrame(self.canvas_panel)
        self.error_notice.setObjectName("readerWarning")
        error_layout = QHBoxLayout(self.error_notice)
        error_layout.setContentsMargins(9, 5, 6, 5)
        self.error_label = BodyLabel(self.error_notice)
        self.error_label.setWordWrap(True)
        self.retry_btn = PushButton("Dịch lại trang", self.error_notice)
        self.retry_btn.clicked.connect(self._retry_failed_page)
        error_layout.addWidget(self.error_label, 1)
        error_layout.addWidget(self.retry_btn)
        self.error_notice.hide()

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
        self.retranslate_btn.clicked.connect(self._retry_current_page)
        self.drawer_btn.clicked.connect(self._toggle_drawer)
        self.focus_btn.clicked.connect(lambda: self._store.dispatch(ToggleFocusModeIntent()))
        self.direction_btn.clicked.connect(self._toggle_direction)
        self.original_btn.clicked.connect(lambda: self._store.dispatch(ToggleOriginalIntent()))
        self.zoom_out_btn.clicked.connect(self.zoom_out)
        self.zoom_reset_btn.clicked.connect(self.reset_zoom)
        self.zoom_in_btn.clicked.connect(self.zoom_in)
        self.font_combo.currentIndexChanged.connect(self._on_font_combo_changed)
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
        target = QColor(palette_for(mode).zen_bg)
        if (
            self._background_anim.state() == QAbstractAnimation.State.Running
            and target == self._background_anim.endValue()
        ):
            return
        self._background_anim.stop()
        if target == self.canvas_panel.backgroundColor:
            return
        if self._reduce_motion or not self.isVisible() or self._background_anim.duration() == 0:
            self.canvas_panel.backgroundColor = target
        else:
            self._background_anim.setStartValue(self.canvas_panel.backgroundColor)
            self._background_anim.setEndValue(target)
            self._background_anim.start()

    def set_reduce_motion(self, reduced: bool) -> None:
        self._reduce_motion = reduced
        if reduced and self._background_anim.state() == QAbstractAnimation.State.Running:
            target = self._background_anim.endValue()
            self._background_anim.stop()
            self.canvas_panel.backgroundColor = target
        self._refresh_corner_spinner()
        for canvas in self._canvases:
            canvas.set_reduce_motion(reduced)

    @property
    def focus_mode(self) -> bool:
        return self._focus_mode

    @property
    def zoom_factor(self) -> float:
        return self._zoom_factor

    def set_zoom(self, factor: float) -> None:
        clamped = round(max(self._ZOOM_MIN, min(self._ZOOM_MAX, float(factor))), 2)
        if abs(clamped - self._zoom_factor) < 0.005:
            return
        hbar = self.scroll_area.horizontalScrollBar()
        vbar = self.scroll_area.verticalScrollBar()
        h_ratio = (
            (hbar.value() + hbar.pageStep() / 2.0) / max(1.0, hbar.maximum() + hbar.pageStep())
            if hbar.maximum() > 0
            else 0.5
        )
        v_ratio = (
            (vbar.value() + vbar.pageStep() / 2.0) / max(1.0, vbar.maximum() + vbar.pageStep())
            if vbar.maximum() > 0
            else 0.5
        )
        self._zoom_factor = clamped
        self._update_zoom_controls()
        self._fit_canvases()
        if self._zoom_factor > 1.001 and self._store.state.mode != ReaderMode.LONG_STRIP:
            QTimer.singleShot(
                0,
                lambda hr=h_ratio, vr=v_ratio: self._restore_zoom_scroll(hr, vr),
            )
        self.zoom_changed.emit(self._zoom_factor)
        self.focus_reader()

    def _restore_zoom_scroll(self, h_ratio: float, v_ratio: float) -> None:
        hbar = self.scroll_area.horizontalScrollBar()
        vbar = self.scroll_area.verticalScrollBar()
        if hbar.maximum() > 0:
            hbar.setValue(round(h_ratio * (hbar.maximum() + hbar.pageStep()) - hbar.pageStep() / 2))
        if vbar.maximum() > 0:
            vbar.setValue(round(v_ratio * (vbar.maximum() + vbar.pageStep()) - vbar.pageStep() / 2))

    def zoom_in(self) -> None:
        for level in self._ZOOM_LEVELS:
            if level > self._zoom_factor + 0.01:
                self.set_zoom(level)
                return
        self.set_zoom(self._ZOOM_MAX)

    def zoom_out(self) -> None:
        for level in reversed(self._ZOOM_LEVELS):
            if level < self._zoom_factor - 0.01:
                self.set_zoom(level)
                return
        self.set_zoom(self._ZOOM_MIN)

    def reset_zoom(self) -> None:
        self.set_zoom(1.0)

    def _update_zoom_controls(self) -> None:
        pct = int(round(self._zoom_factor * 100))
        self.zoom_reset_btn.setText(f"{pct}%")
        self.zoom_out_btn.setEnabled(self._zoom_factor > self._ZOOM_MIN + 0.01)
        self.zoom_in_btn.setEnabled(self._zoom_factor < self._ZOOM_MAX - 0.01)
        self.zoom_reset_btn.setToolTip(
            f"Tỉ lệ hiện tại: {pct}% (100% = vừa khít cửa sổ · Ctrl+0 để đặt lại)"
        )

    def set_font_selector(
        self,
        options: tuple[tuple[str, str], ...],
        active_font_id: str,
        on_changed: Callable[[str], None] | None = None,
    ) -> None:
        """Populate the in-reader typesetting font selector dropdown."""
        self._on_font_changed = on_changed
        self.font_combo.blockSignals(True)
        try:
            self.font_combo.clear()
            for font_id, label in options:
                self.font_combo.addItem(label, userData=font_id)
            idx = self.font_combo.findData(active_font_id)
            if idx >= 0:
                self.font_combo.setCurrentIndex(idx)
            elif self.font_combo.count() > 0:
                self.font_combo.setCurrentIndex(0)
        finally:
            self.font_combo.blockSignals(False)
        self.font_combo.setVisible(self.font_combo.count() > 0)

    def _on_font_combo_changed(self, idx: int) -> None:
        font_id = self.font_combo.itemData(idx)
        if isinstance(font_id, str) and self._on_font_changed is not None:
            self._on_font_changed(font_id)
        self.focus_reader()

    def refresh_rendered_pages(self) -> None:
        """Reload rendered pixmaps on currently mounted canvases (e.g. after a font change)."""
        peek = self._store.state.viewing_original
        for canvas in self._canvases:
            canvas.refresh_translated(peek_original=peek)
        self._fit_canvases()

    def set_chapter_navigation(self, can_previous: bool, can_next: bool) -> None:
        self._chapter_navigation = (can_previous, can_next)
        self._refresh_navigation(self._store.state)

    def _refresh_navigation(self, state: ReaderState) -> None:
        has_pages = bool(state.total_pages)
        can_previous, can_next = self._chapter_navigation
        self.prev_chapter_btn.setEnabled(has_pages and can_previous)
        self.next_chapter_btn.setEnabled(has_pages and can_next)
        self.prev_page_btn.setEnabled(has_pages and state.current_index > 0)
        self.next_page_btn.setEnabled(state.can_advance)
        self.page_slider.setEnabled(state.total_pages > 1)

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
        self.canvas_hud.show()
        self.bottom_hud.show()
        self.top_hud.raise_()
        self.canvas_hud.raise_()
        self.bottom_hud.raise_()
        self.hint_label.setVisible(not self._focus_mode)
        self._position_huds()
        self._idle_timer.start(self._hud_idle_ms)

    def _hide_hud(self, *, force: bool = False) -> None:
        focused = self.window().focusWidget()
        hud_in_use = any(
            group.underMouse() or (focused is not None and group.isAncestorOf(focused))
            for group in (self.top_hud, self.canvas_hud, self.bottom_hud)
        )
        if not force and (
            hud_in_use or self._drawer_open
        ):
            self._idle_timer.start(self._hud_idle_ms)
            return
        self._idle_timer.stop()
        self.top_hud.hide()
        self.canvas_hud.hide()
        self.bottom_hud.hide()
        self.hint_label.hide()
        self._position_huds()

    def _toggle_hud(self) -> None:
        if self.top_hud.isVisible():
            self._hide_hud(force=True)
        else:
            self.show_hud()

    def _position_huds(self) -> None:
        margin = self._outer_layout.contentsMargins().left()
        if self._drawer_open:
            self.drawer_panel.setFixedWidth(min(316, max(180, self.width() - 2 * margin)))
            self.drawer_panel.move(
                max(margin, self.width() - margin - self.drawer_panel.width()),
                self.canvas_panel.y(),
            )
            self.drawer_panel.resize(self.drawer_panel.width(), self.canvas_panel.height())
            self.drawer_panel.raise_()
        panel_w = self.canvas_panel.width()
        panel_h = self.canvas_panel.height()
        inset = 13 if panel_w >= 440 else 7
        inner_w = max(1, panel_w - 2 * inset)
        compact, tight = panel_w < 560, panel_w < 425
        self.back_btn.setText("‹" if self.width() < 580 else "‹ Truyện")
        if (compact, tight) != self._compact_hud:
            self._compact_hud = compact, tight
            self.prev_chapter_btn.setText("«" if compact else "‹ Chương")
            self.next_chapter_btn.setText("»" if compact else "Chương ›")
            self.prev_page_btn.setText("‹" if compact else "‹ Trang")
            self.next_page_btn.setText("›" if compact else "Trang ›")
            self.retranslate_btn.setText("↻" if tight else "Dịch lại")
            self.drawer_btn.setText("≡" if tight else "Từ điển")
        self.original_btn.setText("◧" if panel_w < 355 else "Ảnh gốc")
        rtl = self._store.state.page_direction == "rtl"
        direction = "Phải → trái" if rtl else "Trái → phải"
        self.direction_btn.setText(("RTL" if rtl else "LTR") if compact else direction)
        self.direction_btn.setToolTip(f"Hướng đọc hiện tại: {direction}")
        header_width = max(1, self.width() - 2 * margin)
        self.top_hud.setGeometry(margin, 8 if self._focus_mode else 12, header_width, 45)
        self.canvas_hud.setGeometry(inset, 9, inner_w, 38)
        self.bottom_hud.setGeometry(inset, max(0, panel_h - 47), inner_w, 38)
        self.hint_label.setGeometry(margin, max(0, self.height() - 28), header_width, 22)

        notice_width = min(460, inner_w)
        notice_height = self.error_notice.sizeHint().height()
        if self._failed_page is not None:
            button_width = self.retry_btn.sizeHint().width() if not self.retry_btn.isHidden() else 0
            label_height = self.error_label.heightForWidth(max(1, notice_width - button_width - 24))
            notice_height = max(notice_height, label_height + 10)
        self.error_notice.setGeometry(inset, 51, notice_width, notice_height)

        self.corner_loading_pill.adjustSize()
        pill_w = self.corner_loading_pill.sizeHint().width()
        pill_h = self.corner_loading_pill.sizeHint().height()
        pill_y = 51
        if self._failed_page is not None and panel_w < notice_width + pill_w + 2 * inset:
            pill_y += notice_height + 6
        self.corner_loading_pill.setGeometry(
            max(inset, panel_w - pill_w - inset), pill_y, pill_w, pill_h
        )
        self.prefetch_status.adjustSize()
        self.prefetch_status.move(
            max(inset, panel_w - self.prefetch_status.width() - inset), max(0, panel_h - 72)
        )
        for status in (self.error_notice, self.corner_loading_pill, self.prefetch_status):
            status.raise_()

    def _toggle_drawer(self) -> None:
        state = self._store.dispatch(ToggleSidebarIntent())
        if state.sidebar_open:
            self.gloss_src_input.setFocus()
        else:
            self.focus_reader()

    def _toggle_direction(self) -> None:
        direction = "ltr" if self._store.state.page_direction == "rtl" else "rtl"
        self._store.dispatch(SetDisplayDirectionIntent(direction))

    def _retry_current_page(self) -> None:
        current = self._store.state.current_page
        if current is not None and current.status in (PageStatus.READY, PageStatus.ERROR):
            if self._has_page_image(current.page_index):
                self._store.dispatch(RetranslateCurrentPageIntent())
            elif self._on_retry_chapter is not None:
                self._on_retry_chapter()

    def _retry_failed_page(self) -> None:
        if self._failed_page is None:
            return
        if self._has_page_image(self._failed_page.page_index):
            self._store.dispatch(RetranslatePageIntent(self._failed_page.page_index))
        elif self._on_retry_chapter is not None:
            self._on_retry_chapter()

    def _has_page_image(self, page_index: int) -> bool:
        return any(
            canvas._page_vm is not None
            and canvas._page_vm.page_index == page_index
            and not canvas._orig_pixmap.isNull()
            for canvas in self._canvases
        )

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
        if (
            self._syncing_scroll or self._pending_scroll is not None
            or self._store.state.mode != ReaderMode.LONG_STRIP
        ):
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
        else:
            self._canvas_fit_timer.start(0)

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

    def _reconcile_canvases(self, pages: tuple[PageViewModel, ...], *, vertical: bool) -> None:
        existing = {
            canvas._page_vm.page_index: canvas
            for canvas in self._canvases
            if canvas._page_vm is not None
        }
        indices = {page.page_index for page in pages}
        available = [canvas for i, canvas in existing.items() if i not in indices]
        ordered = []
        for page in pages:
            canvas = existing.get(page.page_index)
            if canvas is None:
                if available:
                    canvas = available.pop()
                else:
                    canvas = ZenFadeCanvas(
                        self._page_row_widget,
                        image_resolver=self._resolve_page_bytes,
                    )
                    canvas.set_reduce_motion(self._reduce_motion)
                    canvas.installEventFilter(self)
            ordered.append(canvas)

        if ordered == self._canvases and vertical == self._page_row_widget.isHidden():
            return
        for canvas in self._canvases:
            self._page_row_layout.removeWidget(canvas)
            self.viewport_layout.removeWidget(canvas)
        for canvas in available:
            canvas.hide()
            canvas.deleteLater()

        self._canvases = ordered
        self._page_row_widget.setVisible(not vertical)
        self.viewport_layout.setAlignment(
            Qt.AlignmentFlag.AlignTop if vertical else Qt.AlignmentFlag.AlignVCenter
        )
        for canvas in ordered:
            if vertical:
                self.viewport_layout.addWidget(canvas, alignment=Qt.AlignmentFlag.AlignHCenter)
            else:
                self._page_row_layout.addWidget(canvas, alignment=Qt.AlignmentFlag.AlignCenter)
            canvas.show()

    def _resolve_page_bytes(self, page_hash: str, translated: bool) -> bytes | None:
        return self._store.get_page_bytes(page_hash, translated=translated)

    def _fit_canvases(self) -> None:
        if not self._canvases:
            return
        state = self._store.state
        viewport = self.scroll_area.viewport()
        avail_w = max(1, viewport.width() - 12)
        avail_h = max(1, viewport.height() - 10)
        vertical = state.mode == ReaderMode.LONG_STRIP
        zoom = self._zoom_factor
        zoomed_in = zoom > 1.001

        self.scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if zoomed_in
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )

        anchor = self._pending_scroll or (self._current_scroll_anchor() if vertical else None)
        if vertical:
            # Default 100% fills the reader viewport width cleanly; zoom scales proportionally.
            width = max(120, round(avail_w * zoom))
            height = None
        else:
            count = len(self._canvases)
            base_w = max(1, (avail_w - (count - 1) * 11) // count)
            base_h = avail_h
            # Default 100% scales to full window viewport (no artificial 620px/860px cap).
            width = max(80, round(base_w * zoom))
            height = max(80, round(base_h * zoom))

        self._syncing_scroll = True
        changed = False
        try:
            for canvas in self._canvases:
                if canvas.fit_page(width, height):
                    changed = True
            self.viewport_layout.activate()
            if vertical:
                bar = self.scroll_area.verticalScrollBar()
                top = bar.value()
                offsets = []
                offset = self.viewport_layout.contentsMargins().top()
                for canvas in self._canvases:
                    offsets.append(offset)
                    offset += canvas.height() + self.viewport_layout.spacing()
                if anchor is not None:
                    index, fraction = anchor
                    top = round(offsets[index] + fraction * self._canvases[index].height())
                    top = max(0, min(top, offset - viewport.height()))
                margin = max(1, viewport.height())
                for canvas, y in zip(self._canvases, offsets, strict=True):
                    if y + canvas.height() < top - margin or y > top + 2 * margin:
                        canvas.release_images()
                    elif canvas._page_vm is not None:
                        canvas.set_page(canvas._page_vm, peek_original=state.viewing_original)
                        if canvas.fit_page(width, height):
                            changed = True
                self.viewport_layout.activate()
        finally:
            self._syncing_scroll = False
        if anchor is not None and (changed or self._pending_scroll is not None):
            self._pending_scroll = anchor
            self._scroll_sync_timer.start(0)

    def _current_scroll_anchor(self) -> tuple[int, float] | None:
        index = self._store.state.current_index
        if not 0 <= index < len(self._canvases):
            return None
        canvas = self._canvases[index]
        if canvas._page_vm is None or canvas._page_vm.page_index != index:
            return None
        scroll = self.scroll_area.verticalScrollBar().value()
        return index, (scroll - canvas.y()) / max(1, canvas.height())

    def _settle_scroll(self) -> None:
        if self._pending_scroll is None:
            return
        index, fraction = self._pending_scroll
        self._pending_scroll = None
        if self._store.state.mode != ReaderMode.LONG_STRIP or not 0 <= index < len(self._canvases):
            return
        canvas = self._canvases[index]
        self._syncing_scroll = True
        try:
            position = round(canvas.y() + fraction * canvas.height())
            self.scroll_area.verticalScrollBar().setValue(position)
        finally:
            self._syncing_scroll = False

    def _render_page_status(self, state: ReaderState) -> None:
        current = state.current_page
        active = state.visible_pages if state.mode != ReaderMode.LONG_STRIP else (current,)
        active = tuple(page for page in active if page is not None)
        pending = next(
            (page for page in active if page.status in (PageStatus.IDLE, PageStatus.TRANSLATING)),
            None,
        )
        self.corner_loading_pill.setVisible(pending is not None)
        self._refresh_corner_spinner()
        if pending is not None:
            self.corner_loading_label.setText(f"Đang dịch trang {pending.page_index + 1}…")

        prefetch = [
            page for page in state.pages[state.current_index + len(active) :]
            if page.status == PageStatus.TRANSLATING
        ]
        self.prefetch_status.setVisible(bool(prefetch))
        if prefetch:
            self.prefetch_status.setText(f"Đang nạp trước {len(prefetch)} trang")
            self.prefetch_status.setToolTip(
                "Trang " + ", ".join(str(page.page_index + 1) for page in prefetch)
            )

        self._failed_page = next((page for page in active if page.status == PageStatus.ERROR), None)
        self.error_notice.setVisible(self._failed_page is not None)
        if self._failed_page is not None:
            page = self._failed_page
            has_original = self._has_page_image(page.page_index)
            self.error_label.setText(
                f"Trang {page.page_index + 1} chưa dịch được. Đang hiển thị ảnh gốc."
                if has_original else f"Không tải được ảnh trang {page.page_index + 1}."
            )
            self.error_label.setToolTip(page.error_message)
            self.retry_btn.setText("Dịch lại trang" if has_original else "Mở lại chương")
            self.retry_btn.setVisible(has_original or self._on_retry_chapter is not None)
        self.retranslate_btn.setEnabled(
            current is not None
            and current.status in (PageStatus.READY, PageStatus.ERROR)
            and (self._has_page_image(current.page_index) or self._on_retry_chapter is not None)
        )

    def _refresh_corner_spinner(self) -> None:
        self._corner_spinner.setVisible(not self._reduce_motion)
        active = self.isVisible() and not self.corner_loading_pill.isHidden()
        if active and not self._reduce_motion:
            if self._corner_spinner.aniGroup.state() != QAbstractAnimation.State.Running:
                self._corner_spinner.start()
        else:
            self._corner_spinner.stop()

    def _render_heading(self, state: ReaderState) -> None:
        self.title_label.setText(state.series_title)
        self.title_label.setToolTip(state.series_title)
        source = state.source_language.strip().lower()
        if source in ("vi", "vie"):
            translation = "Bản tiếng Việt"
        else:
            quality = "Dịch kỹ" if state.prefer_high_quality else "Dịch nhanh"
            translation = quality
            if source not in ("", "auto"):
                translation = f"{source.upper()} → VI · {quality}"
        subtitle = " · ".join(part for part in (state.chapter_label, translation) if part)
        self.chapter_label.setText(subtitle if state.chapter_id else "")
        self.chapter_label.setToolTip(subtitle if state.chapter_id else "")

    def render_state(self, state: ReaderState) -> None:
        new_chapter = state.chapter_generation != self._last_chapter_generation
        mode_changed = state.mode != self._last_rendered_mode
        vertical = state.mode == ReaderMode.LONG_STRIP
        if new_chapter:
            self._strip_anchor = None
        elif self._last_rendered_mode == ReaderMode.LONG_STRIP and not vertical:
            self._strip_anchor = self._current_scroll_anchor()
        if not vertical or not state.pages:
            self._pending_scroll = None

        visible = state.visible_pages
        if state.mode == ReaderMode.DOUBLE and state.page_direction == "rtl":
            visible = tuple(reversed(visible))
        self._reconcile_canvases(visible, vertical=vertical)
        for canvas, page in zip(self._canvases, visible, strict=True):
            if vertical:
                if canvas._page_vm is None or canvas._page_vm.page_hash != page.page_hash:
                    canvas.release_images()
                    canvas._natural_size = QSize()
                canvas._page_vm = page
            else:
                canvas.set_page(page, peek_original=state.viewing_original)

        if vertical and not self._scrolling_from_user and (
            new_chapter or mode_changed or state.current_index != self._last_rendered_index
        ):
            anchor = self._strip_anchor if mode_changed else None
            self._pending_scroll = (state.current_index, 0.0)
            if anchor and anchor[0] == state.current_index:
                self._pending_scroll = anchor
        self._fit_canvases()
        self._last_chapter_generation = state.chapter_generation
        self._last_rendered_index = state.current_index
        self._last_rendered_mode = state.mode

        self._render_heading(state)
        current = state.current_index + 1 if state.total_pages else 0
        self.status_label.setText(f"{current} / {state.total_pages}")
        self.page_slider.setAccessibleDescription(f"Trang {current} trên {state.total_pages}")
        self._refresh_navigation(state)
        self.page_slider.blockSignals(True)
        self.page_slider.setMaximum(max(0, state.total_pages - 1))
        self.page_slider.setValue(state.current_index)
        self.page_slider.blockSignals(False)

        mode_idx = self.mode_combo.findData(state.mode.value)
        if mode_idx >= 0 and self.mode_combo.currentIndex() != mode_idx:
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentIndex(mode_idx)
            self.mode_combo.blockSignals(False)

        self.original_btn.setChecked(state.viewing_original)
        self.original_btn.setEnabled(bool(state.pages))
        self.drawer_btn.setChecked(state.sidebar_open)
        if self._drawer_open != state.sidebar_open:
            self._drawer_open = state.sidebar_open
            self.drawer_panel.setVisible(state.sidebar_open)
            self._update_reader_margins()
        self._render_page_status(state)
        self._render_focus_mode(state.focus_mode)

        if state.glossary != self._last_glossary:
            self._last_glossary = state.glossary
            self.glossary_empty_label.setVisible(not state.glossary)
            self.glossary_table.setRowCount(len(state.glossary))
            for row, entry in enumerate(state.glossary):
                self.glossary_table.setItem(row, 0, QTableWidgetItem(entry.src))
                self.glossary_table.setItem(row, 1, QTableWidgetItem(entry.vi))
                self.glossary_table.setItem(row, 2, QTableWidgetItem(entry.category.value))
        self._position_huds()

    def _render_focus_mode(self, focused: bool) -> None:
        if self._focus_mode == focused:
            return
        self._focus_mode = focused
        self.focus_btn.setChecked(focused)
        self.focus_btn.setText("Thoát tập trung" if focused else "Tập trung")
        if focused:
            self._canvas_layout.setContentsMargins(4, 4, 4, 4)
        else:
            self._canvas_layout.setContentsMargins(8, 44, 8, 46)
        self._update_reader_margins()
        self.show_hud()
        self.focus_mode_changed.emit(focused)

    def _update_reader_margins(self) -> None:
        margin, top, bottom = (4, 6, 4) if self._focus_mode else (12, 58, 26)
        drawer_space = 328 if self._drawer_open and self.width() >= 760 else 0
        self._outer_layout.setContentsMargins(margin, top, margin + drawer_space, bottom)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        etype = event.type()
        if etype == QEvent.Type.Resize and obj is self.scroll_area.viewport():
            self._canvas_fit_timer.start(0)
            self._position_huds()
        if etype == QEvent.Type.Wheel and isinstance(event, QWheelEvent):
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                delta = event.angleDelta().y()
                if delta > 0:
                    self.zoom_in()
                elif delta < 0:
                    self.zoom_out()
                event.accept()
                return True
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
        mods = event.modifiers()
        if mods & Qt.KeyboardModifier.ControlModifier:
            if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
                self.zoom_in()
                event.accept()
                return True
            if key in (Qt.Key.Key_Minus, Qt.Key.Key_Underscore):
                self.zoom_out()
                event.accept()
                return True
            if key == Qt.Key.Key_0:
                self.reset_zoom()
                event.accept()
                return True
        if key == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._store.dispatch(SetPeekOriginalIntent(True))
            event.accept()
            return True
        if key in (Qt.Key.Key_Right, Qt.Key.Key_Left, Qt.Key.Key_PageDown, Qt.Key.Key_PageUp):
            # Existing installations retain their arrow mapping until an in-reader
            # direction is chosen. Page Up/Down always move through reading order.
            rtl = self._store.state.display_direction == "rtl"
            forward = key == Qt.Key.Key_PageDown or key == (
                Qt.Key.Key_Left if rtl else Qt.Key.Key_Right
            )
            self._store.dispatch(NextPageIntent() if forward else PrevPageIntent())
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
            self._retry_current_page()
            event.accept()
            return True
        if key == Qt.Key.Key_Escape:
            if self._drawer_open:
                self._toggle_drawer()
                event.accept()
                return True
            if self.focus_mode:
                self._store.dispatch(ToggleFocusModeIntent())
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
        self._refresh_corner_spinner()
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
        self._update_reader_margins()
        self._position_huds()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._idle_timer.stop()
        self._corner_spinner.stop()
        if self._store.state.peek_original:
            self._store.dispatch(SetPeekOriginalIntent(False))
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
        self._canvas_fit_timer.stop()
        self._scroll_sync_timer.stop()
        self._unsub_state()
        self._unsub_effect()
        super().closeEvent(event)
