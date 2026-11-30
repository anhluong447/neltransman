"""Unit tests for pure domain region fusion and DetectedRegion helpers."""

from __future__ import annotations

from nelmantrans.domain.models import (
    BoundingBox,
    BubbleInstance,
    DetectedBox,
    DetectedRegion,
    MaskArtifact,
    TextBoxType,
)
from nelmantrans.domain.region_fusion import (
    build_som_id_mapping,
    fuse_regions,
    regions_to_detected_boxes,
)


def test_fuse_regions_keeps_adjacent_touching_bubbles_separate() -> None:
    # Two side-by-side speech bubbles whose outer bounding boxes touch at x=120
    t_left = DetectedBox(id=1, bbox=BoundingBox(30, 40, 70, 80))
    t_right = DetectedBox(id=2, bbox=BoundingBox(135, 45, 70, 75))
    b_left = BubbleInstance(
        bubble_id="b1",
        bbox=BoundingBox(10, 20, 110, 120),
        mask=MaskArtifact(bbox=BoundingBox(10, 20, 110, 120), mask_png_bytes=b"m1"),
        confidence=0.95,
    )
    b_right = BubbleInstance(
        bubble_id="b2",
        bbox=BoundingBox(120, 20, 110, 120),
        mask=MaskArtifact(bbox=BoundingBox(120, 20, 110, 120), mask_png_bytes=b"m2"),
        confidence=0.92,
    )

    regions = fuse_regions((t_left, t_right), (b_left, b_right), reading_direction="rtl")

    assert len(regions) == 2
    # RTL reading order: right bubble is reading_order=1, left bubble is reading_order=2
    assert regions[0].reading_order == 1
    assert regions[0].bubble_bbox == b_right.bbox
    assert regions[0].geometry_status == "reliable"
    assert regions[0].box_type == TextBoxType.DIALOGUE

    assert regions[1].reading_order == 2
    assert regions[1].bubble_bbox == b_left.bbox
    assert regions[1].geometry_status == "reliable"
    assert regions[0].region_id != regions[1].region_id


def test_fuse_regions_preserves_free_text_and_marks_ambiguous_multi_bubble_box() -> None:
    # One free-text SFX outside all bubbles, plus one box spanning two bubbles
    sfx_box = DetectedBox(
        id=1,
        bbox=BoundingBox(300, 300, 80, 40),
        box_type=TextBoxType.SFX,
    )
    spanning_box = DetectedBox(id=2, bbox=BoundingBox(50, 50, 160, 60))
    b1 = BubbleInstance(bubble_id="b1", bbox=BoundingBox(20, 30, 110, 100), confidence=0.9)
    b2 = BubbleInstance(bubble_id="b2", bbox=BoundingBox(125, 30, 110, 100), confidence=0.85)

    regions = fuse_regions((sfx_box, spanning_box), (b1, b2), reading_direction="ltr")

    assert len(regions) == 2
    by_status = {r.geometry_status: r for r in regions}
    assert "ambiguous" in by_status
    assert "free_text" in by_status
    assert by_status["free_text"].bubble_bbox is None
    assert by_status["free_text"].box_type == TextBoxType.SFX
    assert by_status["ambiguous"].bubble_bbox == b2.bbox


def test_regions_to_detected_boxes_and_som_mapping_and_primary_bbox() -> None:
    r1 = DetectedRegion(
        region_id="r_second",
        reading_order=2,
        text_boxes=(BoundingBox(10, 10, 30, 20), BoundingBox(20, 25, 40, 25)),
        box_type=TextBoxType.DIALOGUE,
    )
    r2 = DetectedRegion(
        region_id="r_first",
        reading_order=1,
        text_boxes=(BoundingBox(100, 10, 50, 50),),
        box_type=TextBoxType.NARRATION,
    )

    # Union bbox of r1's two text_boxes: (10,10)-(60,50) => 50x40
    assert r1.primary_bbox == BoundingBox(10, 10, 50, 40)

    boxes = regions_to_detected_boxes((r1, r2))
    assert [b.id for b in boxes] == [1, 2]
    assert boxes[0].bbox == BoundingBox(100, 10, 50, 50)
    assert boxes[1].bbox == BoundingBox(10, 10, 50, 40)

    mapping = build_som_id_mapping((r1, r2))
    assert mapping == {1: "r_first", 2: "r_second"}


def test_fuse_regions_empty_input() -> None:
    assert fuse_regions(()) == ()
