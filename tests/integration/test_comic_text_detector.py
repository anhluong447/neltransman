"""Integration smoke tests for ComicTextDetectorOnnx on a real manga page."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from nelmantrans.infrastructure.detectors.comic_text_detector import (
    ComicTextDetectorConfig,
    ComicTextDetectorOnnx,
)
from nelmantrans.infrastructure.detectors.som_annotator import annotate_som

ROOT_DIR = Path(__file__).resolve().parents[2]
MODEL_PATH = ROOT_DIR / "models" / "comictextdetector.pt.onnx"
SAMPLE_PATH = ROOT_DIR / "benchmarks" / "data" / "sample_page_01.jpg"


@pytest.mark.skipif(
    not MODEL_PATH.exists() or not SAMPLE_PATH.exists(),
    reason="comictextdetector.pt.onnx or sample_page_01.jpg not present locally",
)
def test_comic_text_detector_detects_boxes_and_mask_on_real_manga_page() -> None:
    # Crop left page (827x1170) for single-page verification
    with Image.open(SAMPLE_PATH) as full:
        left_page = full.crop((0, 0, full.width // 2, full.height))
        buf = BytesIO()
        left_page.save(buf, format="JPEG", quality=95)
        raw_bytes = buf.getvalue()

    detector = ComicTextDetectorOnnx(ComicTextDetectorConfig(model_path=MODEL_PATH))
    out = detector.detect(raw_bytes)

    assert out.image_width == left_page.width
    assert out.image_height == left_page.height
    assert len(out.boxes) >= 4
    assert [b.id for b in out.boxes] == list(range(1, len(out.boxes) + 1))
    assert out.mask_png_bytes is not None

    with Image.open(BytesIO(out.mask_png_bytes)) as mask_img:
        assert mask_img.size == (left_page.width, left_page.height)

    # Also verify Set-of-Mark annotator works seamlessly on detector output
    som_bytes = annotate_som(raw_bytes, out.boxes)
    with Image.open(BytesIO(som_bytes)) as som_img:
        assert som_img.size == (left_page.width, left_page.height)
