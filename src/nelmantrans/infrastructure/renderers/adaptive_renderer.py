"""Adaptive Vietnamese manga renderer (bubble expansion + CTD-mask inpainting)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from nelmantrans.domain.models import BoundingBox, DetectedBox, TextBoxType, TranslatedBox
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


@dataclass(frozen=True)
class AdaptiveRendererConfig:
    """Configuration for adaptive bubble fill, inpainting, and Vietnamese typesetting."""

    font_candidates: tuple[str, ...] = _DEFAULT_FONT_CANDIDATES
    min_font_size: int = 11
    max_font_size: int = 28
    line_spacing_ratio: float = 1.24
    edge_variance_threshold: float = 22.0
    color_match_tolerance: float = 28.0
    max_horizontal_expand_px: int = 100
    bubble_padding_px: int = 5
    output_format: str = "PNG"


@dataclass(frozen=True)
class FittedTextLayout:
    """Computed font size, wrapped lines, and bounding metrics for a text box."""

    lines: tuple[str, ...]
    font_size: int
    line_height: int
    total_height: int
    max_line_width: int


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
    paragraphs = [p.strip() for p in text.splitlines() if p.strip()]
    if not paragraphs:
        return []

    lines: list[str] = []
    for para in paragraphs:
        words = para.split()
        current = ""
        for word in words:
            candidate = word if not current else f"{current} {word}"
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
                # Hard-break extra-long single token if narrower than box
                chunk = ""
                for ch in word:
                    if chunk and measure_fn(chunk + ch) > max_width:
                        lines.append(chunk)
                        chunk = ch
                    else:
                        chunk += ch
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
    """Find the largest font size whose wrapped Vietnamese lines fit inside the target box.

    Policy when no font in ``[min_font_size, max_font_size]`` fits: falls back to the layout
    with minimal vertical overflow (``min_font_size``, wrapping with ``allow_word_split=True``)
    rather than truncating or picking the largest overflowing font.
    """
    cleaned = " ".join(text.split())
    if not cleaned:
        return FittedTextLayout(
            lines=(),
            font_size=min_font_size,
            line_height=int(round(min_font_size * line_spacing_ratio)),
            total_height=0,
            max_line_width=0,
        )

    safe_w = max(16, max_width)
    safe_h = max(16, max_height)
    dummy = Image.new("RGB", (1, 1))
    draw = ImageDraw.Draw(dummy)

    best_overflow_layout: FittedTextLayout | None = None

    for size in range(max_font_size, min_font_size - 1, -1):
        font = load_comic_font(size, font_candidates)
        stroke_w = max(0, int(round(size * stroke_ratio))) if stroke_ratio > 0 else 0

        def _measure(s: str, f=font, sw=stroke_w) -> int:
            bb = draw.textbbox((0, 0), s, font=f, stroke_width=sw)
            return int(bb[2] - bb[0])

        lines = _wrap_words_to_width(cleaned, safe_w, _measure, allow_word_split=False)
        if lines is None:
            if size == min_font_size:
                lines = _wrap_words_to_width(cleaned, safe_w, _measure, allow_word_split=True)
            else:
                continue
        elif size == min_font_size:
            lines = _wrap_words_to_width(cleaned, safe_w, _measure, allow_word_split=True)
        if not lines:
            continue

        line_h = max(size + 2, int(round(size * line_spacing_ratio)))
        total_h = line_h * len(lines)
        max_lw = max(_measure(line) for line in lines)

        layout = FittedTextLayout(
            lines=tuple(lines),
            font_size=size,
            line_height=line_h,
            total_height=total_h,
            max_line_width=max_lw,
        )
        if total_h <= safe_h and max_lw <= safe_w:
            return layout
        if best_overflow_layout is None or layout.total_height <= best_overflow_layout.total_height:
            best_overflow_layout = layout

    assert best_overflow_layout is not None
    return best_overflow_layout


def _estimate_bubble_background(
    img_rgb: np.ndarray,
    bbox: BoundingBox,
    mask_arr: np.ndarray | None,
    *,
    tolerance: float,
) -> tuple[bool, tuple[int, int, int]]:
    """Detect whether a text box sits inside a relatively flat speech bubble and pick fill RGB."""
    h, w = img_rgb.shape[:2]
    pad = 6
    ox1 = max(0, bbox.x - pad)
    oy1 = max(0, bbox.y - pad)
    ox2 = min(w, bbox.x2 + pad)
    oy2 = min(h, bbox.y2 + pad)
    patch = img_rgb[oy1:oy2, ox1:ox2]
    if patch.size == 0:
        return True, (255, 255, 255)

    ring_mask = np.ones((oy2 - oy1, ox2 - ox1), dtype=bool)
    ix1 = max(0, bbox.x - ox1)
    iy1 = max(0, bbox.y - oy1)
    ix2 = min(ox2 - ox1, bbox.x2 - ox1)
    iy2 = min(oy2 - oy1, bbox.y2 - oy1)
    if ix2 > ix1 + 4 and iy2 > iy1 + 4:
        ring_mask[iy1 + 2 : iy2 - 2, ix1 + 2 : ix2 - 2] = False

    if mask_arr is not None:
        local_text = mask_arr[oy1:oy2, ox1:ox2] > 0
        non_text = ~local_text
        sample = patch[non_text] if np.any(non_text) else patch[ring_mask]
    else:
        sample = patch[ring_mask] if np.any(ring_mask) else patch.reshape(-1, 3)

    if sample.size == 0:
        sample = patch.reshape(-1, 3)

    sample_f = sample.astype(np.float32)
    luma = 0.299 * sample_f[:, 0] + 0.587 * sample_f[:, 1] + 0.114 * sample_f[:, 2]
    chroma = np.max(sample_f, axis=1) - np.min(sample_f, axis=1)

    bright_flat = sample_f[(luma >= 210.0) & (chroma <= 30.0)]
    dark_flat = sample_f[(luma <= 45.0) & (chroma <= 30.0)]

    if len(bright_flat) >= max(12, int(0.32 * len(sample_f))):
        med = np.median(bright_flat, axis=0)
        bg = (int(med[0]), int(med[1]), int(med[2]))
        return True, bg

    if len(dark_flat) >= max(12, int(0.35 * len(sample_f))):
        med = np.median(dark_flat, axis=0)
        bg = (int(med[0]), int(med[1]), int(med[2]))
        return True, bg

    ring_pixels = patch[ring_mask] if np.any(ring_mask) else sample
    med = np.median(ring_pixels, axis=0)
    bg = (int(med[0]), int(med[1]), int(med[2]))
    dist = np.linalg.norm(ring_pixels.astype(np.float32) - np.array(bg, dtype=np.float32), axis=1)
    flat_ratio = float(np.mean(dist <= tolerance))
    std_mean = float(np.mean(np.std(ring_pixels.astype(np.float32), axis=0)))
    return (flat_ratio >= 0.72 and std_mean < 28.0), bg


def _clean_bubble_interior(
    canvas_rgb: np.ndarray,
    base_rgb: np.ndarray,
    bbox: BoundingBox,
    bg_color: tuple[int, int, int],
    mask_arr: np.ndarray | None,
    *,
    tolerance: float,
    max_expand: int,
) -> BoundingBox:
    """Fill the interior text inside a flat speech bubble cleanly without leaking out."""
    h, w = base_rgb.shape[:2]
    rx1 = max(0, bbox.x - max_expand)
    ry1 = max(0, bbox.y - 24)
    rx2 = min(w, bbox.x2 + max_expand)
    ry2 = min(h, bbox.y2 + 24)

    roi = base_rgb[ry1:ry2, rx1:rx2].astype(np.float32)
    target = np.array(bg_color, dtype=np.float32)
    bg_bin = (np.linalg.norm(roi - target, axis=2) <= tolerance).astype(np.uint8)

    bx1 = max(0, bbox.x - rx1)
    by1 = max(0, bbox.y - ry1)
    bx2 = min(rx2 - rx1, bbox.x2 - rx1)
    by2 = min(ry2 - ry1, bbox.y2 - ry1)

    # Identify connected background component(s) touching the inside of bbox
    num_labels, labels = cv2.connectedComponents(bg_bin, connectivity=8)
    seed_region = labels[by1:by2, bx1:bx2]
    touching = [int(lbl) for lbl in np.unique(seed_region) if lbl > 0]

    filled_interior = np.zeros_like(bg_bin)
    if touching:
        best_lbl = max(touching, key=lambda lbl: int(np.sum(seed_region == lbl)))
        comp = (labels == best_lbl).astype(np.uint8) * 255
        contours, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if contours:
            cv2.drawContours(filled_interior, contours, -1, 1, thickness=-1)

    # Guard against leaked open-border bubbles: require interior stays reasonably bounded
    border_hits = (
        int(np.sum(filled_interior[0, :] > 0))
        + int(np.sum(filled_interior[-1, :] > 0))
        + int(np.sum(filled_interior[:, 0] > 0))
        + int(np.sum(filled_interior[:, -1] > 0))
    )
    perim = 2 * (filled_interior.shape[0] + filled_interior.shape[1])
    leaked = perim > 0 and border_hits > int(0.55 * perim)

    if leaked or int(np.sum(filled_interior)) < max(16, (bx2 - bx1) * (by2 - by1) // 3):
        expanded = _expand_bubble_horizontally(
            base_rgb, bbox, bg_color, tolerance=tolerance, max_expand=max_expand
        )
        ex1 = max(rx1, expanded.x) - rx1
        ex2 = min(rx2, expanded.x2) - rx1
        clean_mask = np.zeros_like(bg_bin)
        clean_mask[by1:by2, ex1:ex2] = 1
        if mask_arr is not None:
            local_m = (mask_arr[ry1:ry2, rx1:rx2] > 0).astype(np.uint8)
            dil_m = cv2.dilate(local_m, np.ones((5, 5), dtype=np.uint8), iterations=1)
            box_gate = np.zeros_like(bg_bin)
            gate_x1, gate_y1 = max(0, bx1 - 4), max(0, by1 - 4)
            gate_x2, gate_y2 = min(rx2 - rx1, bx2 + 4), min(ry2 - ry1, by2 + 4)
            box_gate[gate_y1:gate_y2, gate_x1:gate_x2] = 1
            clean_mask = np.maximum(clean_mask, dil_m & box_gate)
        canvas_rgb[ry1:ry2, rx1:rx2][clean_mask > 0] = bg_color
        return expanded

    # Erase interior text holes + CTD text mask inside the text bbox without eating bubble border
    clean_roi_mask = np.zeros_like(bg_bin)
    pad_x1, pad_y1 = max(0, bx1 - 3), max(0, by1 - 3)
    pad_x2, pad_y2 = min(rx2 - rx1, bx2 + 3), min(ry2 - ry1, by2 + 3)
    bbox_region = np.zeros_like(bg_bin)
    bbox_region[pad_y1:pad_y2, pad_x1:pad_x2] = 1

    # Everything inside filled_interior & bbox_region gets flattened cleanly to bg_color
    clean_roi_mask = filled_interior & bbox_region
    if mask_arr is not None:
        local_m = (mask_arr[ry1:ry2, rx1:rx2] > 0).astype(np.uint8)
        dil_m = cv2.dilate(local_m, np.ones((5, 5), dtype=np.uint8), iterations=1)
        clean_roi_mask = np.maximum(clean_roi_mask, dil_m & filled_interior & bbox_region)

    # Also erase any isolated text holes slightly outside pad inside the middle of the bubble
    inner_holes = (filled_interior > 0) & (bg_bin == 0)
    clean_roi_mask = np.maximum(clean_roi_mask, inner_holes.astype(np.uint8) & bbox_region)
    # Dilate text mask 1px inside filled_interior so anti-aliased glyph halos vanish cleanly
    halos = cv2.dilate((bg_bin == 0).astype(np.uint8) & filled_interior, np.ones((3, 3), np.uint8))
    clean_roi_mask = np.maximum(clean_roi_mask, halos & filled_interior & bbox_region)

    canvas_rgb[ry1:ry2, rx1:rx2][clean_roi_mask > 0] = bg_color

    # Compute largest safe horizontal span inside filled_interior across central rows of bbox
    mid_y1 = min(by2 - 1, by1 + max(1, (by2 - by1) // 5))
    mid_y2 = max(mid_y1 + 1, by2 - max(1, (by2 - by1) // 5))
    band = filled_interior[mid_y1:mid_y2, :]
    col_ok = np.mean(band > 0, axis=0) >= 0.85
    cx = max(0, min(col_ok.shape[0] - 1, (bx1 + bx2) // 2))
    if col_ok[cx]:
        lx = cx
        while lx > 0 and col_ok[lx - 1]:
            lx -= 1
        rx = cx
        while rx + 1 < col_ok.shape[0] and col_ok[rx + 1]:
            rx += 1
        safe_x1 = rx1 + lx + 3
        safe_x2 = rx1 + rx - 2
        if safe_x2 - safe_x1 >= max(bbox.width, 24):
            draw_box = BoundingBox(
                x=safe_x1,
                y=bbox.y,
                width=safe_x2 - safe_x1,
                height=bbox.height,
            )
            # Also flatten inside the chosen draw_box where it stays inside filled_interior
            dx1, dx2 = max(0, safe_x1 - rx1), min(rx2 - rx1, safe_x2 - rx1)
            canvas_rgb[ry1 + by1 : ry1 + by2, rx1 + dx1 : rx1 + dx2][
                filled_interior[by1:by2, dx1:dx2] > 0
            ] = bg_color
            return draw_box

    return _expand_bubble_horizontally(
        base_rgb, bbox, bg_color, tolerance=tolerance, max_expand=max_expand
    )


def _expand_bubble_horizontally(
    img_rgb: np.ndarray,
    bbox: BoundingBox,
    bg_color: tuple[int, int, int],
    *,
    tolerance: float,
    max_expand: int,
) -> BoundingBox:
    h, w = img_rgb.shape[:2]
    target = np.array(bg_color, dtype=np.float32)

    y_start = max(0, bbox.y + bbox.height // 4)
    y_end = min(h, bbox.y2 - bbox.height // 4)
    if y_end <= y_start:
        y_start, y_end = max(0, bbox.y), min(h, bbox.y2)

    margin = 4
    new_x1 = bbox.x
    limit_left = max(0, bbox.x - max_expand)
    for x in range(bbox.x - 1, limit_left - 1, -1):
        col = img_rgb[y_start:y_end, x].astype(np.float32)
        dist = np.linalg.norm(col - target, axis=1)
        if float(np.mean(dist <= tolerance)) < 0.85:
            new_x1 = min(bbox.x, x + margin)
            break
    else:
        new_x1 = limit_left

    new_x2 = bbox.x2
    limit_right = min(w, bbox.x2 + max_expand)
    for x in range(bbox.x2, limit_right):
        col = img_rgb[y_start:y_end, x].astype(np.float32)
        dist = np.linalg.norm(col - target, axis=1)
        if float(np.mean(dist <= tolerance)) < 0.85:
            new_x2 = max(bbox.x2, x - margin)
            break
    else:
        new_x2 = limit_right

    if new_x2 <= new_x1:
        return bbox
    return BoundingBox(x=new_x1, y=bbox.y, width=new_x2 - new_x1, height=bbox.height)


def _luminance(rgb: tuple[int, int, int]) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


class OpenCvPillowRenderer:
    """PageRendererPort adapter combining OpenCV mask inpainting and Pillow Unicode typesetting."""

    def __init__(self, config: AdaptiveRendererConfig | None = None) -> None:
        self._config = config or AdaptiveRendererConfig()

    def render_page(
        self,
        original_image_bytes: bytes,
        detected_boxes: tuple[DetectedBox, ...],
        translated_boxes: tuple[TranslatedBox, ...],
        mask_png_bytes: bytes | None = None,
    ) -> bytes:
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
        canvas = base_rgb.copy()

        # Pass 1: erase/clean original text regions (flood-fill bubble clean or mask inpaint)
        render_specs: list[tuple[BoundingBox, TranslatedBox, bool, tuple[int, int, int]]] = []
        for det in detected_boxes:
            tr = by_id.get(det.id)
            if tr is None or not tr.vi.strip():
                continue

            is_bubble, bg_color = _estimate_bubble_background(
                base_rgb,
                det.bbox,
                mask_arr,
                tolerance=self._config.color_match_tolerance,
            )
            if is_bubble and tr.box_type != TextBoxType.SFX:
                draw_box = _clean_bubble_interior(
                    canvas,
                    base_rgb,
                    det.bbox,
                    bg_color,
                    mask_arr,
                    tolerance=self._config.color_match_tolerance,
                    max_expand=self._config.max_horizontal_expand_px,
                )
                render_specs.append((draw_box, tr, True, bg_color))
            else:
                draw_box = det.bbox
                self._inpaint_region(canvas, draw_box, mask_arr)
                render_specs.append((draw_box, tr, False, bg_color))

        pil_canvas = Image.fromarray(canvas, mode="RGB")
        draw = ImageDraw.Draw(pil_canvas)

        # Pass 2: draw Vietnamese text cleanly into cleaned bubble or inpainted SFX region
        pad = self._config.bubble_padding_px
        for draw_box, tr, is_bubble, bg_color in render_specs:

            inner_w = max(16, draw_box.width - 2 * pad)
            inner_h = max(16, draw_box.height - 2 * pad)
            stroke_ratio = 0.0 if is_bubble else 0.16
            effective_min_font = (
                min(self._config.min_font_size, 8)
                if inner_w < 64
                else self._config.min_font_size
            )

            layout = fit_vietnamese_text(
                tr.vi,
                inner_w,
                inner_h,
                min_font_size=effective_min_font,
                max_font_size=self._config.max_font_size,
                line_spacing_ratio=self._config.line_spacing_ratio,
                stroke_ratio=stroke_ratio,
                font_candidates=self._config.font_candidates,
            )
            if not layout.lines:
                continue

            font = load_comic_font(layout.font_size, self._config.font_candidates)
            is_light_bg = _luminance(bg_color) >= 128.0
            if is_bubble:
                text_fill = (18, 18, 18) if is_light_bg else (245, 245, 245)
                stroke_w = 0
                stroke_fill = None
            else:
                text_fill = (255, 255, 255) if not is_light_bg else (20, 20, 20)
                stroke_fill = (15, 15, 15) if not is_light_bg else (255, 255, 255)
                stroke_w = max(2, int(round(layout.font_size * 0.16)))

            start_y = draw_box.y + max(0, (draw_box.height - layout.total_height) // 2)
            for idx, line in enumerate(layout.lines):
                tb = draw.textbbox((0, 0), line, font=font, stroke_width=stroke_w)
                lw = tb[2] - tb[0]
                lx = draw_box.x + max(0, (draw_box.width - lw) // 2) - tb[0]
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
            _LOG, "renderer.page.completed", width=pil_canvas.width, height=pil_canvas.height,
            rendered_count=len(render_specs),
            inpaint_count=sum(not is_bubble for _, _, is_bubble, _ in render_specs),
            bytes_count=out.tell(),
        )
        return out.getvalue()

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
        if x2 <= x1 or y2 <= y1:
            return

        roi_bgr = cv2.cvtColor(canvas_rgb[y1:y2, x1:x2], cv2.COLOR_RGB2BGR)
        if mask_arr is not None:
            local_mask = mask_arr[y1:y2, x1:x2]
            if np.any(local_mask > 0):
                kernel = np.ones((5, 5), dtype=np.uint8)
                dilated = cv2.dilate(local_mask, kernel, iterations=1)
                cleaned_bgr = cv2.inpaint(
                    roi_bgr, dilated, inpaintRadius=4, flags=cv2.INPAINT_NS
                )
                canvas_rgb[y1:y2, x1:x2] = cv2.cvtColor(cleaned_bgr, cv2.COLOR_BGR2RGB)
                return

        # Fallback if no mask was produced: soft blur over inner box
        blurred_bgr = cv2.GaussianBlur(roi_bgr, (9, 9), 0)
        canvas_rgb[y1:y2, x1:x2] = cv2.cvtColor(blurred_bgr, cv2.COLOR_BGR2RGB)
