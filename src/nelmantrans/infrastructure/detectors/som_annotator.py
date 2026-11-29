"""Set-of-Mark (SoM) annotator placing readable numbered badges on manga pages."""

from __future__ import annotations

import logging
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from nelmantrans.domain.models import BoundingBox, DetectedBox
from nelmantrans.infrastructure.diagnostics.records import log_event

_LOG = logging.getLogger(__name__)


def _load_badge_font(size: int = 18) -> ImageFont.ImageFont:
    for candidate in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


def _rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def compute_som_badge_rect(
    bbox: BoundingBox,
    badge_w: int,
    badge_h: int,
    img_w: int,
    img_h: int,
    occupied: list[tuple[int, int, int, int]],
) -> tuple[int, int, int, int]:
    """Compute an in-bounds badge rectangle outside the text box, avoiding occupied rects."""
    gap = 2
    candidates = [
        # Above top-left
        (bbox.x, bbox.y - badge_h - gap),
        # Above top-right
        (bbox.x2 - badge_w, bbox.y - badge_h - gap),
        # Below bottom-left
        (bbox.x, bbox.y2 + gap),
        # Below bottom-right
        (bbox.x2 - badge_w, bbox.y2 + gap),
        # Left of top-left
        (bbox.x - badge_w - gap, bbox.y),
        # Right of top-right
        (bbox.x2 + gap, bbox.y),
        # Fallback inside top-left
        (bbox.x + 2, bbox.y + 2),
    ]

    clamped_candidates: list[tuple[int, int, int, int]] = []
    max_x = max(0, img_w - badge_w)
    max_y = max(0, img_h - badge_h)

    for cx, cy in candidates:
        rx1 = max(0, min(max_x, cx))
        ry1 = max(0, min(max_y, cy))
        rect = (rx1, ry1, rx1 + badge_w, ry1 + badge_h)
        clamped_candidates.append(rect)
        if not any(_rects_overlap(rect, occ) for occ in occupied):
            return rect

    return clamped_candidates[0]


def annotate_som(
    image_bytes: bytes,
    boxes: tuple[DetectedBox, ...],
    *,
    output_format: str = "JPEG",
    outline_color: tuple[int, int, int] = (220, 38, 38),
) -> bytes:
    """Draw numbered Set-of-Mark bounding boxes on a manga page image."""
    with Image.open(BytesIO(image_bytes)) as raw_im:
        oriented = ImageOps.exif_transpose(raw_im) or raw_im
        annotated = oriented.convert("RGB")

    if not boxes:
        out = BytesIO()
        annotated.save(out, format=output_format, quality=92)
        return out.getvalue()

    img_w, img_h = annotated.size
    font_size = max(14, min(22, int(round(min(img_w, img_h) * 0.018))))
    font = _load_badge_font(font_size)
    draw = ImageDraw.Draw(annotated)
    # Seed occupied rectangles with every text box so badges never obscure neighboring text.
    occupied: list[tuple[int, int, int, int]] = [
        (box.bbox.x, box.bbox.y, box.bbox.x2, box.bbox.y2) for box in boxes
    ]
    pad_x, pad_y = 5, 2

    for box in boxes:
        b = box.bbox
        draw.rectangle([b.x, b.y, b.x2, b.y2], outline=outline_color, width=3)

        label = f"[{box.id}]"
        tb = draw.textbbox((0, 0), label, font=font)
        tw = tb[2] - tb[0]
        th = tb[3] - tb[1]
        badge_w = tw + 2 * pad_x
        badge_h = th + 2 * pad_y

        rect = compute_som_badge_rect(b, badge_w, badge_h, img_w, img_h, occupied)
        occupied.append(rect)

        draw.rectangle(rect, fill=outline_color)
        draw.text((rect[0] + pad_x, rect[1] + pad_y - 1), label, fill=(255, 255, 255), font=font)

    out = BytesIO()
    annotated.save(out, format=output_format, quality=92)
    return out.getvalue()


class FileSomAnnotator:
    """SomAnnotatorPort implementation writing Set-of-Mark images into a shared work directory."""

    def __init__(self, work_dir: Path | str) -> None:
        self._work_dir = Path(work_dir)
        self._work_dir.mkdir(parents=True, exist_ok=True)

    def annotate_to_file(
        self,
        image_bytes: bytes,
        boxes: tuple[DetectedBox, ...],
        page_hash: str,
    ) -> str:
        annotated_bytes = annotate_som(image_bytes, boxes, output_format="JPEG")
        safe_prefix = page_hash[:16] if page_hash else "page"
        out_path = self._work_dir / f"som_{safe_prefix}.jpg"
        out_path.write_bytes(annotated_bytes)
        log_event(
            _LOG, "pipeline.som.written", box_count=len(boxes), bytes_count=len(annotated_bytes)
        )
        return str(out_path)
