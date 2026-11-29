"""Unit tests for pure domain OCR segment-to-region mapping and reading-order assembly."""

from __future__ import annotations

import math

from nelmantrans.domain.models import (
    BoundingBox,
    DetectedRegion,
    OcrSegment,
    TextBoxType,
)
from nelmantrans.domain.ocr_mapping import map_segments_to_regions


def test_map_vertical_japanese_segments_orders_columns_rtl_and_top_to_bottom() -> None:
    region = DetectedRegion(
        region_id="r1",
        reading_order=1,
        text_boxes=(BoundingBox(100, 100, 120, 180),),
        box_type=TextBoxType.DIALOGUE,
        is_vertical=True,
    )
    # Right column (x~185) should be read BEFORE left column (x~130), top-to-bottom within each
    segs = (
        OcrSegment(text="手紙…?", bbox=BoundingBox(122, 175, 22, 70), writing_direction=2),
        OcrSegment(text="麻美さん", bbox=BoundingBox(178, 175, 22, 80), writing_direction=2),
        OcrSegment(text="実家からの", bbox=BoundingBox(122, 105, 22, 65), writing_direction=2),
        OcrSegment(text="あ", bbox=BoundingBox(178, 110, 22, 40), writing_direction=2),
    )

    mapped = map_segments_to_regions(segs, (region,), detected_language="ja")
    assert len(mapped) == 1
    assert mapped[0].status == "ok"
    assert mapped[0].raw_text == "あ麻美さん実家からの手紙…?"


def test_map_horizontal_latin_segments_dehyphenates_and_respects_rotation() -> None:
    region = DetectedRegion(
        region_id="r1",
        reading_order=1,
        text_boxes=(BoundingBox(50, 50, 160, 140),),
        box_type=TextBoxType.DIALOGUE,
        is_vertical=False,
    )
    # Out-of-order Hungarian lines with soft line-break hyphen
    segs = (
        OcrSegment(text="MILYEN", bbox=BoundingBox(70, 110, 80, 18), writing_direction=0),
        OcrSegment(text="TALÁN", bbox=BoundingBox(70, 60, 75, 18), writing_direction=0),
        OcrSegment(text="VALA-", bbox=BoundingBox(70, 85, 70, 18), writing_direction=0),
    )

    mapped = map_segments_to_regions(segs, (region,), detected_language="hu")
    assert mapped[0].status == "ok"
    assert mapped[0].raw_text == "TALÁN VALAMILYEN"

    # Rotated text lines tilted ~22 degrees
    rot = math.radians(22)
    rot_reg = DetectedRegion(
        region_id="r_rot",
        reading_order=1,
        text_boxes=(BoundingBox(100, 100, 180, 120),),
        is_vertical=False,
    )
    rot_segs = (
        OcrSegment(text="WORLD", bbox=BoundingBox(170, 165, 60, 20), rotation_rad=rot),
        OcrSegment(text="HELLO", bbox=BoundingBox(120, 120, 60, 20), rotation_rad=rot),
    )
    rot_mapped = map_segments_to_regions(rot_segs, (rot_reg,), detected_language="en")
    assert rot_mapped[0].raw_text == "HELLO WORLD"


def test_adjacent_bubbles_do_not_steal_segments_and_empty_region_is_marked_empty() -> None:
    r_left = DetectedRegion(
        region_id="r_left",
        reading_order=1,
        text_boxes=(BoundingBox(30, 40, 70, 80),),
        bubble_bbox=BoundingBox(10, 20, 110, 120),
        is_vertical=False,
    )
    r_right = DetectedRegion(
        region_id="r_right",
        reading_order=2,
        text_boxes=(BoundingBox(135, 40, 70, 80),),
        bubble_bbox=BoundingBox(120, 20, 110, 120),
        is_vertical=False,
    )
    r_empty = DetectedRegion(
        region_id="r_empty",
        reading_order=3,
        text_boxes=(BoundingBox(300, 300, 60, 60),),
        is_vertical=False,
    )
    segs = (
        OcrSegment(text="LEFT", bbox=BoundingBox(45, 70, 40, 18)),
        OcrSegment(text="RIGHT", bbox=BoundingBox(150, 70, 45, 18)),
        OcrSegment(text="OUTSIDE_NOISE", bbox=BoundingBox(480, 480, 50, 20)),
    )

    mapped = map_segments_to_regions(segs, (r_left, r_right, r_empty), detected_language="en")
    by_id = {m.region_id: m for m in mapped}
    assert by_id["r_left"].raw_text == "LEFT"
    assert by_id["r_right"].raw_text == "RIGHT"
    assert by_id["r_empty"].status == "empty"
    assert by_id["r_empty"].raw_text == ""
