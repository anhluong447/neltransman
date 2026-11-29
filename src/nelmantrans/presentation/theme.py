"""Vườn Mơ and Đêm Sao palettes for the desktop shell."""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass

from PySide6.QtCore import QPropertyAnimation
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QStyle, QWidget
from qfluentwidgets import Theme, qconfig
from qfluentwidgets.common.style_sheet import (
    StyleSheetBase,
    addStyleSheet,
    setStyleSheet,
    styleSheetManager,
)
from shiboken6 import isValid

from nelmantrans.presentation.app.state import ThemeMode

_SPI_GETCLIENTAREAANIMATION = 0x1042


@dataclass(frozen=True)
class ThemePalette:
    canvas_bg: str = "#F8F7FC"
    zen_bg: str = "#EEE8F3"
    card_bg: str = "#FDFBFF"
    elevated_bg: str = "#F1EDF9"
    border_subtle: str = "#D7CDE3"
    accent: str = "#6746B4"
    on_accent: str = "#FFFFFF"
    text_primary: str = "#282139"
    text_secondary: str = "#655E76"
    text_muted: str = "#726780"


DREAM_PALETTE = ThemePalette()
NIGHT_PALETTE = ThemePalette(
    canvas_bg="#151526",
    zen_bg="#100E1B",
    card_bg="#222238",
    elevated_bg="#2C2A47",
    border_subtle="#4B435E",
    accent="#C7ADFF",
    on_accent="#27183D",
    text_primary="#F5EEFB",
    text_secondary="#C2B8D4",
    text_muted="#A094B7",
)


def palette_for(mode: ThemeMode) -> ThemePalette:
    return NIGHT_PALETTE if mode == ThemeMode.NIGHT else DREAM_PALETTE


class _PaletteStyle(StyleSheetBase):
    def __init__(self, rules: Callable[[ThemePalette], str]) -> None:
        self._rules = rules

    def content(self, theme: Theme = Theme.AUTO) -> str:
        current = qconfig.theme if theme == Theme.AUTO else theme
        return self._rules(NIGHT_PALETTE if current == Theme.DARK else DREAM_PALETTE)


def style_with_palette(widget: QWidget, rules: Callable[[ThemePalette], str]) -> None:
    """Register both variants so the existing widget repaints on a Fluent theme change."""
    addStyleSheet(widget, _PaletteStyle(rules))


def _animations_enabled() -> bool:
    windows = getattr(ctypes, "windll", None)
    if windows is not None:
        enabled = wintypes.BOOL()
        if windows.user32.SystemParametersInfoW(
            _SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(enabled), 0,
        ):
            return bool(enabled.value)
    return QApplication.style().styleHint(QStyle.StyleHint.SH_Widget_Animation_Duration) > 0


def apply_fluent_theme(
    mode: ThemeMode, window: QWidget, reduce_motion: bool = False,
) -> ThemePalette:
    palette = palette_for(mode)
    qt_theme = Theme.DARK if mode == ThemeMode.NIGHT else Theme.LIGHT
    duration = 170 if not reduce_motion and _animations_enabled() else 0
    for animation in window.findChildren(QPropertyAnimation):
        if animation.propertyName() == b"backgroundColor":
            animation.setDuration(duration)
    qconfig.set(qconfig.themeMode, qt_theme, save=False)
    qconfig.set(qconfig.themeColor, QColor(palette.accent), save=False)
    # Refresh each source once. QFluentWidgets' default refresh re-registers the
    # composed stylesheets and nests another copy of the custom rules on every switch.
    for widget, source in tuple(styleSheetManager.items()):
        if isValid(widget):
            setStyleSheet(widget, source, register=False)
    qconfig.themeChangedFinished.emit()
    return palette


def set_secondary_text(widget: QWidget) -> None:
    style_with_palette(widget, lambda palette: f"QLabel {{ color: {palette.text_secondary}; }}")


def build_global_qss(palette: ThemePalette) -> str:
    """Return the shared typography and table styling for the active palette."""
    return (
        f"QWidget {{ color: {palette.text_primary}; "
        "font-family: 'Segoe UI Variable', 'Segoe UI'; }"
        "QScrollArea { background: transparent; border: none; }"
        f"QTableWidget {{ background-color: {palette.card_bg}; "
        f"border: 1px solid {palette.border_subtle}; border-radius: 6px; }}"
    )
