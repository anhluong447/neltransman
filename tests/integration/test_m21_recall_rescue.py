"""Regression tests for M21 recall rescue (DBNet + Weak-YOLO & OCR closed-bubble rescue)."""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO

import numpy as np
import pytest
from PIL import Image, ImageDraw

from nelmantrans.application.dtos import PageInput
from nelmantrans.application.use_cases import (
    EditBoxTranslationUseCase,
    TranslateBatchUseCase,
    TranslatePageUseCase,
    _geometry_key,
)
from nelmantrans.domain.models import (
    BoundingBox,
    DetectedBox,
    DetectedRegion,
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


@pytest.mark.parametrize("ctd_count", [0, 1, 2])
def test_ocr_geometry_stays_aligned_across_backends_and_reading_orders(tmp_path, ctd_count) -> None:
    """Exercise raw OCR remapping both with and without closed-bubble rescue."""
    im = Image.new("RGB", (400, 400), color=(50, 50, 50))
    draw = ImageDraw.Draw(im)
    # Bubble 1 (detected by CTD)
    draw.ellipse([30, 40, 180, 160], fill=(255, 255, 255), outline=(10, 10, 10), width=4)
    # Bubble 2 is read by Lens even when CTD misses it.
    draw.ellipse([210, 40, 360, 160], fill=(255, 255, 255), outline=(10, 10, 10), width=4)
    img_bytes = _encode_png(im)

    class _StubDetector:
        detector_fingerprint = "stub-m21"

        def detect(self, _img: bytes) -> DetectionOutput:
            boxes = (
                DetectedBox(id=1, bbox=BoundingBox(65, 80, 80, 40)),
                DetectedBox(id=2, bbox=BoundingBox(235, 80, 90, 40)),
            )
            return DetectionOutput(
                boxes=boxes[:ctd_count],
                mask_png_bytes=None,
                image_width=400,
                image_height=400,
                detector_fingerprint=self.detector_fingerprint,
            )

    class _StubOcr:
        ocr_fingerprint = "stub-ocr"
        calls = 0

        def recognize_page(self, _img, regions, *, page_hash, **_kw) -> PageOcrResult:
            self.calls += 1
            if page_hash.startswith("blank-page"):
                return PageOcrResult(
                    page_hash=page_hash, ocr_fingerprint=self.ocr_fingerprint,
                    detected_language="en",
                )
            return PageOcrResult(
                page_hash=page_hash,
                ocr_fingerprint=self.ocr_fingerprint,
                detected_language="en",
                regions=(
                    RegionOcrResult(
                        region_id="r1",
                        raw_text="FIRST",
                        detected_language="en",
                        status="ok",
                    ),
                ),
                raw_segments=(
                    OcrSegment(text="FIRST", bbox=BoundingBox(75, 90, 60, 20)),
                    OcrSegment(text="I GOT ONE!", bbox=BoundingBox(245, 90, 80, 26)),
                ),
            )

    class _StubTextTranslator:
        calls = 0

        def translate_regions(self, items, _ctx, page_hash, **_kw) -> PageTranslationResult:
            self.calls += 1
            return PageTranslationResult(
                page_hash=page_hash,
                boxes=tuple(
                    TranslatedBox(id=it.box_id, box_type=it.box_type, src=it.src, vi=f"VI:{it.src}")
                    for it in items
                ),
                model_used="stub-gemini",
                backend="ocr_gemini_api",
            )

    class _StubAnnotator:
        def annotate_to_file(self, _image, _boxes, _hash):
            path = tmp_path / "som.png"
            path.write_bytes(b"som")
            return str(path)

    class _StubAgy:
        def translate_page(self, _path, boxes, _ctx, page_hash, **_kw):
            return PageTranslationResult(
                page_hash=page_hash,
                boxes=tuple(TranslatedBox(box.id, box.box_type, "original", "translated")
                            for box in boxes),
            )

    class _StubRenderer:
        def render_page(self, orig, _boxes, _tr, _mask=None) -> bytes:
            return orig

    from nelmantrans.infrastructure.storage.sqlite_repositories import SqliteMangaRepository

    repo = SqliteMangaRepository(tmp_path / "rescue.db")
    backend = "agy_cli"
    detector = _StubDetector()
    ocr = _StubOcr()
    translator = _StubTextTranslator()
    renderer = _StubRenderer()
    kwargs = dict(
        detector=detector,
        som_annotator=_StubAnnotator(),
        translator=_StubAgy(),
        renderer=renderer,
        translation_cache=repo,  # type: ignore[arg-type]
        glossary_repo=repo,  # type: ignore[arg-type]
        detection_cache=repo,
        ocr_cache=repo,
        ocr_port=ocr,
        text_translator=translator,
        backend_provider=lambda: backend,
        bubble_detector=LocalBubbleDetector(),
    )

    uc = TranslatePageUseCase(**kwargs)
    batch = TranslateBatchUseCase(**kwargs)
    page = PageInput(
        series_id="s1",
        series_title="Test",
        chapter_id="c1",
        chapter_label="Ch.1",
        page_index=0,
        image_bytes=img_bytes,
        source_language="en",
        reading_direction="rtl",
    )
    agy = uc.execute(page)
    assert len(agy.detection.boxes) == ctd_count
    backend = "ocr_gemini_api"
    art = uc.execute(page)
    assert len(art.detection.boxes) == 2
    assert len(art.translation.boxes) == 2
    srcs = {b.src for b in art.translation.boxes}
    assert srcs == {"FIRST", "I GOT ONE!"}
    for direction in ("rtl", "ltr"):
        retry_page = replace(page, reading_direction=direction)
        for force in (True, False):
            retry = uc.execute(retry_page, force_retranslate=force)
            assert [box.src for box in retry.translation.boxes] == [
                "FIRST" if box.bbox.x < 200 else "I GOT ONE!" for box in retry.detection.boxes
            ]
            assert len(retry.detection.boxes) == 2
    assert ocr.calls == 1
    backend = "agy_cli"
    assert uc.execute(page).detection == agy.detection
    assert uc.execute(page, force_retranslate=True).detection == agy.detection

    backend = "ocr_gemini_api"
    page = replace(page, reading_direction="ltr")
    fresh = uc.execute(page)
    original_lookup = repo.get_detection

    def lookup_without_geometry(key, **kwargs):
        if key == _geometry_key(fresh.translation):
            return None
        return original_lookup(key, **kwargs)

    repo.get_detection = lookup_without_geometry
    edit = EditBoxTranslationUseCase(
        detector=detector, renderer=renderer, translation_cache=repo,
        detection_cache=repo, backend_provider=lambda: backend, translate_use_case=uc,
    )
    edited = edit.execute(
        page_hash=page.resolved_hash(), original_image_bytes=img_bytes, box_id=1,
        new_vi_text="manual translation",
    )
    assert edited.translation.boxes[0].vi == "manual translation"
    assert uc.execute(page).translation == edited.translation
    assert batch.execute((page,))[0].translation == edited.translation

    swapped_sources = tuple(
        replace(box, src=source)
        for box, source in zip(edited.translation.boxes, ("I GOT ONE!", "FIRST"), strict=True)
    )
    stale = replace(edited.translation, boxes=swapped_sources)
    repo.save_translation(stale)
    with pytest.raises(ValueError, match="geometry is unavailable"):
        edit.execute(
            page_hash=page.resolved_hash(), original_image_bytes=img_bytes, box_id=1,
            new_vi_text="wrong bubble",
        )
    assert repo.get_translation(page.resolved_hash(), backend=backend) == stale
    assert not batch.execute((page,))[0].from_cache

    repo.get_detection = original_lookup
    blank = replace(fresh.translation.boxes[0], vi=" ")
    repo.save_translation(replace(fresh.translation, boxes=(blank, fresh.translation.boxes[1])))
    assert not uc.execute(page).from_cache
    assert ocr.calls == 1

    if ctd_count == 0:
        blank_single = replace(page, page_hash="blank-page-single")
        blank_batch = replace(page, page_hash="blank-page-batch")
        translator_calls = translator.calls
        assert uc.execute(blank_single).translation.model_used == "none"
        assert batch.execute((blank_batch,))[0].translation.model_used == "none"
        assert batch.execute((blank_single,))[0].from_cache
        assert uc.execute(blank_batch).from_cache
        assert translator.calls == translator_calls
        assert ocr.calls == 3
    repo.close()
