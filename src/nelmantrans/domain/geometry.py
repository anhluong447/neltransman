"""Pure domain geometry helpers for letterboxed manga canvas hit-testing."""

from __future__ import annotations

from collections.abc import Iterable

from nelmantrans.domain.models import DetectedBox


def widget_point_to_image_point(
    wx: int | float,
    wy: int | float,
    widget_w: int,
    widget_h: int,
    img_w: int,
    img_h: int,
) -> tuple[int, int] | None:
    """Map a widget pixel coordinate on a KeepAspectRatio-scaled canvas back to image space.

    Returns None when the point falls inside letterbox margins or dimensions are invalid.
    """
    if widget_w <= 0 or widget_h <= 0 or img_w <= 0 or img_h <= 0:
        return None

    scale = min(widget_w / img_w, widget_h / img_h)
    drawn_w = img_w * scale
    drawn_h = img_h * scale
    offset_x = (widget_w - drawn_w) / 2.0
    offset_y = (widget_h - drawn_h) / 2.0

    rel_x = wx - offset_x
    rel_y = wy - offset_y
    if rel_x < 0 or rel_y < 0 or rel_x > drawn_w or rel_y > drawn_h:
        return None

    ix = max(0, min(img_w - 1, int(rel_x / scale)))
    iy = max(0, min(img_h - 1, int(rel_y / scale)))
    return ix, iy


def find_box_at_point(
    boxes: Iterable[DetectedBox],
    ix: int,
    iy: int,
    *,
    padding: int = 4,
) -> DetectedBox | None:
    """Return the smallest/closest DetectedBox containing (ix, iy) within optional padding."""
    best: DetectedBox | None = None
    best_rank: tuple[int, float] | None = None
    for box in boxes:
        b = box.bbox
        if (b.x - padding) <= ix <= (b.x2 + padding) and (b.y - padding) <= iy <= (b.y2 + padding):
            area = b.width * b.height
            dist_sq = (ix - b.center_x) ** 2 + (iy - b.center_y) ** 2
            rank = (area, dist_sq)
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best = box
    return best
