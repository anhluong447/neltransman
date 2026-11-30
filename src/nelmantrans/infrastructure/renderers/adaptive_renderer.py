"""Adaptive Vietnamese manga renderer (disjoint bubble ownership + safe mask-aware typesetting)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Literal

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from nelmantrans.domain.models import BoundingBox, DetectedBox, TextBoxType, TranslatedBox
from nelmantrans.infrastructure.detectors.bubble_detector import (
    BubbleOwnership,
    compute_disjoint_bubble_ownership,
    estimate_bubble_background,
)
from nelmantrans.infrastructure.diagnostics.records import log_event
from nelmantrans.infrastructure.renderers.font_registry import (
    DEFAULT_FONT_ID,
    resolve_font_spec,
)

_LOG = logging.getLogger(__name__)

_, _DEFAULT_FONT_CANDIDATES, _DEFAULT_FONT_VARIATION = resolve_font_spec(DEFAULT_FONT_ID)
_VI_GLYPH_PROBE = "ăâđêôơưĂÂĐÊÔƠƯệộữả"

LayoutStatus = Literal["fits", "overflow", "unsafe_geometry"]


@dataclass(frozen=True)
class AdaptiveRendererConfig:
    """Configuration for adaptive bubble fill, inpainting, and Vietnamese typesetting."""

    font_candidates: tuple[str, ...] = _DEFAULT_FONT_CANDIDATES
    font_variation: str | None = _DEFAULT_FONT_VARIATION
    min_font_size: int = 11
    max_font_size: int = 28
    line_spacing_ratio: float = 1.24
    edge_variance_threshold: float = 22.0
    color_match_tolerance: float = 28.0
    max_horizontal_expand_px: int = 72
    bubble_padding_px: int = 4
    output_format: str = "PNG"


@dataclass(frozen=True)
class FittedTextLayout:
    """Computed font size, wrapped lines, and bounding metrics for a text box."""

    lines: tuple[str, ...]
    font_size: int
    line_height: int
    total_height: int
    max_line_width: int
    status: LayoutStatus = "fits"


@dataclass(frozen=True)
class MaskLinePlacement:
    """Exact local coordinates for one rendered line inside an ownership mask."""

    text: str
    x: int  # local draw x relative to ownership bbox.x
    y: int  # local draw y relative to ownership bbox.y


@dataclass(frozen=True)
class MaskAwareLayout:
    """Contour-aware layout verified strictly against a bubble's safe interior mask."""

    placements: tuple[MaskLinePlacement, ...]
    font_size: int
    line_height: int
    status: LayoutStatus


def _supports_vietnamese(font: ImageFont.FreeTypeFont) -> bool:
    notdef = bytes(font.getmask("\uffff"))
    return all(bytes(font.getmask(ch)) != notdef for ch in _VI_GLYPH_PROBE)


@lru_cache(maxsize=256)
def load_comic_font(
    size: int,
    candidates: tuple[str, ...] = _DEFAULT_FONT_CANDIDATES,
    variation: str | None = _DEFAULT_FONT_VARIATION,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load the first available Unicode-capable font covering Vietnamese diacritics."""
    for idx, candidate in enumerate(candidates):
        p = Path(candidate)
        paths_to_try = [candidate]
        if not p.is_absolute():
            win_font = Path("C:/Windows/Fonts") / candidate
            if win_font.exists():
                paths_to_try.insert(0, str(win_font))
        for font_ref in paths_to_try:
            try:
                font = ImageFont.truetype(font_ref, size=size)
            except OSError:
                continue
            # Apply requested variable-font weight (e.g. 'SemiBold' / 'Bold') on primary candidate
            if idx == 0 and variation:
                try:
                    raw_names = font.get_variation_names()
                    names = [
                        n.decode("utf-8", "ignore") if isinstance(n, bytes) else str(n)
                        for n in raw_names
                    ]
                    match = (
                        variation
                        if variation in names
                        else next((n for n in names if variation.lower() in n.lower()), None)
                    )
                    if match:
                        font.set_variation_by_name(match)
                except (OSError, AttributeError, ValueError):
                    pass
            if _supports_vietnamese(font):
                return font
    return ImageFont.load_default()


@lru_cache(maxsize=16384)
def _cached_textbbox(
    text: str,
    size: int,
    candidates: tuple[str, ...],
    variation: str | None,
    stroke_width: int = 0,
) -> tuple[int, int, int, int]:
    """Thread-safe cached single-line text bounding box matching ImageDraw.textbbox((0,0), ...)."""
    font = load_comic_font(size, candidates, variation)
    try:
        tb = font.getbbox(text, stroke_width=stroke_width)
    except TypeError:
        probe = Image.new("RGB", (1, 1))
        tb = ImageDraw.Draw(probe).textbbox((0, 0), text, font=font, stroke_width=stroke_width)
    return (int(tb[0]), int(tb[1]), int(tb[2]), int(tb[3]))


def _cached_text_width(
    text: str,
    size: int,
    candidates: tuple[str, ...],
    variation: str | None,
    stroke_width: int = 0,
) -> int:
    tb = _cached_textbbox(text, size, candidates, variation, stroke_width)
    return tb[2] - tb[0]


@lru_cache(maxsize=512)
def _cached_glyph_height(
    size: int,
    candidates: tuple[str, ...],
    variation: str | None,
    stroke_width: int = 0,
) -> int:
    tb = _cached_textbbox(_VI_GLYPH_PROBE, size, candidates, variation, stroke_width)
    return max(size, tb[3] - tb[1])


def _split_hyphen_word(word: str) -> list[str] | None:
    """Split an internal hyphenated compound (e.g. 'ITONAGA-KUN?') keeping hyphens on prefixes."""
    if "-" not in word or len(word) < 6:
        return None
    parts = word.split("-")
    if len(parts) < 2 or any(not p for p in parts):
        return None
    return [f"{p}-" for p in parts[:-1]] + [parts[-1]]


def _wrap_words_to_width(
    text: str,
    max_width: int,
    measure_fn: Callable[[str], int],
    *,
    allow_word_split: bool = True,
) -> list[str] | None:
    lines: list[str] = []
    for paragraph in text.splitlines():
        raw_words = paragraph.strip().split()
        if not raw_words:
            continue
        words: list[str] = []
        for w in raw_words:
            if measure_fn(w) > max_width:
                hyphen_parts = _split_hyphen_word(w)
                if hyphen_parts and all(measure_fn(hp) <= max_width for hp in hyphen_parts):
                    words.extend(hyphen_parts)
                    continue
            words.append(w)
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if measure_fn(candidate) <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
                current = ""
            if measure_fn(word) <= max_width:
                current = word
            elif not allow_word_split:
                return None
            else:
                chunk = ""
                for ch in word:
                    if measure_fn(chunk + ch) <= max_width or not chunk:
                        chunk += ch
                    else:
                        lines.append(chunk)
                        chunk = ch
                current = chunk
        if current:
            lines.append(current)
    return lines


def fit_vietnamese_text(
    text: str,
    max_width: int,
    max_height: int,
    *,
    min_font_size: int = 11,
    max_font_size: int = 28,
    line_spacing_ratio: float = 1.24,
    stroke_ratio: float = 0.0,
    font_candidates: tuple[str, ...] = _DEFAULT_FONT_CANDIDATES,
    font_variation: str | None = _DEFAULT_FONT_VARIATION,
) -> FittedTextLayout:
    """Find the largest readable font size so wrapped Vietnamese text fits inside a box."""
    clean = " ".join(text.strip().split())
    if not clean:
        return FittedTextLayout(
            lines=(),
            font_size=min_font_size,
            line_height=min_font_size,
            total_height=0,
            max_line_width=0,
            status="fits",
        )

    safe_w = max(16, max_width)
    safe_h = max(16, max_height)

    fallback: FittedTextLayout | None = None
    for allow_split in (False, True):
        for size in range(max_font_size, min_font_size - 1, -1):
            stroke_w = max(2, int(round(size * stroke_ratio))) if stroke_ratio > 0 else 0

            def _measure(
                s: str,
                sz: int = size,
                sw: int = stroke_w,
            ) -> int:
                return _cached_text_width(s, sz, font_candidates, font_variation, sw)

            lines = _wrap_words_to_width(clean, safe_w, _measure, allow_word_split=allow_split)
            if not lines:
                continue

            glyph_h = _cached_glyph_height(size, font_candidates, font_variation, stroke_w)
            line_h = max(glyph_h + 2, int(round(glyph_h * line_spacing_ratio)))
            total_h = line_h * len(lines)
            max_lw = max(_measure(line) for line in lines)

            candidate = FittedTextLayout(
                lines=tuple(lines),
                font_size=size,
                line_height=line_h,
                total_height=total_h,
                max_line_width=max_lw,
                status="fits" if (total_h <= safe_h and max_lw <= safe_w) else "overflow",
            )
            if allow_split:
                fallback = candidate
            if total_h <= safe_h and max_lw <= safe_w:
                return candidate

    assert fallback is not None
    return fallback


def _erode_safe_interior(ownership_mask: np.ndarray, margin_px: int) -> np.ndarray:
    """Erode an ownership mask inward so glyphs never touch bubble borders or seam cutlines."""
    if margin_px <= 0:
        return (ownership_mask > 0).astype(np.uint8)
    # Pad with 0 border so erosion shrinks away from ROI edges too (in case mask touches edge).
    padded = np.pad(
        (ownership_mask > 0).astype(np.uint8), margin_px, mode="constant", constant_values=0
    )
    ksize = 2 * margin_px + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
    eroded = cv2.erode(padded, kernel, iterations=1)
    return eroded[margin_px:-margin_px, margin_px:-margin_px]


def _row_safe_spans(safe_mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Compute leftmost and rightmost owned x for each row (invalid rows have lx > rx)."""
    h, w = safe_mask.shape[:2]
    row_lx = np.full(h, w, dtype=np.int32)
    row_rx = np.full(h, -1, dtype=np.int32)
    for y in range(h):
        xs = np.flatnonzero(safe_mask[y] > 0)
        if xs.size == 0:
            continue
        # Pick the widest contiguous run on row y (handles concave bubbles cleanly)
        if xs[-1] - xs[0] + 1 == xs.size:
            row_lx[y] = int(xs[0])
            row_rx[y] = int(xs[-1]) + 1
        else:
            splits = np.where(np.diff(xs) > 1)[0] + 1
            runs = np.split(xs, splits)
            best = max(runs, key=lambda r: r.size)
            row_lx[y] = int(best[0])
            row_rx[y] = int(best[-1]) + 1
    return row_lx, row_rx


def _band_span(
    row_lx: np.ndarray, row_rx: np.ndarray, y1: int, y2: int
) -> tuple[int, int] | None:
    """Return the guaranteed horizontal interval [lx, rx) valid across EVERY row in [y1, y2)."""
    h = len(row_lx)
    if y1 < 0 or y2 > h or y2 <= y1:
        return None
    lx = int(row_lx[y1:y2].max())
    rx = int(row_rx[y1:y2].min())
    if rx - lx < 12:
        return None
    return lx, rx


def _verify_glyph_pixels_inside_mask(
    placements: list[MaskLinePlacement],
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    safe_mask: np.ndarray,
) -> tuple[bool, int, int]:
    """Rasterize lines, verify 0 pixels leave safe_mask, and return (ok, ink_y1, ink_y2)."""
    h, w = safe_mask.shape[:2]
    alpha_im = Image.new("L", (w, h), color=0)
    draw = ImageDraw.Draw(alpha_im)
    for item in placements:
        draw.text((item.x, item.y), item.text, font=font, fill=255)
    alpha_arr = np.asarray(alpha_im, dtype=np.uint8)
    inked = alpha_arr > 48
    if not np.any(inked):
        return False, 0, 0
    outside = inked & (safe_mask == 0)
    if int(outside.sum()) > 0:
        return False, 0, 0
    ys = np.flatnonzero(np.any(inked, axis=1))
    return True, int(ys[0]), int(ys[-1]) + 1


def _is_cjk_or_kana(code: int) -> bool:
    return (
        0x3000 <= code <= 0x30FF
        or 0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xAC00 <= code <= 0xD7AF
    )


def _sanitize_render_text(
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
) -> str:
    """Normalize punctuation and strip stray non-Latin characters missing glyphs (no tofu boxes)."""
    normalized = text.replace("\u2026", "...")
    has_cjk = any(_is_cjk_or_kana(ord(ch)) for ch in normalized)
    if not has_cjk:
        cleaned = " ".join(normalized.split()).strip()
        return cleaned
    notdef_bytes: bytes | None = None
    try:
        notdef_bytes = bytes(font.getmask("\u0378"))
    except Exception:
        notdef_bytes = None
    out_chars: list[str] = []
    for ch in normalized:
        if ch.isspace():
            out_chars.append(" ")
            continue
        if _is_cjk_or_kana(ord(ch)):
            try:
                mask = font.getmask(ch)
                if mask.getbbox() is None or (
                    notdef_bytes is not None and bytes(mask) == notdef_bytes
                ):
                    continue
            except Exception:
                continue
        out_chars.append(ch)
    cleaned = " ".join("".join(out_chars).split()).strip()
    return cleaned or " ".join(normalized.split()).strip()


@lru_cache(maxsize=4096)
def _cached_sanitize_render_text(
    text: str,
    size: int,
    candidates: tuple[str, ...],
    variation: str | None,
) -> str:
    return _sanitize_render_text(text, load_comic_font(size, candidates, variation))


def _optical_center(safe_mask: np.ndarray) -> tuple[float, float]:
    """Compute the tail-resistant optical interior center (cx, cy) via distance transform."""
    dist = cv2.distanceTransform((safe_mask > 0).astype(np.uint8), cv2.DIST_L2, 5)
    max_d = float(dist.max())
    if max_d <= 0.0:
        ys, xs = np.where(safe_mask > 0)
        return float(np.mean(xs)), float(np.mean(ys))
    core = dist >= max_d * 0.72
    ys, xs = np.where(core)
    weights = dist[ys, xs].astype(np.float64) ** 2
    total = float(weights.sum())
    if total <= 0.0:
        return float(np.mean(xs)), float(np.mean(ys))
    return float(np.sum(xs * weights) / total), float(np.sum(ys * weights) / total)


def _wrap_balanced_into_bands(
    words: list[str],
    capacities: list[int],
    measure: Callable[[str], int],
    *,
    allow_split: bool,
    min_char_w: int,
) -> list[str] | None:
    """Wrap words across ``capacities`` balancing line widths and avoiding 1-word orphans."""
    n_lines = len(capacities)
    if n_lines <= 0 or not words:
        return None
    # Pre-split oversized words: first cleanly at internal hyphens (even with allow_split=False),
    # then by character only when allow_split=True.
    max_cap = max(capacities)
    tokens: list[str] = []
    for tok in words:
        if measure(tok) <= max_cap:
            tokens.append(tok)
            continue
        hyphen_parts = _split_hyphen_word(tok)
        if hyphen_parts and all(measure(hp) <= max_cap for hp in hyphen_parts):
            tokens.extend(hyphen_parts)
            continue
        if allow_split and max_cap >= min_char_w:
            rem = tok
            while rem:
                chunk = ""
                for ch in rem:
                    if measure(chunk + ch) <= max_cap or not chunk:
                        chunk += ch
                    else:
                        break
                tokens.append(chunk)
                rem = rem[len(chunk) :]
        else:
            return None

    m = len(tokens)
    if m < n_lines:
        return None

    # Precompute width of tokens[i..j] joined by space
    line_w: dict[tuple[int, int], int] = {}
    for i in range(m):
        cur = ""
        for j in range(i, m):
            cur = f"{cur} {tokens[j]}".strip()
            w_val = measure(cur)
            if w_val > max_cap:
                break
            line_w[(i, j)] = w_val

    inf = 1e18
    # dp[k][j] = min cost to place tokens[0..j-1] into exactly k lines
    dp = [[inf] * (m + 1) for _ in range(n_lines + 1)]
    back: list[list[int]] = [[-1] * (m + 1) for _ in range(n_lines + 1)]
    dp[0][0] = 0.0

    for k in range(1, n_lines + 1):
        cap = capacities[k - 1]
        if cap < min_char_w:
            return None
        for end in range(k, m - (n_lines - k) + 1):
            best_cost = inf
            best_start = -1
            for start in range(k - 1, end):
                prev = dp[k - 1][start]
                if prev >= inf * 0.5:
                    continue
                w_val = line_w.get((start, end - 1))
                if w_val is None or w_val > cap:
                    continue
                fill = w_val / float(max(1, cap))
                # Penalize unused slack squared so lines distribute evenly across the bubble oval
                cost = (1.0 - fill) ** 2
                # Penalize tiny orphan single-word lines when there are >= 3 lines
                if n_lines >= 3 and (end - start) == 1 and fill < 0.35:
                    cost += 0.45
                total_cost = prev + cost
                if total_cost < best_cost:
                    best_cost = total_cost
                    best_start = start
            dp[k][end] = best_cost
            back[k][end] = best_start

    if dp[n_lines][m] >= inf * 0.5:
        return None

    result: list[str] = []
    cur_end = m
    for k in range(n_lines, 0, -1):
        st = back[k][cur_end]
        if st < 0:
            return None
        result.append(" ".join(tokens[st:cur_end]))
        cur_end = st
    result.reverse()
    return result


def fit_text_in_mask(
    text: str,
    ownership_mask: np.ndarray,
    *,
    min_font_size: int = 8,
    max_font_size: int = 28,
    line_spacing_ratio: float = 1.20,
    border_margins: tuple[int, ...] = (4, 2),
    font_candidates: tuple[str, ...] = _DEFAULT_FONT_CANDIDATES,
    font_variation: str | None = _DEFAULT_FONT_VARIATION,
) -> MaskAwareLayout:
    """Contour-aware Vietnamese typesetting centered optically on a single shared axis.

    Never returns a layout whose glyph pixels touch borders, intruding artwork, or
    adjacent speech bubbles. Returns ``status='overflow'`` or ``'unsafe_geometry'`` if no
    readable layout fits inside the mask.
    """
    raw_clean = " ".join(text.strip().split())
    if not raw_clean:
        return MaskAwareLayout(
            placements=(), font_size=min_font_size, line_height=min_font_size, status="fits"
        )

    h, w = ownership_mask.shape[:2]
    if h < 12 or w < 12 or int(ownership_mask.sum()) < 64:
        return MaskAwareLayout(
            placements=(),
            font_size=min_font_size,
            line_height=min_font_size,
            status="unsafe_geometry",
        )

    for margin_px in border_margins:
        safe_mask = _erode_safe_interior(ownership_mask, margin_px)
        if int(safe_mask.sum()) < 48:
            continue

        row_lx, row_rx = _row_safe_spans(safe_mask)
        widths = np.maximum(0, row_rx - row_lx)
        valid_rows = np.flatnonzero(widths >= 14)
        if valid_rows.size < 10:
            continue

        y_min = int(valid_rows[0])
        y_max = int(valid_rows[-1]) + 1
        avail_h = y_max - y_min
        opt_cx, opt_cy = _optical_center(safe_mask)

        for allow_split in (False, True):
            for size in range(max_font_size, min_font_size - 1, -1):
                clean = _cached_sanitize_render_text(
                    raw_clean, size, font_candidates, font_variation
                )
                words = clean.split()
                if not words:
                    return MaskAwareLayout(
                        placements=(), font_size=size, line_height=size, status="fits"
                    )
                glyph_h = _cached_glyph_height(size, font_candidates, font_variation)
                line_h = max(glyph_h + 1, int(round(glyph_h * line_spacing_ratio)))
                if line_h > avail_h:
                    continue

                font = load_comic_font(size, font_candidates, font_variation)

                def _measure(s: str, sz: int = size) -> int:
                    return _cached_text_width(s, sz, font_candidates, font_variation)

                max_lines = max(1, avail_h // line_h)
                mid_y = int(round(opt_cy))
                mid_band = _band_span(
                    row_lx,
                    row_rx,
                    max(y_min, mid_y - line_h // 2),
                    min(y_max, mid_y + max(1, line_h - line_h // 2)),
                )
                if mid_band is None:
                    continue
                mid_w = mid_band[1] - mid_band[0]
                rough_lines = _wrap_words_to_width(
                    clean, mid_w, _measure, allow_word_split=allow_split
                )
                if not rough_lines or len(rough_lines) > max_lines:
                    continue

                found_placements: list[MaskLinePlacement] | None = None
                min_n = max(1, len(rough_lines) - 1)
                max_n = min(max_lines, len(rough_lines) + 2)

                for est_n in range(min_n, max_n + 1):
                    total_h = est_n * line_h
                    if total_h > avail_h:
                        continue
                    start_y = int(round(opt_cy - total_h / 2.0))
                    start_y = max(y_min, min(y_max - total_h, start_y))

                    bands: list[tuple[int, int]] = []
                    bands_ok = True
                    for idx_l in range(est_n):
                        ly = start_y + idx_l * line_h
                        band = _band_span(row_lx, row_rx, ly, min(y_max, ly + glyph_h + 1))
                        if band is None:
                            bands_ok = False
                            break
                        bands.append(band)
                    if not bands_ok:
                        continue

                    # Lock a single shared horizontal axis_x across ALL lines so the text block
                    # is genuinely center-aligned rather than zigzagging row-by-row.
                    band_mids = [(bl + br) * 0.5 for bl, br in bands]
                    shared_axis_x = float(np.median(band_mids))
                    # Nudge towards optical center when still safely inside all bands
                    blended_x = 0.65 * opt_cx + 0.35 * shared_axis_x
                    axis_candidates = (blended_x, shared_axis_x)

                    for axis_x in axis_candidates:
                        # Compute symmetric widths centered on axis_x (with small 4px tolerance)
                        sym_caps: list[int] = []
                        for bl, br in bands:
                            half_l = axis_x - bl
                            half_r = br - axis_x
                            sym = int(2.0 * min(half_l, half_r))
                            if sym < 12:
                                sym = br - bl
                            else:
                                sym = min(br - bl, sym + 4)
                            sym_caps.append(max(0, sym))

                        wrapped = _wrap_balanced_into_bands(
                            words,
                            sym_caps,
                            _measure,
                            allow_split=allow_split,
                            min_char_w=max(8, size),
                        )
                        if wrapped is None:
                            continue

                        placements: list[MaskLinePlacement] = []
                        for idx_l, (line_txt, (bl, br)) in enumerate(
                            zip(wrapped, bands, strict=True)
                        ):
                            ly = start_y + idx_l * line_h
                            tb = _cached_textbbox(line_txt, size, font_candidates, font_variation)
                            lw = int(tb[2] - tb[0])
                            # Place centered on shared axis_x, clamped strictly inside [bl, br]
                            desired_left = int(round(axis_x - lw / 2.0))
                            clamped_left = max(bl, min(br - lw, desired_left))
                            lx = clamped_left - int(tb[0])
                            draw_y = ly - int(tb[1])
                            placements.append(MaskLinePlacement(text=line_txt, x=lx, y=draw_y))

                        ok_px, ink_y1, ink_y2 = _verify_glyph_pixels_inside_mask(
                            placements, font, safe_mask
                        )
                        if not ok_px:
                            continue

                        # Optically re-center actual rendered ink vertically on opt_cy!
                        ink_cy = (ink_y1 + ink_y2) * 0.5
                        shift_y = int(round(opt_cy - ink_cy))
                        if abs(shift_y) >= 2:
                            shifted = [
                                MaskLinePlacement(text=p.text, x=p.x, y=p.y + shift_y)
                                for p in placements
                            ]
                            ok_sh, _, _ = _verify_glyph_pixels_inside_mask(
                                shifted, font, safe_mask
                            )
                            if ok_sh:
                                found_placements = shifted
                                break
                        found_placements = placements
                        break
                    if found_placements is not None:
                        break

                if found_placements is not None:
                    return MaskAwareLayout(
                        placements=tuple(found_placements),
                        font_size=size,
                        line_height=line_h,
                        status="fits",
                    )

    return MaskAwareLayout(
        placements=(),
        font_size=min_font_size,
        line_height=min_font_size,
        status="overflow",
    )


def _erase_bubble_text_safely(
    canvas_rgb: np.ndarray,
    base_rgb: np.ndarray,
    det_bbox: BoundingBox,
    ownership: BubbleOwnership,
    mask_arr: np.ndarray | None,
    *,
    color_tolerance: float,
) -> None:
    """Erase original glyphs strictly inside ``ownership.mask`` without touching borders/art."""
    ox1, oy1, ox2, oy2 = ownership.bbox.x, ownership.bbox.y, ownership.bbox.x2, ownership.bbox.y2
    own_m = ownership.mask > 0
    if not np.any(own_m):
        return

    roi = base_rgb[oy1:oy2, ox1:ox2].astype(np.float32)
    target = np.array(ownership.bg_color, dtype=np.float32)
    bg_bin = (np.linalg.norm(roi - target, axis=2) <= color_tolerance).astype(np.uint8)

    bx1 = max(0, det_bbox.x - ox1 - 4)
    by1 = max(0, det_bbox.y - oy1 - 4)
    bx2 = min(ox2 - ox1, det_bbox.x2 - ox1 + 4)
    by2 = min(oy2 - oy1, det_bbox.y2 - oy1 + 4)
    in_text_bbox = np.zeros_like(bg_bin)
    if bx2 > bx1 and by2 > by1:
        in_text_bbox[by1:by2, bx1:bx2] = 1

    # 1) Erase owned pixels inside det_bbox + CTD glyph mask dilated slightly (capped to own_m).
    #    When artwork/stripes intrude inside det_bbox (high interior_art_ratio) and we have a
    #    CTD glyph mask, only erase the dilated glyph strokes instead of blanking the whole box.
    own_u8 = own_m.astype(np.uint8)
    if mask_arr is not None:
        local_m = (mask_arr[oy1:oy2, ox1:ox2] > 0).astype(np.uint8)
        dil_m = cv2.dilate(local_m, np.ones((5, 5), dtype=np.uint8), iterations=1)
        if ownership.interior_art_ratio >= 0.12:
            clean_mask = dil_m & own_u8
        else:
            clean_mask = np.maximum(own_u8 & in_text_bbox, dil_m & own_u8)
    else:
        clean_mask = own_u8 & in_text_bbox

    # 2) Clean 1px anti-aliased glyph halos strictly inside ownership & text bbox (clean bubbles)
    non_bg_owned = ((bg_bin == 0) & own_m).astype(np.uint8)
    if ownership.interior_art_ratio < 0.12:
        halos = cv2.dilate(non_bg_owned, np.ones((3, 3), dtype=np.uint8), iterations=1)
        clean_mask = np.maximum(clean_mask, halos & own_u8 & in_text_bbox)

    # 3) Clean strictly floating ghost glyphs/punctuation enclosed inside the eroded bubble core
    #    ONLY on clean closed speech bubbles (never on open/art-overlapping backgrounds).
    if ownership.is_closed and ownership.interior_art_ratio < 0.08:
        inner_safe = _erode_safe_interior(own_u8, 3)
        if np.any(inner_safe):
            outer_ring = (own_u8 > 0) & (inner_safe == 0)
            n_cc, cc_lbls = cv2.connectedComponents(non_bg_owned, connectivity=8)
            if n_cc > 1:
                touching_border = set(np.unique(cc_lbls[outer_ring]).tolist())
                floating = (cc_lbls > 0) & (~np.isin(cc_lbls, list(touching_border)))
                if np.any(floating):
                    float_dil = cv2.dilate(
                        floating.astype(np.uint8), np.ones((3, 3), dtype=np.uint8), iterations=1
                    )
                    clean_mask = np.maximum(clean_mask, float_dil & inner_safe)

    canvas_rgb[oy1:oy2, ox1:ox2][clean_mask > 0] = ownership.bg_color


def _luminance(rgb: tuple[int, int, int]) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


# Backwards-compatible helper aliases kept for internal callers/diagnostics
_estimate_bubble_background = estimate_bubble_background


class OpenCvPillowRenderer:
    """PageRendererPort adapter combining disjoint bubble ownership, inpainting & Unicode layout."""

    def __init__(
        self,
        config: AdaptiveRendererConfig | None = None,
        *,
        font_id: str | None = None,
        custom_fonts_dir: Path | None = None,
    ) -> None:
        self._config = config or AdaptiveRendererConfig()
        self._custom_fonts_dir = custom_fonts_dir
        self._active_font_id = DEFAULT_FONT_ID
        if font_id is not None:
            self.set_font(font_id, custom_fonts_dir=custom_fonts_dir)

    @property
    def active_font_id(self) -> str:
        return self._active_font_id

    def set_font(self, font_id: str, *, custom_fonts_dir: Path | None = None) -> str:
        """Switch active typesetting font preset thread-safely via immutable config swap."""
        fdir = custom_fonts_dir if custom_fonts_dir is not None else self._custom_fonts_dir
        resolved_id, candidates, variation = resolve_font_spec(font_id, custom_fonts_dir=fdir)
        self._custom_fonts_dir = fdir
        self._active_font_id = resolved_id
        self._config = replace(
            self._config,
            font_candidates=candidates,
            font_variation=variation,
        )
        return resolved_id

    def render_page_with_report(
        self,
        original_image_bytes: bytes,
        detected_boxes: tuple[DetectedBox, ...],
        translated_boxes: tuple[TranslatedBox, ...],
        mask_png_bytes: bytes | None = None,
    ) -> tuple[bytes, dict[int, str], dict[int, BubbleOwnership]]:
        """Render translated boxes transactionally and return (bytes, statuses, ownerships)."""
        cfg = self._config
        with Image.open(BytesIO(original_image_bytes)) as raw_im:
            oriented = ImageOps.exif_transpose(raw_im) or raw_im
            base_rgb = np.array(oriented.convert("RGB"), dtype=np.uint8)

        im_h, im_w = base_rgb.shape[:2]
        mask_arr: np.ndarray | None = None
        if mask_png_bytes:
            with Image.open(BytesIO(mask_png_bytes)) as mask_im:
                m = np.array(mask_im.convert("L"), dtype=np.uint8)
                if m.shape[:2] != (im_h, im_w):
                    m = cv2.resize(m, (im_w, im_h), interpolation=cv2.INTER_NEAREST)
                mask_arr = m

        by_id = {b.id: b for b in translated_boxes}
        # Compute mutually exclusive ownership across ALL detected boxes so untranslated
        # neighbors still protect their own bubble territory.
        ownerships = compute_disjoint_bubble_ownership(
            base_rgb,
            detected_boxes,
            mask_arr,
            color_tolerance=cfg.color_match_tolerance,
            max_expand_px=cfg.max_horizontal_expand_px,
        )

        # Pass 1 (Layout BEFORE erasing!): plan every box transactionally
        bubble_plans: list[tuple[DetectedBox, TranslatedBox, BubbleOwnership, MaskAwareLayout]] = []
        free_plans: list[
            tuple[DetectedBox, TranslatedBox, tuple[int, int, int], FittedTextLayout]
        ] = []
        statuses: dict[int, str] = {}

        for det in detected_boxes:
            tr = by_id.get(det.id)
            if tr is None or not tr.vi.strip():
                statuses[det.id] = "skipped"
                continue

            own = ownerships.get(det.id)
            own_area = int((own.mask > 0).sum()) if own is not None else 0
            det_area = max(1, det.bbox.width * det.bbox.height)
            use_bubble = own is not None and (
                (tr.box_type != TextBoxType.SFX and own.interior_art_ratio < 0.22)
                or (
                    own.is_closed
                    and own.interior_art_ratio < 0.08
                    and own_area >= int(det_area * 1.15)
                )
            )
            if use_bubble and own is not None:
                effective_min = min(cfg.min_font_size, 8)
                clean_len = len(" ".join(tr.vi.strip().split()))
                effective_max = (
                    max(cfg.max_font_size, 38)
                    if clean_len <= 4
                    else cfg.max_font_size
                )
                layout = fit_text_in_mask(
                    tr.vi,
                    own.mask,
                    min_font_size=effective_min,
                    max_font_size=effective_max,
                    line_spacing_ratio=min(cfg.line_spacing_ratio, 1.20),
                    border_margins=(cfg.bubble_padding_px, 2),
                    font_candidates=cfg.font_candidates,
                    font_variation=cfg.font_variation,
                )
                if layout.status == "fits" and layout.placements:
                    bubble_plans.append((det, tr, own, layout))
                    statuses[det.id] = "fits"
                else:
                    # Transactional safety: do NOT erase original text if layout overflows
                    statuses[det.id] = layout.status
                    log_event(
                        _LOG,
                        "renderer.region.preserved",
                        level=logging.WARNING,
                        box_id=det.id,
                        reason=layout.status,
                    )
            else:
                _, bg_color = estimate_bubble_background(
                    base_rgb,
                    det.bbox,
                    mask_arr,
                    tolerance=cfg.color_match_tolerance,
                )
                pad = cfg.bubble_padding_px
                inner_w = max(16, det.bbox.width - 2 * pad)
                inner_h = max(16, det.bbox.height - 2 * pad)
                effective_min = (
                    min(cfg.min_font_size, 8)
                    if inner_w < 64
                    else cfg.min_font_size
                )
                free_layout = fit_vietnamese_text(
                    tr.vi,
                    inner_w,
                    inner_h,
                    min_font_size=effective_min,
                    max_font_size=cfg.max_font_size,
                    line_spacing_ratio=cfg.line_spacing_ratio,
                    stroke_ratio=0.16,
                    font_candidates=cfg.font_candidates,
                    font_variation=cfg.font_variation,
                )
                if (
                    free_layout.status == "fits" and free_layout.lines
                    and free_layout.max_line_width <= det.bbox.width
                    and free_layout.total_height <= det.bbox.height
                ):
                    free_plans.append((det, tr, bg_color, free_layout))
                    statuses[det.id] = "inpainted"
                else:
                    statuses[det.id] = "overflow"

        # Pass 2: erase ONLY regions with verified layouts
        canvas = base_rgb.copy()
        for det, _tr, own, _layout in bubble_plans:
            _erase_bubble_text_safely(
                canvas,
                base_rgb,
                det.bbox,
                own,
                mask_arr,
                color_tolerance=cfg.color_match_tolerance,
            )
        for det, _tr, _bg, _layout in free_plans:
            self._inpaint_region(canvas, det.bbox, mask_arr)

        # Pass 3: draw verified Vietnamese typography
        pil_canvas = Image.fromarray(canvas, mode="RGB")
        draw = ImageDraw.Draw(pil_canvas)

        for _det, _tr, own, layout in bubble_plans:
            font = load_comic_font(layout.font_size, cfg.font_candidates, cfg.font_variation)
            text_fill = (245, 245, 245) if own.is_dark else (18, 18, 18)
            for item in layout.placements:
                draw.text(
                    (own.bbox.x + item.x, own.bbox.y + item.y),
                    item.text,
                    font=font,
                    fill=text_fill,
                )

        for det, _tr, bg_color, layout in free_plans:
            font = load_comic_font(layout.font_size, cfg.font_candidates, cfg.font_variation)
            is_light_bg = _luminance(bg_color) >= 128.0
            text_fill = (255, 255, 255) if not is_light_bg else (20, 20, 20)
            stroke_fill = (15, 15, 15) if not is_light_bg else (255, 255, 255)
            stroke_w = max(2, int(round(layout.font_size * 0.16)))
            start_y = det.bbox.y + max(0, (det.bbox.height - layout.total_height) // 2)
            for idx, line in enumerate(layout.lines):
                tb = draw.textbbox((0, 0), line, font=font, stroke_width=stroke_w)
                lw = tb[2] - tb[0]
                lx = det.bbox.x + max(0, (det.bbox.width - lw) // 2) - tb[0]
                ly = start_y + idx * layout.line_height
                draw.text(
                    (lx, ly),
                    line,
                    font=font,
                    fill=text_fill,
                    stroke_width=stroke_w,
                    stroke_fill=stroke_fill,
                )

        out = BytesIO()
        pil_canvas.save(out, format=cfg.output_format)
        log_event(
            _LOG,
            "renderer.page.completed",
            width=pil_canvas.width,
            height=pil_canvas.height,
            rendered_count=len(bubble_plans) + len(free_plans),
            inpaint_count=len(free_plans),
            preserved_count=sum(
                1 for st in statuses.values() if st in ("overflow", "unsafe_geometry")
            ),
            bytes_count=out.tell(),
        )
        return out.getvalue(), statuses, ownerships

    def render_page(
        self,
        original_image_bytes: bytes,
        detected_boxes: tuple[DetectedBox, ...],
        translated_boxes: tuple[TranslatedBox, ...],
        mask_png_bytes: bytes | None = None,
    ) -> bytes:
        rendered_bytes, _, _ = self.render_page_with_report(
            original_image_bytes,
            detected_boxes,
            translated_boxes,
            mask_png_bytes,
        )
        return rendered_bytes

    def _inpaint_region(
        self,
        canvas_rgb: np.ndarray,
        bbox: BoundingBox,
        mask_arr: np.ndarray | None,
    ) -> None:
        h, w = canvas_rgb.shape[:2]
        pad = 6
        x1 = max(0, bbox.x - pad)
        y1 = max(0, bbox.y - pad)
        x2 = min(w, bbox.x2 + pad)
        y2 = min(h, bbox.y2 + pad)
        roi = canvas_rgb[y1:y2, x1:x2]
        if roi.size == 0:
            return

        if mask_arr is not None:
            local_mask = (mask_arr[y1:y2, x1:x2] > 0).astype(np.uint8) * 255
            local_mask = cv2.dilate(local_mask, np.ones((5, 5), dtype=np.uint8), iterations=1)
        else:
            local_mask = np.zeros(roi.shape[:2], dtype=np.uint8)

        if not np.any(local_mask):
            local_mask[
                max(0, bbox.y - y1) : max(0, bbox.y2 - y1),
                max(0, bbox.x - x1) : max(0, bbox.x2 - x1),
            ] = 255

        inpainted = cv2.inpaint(roi, local_mask, inpaintRadius=5, flags=cv2.INPAINT_NS)
        canvas_rgb[y1:y2, x1:x2] = inpainted
