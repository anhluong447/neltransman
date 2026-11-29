"""Adaptive Vietnamese manga renderer (disjoint bubble ownership + safe mask-aware typesetting)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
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

_LOG = logging.getLogger(__name__)

_DEFAULT_FONT_CANDIDATES = (
    "segoeuib.ttf",
    "tahomabd.ttf",
    "calibrib.ttf",
    "arialbd.ttf",
    "DejaVuSans-Bold.ttf",
)
_VI_GLYPH_PROBE = "ăâđêôơưĂÂĐÊÔƠƯệộữả"

LayoutStatus = Literal["fits", "overflow", "unsafe_geometry"]


@dataclass(frozen=True)
class AdaptiveRendererConfig:
    """Configuration for adaptive bubble fill, inpainting, and Vietnamese typesetting."""

    font_candidates: tuple[str, ...] = _DEFAULT_FONT_CANDIDATES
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


@lru_cache(maxsize=64)
def load_comic_font(
    size: int,
    candidates: tuple[str, ...] = _DEFAULT_FONT_CANDIDATES,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load the first available Unicode-capable font covering Vietnamese diacritics."""
    for candidate in candidates:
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
            if _supports_vietnamese(font):
                return font
    return ImageFont.load_default()


def _wrap_words_to_width(
    text: str,
    max_width: int,
    measure_fn: Callable[[str], int],
    *,
    allow_word_split: bool = True,
) -> list[str] | None:
    lines: list[str] = []
    for paragraph in text.splitlines():
        words = paragraph.strip().split()
        if not words:
            continue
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
    probe = Image.new("RGB", (1, 1))
    draw = ImageDraw.Draw(probe)

    fallback: FittedTextLayout | None = None
    for allow_split in (False, True):
        for size in range(max_font_size, min_font_size - 1, -1):
            font = load_comic_font(size, font_candidates)
            stroke_w = max(2, int(round(size * stroke_ratio))) if stroke_ratio > 0 else 0

            def _measure(
                s: str,
                f: ImageFont.FreeTypeFont | ImageFont.ImageFont = font,
                sw: int = stroke_w,
            ) -> int:
                bbox = draw.textbbox((0, 0), s, font=f, stroke_width=sw)
                return int(bbox[2] - bbox[0])

            lines = _wrap_words_to_width(clean, safe_w, _measure, allow_word_split=allow_split)
            if not lines:
                continue

            sample_bbox = draw.textbbox((0, 0), _VI_GLYPH_PROBE, font=font, stroke_width=stroke_w)
            glyph_h = max(size, int(sample_bbox[3] - sample_bbox[1]))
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
) -> bool:
    """Rasterize candidate lines to an alpha buffer and confirm 0 inked pixels leave safe_mask."""
    h, w = safe_mask.shape[:2]
    alpha_im = Image.new("L", (w, h), color=0)
    draw = ImageDraw.Draw(alpha_im)
    for item in placements:
        draw.text((item.x, item.y), item.text, font=font, fill=255)
    alpha_arr = np.asarray(alpha_im, dtype=np.uint8)
    inked = alpha_arr > 48
    if not np.any(inked):
        return False
    outside = inked & (safe_mask == 0)
    return int(outside.sum()) == 0


def fit_text_in_mask(
    text: str,
    ownership_mask: np.ndarray,
    *,
    min_font_size: int = 8,
    max_font_size: int = 28,
    line_spacing_ratio: float = 1.20,
    border_margins: tuple[int, ...] = (4, 2),
    font_candidates: tuple[str, ...] = _DEFAULT_FONT_CANDIDATES,
) -> MaskAwareLayout:
    """Contour-aware Vietnamese typesetting verified strictly inside a bubble's ownership mask.

    Never returns a layout whose glyph pixels touch borders, intruding artwork, or
    adjacent speech bubbles. Returns ``status='overflow'`` or ``'unsafe_geometry'`` if no
    readable layout fits inside the mask.
    """
    clean = " ".join(text.strip().split())
    if not clean:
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

    probe = Image.new("RGB", (1, 1))
    probe_draw = ImageDraw.Draw(probe)
    words = clean.split()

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
        # Weighted vertical center of the bubble interior (robust to thin tails)
        weights = widths[valid_rows].astype(np.float64)
        center_y = float(np.sum(valid_rows * weights) / np.sum(weights))

        for allow_split in (False, True):
            for size in range(max_font_size, min_font_size - 1, -1):
                font = load_comic_font(size, font_candidates)
                sample_tb = probe_draw.textbbox((0, 0), _VI_GLYPH_PROBE, font=font)
                glyph_h = max(size, int(sample_tb[3] - sample_tb[1]))
                line_h = max(glyph_h + 1, int(round(glyph_h * line_spacing_ratio)))
                if line_h > avail_h:
                    continue

                def _measure(
                    s: str, f: ImageFont.FreeTypeFont | ImageFont.ImageFont = font
                ) -> int:
                    tb = probe_draw.textbbox((0, 0), s, font=f)
                    return int(tb[2] - tb[0])

                # Estimate max lines that could fit inside avail_h
                max_lines = max(1, avail_h // line_h)
                # Try wrapping greedily across centered contour-aware bands for target line count
                # Start with the widest central span to estimate line count, then refine per-line
                mid_y = int(round(center_y))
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

                # Try candidate vertical start anchors around center_y (for n, n+1, n+2 lines)
                found_placements: list[MaskLinePlacement] | None = None
                for extra_lines in (0, 1, 2):
                    est_n = min(max_lines, len(rough_lines) + extra_lines)
                    total_h = est_n * line_h
                    start_y = int(round(center_y - total_h / 2.0))
                    start_y = max(y_min, min(y_max - total_h, start_y))

                    # Greedily wrap words into each row's true horizontal safe span
                    placements: list[MaskLinePlacement] = []
                    word_idx = 0
                    line_idx = 0
                    ok = True
                    while word_idx < len(words):
                        ly = start_y + line_idx * line_h
                        if ly + glyph_h > y_max:
                            ok = False
                            break
                        band = _band_span(row_lx, row_rx, ly, min(y_max, ly + glyph_h + 1))
                        if band is None:
                            ok = False
                            break
                        blx, brx = band
                        bw = brx - blx

                        cur_line = ""
                        while word_idx < len(words):
                            w_tok = words[word_idx]
                            cand = f"{cur_line} {w_tok}".strip()
                            if _measure(cand) <= bw:
                                cur_line = cand
                                word_idx += 1
                            elif cur_line:
                                break
                            elif allow_split and bw >= size:
                                # Split oversized token across lines when allow_split=True
                                chunk = ""
                                for ch in w_tok:
                                    if _measure(chunk + ch) <= bw or not chunk:
                                        chunk += ch
                                    else:
                                        break
                                cur_line = chunk
                                rem = w_tok[len(chunk) :]
                                if rem:
                                    words = [*words[:word_idx], rem, *words[word_idx + 1 :]]
                                else:
                                    word_idx += 1
                                break
                            else:
                                ok = False
                                break

                        if not ok or not cur_line:
                            ok = False
                            break

                        tb = probe_draw.textbbox((0, 0), cur_line, font=font)
                        lw = int(tb[2] - tb[0])
                        lx = blx + max(0, (bw - lw) // 2) - int(tb[0])
                        draw_y = ly - int(tb[1])
                        placements.append(MaskLinePlacement(text=cur_line, x=lx, y=draw_y))
                        line_idx += 1

                    if ok and placements:
                        # Re-center actual placed line block vertically inside [y_min, y_max]
                        actual_h = len(placements) * line_h
                        shift_y = int(round((center_y - actual_h / 2.0) - start_y))
                        if shift_y != 0:
                            shifted = [
                                MaskLinePlacement(text=p.text, x=p.x, y=p.y + shift_y)
                                for p in placements
                            ]
                            if _verify_glyph_pixels_inside_mask(shifted, font, safe_mask):
                                found_placements = shifted
                                break
                        if _verify_glyph_pixels_inside_mask(placements, font, safe_mask):
                            found_placements = placements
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

    bx1 = max(0, det_bbox.x - ox1 - 3)
    by1 = max(0, det_bbox.y - oy1 - 3)
    bx2 = min(ox2 - ox1, det_bbox.x2 - ox1 + 3)
    by2 = min(oy2 - oy1, det_bbox.y2 - oy1 + 3)
    in_text_bbox = np.zeros_like(bg_bin)
    if bx2 > bx1 and by2 > by1:
        in_text_bbox[by1:by2, bx1:bx2] = 1

    # Erase owned pixels inside det_bbox + CTD glyph mask dilated slightly (capped to own_m)
    clean_mask = (own_m.astype(np.uint8)) & in_text_bbox
    if mask_arr is not None:
        local_m = (mask_arr[oy1:oy2, ox1:ox2] > 0).astype(np.uint8)
        dil_m = cv2.dilate(local_m, np.ones((5, 5), dtype=np.uint8), iterations=1)
        clean_mask = np.maximum(clean_mask, dil_m & own_m.astype(np.uint8))

    # Also clean 1px anti-aliased glyph halos strictly inside ownership & text bbox
    non_bg_owned = ((bg_bin == 0) & own_m).astype(np.uint8)
    halos = cv2.dilate(non_bg_owned, np.ones((3, 3), dtype=np.uint8), iterations=1)
    clean_mask = np.maximum(clean_mask, halos & own_m.astype(np.uint8) & in_text_bbox)

    canvas_rgb[oy1:oy2, ox1:ox2][clean_mask > 0] = ownership.bg_color


def _luminance(rgb: tuple[int, int, int]) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


# Backwards-compatible helper aliases kept for internal callers/diagnostics
_estimate_bubble_background = estimate_bubble_background


class OpenCvPillowRenderer:
    """PageRendererPort adapter combining disjoint bubble ownership, inpainting & Unicode layout."""

    def __init__(self, config: AdaptiveRendererConfig | None = None) -> None:
        self._config = config or AdaptiveRendererConfig()

    def render_page_with_report(
        self,
        original_image_bytes: bytes,
        detected_boxes: tuple[DetectedBox, ...],
        translated_boxes: tuple[TranslatedBox, ...],
        mask_png_bytes: bytes | None = None,
    ) -> tuple[bytes, dict[int, str], dict[int, BubbleOwnership]]:
        """Render translated boxes transactionally and return (bytes, statuses, ownerships)."""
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
            color_tolerance=self._config.color_match_tolerance,
            max_expand_px=self._config.max_horizontal_expand_px,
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
            if own is not None and tr.box_type != TextBoxType.SFX:
                effective_min = min(self._config.min_font_size, 8)
                layout = fit_text_in_mask(
                    tr.vi,
                    own.mask,
                    min_font_size=effective_min,
                    max_font_size=self._config.max_font_size,
                    line_spacing_ratio=min(self._config.line_spacing_ratio, 1.20),
                    border_margins=(self._config.bubble_padding_px, 2),
                    font_candidates=self._config.font_candidates,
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
                    tolerance=self._config.color_match_tolerance,
                )
                pad = self._config.bubble_padding_px
                inner_w = max(16, det.bbox.width - 2 * pad)
                inner_h = max(16, det.bbox.height - 2 * pad)
                effective_min = (
                    min(self._config.min_font_size, 8)
                    if inner_w < 64
                    else self._config.min_font_size
                )
                free_layout = fit_vietnamese_text(
                    tr.vi,
                    inner_w,
                    inner_h,
                    min_font_size=effective_min,
                    max_font_size=self._config.max_font_size,
                    line_spacing_ratio=self._config.line_spacing_ratio,
                    stroke_ratio=0.16,
                    font_candidates=self._config.font_candidates,
                )
                if free_layout.lines:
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
                color_tolerance=self._config.color_match_tolerance,
            )
        for det, _tr, _bg, _layout in free_plans:
            self._inpaint_region(canvas, det.bbox, mask_arr)

        # Pass 3: draw verified Vietnamese typography
        pil_canvas = Image.fromarray(canvas, mode="RGB")
        draw = ImageDraw.Draw(pil_canvas)

        for _det, _tr, own, layout in bubble_plans:
            font = load_comic_font(layout.font_size, self._config.font_candidates)
            text_fill = (245, 245, 245) if own.is_dark else (18, 18, 18)
            for item in layout.placements:
                draw.text(
                    (own.bbox.x + item.x, own.bbox.y + item.y),
                    item.text,
                    font=font,
                    fill=text_fill,
                )

        for det, _tr, bg_color, layout in free_plans:
            font = load_comic_font(layout.font_size, self._config.font_candidates)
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
        pil_canvas.save(out, format=self._config.output_format)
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
