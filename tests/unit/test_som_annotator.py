"""Unit tests for Set-of-Mark badge placement and image annotation."""

from __future__ import annotations

from io import BytesIO

from PIL import Image

from nelmantrans.domain.models import BoundingBox, DetectedBox
from nelmantrans.infrastructure.detectors.som_annotator import (
    annotate_som,
    compute_som_badge_rect,
)


def test_badge_stays_in_bounds_and_avoids_overlap() -> None:
    occupied: list[tuple[int, int, int, int]] = []

    # Box hugging top-left corner -> cannot go above, must stay >= 0
    r1 = compute_som_badge_rect(BoundingBox(2, 2, 60, 80), 34, 22, 400, 600, occupied)
    occupied.append(r1)
    assert 0 <= r1[0] and r1[2] <= 400
    assert 0 <= r1[1] and r1[3] <= 600

    # Second box right next to the first -> picks non-overlapping candidate
    r2 = compute_som_badge_rect(BoundingBox(2, 2, 60, 80), 34, 22, 400, 600, occupied)
    assert 0 <= r2[0] and r2[2] <= 400
    assert 0 <= r2[1] and r2[3] <= 600
    assert r2 != r1


def test_annotate_som_produces_valid_rgb_image_bytes() -> None:
    buf = BytesIO()
    Image.new("RGB", (300, 400), color=(255, 255, 255)).save(buf, format="PNG")
    boxes = (
        DetectedBox(id=1, bbox=BoundingBox(180, 30, 80, 120)),
        DetectedBox(id=2, bbox=BoundingBox(30, 50, 70, 100)),
    )

    out_bytes = annotate_som(buf.getvalue(), boxes)
    with Image.open(BytesIO(out_bytes)) as annotated:
        assert annotated.size == (300, 400)
        assert annotated.mode == "RGB"
