"""Pure domain region fusion associating text boxes with bubble instances."""

from __future__ import annotations

from nelmantrans.domain.models import (
    BoundingBox,
    BubbleInstance,
    DetectedBox,
    DetectedRegion,
    TextBoxType,
)
from nelmantrans.domain.reading_order import resolve_reading_order


def _intersection_area(a: BoundingBox, b: BoundingBox) -> int:
    ix1 = max(a.x, b.x)
    iy1 = max(a.y, b.y)
    ix2 = min(a.x2, b.x2)
    iy2 = min(a.y2, b.y2)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0
    return (ix2 - ix1) * (iy2 - iy1)


def _containment_ratio(inner: BoundingBox, outer: BoundingBox) -> float:
    area = inner.width * inner.height
    if area <= 0:
        return 0.0
    return _intersection_area(inner, outer) / float(area)


def _center_inside(inner: BoundingBox, outer: BoundingBox) -> bool:
    cx, cy = inner.center_x, inner.center_y
    return outer.x <= cx <= outer.x2 and outer.y <= cy <= outer.y2


def fuse_regions(
    text_boxes: tuple[DetectedBox, ...],
    bubbles: tuple[BubbleInstance, ...] = (),
    *,
    reading_direction: str = "rtl",
) -> tuple[DetectedRegion, ...]:
    """Fuse ordered text detections with disjoint bubble instances into DetectedRegions.

    Rules:
    - Each text unit receives an immutable ``region_id`` within this snapshot and an
      independent 1-based ``reading_order``.
    - Each ``BubbleInstance`` is claimed by at most one primary region when bboxes overlap;
      adjacent bubbles are never merged merely because their outer rectangles touch.
    - Text units without a matching bubble instance remain ``geometry_status='free_text'``
      so SFX and narration outside speech bubbles are never dropped.
    """
    if not text_boxes:
        return ()

    ordered = resolve_reading_order(text_boxes, reading_direction)
    claimed_bubbles: set[str] = set()
    regions: list[DetectedRegion] = []

    # Score candidate (text_idx, bubble_idx) pairs globally so best containment wins ownership.
    pair_scores: list[tuple[float, int, int]] = []
    for t_idx, det in enumerate(ordered):
        for b_idx, bub in enumerate(bubbles):
            cont = _containment_ratio(det.bbox, bub.bbox)
            center_hit = _center_inside(det.bbox, bub.bbox)
            if cont < 0.35 and not center_hit:
                continue
            score = cont * 2.0 + (0.6 if center_hit else 0.0) + bub.confidence * 0.25
            pair_scores.append((score, t_idx, b_idx))

    pair_scores.sort(key=lambda item: item[0], reverse=True)
    assigned_bubble: dict[int, BubbleInstance] = {}
    for _, t_idx, b_idx in pair_scores:
        if t_idx in assigned_bubble:
            continue
        bub = bubbles[b_idx]
        if bub.bubble_id in claimed_bubbles:
            continue
        assigned_bubble[t_idx] = bub
        claimed_bubbles.add(bub.bubble_id)

    for order_idx, det in enumerate(ordered, start=1):
        t_idx = order_idx - 1
        bub = assigned_bubble.get(t_idx)
        if bub is not None:
            # Check if text bbox strongly spans another distinct bubble too -> ambiguous
            competing = sum(
                1
                for other in bubbles
                if other.bubble_id != bub.bubble_id
                and _containment_ratio(det.bbox, other.bbox) >= 0.35
            )
            status = "ambiguous" if competing > 0 else "reliable"
            regions.append(
                DetectedRegion(
                    region_id=f"r{order_idx}",
                    reading_order=order_idx,
                    text_boxes=(det.bbox,),
                    bubble_bbox=bub.bbox,
                    bubble_mask=bub.mask,
                    box_type=(
                        det.box_type
                        if det.box_type != TextBoxType.UNKNOWN
                        else TextBoxType.DIALOGUE
                    ),
                    is_vertical=det.is_vertical,
                    confidence=det.confidence,
                    geometry_status=status,
                )
            )
        else:
            regions.append(
                DetectedRegion(
                    region_id=f"r{order_idx}",
                    reading_order=order_idx,
                    text_boxes=(det.bbox,),
                    bubble_bbox=None,
                    bubble_mask=None,
                    box_type=det.box_type,
                    is_vertical=det.is_vertical,
                    confidence=det.confidence,
                    geometry_status="free_text",
                )
            )

    return tuple(regions)


def regions_to_detected_boxes(regions: tuple[DetectedRegion, ...]) -> tuple[DetectedBox, ...]:
    """Project DetectedRegions back to 1-based DetectedBoxes ordered by reading_order."""
    ordered = sorted(regions, key=lambda r: r.reading_order)
    return tuple(
        DetectedBox(
            id=idx,
            bbox=region.primary_bbox,
            box_type=region.box_type,
            is_vertical=region.is_vertical,
            confidence=region.confidence,
        )
        for idx, region in enumerate(ordered, start=1)
    )


def build_som_id_mapping(regions: tuple[DetectedRegion, ...]) -> dict[int, str]:
    """Map 1-based Set-of-Mark integer IDs to immutable snapshot region_ids."""
    ordered = sorted(regions, key=lambda r: r.reading_order)
    return {idx: region.region_id for idx, region in enumerate(ordered, start=1)}
