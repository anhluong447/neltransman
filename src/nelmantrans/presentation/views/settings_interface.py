"""Grouped reader, appearance, translation, and diagnostics settings."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    LargeTitleLabel,
    MessageBox,
    PrimaryPushButton,
    PushButton,
    RadioButton,
    ScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    SwitchButton,
)

from nelmantrans.presentation.app.intents import SetThemeModeIntent, UpdateSettingsIntent
from nelmantrans.presentation.app.state import AppState, ThemeMode
from nelmantrans.presentation.app.store import AppStore
from nelmantrans.presentation.theme import ThemePalette, set_secondary_text, style_with_palette


def _settings_style(palette: ThemePalette) -> str:
    return (
        f"#settingsInterface, #settingsViewport, #settingsCanvas {{ "
        f"background: {palette.canvas_bg}; border: 0; }}"
        f"#settingsCard {{ background: {palette.card_bg}; border: 1px solid "
        f"{palette.border_subtle}; border-radius: 14px; }}"
        f"#settingsAppearance {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
        f"stop:0 {palette.card_bg}, stop:1 {palette.elevated_bg}); "
        f"border: 1px solid {palette.border_subtle}; border-radius: 14px; }}"
        f"#dreamChoice, #nightChoice {{ background: {palette.card_bg}; "
        f"border: 1px solid {palette.border_subtle}; border-radius: 10px; padding: 7px 11px; }}"
        f"#dreamChoice:checked, #nightChoice:checked {{ border-color: {palette.accent}; }}"
    )


def _settings_panel(
    parent: QWidget, title: str, *, appearance: bool = False
) -> tuple[QFrame, QVBoxLayout]:
    panel = QFrame(parent)
    panel.setObjectName("settingsAppearance" if appearance else "settingsCard")
    box = QVBoxLayout(panel)
    box.setContentsMargins(18, 16, 18, 16)
    box.setSpacing(12)
    box.addWidget(SubtitleLabel(title, panel))
    return panel, box


def _setting_row(box: QVBoxLayout, name: str, description: str, control: QWidget) -> None:
    row = QHBoxLayout()
    row.setSpacing(12)
    labels = QVBoxLayout()
    labels.setSpacing(3)
    label = StrongBodyLabel(name)
    label.setWordWrap(True)
    labels.addWidget(label)
    detail = CaptionLabel(description)
    detail.setWordWrap(True)
    set_secondary_text(detail)
    labels.addWidget(detail)
    row.addLayout(labels, 1)
    control.setAccessibleName(name)
    row.addWidget(control)
    box.addLayout(row)


class SettingsInterface(ScrollArea):
    """Manage local preferences and open the live diagnostics dialog."""

    def __init__(self, app_store: AppStore, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsInterface")
        self.viewport().setObjectName("settingsViewport")
        self._store = app_store
        self._form_settings: tuple[str, str, bool, str, bool, str, int, int] | None = None

        container = QWidget(self)
        container.setObjectName("settingsCanvas")
        root = QVBoxLayout(container)
        root.setContentsMargins(28, 24, 28, 24)
        root.setSpacing(14)
        root.addWidget(LargeTitleLabel("Cài đặt", container))

        appearance, appearance_layout = _settings_panel(container, "Giao diện", appearance=True)
        themes = QHBoxLayout()
        themes.setSpacing(10)
        self.dream_theme_btn = RadioButton("Vườn Mơ · Sáng", appearance)
        self.dream_theme_btn.setObjectName("dreamChoice")
        self.night_theme_btn = RadioButton("Đêm Sao · Tối", appearance)
        self.night_theme_btn.setObjectName("nightChoice")
        self.dream_theme_btn.clicked.connect(
            lambda: self._store.dispatch(SetThemeModeIntent(ThemeMode.DREAM))
        )
        self.night_theme_btn.clicked.connect(
            lambda: self._store.dispatch(SetThemeModeIntent(ThemeMode.NIGHT))
        )
        themes.addWidget(self.dream_theme_btn)
        themes.addWidget(self.night_theme_btn)
        themes.addStretch(1)
        appearance_layout.addLayout(themes)
        root.addWidget(appearance)

        reading, reading_layout = _settings_panel(container, "Trải nghiệm đọc")
        self.mode_combo = ComboBox(reading)
        self.mode_combo.addItem("Một trang", userData="single")
        self.mode_combo.addItem("Hai trang", userData="double")
        self.mode_combo.addItem("Cuộn dọc", userData="long_strip")
        _setting_row(reading_layout, "Bố cục mặc định", "Áp dụng khi mở chương.", self.mode_combo)

        self.direction_combo = ComboBox(reading)
        self.direction_combo.addItem("Theo truyện", userData="auto")
        self.direction_combo.addItem("Phải sang trái", userData="rtl")
        self.direction_combo.addItem("Trái sang phải", userData="ltr")
        _setting_row(
            reading_layout, "Chiều đọc", "Có thể đặt riêng cho từng truyện.", self.direction_combo
        )

        self.gate_combo = ComboBox(reading)
        self.gate_combo.addItem("Mở ngay (không chờ dịch)", userData=0)
        self.gate_combo.addItem("Chờ 1 trang đầu (Nhanh)", userData=1)
        self.gate_combo.addItem("Chờ lô 5 trang", userData=5)
        _setting_row(
            reading_layout,
            "Mở màn đọc",
            "Chọn mở ngay ảnh gốc hoặc dịch trước 1–5 trang đầu.",
            self.gate_combo,
        )
        self.reduce_motion_switch = SwitchButton(reading)
        self.reduce_motion_switch.setOnText("Bật")
        self.reduce_motion_switch.setOffText("Tắt")
        _setting_row(
            reading_layout, "Giảm chuyển động", "Giảm hiệu ứng giao diện.",
            self.reduce_motion_switch,
        )

        translation, translation_layout = _settings_panel(container, "Dịch")
        self.backend_combo = ComboBox(translation)
        self.backend_combo.addItem(
            "Google Lens OCR + Gemini API (Mặc định)", userData="ocr_gemini_api"
        )
        self.backend_combo.addItem("Antigravity CLI", userData="agy_cli")
        _setting_row(
            translation_layout,
            "Phương thức dịch",
            "Mặc định dùng Chrome Lens OCR + Gemini API xoay key, hoặc chọn AGY CLI.",
            self.backend_combo,
        )

        self.ocr_batch_combo = ComboBox(translation)
        self.ocr_batch_combo.addItem("1 trang / lượt (Nhanh trang đầu)", userData=1)
        self.ocr_batch_combo.addItem("3 trang / lượt (Mặc định · Cân bằng)", userData=3)
        self.ocr_batch_combo.addItem("5 trang / lượt (Ngữ cảnh rộng)", userData=5)
        _setting_row(
            translation_layout,
            "Gộp trang Text-Batch (Gemini API)",
            "Số trang gom chung vào 1 lượt gọi Gemini API (giữ ảnh gốc PNG & mạch thoại).",
            self.ocr_batch_combo,
        )

        self._gemini_test_action: Callable[[], None] | None = None
        self.gemini_status_label = CaptionLabel("Chưa nạp .env Gemini API", translation)
        self.gemini_status_label.setWordWrap(True)
        self.test_gemini_btn = PushButton("Kiểm tra kết nối", translation)
        self.test_gemini_btn.setEnabled(False)
        self.test_gemini_btn.clicked.connect(self._on_test_gemini)
        gemini_row = QWidget(translation)
        gemini_layout = QHBoxLayout(gemini_row)
        gemini_layout.setContentsMargins(0, 0, 0, 0)
        gemini_layout.addWidget(self.gemini_status_label)
        gemini_layout.addWidget(self.test_gemini_btn)
        _setting_row(
            translation_layout,
            "Khóa Gemini (.env)",
            "Đọc từ file .env cục bộ, không lưu vào cơ sở dữ liệu.",
            gemini_row,
        )

        self.lang_combo = ComboBox(translation)
        self.lang_combo.addItem("Tự động", userData="all")
        self.lang_combo.addItem("Nhật (ja)", userData="ja")
        self.lang_combo.addItem("Anh (en)", userData="en")
        self.lang_combo.addItem("Trung (zh)", userData="zh")
        self.lang_combo.addItem("Hàn (ko)", userData="ko")
        _setting_row(
            translation_layout, "Ngôn ngữ nguồn", "Tự động dựa vào ngôn ngữ chương.",
            self.lang_combo,
        )

        self.pro_switch = SwitchButton(translation)
        self.pro_switch.setOnText("Bật")
        self.pro_switch.setOffText("Tắt")
        _setting_row(
            translation_layout, "Ưu tiên dịch kỹ", "Dùng model Pro của AGY.", self.pro_switch
        )
        self._cover_cache_action: Callable[[bool], None] | None = None
        self.cover_cache_label = CaptionLabel("Chưa kiểm tra", translation)
        self.cover_cache_btn = PushButton("Xóa bộ đệm", translation)
        self.cover_cache_btn.setEnabled(False)
        self.cover_cache_btn.clicked.connect(self._confirm_clear_covers)
        cache_row = QWidget(translation)
        cache_layout = QHBoxLayout(cache_row)
        cache_layout.setContentsMargins(0, 0, 0, 0)
        cache_layout.addWidget(self.cover_cache_label)
        cache_layout.addWidget(self.cover_cache_btn)
        _setting_row(
            translation_layout, "Bộ đệm bìa", "Ảnh bìa có thể tải lại từ MangaDex.", cache_row,
        )
        translation_layout.addStretch(1)

        bridge, bridge_layout = _settings_panel(container, "Kết nối nội bộ")
        self.bridge_status_label = CaptionLabel("Chưa có thông tin", bridge)
        self.bridge_status_label.setWordWrap(True)
        self._bridge_toggle = PushButton("Bật", bridge)
        self._bridge_toggle.setAccessibleName("Bật Local Bridge")
        self._bridge_toggle.hide()
        self._bridge_action: Callable[[], None] | None = None
        self._bridge_toggle.clicked.connect(self._on_bridge_toggle)
        bridge_controls = QWidget(bridge)
        bridge_controls_layout = QVBoxLayout(bridge_controls)
        bridge_controls_layout.setContentsMargins(0, 0, 0, 0)
        bridge_controls_layout.setSpacing(5)
        bridge_controls_layout.addWidget(self.bridge_status_label)
        bridge_controls_layout.addWidget(self._bridge_toggle, alignment=Qt.AlignmentFlag.AlignRight)
        _setting_row(
            bridge_layout, "Local Bridge", "Nhận chương từ userscript MangaDex.",
            bridge_controls,
        )
        bridge_layout.addStretch(1)

        diagnostics, diagnostics_layout = _settings_panel(container, "Chẩn đoán")
        self._diagnostics_button = PushButton("Mở log", diagnostics)
        self._diagnostics_button.setEnabled(False)
        _setting_row(
            diagnostics_layout, "Nhật ký ứng dụng", "Lọc sự kiện và xuất gói log ZIP.",
            self._diagnostics_button,
        )
        diagnostics_layout.addStretch(1)

        self._grid = QGridLayout()
        self._grid.setSpacing(14)
        self._panels = (reading, translation, bridge, diagnostics)
        self._columns = 0
        self._layout_panels(1)
        root.addLayout(self._grid)
        self._panel_reflow = QTimer(self)
        self._panel_reflow.setSingleShot(True)
        self._panel_reflow.timeout.connect(self._reflow_panels)

        self.save_btn = PrimaryPushButton("Lưu cài đặt", container)
        self.save_btn.clicked.connect(self._on_save)
        root.addWidget(self.save_btn, alignment=Qt.AlignmentFlag.AlignRight)
        root.addStretch(1)
        self.setWidget(container)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        style_with_palette(self, _settings_style)

    def _layout_panels(self, columns: int) -> None:
        if columns == self._columns:
            return
        self._columns = columns
        self._grid.setColumnStretch(0, 1)
        self._grid.setColumnStretch(1, int(columns == 2))
        for index, panel in enumerate(self._panels):
            self._grid.removeWidget(panel)
            self._grid.addWidget(panel, index // columns, index % columns)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # Rebuild the grid after Qt finishes propagating resize through the parent stack.
        self._panel_reflow.start()

    def _reflow_panels(self) -> None:
        self._layout_panels(2 if self.width() >= 780 else 1)

    def _on_save(self) -> None:
        self._store.dispatch(
            UpdateSettingsIntent(
                replace(
                    self._store.state.settings,
                    default_source_language=str(self.lang_combo.currentData() or "all"),
                    prefer_high_quality=self.pro_switch.isChecked(),
                    default_reader_mode=str(self.mode_combo.currentData() or "single"),
                    default_reading_direction=str(self.direction_combo.currentData() or "auto"),
                    reduce_motion=self.reduce_motion_switch.isChecked(),
                    translation_backend=str(
                        self.backend_combo.currentData() or "ocr_gemini_api"
                    ),
                    reader_gate_size=(
                        int(self.gate_combo.currentData())
                        if self.gate_combo.currentData() is not None
                        else 1
                    ),
                    ocr_gemini_batch_size=(
                        int(self.ocr_batch_combo.currentData())
                        if self.ocr_batch_combo.currentData() is not None
                        else 3
                    ),
                )
            )
        )

    def set_gemini_status(self, text: str) -> None:
        self.gemini_status_label.setText(text)

    def set_gemini_test_action(self, action: Callable[[], None] | None) -> None:
        self._gemini_test_action = action
        self.test_gemini_btn.setEnabled(action is not None)

    def set_gemini_test_busy(self, busy: bool) -> None:
        self.test_gemini_btn.setEnabled(not busy and self._gemini_test_action is not None)
        self.test_gemini_btn.setText("Đang kiểm tra..." if busy else "Kiểm tra kết nối")

    def _on_test_gemini(self) -> None:
        if self._gemini_test_action is not None:
            self._gemini_test_action()

    def set_bridge_status(self, address: str | None) -> None:
        self.bridge_status_label.setText(f"Đang lắng nghe · {address}" if address else "Đã dừng")
        action = "Tắt" if address else "Bật"
        self._bridge_toggle.setText(action)
        self._bridge_toggle.setAccessibleName(f"{action} Local Bridge")

    def set_cover_cache_action(self, action: Callable[[bool], None]) -> None:
        self._cover_cache_action = action
        self.cover_cache_btn.setEnabled(True)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._cover_cache_action is not None:
            self._cover_cache_action(False)

    def set_cover_cache_size(self, size: int | None) -> None:
        label = (
            "Không đọc được dung lượng" if size is None else
            f"{size / (1024 * 1024):.1f} MiB" if size >= 1024 * 1024 else
            f"{(size + 1023) // 1024} KiB" if size else "0 KiB"
        )
        self.cover_cache_label.setText(label)
        self.cover_cache_btn.setEnabled(True)

    def _confirm_clear_covers(self) -> None:
        if self._cover_cache_action is None:
            return
        dialog = MessageBox(
            "Xóa ảnh bìa đã lưu?",
            "Ảnh bìa sẽ được tải lại khi cần. Tủ truyện, lịch sử và bản dịch được giữ lại.",
            self.window(),
        )
        dialog.yesButton.setText("Xóa bộ đệm")
        dialog.cancelButton.setText("Hủy")
        if dialog.exec():
            self._cover_cache_action(True)

    def set_bridge_toggle(self, action: Callable[[], None] | None) -> None:
        self._bridge_action = action
        self._bridge_toggle.setVisible(action is not None)

    def set_bridge_busy(self, busy: bool) -> None:
        self._bridge_toggle.setEnabled(not busy)

    def _on_bridge_toggle(self) -> None:
        if self._bridge_action is not None:
            self._bridge_action()

    def add_diagnostics_action(self, open_dialog: Callable[[], None]) -> None:
        self._diagnostics_button.clicked.connect(open_dialog)
        self._diagnostics_button.setEnabled(True)

    def render_state(self, state: AppState) -> None:
        settings = state.settings
        self.dream_theme_btn.setChecked(settings.theme_mode == ThemeMode.DREAM)
        self.night_theme_btn.setChecked(settings.theme_mode == ThemeMode.NIGHT)

        form_settings = (
            settings.default_source_language,
            settings.default_reader_mode,
            settings.prefer_high_quality,
            settings.default_reading_direction,
            settings.reduce_motion,
            settings.translation_backend,
            settings.reader_gate_size,
            settings.ocr_gemini_batch_size,
        )
        if form_settings == self._form_settings:
            return
        self._form_settings = form_settings
        for combo, value in (
            (self.lang_combo, settings.default_source_language),
            (self.mode_combo, settings.default_reader_mode),
            (self.direction_combo, settings.default_reading_direction),
            (self.backend_combo, settings.translation_backend),
            (self.gate_combo, settings.reader_gate_size),
            (self.ocr_batch_combo, settings.ocr_gemini_batch_size),
        ):
            index = combo.findData(value)
            with QSignalBlocker(combo):
                combo.setCurrentIndex(max(index, 0))

        with QSignalBlocker(self.pro_switch), QSignalBlocker(self.reduce_motion_switch):
            self.pro_switch.setChecked(settings.prefer_high_quality)
            self.reduce_motion_switch.setChecked(settings.reduce_motion)
