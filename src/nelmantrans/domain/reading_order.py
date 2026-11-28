"""Pure domain algorithm for manga right-to-left, top-to-bottom reading order."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from nelmantrans.domain.models import DetectedBox


def sort_boxes_manga_order(
    boxes: Iterable[DetectedBox],
    *,
    rtl: bool = True,
) -> tuple[DetectedBox, ...]:
    """Sort detected text boxes into reading order (top-to-bottom bands, RTL or LTR).

    Returns new DetectedBox instances with sequential 1-based IDs.
    """
    items = list(boxes)
    if not items:
        return ()

    # First order top-to-bottom so band anchors progress naturally down the page.
    items.sort(key=lambda b: (b.bbox.y, -b.bbox.center_x if rtl else b.bbox.center_x))

    bands: list[list[DetectedBox]] = []
    band_anchor_y1 = 0
    band_anchor_y2 = 0

    for box in items:
        if not bands:
            bands.append([box])
            band_anchor_y1 = box.bbox.y
            band_anchor_y2 = box.bbox.y2
            continue

        overlap = min(band_anchor_y2, box.bbox.y2) - max(band_anchor_y1, box.bbox.y)
        min_h = min(band_anchor_y2 - band_anchor_y1, box.bbox.height)
        if overlap > 0 and overlap >= 0.35 * min_h:
            bands[-1].append(box)
        else:
            bands.append([box])
            band_anchor_y1 = box.bbox.y
            band_anchor_y2 = box.bbox.y2

    ordered: list[DetectedBox] = []
    next_id = 1
    for band in bands:
        band.sort(key=lambda b: (-b.bbox.center_x if rtl else b.bbox.center_x, b.bbox.y))
        for box in band:
            ordered.append(replace(box, id=next_id))
            next_id += 1

    return tuple(ordered)


def resolve_reading_order(
    boxes: Iterable[DetectedBox],
    reading_direction: str = "rtl",
) -> tuple[DetectedBox, ...]:
    """Single source of truth assigning 1-based reading-order IDs for 'rtl' or 'ltr'."""
    is_rtl = reading_direction.strip().lower() != "ltr"
    return sort_boxes_manga_order(boxes, rtl=is_rtl)
