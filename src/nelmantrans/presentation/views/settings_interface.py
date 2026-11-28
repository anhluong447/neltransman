"""Application settings interface."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    ComboBox,
    PrimaryPushButton,
    RadioButton,
    ScrollArea,
    SwitchButton,
    TitleLabel,
)

from nelmantrans.presentation.app.intents import SetThemeModeIntent, UpdateSettingsIntent
from nelmantrans.presentation.app.state import AppState, ThemeMode
from nelmantrans.presentation.app.store import AppStore


class SettingsInterface(ScrollArea):
    """Fluent settings screen for default language, model quality tier, and reader layout."""

    def __init__(self, app_store: AppStore, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsInterface")
        self._store = app_store
        self._form_settings: tuple[str, str, bool] | None = None

        container = QWidget(self)
        root = QVBoxLayout(container)
        root.setContentsMargins(28, 24, 28, 24)
        root.setSpacing(14)
        root.addWidget(TitleLabel("Cài đặt ứng dụng", container))

        appearance = CardWidget(container)
        appearance_layout = QVBoxLayout(appearance)
        appearance_layout.setContentsMargins(20, 16, 20, 16)
        heading = BodyLabel("Giao diện", appearance)
        appearance_layout.addWidget(heading)
        themes = QHBoxLayout()
        self.dream_theme_btn = RadioButton("Vườn Mơ · Sáng", appearance)
        self.night_theme_btn = RadioButton("Đêm Sao · Tối", appearance)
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

        card = CardWidget(container)
        form = QVBoxLayout(card)
        form.setContentsMargins(20, 18, 20, 18)
        form.setSpacing(14)

        row1 = QHBoxLayout()
        row1.addWidget(BodyLabel("Ngôn ngữ nguồn mặc định:", card))
        self.lang_combo = ComboBox(card)
        self.lang_combo.addItem("Tất cả", userData="all")
        self.lang_combo.addItem("Nhật (ja)", userData="ja")
        self.lang_combo.addItem("Anh (en)", userData="en")
        self.lang_combo.addItem("Trung (zh)", userData="zh")
        self.lang_combo.addItem("Hàn (ko)", userData="ko")
        row1.addStretch(1)
        row1.addWidget(self.lang_combo)
        form.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(BodyLabel("Chế độ đọc mặc định:", card))
        self.mode_combo = ComboBox(card)
        self.mode_combo.addItem("Single Page", userData="single")
        self.mode_combo.addItem("Double Spread", userData="double")
        self.mode_combo.addItem("Long Strip", userData="long_strip")
        row2.addStretch(1)
        row2.addWidget(self.mode_combo)
        form.addLayout(row2)

        row3 = QHBoxLayout()
        row3.addWidget(BodyLabel("Ưu tiên model Pro cho dịch live:", card))
        self.pro_switch = SwitchButton(card)
        row3.addStretch(1)
        row3.addWidget(self.pro_switch)
        form.addLayout(row3)

        self.save_btn = PrimaryPushButton("Lưu cài đặt", card)
        self.save_btn.clicked.connect(self._on_save)
        form.addWidget(self.save_btn, alignment=Qt.AlignmentFlag.AlignRight)

        self._settings_layout = root
        root.addWidget(card)
        root.addStretch(1)
        self.setWidget(container)
        self.setWidgetResizable(True)
        self.enableTransparentBackground()

    def _on_save(self) -> None:
        self._store.dispatch(
            UpdateSettingsIntent(
                replace(
                    self._store.state.settings,
                    default_source_language=str(self.lang_combo.currentData() or "all"),
                    prefer_high_quality=self.pro_switch.isChecked(),
                    default_reader_mode=str(self.mode_combo.currentData() or "single"),
                )
            )
        )

    def add_diagnostics_action(self, open_dialog: Callable[[], None]) -> None:
        button = PrimaryPushButton("Chẩn đoán", self)
        button.clicked.connect(open_dialog)
        self._settings_layout.insertWidget(self._settings_layout.count() - 1, button)

    def render_state(self, state: AppState) -> None:
        self.dream_theme_btn.setChecked(state.settings.theme_mode == ThemeMode.DREAM)
        self.night_theme_btn.setChecked(state.settings.theme_mode == ThemeMode.NIGHT)

        form_settings = (
            state.settings.default_source_language,
            state.settings.default_reader_mode,
            state.settings.prefer_high_quality,
        )
        if form_settings == self._form_settings:
            return
        self._form_settings = form_settings
        lang_idx = self.lang_combo.findData(state.settings.default_source_language)
        if lang_idx >= 0 and self.lang_combo.currentIndex() != lang_idx:
            self.lang_combo.blockSignals(True)
            self.lang_combo.setCurrentIndex(lang_idx)
            self.lang_combo.blockSignals(False)

        mode_idx = self.mode_combo.findData(state.settings.default_reader_mode)
        if mode_idx >= 0 and self.mode_combo.currentIndex() != mode_idx:
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentIndex(mode_idx)
            self.mode_combo.blockSignals(False)

        self.pro_switch.blockSignals(True)
        self.pro_switch.setChecked(state.settings.prefer_high_quality)
        self.pro_switch.blockSignals(False)
