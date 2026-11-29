"""Regression tests for M21 recall rescue (DBNet + Weak-YOLO & OCR closed-bubble rescue)."""

from __future__ import annotations

from io import BytesIO

import numpy as np
from PIL import Image, ImageDraw

from nelmantrans.application.dtos import PageInput
from nelmantrans.application.use_cases import TranslatePageUseCase
from nelmantrans.domain.models import (
    BoundingBox,
    DetectedBox,
    DetectedRegion,
    GlossaryEntry,
    OcrSegment,
    PageOcrResult,
    PageTranslationResult,
    RegionOcrResult,
    TranslatedBox,
)
from nelmantrans.domain.ocr_mapping import find_unmapped_ocr_clusters
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.infrastructure.detectors.bubble_detector import (
    LocalBubbleDetector,
    compute_disjoint_bubble_ownership,
)
from nelmantrans.infrastructure.detectors.comic_text_detector import _rescue_missed_text_boxes


def _encode_png(im: Image.Image) -> bytes:
    buf = BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_dbnet_rescue_recovers_closed_bubble_and_rejects_margin_and_sfx() -> None:
    """Layer 1 rescues closed-bubble text (even YOLO=0) while rejecting margin credits & SFX."""
    im = Image.new("RGB", (500, 700), color=(40, 40, 40))
    draw = ImageDraw.Draw(im)

    # Outer white page margin at bottom (y=655..700) with author credit "ODA TOMOHITO"
    draw.rectangle([0, 650, 500, 700], fill=(255, 255, 255))
    draw.rectangle([330, 668, 470, 690], fill=(15, 15, 15))

    # 1) Clean closed speech bubble in page body missed completely by YOLO (e.g. "HAAH...")
    draw.ellipse([50, 220, 220, 340], fill=(255, 255, 255), outline=(10, 10, 10), width=4)
    draw.rectangle([90, 265, 180, 295], fill=(15, 15, 15))

    # 2) Giant open SFX drawn over white/dark striped artwork (must NOT be rescued!)
    draw.rectangle([255, 395, 445, 585], fill=(255, 255, 255))
    for sx in range(260, 440, 10):
        draw.line([(sx, 400), (sx, 580)], fill=(25, 25, 25), width=4)
    # Discrete SFX letter strokes leaving background stripes exposed between strokes
    for sy in (430, 475, 520):
        draw.rectangle([300, sy, 395, sy + 18], fill=(10, 10, 10))

    img_rgb = np.array(im, dtype=np.uint8)
    img_bgr = img_rgb[:, :, ::-1].copy()
    seg_u8 = np.zeros((700, 500), dtype=np.uint8)
    det_u8 = np.zeros((700, 500), dtype=np.uint8)

    # Mark DBNet + Seg for all 3 regions
    det_u8[268:292, 95:175] = 255
    seg_u8[264:296, 88:182] = 255

    det_u8[670:688, 335:465] = 255
    seg_u8[668:690, 330:470] = 255

    for sy in (430, 475, 520):
        det_u8[sy + 2 : sy + 16, 305:390] = 255
        seg_u8[sy : sy + 18, 300:395] = 255

    weak_boxes = (
        DetectedBox(id=1, bbox=BoundingBox(285, 425, 130, 130), confidence=0.28),
        DetectedBox(id=2, bbox=BoundingBox(325, 665, 150, 28), confidence=0.25),
    )

    rescued = _rescue_missed_text_boxes(
        img_bgr,
        strong_boxes=(),
        weak_boxes=weak_boxes,
        seg_u8=seg_u8,
        det_u8=det_u8,
    )
    # ONLY the clean closed speech bubble at (50..220, 220..340) should be rescued!
    assert len(rescued) == 1
    bb = rescued[0].bbox
    assert 60 <= bb.x <= 110 and 240 <= bb.y <= 280


def test_narrow_bubble_border_not_counted_as_interior_art_ratio() -> None:
    """Narrow speech bubble ('THAT'S BECAUSE...!') must keep interior_art_ratio ~ 0 & is_closed."""
    im = Image.new("RGB", (260, 260), color=(30, 30, 30))
    draw = ImageDraw.Draw(im)
    # Narrow 66px-wide closed white speech bubble with dark 4px outline
    draw.ellipse([90, 40, 156, 200], fill=(255, 255, 255), outline=(10, 10, 10), width=4)
    # Text sitting within 3px of the inner left/right bubble wall
    draw.rectangle([97, 95, 149, 140], fill=(15, 15, 15))

    rgb = np.array(im, dtype=np.uint8)
    seg = np.zeros((260, 260), dtype=np.uint8)
    seg[95:140, 97:149] = 255
    boxes = (DetectedBox(id=1, bbox=BoundingBox(97, 95, 52, 45)),)

    owns = compute_disjoint_bubble_ownership(rgb, boxes, seg)
    assert 1 in owns
    assert owns[1].is_closed is True
    assert owns[1].interior_art_ratio < 0.05


def test_find_unmapped_ocr_clusters_filters_page_numbers_margins_and_nearby_fragments() -> None:
    existing = (
        DetectedRegion(
            region_id="r1",
            reading_order=1,
            text_boxes=(BoundingBox(100, 100, 100, 60),),
            is_vertical=False,
        ),
    )
    segs = (
        # Already covered
        OcrSegment(text="HELLO THERE", bbox=BoundingBox(110, 110, 80, 30)),
        # Stray fragment hugging r1 closely (must be skipped)
        OcrSegment(text="THE", bbox=BoundingBox(130, 166, 30, 14)),
        # Page number at bottom margin (must be skipped)
        OcrSegment(text="12", bbox=BoundingBox(40, 970, 18, 16)),
        # Genuine unmapped speech bubble in page body (2 lines -> 1 merged cluster)
        OcrSegment(text="I GOT", bbox=BoundingBox(320, 420, 50, 18)),
        OcrSegment(text="NUMBER 1!", bbox=BoundingBox(318, 444, 64, 18)),
    )
    clusters = find_unmapped_ocr_clusters(segs, existing, page_size=(600, 1000))
    assert len(clusters) == 1
    bb, text = clusters[0]
    assert "I GOT" in text and "NUMBER 1!" in text
    assert 310 <= bb.x <= 322 and 414 <= bb.y <= 424


def test_use_case_ocr_bubble_rescue_promotes_undetected_closed_bubble() -> None:
    """Layer 2: TranslatePageUseCase rescues unmapped OCR inside closed bubble on ocr_gemini_api."""
    im = Image.new("RGB", (400, 400), color=(50, 50, 50))
    draw = ImageDraw.Draw(im)
    # Bubble 1 (detected by CTD)
    draw.ellipse([30, 40, 180, 160], fill=(255, 255, 255), outline=(10, 10, 10), width=4)
    # Bubble 2 (missed by CTD, but read by Chrome Lens OCR!)
    draw.ellipse([210, 190, 360, 320], fill=(255, 255, 255), outline=(10, 10, 10), width=4)
    img_bytes = _encode_png(im)

    class _StubDetector:
        detector_fingerprint = "stub-m21"

        def detect(self, _img: bytes) -> DetectionOutput:
            return DetectionOutput(
                boxes=(DetectedBox(id=1, bbox=BoundingBox(65, 80, 80, 40)),),
                mask_png_bytes=None,
                image_width=400,
                image_height=400,
                detector_fingerprint=self.detector_fingerprint,
            )

    class _StubOcr:
        ocr_fingerprint = "stub-ocr"

        def recognize_page(self, _img, regions, *, page_hash, **_kw) -> PageOcrResult:
            return PageOcrResult(
                page_hash=page_hash,
                ocr_fingerprint=self.ocr_fingerprint,
                detected_language="en",
                regions=(
                    RegionOcrResult(
                        region_id=regions[0].region_id,
                        raw_text="FIRST",
                        detected_language="en",
                        status="ok",
                    ),
                ),
                raw_segments=(
                    OcrSegment(text="FIRST", bbox=BoundingBox(75, 90, 60, 20)),
                    OcrSegment(text="I GOT ONE!", bbox=BoundingBox(245, 240, 80, 26)),
                ),
            )

    class _StubTextTranslator:
        def translate_regions(self, items, _ctx, page_hash, **_kw) -> PageTranslationResult:
            return PageTranslationResult(
                page_hash=page_hash,
                boxes=tuple(
                    TranslatedBox(id=it.box_id, box_type=it.box_type, src=it.src, vi=f"VI:{it.src}")
                    for it in items
                ),
                model_used="stub-gemini",
                backend="ocr_gemini_api",
            )

    class _StubRenderer:
        def render_page(self, orig, _boxes, _tr, _mask=None) -> bytes:
            return orig

    class _StubRepo:
        def get_translation(self, _h, **_kw):
            return None

        def save_translation(self, _t):
            pass

        def get_glossary(self, _sid) -> tuple[GlossaryEntry, ...]:
            return ()

        def merge_glossary(self, _sid, _entries):
            pass

        def get_chapter_summary(self, _cid) -> str:
            return ""

        def save_chapter_summary(self, _cid, _s):
            pass

    repo = _StubRepo()
    uc = TranslatePageUseCase(
        detector=_StubDetector(),
        som_annotator=None,  # type: ignore[arg-type]
        translator=None,  # type: ignore[arg-type]
        renderer=_StubRenderer(),
        translation_cache=repo,  # type: ignore[arg-type]
        glossary_repo=repo,  # type: ignore[arg-type]
        ocr_port=_StubOcr(),  # type: ignore[arg-type]
        text_translator=_StubTextTranslator(),  # type: ignore[arg-type]
        backend_provider=lambda: "ocr_gemini_api",
        bubble_detector=LocalBubbleDetector(),
    )

    art = uc.execute(
        PageInput(
            series_id="s1",
            series_title="Test",
            chapter_id="c1",
            chapter_label="Ch.1",
            page_index=0,
            image_bytes=img_bytes,
            source_language="en",
            reading_direction="rtl",
        )
    )
    assert len(art.detection.boxes) == 2
    assert len(art.translation.boxes) == 2
    srcs = {b.src for b in art.translation.boxes}
    assert srcs == {"FIRST", "I GOT ONE!"}
