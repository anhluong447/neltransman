"""Pure domain vertical slicing and coordinate merging for tall webtoon/long-strip pages."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from nelmantrans.domain.models import BoundingBox, DetectedBox


@dataclass(frozen=True)
class ImageSlice:
    """Horizontal band slice ``[y_start, y_end)`` spanning full page width."""

    y_start: int
    y_end: int

    @property
    def height(self) -> int:
        return max(0, self.y_end - self.y_start)


def plan_slices(
    width: int,
    height: int,
    *,
    max_aspect: float = 3.0,
    overlap: int = 128,
) -> tuple[ImageSlice, ...]:
    """Partition overly tall images into overlapping vertical slices for detection."""
    if width <= 0 or height <= 0:
        return ()
    if height / max(1, width) <= max_aspect:
        return (ImageSlice(0, height),)

    slice_h = max(width, min(height, int(width * 2.0)))
    safe_overlap = max(0, min(overlap, slice_h // 2))
    step = max(1, slice_h - safe_overlap)

    slices: list[ImageSlice] = []
    y = 0
    while y < height:
        y_end = min(height, y + slice_h)
        slices.append(ImageSlice(y, y_end))
        if y_end >= height:
            break
        y += step
    return tuple(slices)


def _iou(a: BoundingBox, b: BoundingBox) -> float:
    ix1 = max(a.x, b.x)
    iy1 = max(a.y, b.y)
    ix2 = min(a.x2, b.x2)
    iy2 = min(a.y2, b.y2)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    union = a.width * a.height + b.width * b.height - inter
    return inter / union if union > 0 else 0.0


def merge_slice_boxes(
    slice_results: Sequence[tuple[ImageSlice, Sequence[DetectedBox]]],
    *,
    iou_threshold: float = 0.45,
) -> tuple[DetectedBox, ...]:
    """Translate per-slice boxes to full-page coordinates and deduplicate overlaps via NMS."""
    candidates: list[DetectedBox] = []
    for sl, boxes in slice_results:
        for box in boxes:
            global_bbox = BoundingBox(
                x=box.bbox.x,
                y=box.bbox.y + sl.y_start,
                width=box.bbox.width,
                height=box.bbox.height,
            )
            candidates.append(replace(box, bbox=global_bbox))

    candidates.sort(key=lambda b: b.confidence, reverse=True)
    kept: list[DetectedBox] = []
    for cand in candidates:
        if any(_iou(cand.bbox, prev.bbox) > iou_threshold for prev in kept):
            continue
        kept.append(cand)

    kept.sort(key=lambda b: (b.bbox.y, b.bbox.x))
    return tuple(replace(box, id=idx + 1) for idx, box in enumerate(kept))
