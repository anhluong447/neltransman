"""Vườn Mơ and Đêm Sao palettes for the desktop shell."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtWidgets import QWidget
from qfluentwidgets.common.style_sheet import CustomStyleSheet, addStyleSheet

from nelmantrans.presentation.app.state import ThemeMode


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


def style_with_palette(widget: QWidget, rules: Callable[[ThemePalette], str]) -> None:
    """Register both variants so the existing widget repaints on a Fluent theme change."""
    themed = CustomStyleSheet(widget).setCustomStyleSheet(
        rules(DREAM_PALETTE), rules(NIGHT_PALETTE),
    )
    addStyleSheet(widget, themed)


def set_secondary_text(widget: QWidget) -> None:
    style_with_palette(widget, lambda palette: f"color: {palette.text_secondary};")


def build_global_qss(palette: ThemePalette) -> str:
    """Return the shared typography and table styling for the active palette."""
    return (
        f"QWidget {{ color: {palette.text_primary}; "
        "font-family: 'Segoe UI Variable', 'Segoe UI'; }"
        "QScrollArea { background: transparent; border: none; }"
        f"QTableWidget {{ background-color: {palette.card_bg}; "
        f"border: 1px solid {palette.border_subtle}; border-radius: 6px; }}"
    )
