"""Unit tests for domain webtoon vertical slicing and ComicTextDetectorOnnx sliced inference."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image

from nelmantrans.domain.models import BoundingBox, DetectedBox, TextBoxType
from nelmantrans.domain.slicing import ImageSlice, merge_slice_boxes, plan_slices
from nelmantrans.infrastructure.detectors.comic_text_detector import (
    ComicTextDetectorConfig,
    ComicTextDetectorOnnx,
)


def test_plan_slices_and_merge_slice_boxes() -> None:
    # Normal manga page stays a single slice
    assert plan_slices(800, 1200, max_aspect=3.0, overlap=128) == (ImageSlice(0, 1200),)

    # Long webtoon strip produces overlapping vertical tiles covering full height
    slices = plan_slices(800, 6000, max_aspect=3.0, overlap=128)
    assert len(slices) >= 3
    assert slices[0].y_start == 0
    assert slices[-1].y_end == 6000
    for i in range(1, len(slices)):
        assert slices[i].y_start < slices[i - 1].y_end

    # Overlap deduplication keeps highest confidence box and offsets coordinates
    s0 = ImageSlice(0, 1600)
    s1 = ImageSlice(1472, 3072)
    b0 = DetectedBox(
        id=1,
        bbox=BoundingBox(100, 1500, 80, 50),
        box_type=TextBoxType.DIALOGUE,
        confidence=0.9,
    )
    b1_dup = DetectedBox(
        id=1,
        bbox=BoundingBox(102, 28, 80, 50),  # y_global = 1472 + 28 = 1500 -> overlaps b0
        box_type=TextBoxType.DIALOGUE,
        confidence=0.6,
    )
    b1_deep = DetectedBox(
        id=2,
        bbox=BoundingBox(120, 1100, 90, 40),  # y_global = 2572
        box_type=TextBoxType.DIALOGUE,
        confidence=0.85,
    )
    merged = merge_slice_boxes([(s0, (b0,)), (s1, (b1_dup, b1_deep))])
    assert len(merged) == 2
    assert merged[0].bbox.y == 1500
    assert merged[1].bbox.y == 2572


def test_comic_text_detector_slices_long_webtoon_with_fake_session(tmp_path: Path) -> None:
    model_file = tmp_path / "dummy.onnx"

    img = Image.new("RGB", (400, 2400), color=(255, 255, 255))
    buf = BytesIO()
    img.save(buf, format="PNG")

    class _FakeSession:
        def __init__(self) -> None:
            self.calls = 0

        def run(self, _output_names, _inputs):
            idx = self.calls
            self.calls += 1
            blk = np.zeros((1, 2, 6), dtype=np.float32)
            # Emit one confident box per slice inside slice local space
            # input_size=1024 -> for slice width 400 height ~800: ratio=1024/800=1.28
            blk[0, 0, :4] = np.array([256.0, 256.0 + idx * 50.0, 120.0, 80.0], dtype=np.float32)
            blk[0, 0, 4] = 0.95
            blk[0, 0, 5] = 0.95
            seg = np.zeros((1, 1, 1024, 1024), dtype=np.float32)
            seg[0, 0, 200:260, 200:260] = 0.9
            return blk, seg, None

    det = ComicTextDetectorOnnx(
        ComicTextDetectorConfig(model_path=model_file, max_aspect_ratio=3.0, slice_overlap_px=64)
    )
    missing_fingerprint = det.detector_fingerprint
    model_file.write_bytes(b"fake")
    fake_sess = _FakeSession()
    det._session = fake_sess  # type: ignore[assignment]
    det._input_name = "images"

    out = det.detect(buf.getvalue())
    assert out.detector_fingerprint != missing_fingerprint
    assert out.detector_fingerprint == det.detector_fingerprint
    assert fake_sess.calls >= 2
    assert out.image_width == 400
    assert out.image_height == 2400
    assert any(b.bbox.y > 700 for b in out.boxes)
    assert out.mask_png_bytes is not None
    with Image.open(BytesIO(out.mask_png_bytes)) as mask_im:
        assert mask_im.size == (400, 2400)
