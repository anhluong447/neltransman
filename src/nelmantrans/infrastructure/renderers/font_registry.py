"""Registry of bundled SIL OFL Vietnamese manga fonts plus optional local custom fonts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

DEFAULT_FONT_ID = "patrick_hand"

_SYSTEM_FALLBACK_FONTS: tuple[str, ...] = (
    "segoeuib.ttf",
    "tahomabd.ttf",
    "calibrib.ttf",
    "arialbd.ttf",
    "DejaVuSans-Bold.ttf",
)


@dataclass(frozen=True)
class MangaFontPreset:
    """Selectable Vietnamese typesetting font preset."""

    font_id: str
    label: str
    file_name: str | None = None
    variation: str | None = None
    custom_path: Path | None = None


_BUNDLED_PRESETS: tuple[MangaFontPreset, ...] = (
    MangaFontPreset("patrick_hand", "Patrick Hand", "PatrickHand-Regular.ttf"),
    MangaFontPreset(
        "playpen_semibold", "Playpen Sans SemiBold", "PlaypenSans-Bold.ttf", "SemiBold"
    ),
    MangaFontPreset("playpen_bold", "Playpen Sans Bold", "PlaypenSans-Bold.ttf", "Bold"),
    MangaFontPreset("shantell_bold", "Shantell Sans Bold", "ShantellSans-Bold.ttf", "Bold"),
    MangaFontPreset("mali_bold", "Mali Bold", "Mali-Bold.ttf"),
    MangaFontPreset("mali_semibold", "Mali SemiBold", "Mali-SemiBold.ttf"),
    MangaFontPreset("baloo2_semibold", "Baloo 2 SemiBold", "Baloo2-SemiBold.ttf", "SemiBold"),
    MangaFontPreset("nunito_bold", "Nunito Bold", "Nunito-Bold.ttf", "Bold"),
    MangaFontPreset("pangolin", "Pangolin", "Pangolin-Regular.ttf"),
    MangaFontPreset(
        "grandstander_semibold",
        "Grandstander SemiBold",
        "Grandstander-Bold.ttf",
        "SemiBold",
    ),
    MangaFontPreset("system_segoe", "Segoe UI Bold (Hệ thống)", None),
)


def bundled_fonts_dir() -> Path:
    """Return the package directory holding bundled SIL OFL Vietnamese fonts."""
    return Path(__file__).resolve().parents[2] / "resources" / "fonts"


def list_font_presets(custom_fonts_dir: Path | None = None) -> tuple[MangaFontPreset, ...]:
    """List bundled OFL presets plus any user-supplied .ttf/.otf files in ``custom_fonts_dir``."""
    base_dir = bundled_fonts_dir()
    presets: list[MangaFontPreset] = []
    for preset in _BUNDLED_PRESETS:
        if preset.file_name is None or (base_dir / preset.file_name).is_file():
            presets.append(preset)

    if custom_fonts_dir is not None and custom_fonts_dir.is_dir():
        seen_ids = {p.font_id for p in presets}
        custom_files = sorted(
            (
                p
                for p in custom_fonts_dir.iterdir()
                if p.is_file() and p.suffix.lower() in (".ttf", ".otf")
            ),
            key=lambda p: p.name.casefold(),
        )
        for fp in custom_files:
            cid = f"custom:{fp.name}"
            if cid in seen_ids:
                continue
            seen_ids.add(cid)
            presets.append(
                MangaFontPreset(
                    font_id=cid,
                    label=f"{fp.stem} (Tùy chỉnh)",
                    custom_path=fp,
                )
            )
    return tuple(presets)


def get_font_options(custom_fonts_dir: Path | None = None) -> tuple[tuple[str, str], ...]:
    """Return ``((font_id, display_label), ...)`` pairs suitable for UI dropdown menus."""
    return tuple((p.font_id, p.label) for p in list_font_presets(custom_fonts_dir))


def resolve_font_spec(
    font_id: str | None = None,
    *,
    custom_fonts_dir: Path | None = None,
) -> tuple[str, tuple[str, ...], str | None]:
    """Resolve ``font_id`` to ``(resolved_id, font_candidates, variation_name)`` with fallbacks."""
    presets = list_font_presets(custom_fonts_dir)
    by_id = {p.font_id: p for p in presets}
    target_id = (font_id or "").strip() or DEFAULT_FONT_ID
    preset = by_id.get(target_id) or by_id.get(DEFAULT_FONT_ID) or presets[0]

    base_dir = bundled_fonts_dir()
    default_ttf = base_dir / "PatrickHand-Regular.ttf"
    candidates: list[str] = []

    if preset.custom_path is not None and preset.custom_path.is_file():
        candidates.append(str(preset.custom_path))
    elif preset.file_name is not None:
        bundled = base_dir / preset.file_name
        if bundled.is_file():
            candidates.append(str(bundled))

    if default_ttf.is_file() and str(default_ttf) not in candidates:
        candidates.append(str(default_ttf))
    for sys_font in _SYSTEM_FALLBACK_FONTS:
        if sys_font not in candidates:
            candidates.append(sys_font)

    return preset.font_id, tuple(candidates), preset.variation
