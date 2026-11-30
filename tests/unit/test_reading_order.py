"""Unit tests for manga right-to-left reading-order sorting."""

from __future__ import annotations

from nelmantrans.domain.models import BoundingBox, DetectedBox
from nelmantrans.domain.reading_order import sort_boxes_manga_order


def test_empty_boxes_returns_empty_tuple() -> None:
    assert sort_boxes_manga_order([]) == ()


def test_right_to_left_within_same_horizontal_band_and_top_to_bottom() -> None:
    # Two top bubbles slightly offset in Y (rightmost is slightly lower) + one bottom bubble
    left_top = DetectedBox(id=10, bbox=BoundingBox(100, 50, 90, 140))
    right_top = DetectedBox(id=20, bbox=BoundingBox(600, 68, 95, 140))
    bottom_mid = DetectedBox(id=30, bbox=BoundingBox(350, 320, 100, 120))

    sorted_boxes = sort_boxes_manga_order([left_top, bottom_mid, right_top])

    assert [b.id for b in sorted_boxes] == [1, 2, 3]
    assert sorted_boxes[0].bbox == right_top.bbox
    assert sorted_boxes[1].bbox == left_top.bbox
    assert sorted_boxes[2].bbox == bottom_mid.bbox


def test_vertical_stack_sorts_top_to_bottom() -> None:
    top = DetectedBox(id=1, bbox=BoundingBox(400, 40, 80, 100))
    mid = DetectedBox(id=2, bbox=BoundingBox(410, 200, 80, 100))
    bot = DetectedBox(id=3, bbox=BoundingBox(395, 360, 80, 100))

    sorted_boxes = sort_boxes_manga_order([bot, top, mid])
    assert [b.bbox for b in sorted_boxes] == [top.bbox, mid.bbox, bot.bbox]
    assert [b.id for b in sorted_boxes] == [1, 2, 3]


def test_ltr_reading_order_sorts_left_to_right_within_band() -> None:
    left_top = DetectedBox(id=1, bbox=BoundingBox(50, 40, 100, 60))
    right_top = DetectedBox(id=2, bbox=BoundingBox(350, 45, 100, 60))
    bottom = DetectedBox(id=3, bbox=BoundingBox(200, 220, 120, 60))

    sorted_boxes = sort_boxes_manga_order([right_top, bottom, left_top], rtl=False)
    assert [b.bbox for b in sorted_boxes] == [left_top.bbox, right_top.bbox, bottom.bbox]
    assert [b.id for b in sorted_boxes] == [1, 2, 3]
