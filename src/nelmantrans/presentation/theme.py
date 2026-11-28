"""Dark-first MangaDex Fluent Design System tokens and QSS helpers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ThemePalette:
    """Contrast-checked dark palette inspired by MangaDex + WinUI 3 Fluent."""

    canvas_bg: str = "#0F1014"
    zen_bg: str = "#090A0D"
    card_bg: str = "#181A20"
    card_hover: str = "#20232C"
    elevated_bg: str = "#222530"
    border_subtle: str = "#2B2F3B"
    accent: str = "#FF6740"
    accent_hover: str = "#FF7C59"
    text_primary: str = "#F4F4F6"
    text_secondary: str = "#A1A6B5"
    text_muted: str = "#6E7385"
    status_ready: str = "#34D399"
    status_translating: str = "#FBBF24"
    status_error: str = "#F87171"


PALETTE = ThemePalette()


def build_global_qss() -> str:
    """Return subtle global QSS harmonizing scrollbars, cards, and dark surfaces."""
    return (
        f"QWidget {{ color: {PALETTE.text_primary}; "
        "font-family: 'Segoe UI Variable', 'Segoe UI'; }"
        f"QScrollArea {{ background: transparent; border: none; }}"
        f"QTableWidget {{ background-color: {PALETTE.card_bg}; "
        f"border: 1px solid {PALETTE.border_subtle}; border-radius: 6px; }}"
    )
