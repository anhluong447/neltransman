"""Unit tests for aspect-ratio letterboxed canvas coordinate hit-testing."""

from __future__ import annotations

from nelmantrans.domain.geometry import find_box_at_point, widget_point_to_image_point
from nelmantrans.domain.models import BoundingBox, DetectedBox


def test_widget_point_to_image_point_handles_letterbox_margins_and_scaling() -> None:
    # Image 400x800 inside 1000x800 widget -> scale = 1.0, rendered 400x800 centered at x=300..700
    assert widget_point_to_image_point(100, 400, 1000, 800, 400, 800) is None
    assert widget_point_to_image_point(800, 400, 1000, 800, 400, 800) is None
    assert widget_point_to_image_point(500, 400, 1000, 800, 400, 800) == (200, 400)

    # Image 800x400 inside 800x1000 widget -> scale = 1.0, rendered 800x400 centered at y=300..700
    assert widget_point_to_image_point(400, 100, 800, 1000, 800, 400) is None
    assert widget_point_to_image_point(400, 500, 800, 1000, 800, 400) == (400, 200)

    # Scaled 2x: 400x600 inside 800x1200 widget -> (400, 600) maps to (200, 300)
    assert widget_point_to_image_point(400, 600, 800, 1200, 400, 600) == (200, 300)


def test_find_box_at_point_returns_matching_detected_box() -> None:
    boxes = (
        DetectedBox(id=1, bbox=BoundingBox(200, 50, 100, 120)),
        DetectedBox(id=2, bbox=BoundingBox(50, 80, 90, 100)),
    )
    assert find_box_at_point(boxes, 250, 100) == boxes[0]
    assert find_box_at_point(boxes, 80, 130) == boxes[1]
    assert find_box_at_point(boxes, 10, 10) is None


def test_find_box_at_point_prefers_smallest_overlapping_box() -> None:
    large = DetectedBox(id=1, bbox=BoundingBox(0, 0, 300, 300))
    small_inner = DetectedBox(id=2, bbox=BoundingBox(100, 100, 60, 40))
    assert find_box_at_point((large, small_inner), 120, 120) == small_inner
