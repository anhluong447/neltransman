"""Integration tests for M16 bubble ownership, safe renderer, box refinement, and v4 cache."""

from __future__ import annotations

import sqlite3
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from nelmantrans.application.dtos import PageInput
from nelmantrans.application.use_cases import TranslatePageUseCase
from nelmantrans.domain.models import (
    BoundingBox,
    DetectedBox,
    PageTranslationResult,
    TextBoxType,
    TranslatedBox,
)
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.infrastructure.detectors.bubble_detector import compute_disjoint_bubble_ownership
from nelmantrans.infrastructure.detectors.comic_text_detector import (
    ComicTextDetectorConfig,
    ComicTextDetectorOnnx,
    _refine_text_boxes,
)
from nelmantrans.infrastructure.renderers.adaptive_renderer import (
    AdaptiveRendererConfig,
    OpenCvPillowRenderer,
    fit_text_in_mask,
)
from nelmantrans.infrastructure.storage.sqlite_repositories import (
    CURRENT_SCHEMA_VERSION,
    SqliteMangaRepository,
)


def _encode_png(im: Image.Image) -> bytes:
    buf = BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_connected_double_bubble() -> tuple[bytes, np.ndarray, tuple[DetectedBox, ...]]:
    """Create two speech bubbles joined by an open white neck (classic double bubble)."""
    im = Image.new("RGB", (420, 260), color=(90, 90, 90))
    draw = ImageDraw.Draw(im)
    # Draw dark outlines first, then fill white interior with an open connecting bridge
    draw.ellipse([20, 30, 200, 220], fill=(255, 255, 255), outline=(10, 10, 10), width=5)
    draw.ellipse([190, 40, 390, 230], fill=(255, 255, 255), outline=(10, 10, 10), width=5)
    # Open white neck connecting both interiors
    draw.rectangle([175, 105, 220, 160], fill=(255, 255, 255))
    # Draw simulated dark source glyphs inside each bubble
    draw.rectangle([80, 95, 140, 160], fill=(15, 15, 15))
    draw.rectangle([265, 105, 325, 165], fill=(15, 15, 15))

    rgb = np.array(im, dtype=np.uint8)
    boxes = (
        DetectedBox(id=1, bbox=BoundingBox(78, 93, 64, 69)),
        DetectedBox(id=2, bbox=BoundingBox(263, 103, 64, 64)),
    )
    return _encode_png(im), rgb, boxes


def test_disjoint_bubble_ownership_splits_connected_neck_with_zero_overlap() -> None:
    png_bytes, rgb, boxes = _make_connected_double_bubble()

    ownerships = compute_disjoint_bubble_ownership(rgb, boxes, mask_arr=None)
    assert set(ownerships.keys()) == {1, 2}

    h, w = rgb.shape[:2]
    coverage = np.zeros((h, w), dtype=np.int32)
    for own in ownerships.values():
        coverage[own.bbox.y : own.bbox.y2, own.bbox.x : own.bbox.x2] += (own.mask > 0).astype(
            np.int32
        )

    # Hard invariant: strictly 0 overlapping ownership pixels between adjacent bubbles
    assert int((coverage > 1).sum()) == 0
    # Neither ownership mask may leak into the dark background outside the bubbles
    outside_gray = (rgb[:, :, 0] < 120) & (rgb[:, :, 1] < 120) & (rgb[:, :, 2] < 120)
    # Exclude the two dark glyph rectangles inside the bubbles
    in_glyphs = np.zeros((h, w), dtype=bool)
    in_glyphs[90:165, 75:145] = True
    in_glyphs[100:170, 260:330] = True
    assert int(((coverage > 0) & outside_gray & (~in_glyphs)).sum()) == 0

    # Render both bubbles and verify neither border nor neighbor territory is corrupted
    renderer = OpenCvPillowRenderer()
    translations = (
        TranslatedBox(id=1, box_type=TextBoxType.DIALOGUE, src="a", vi="Cậu không sao chứ?"),
        TranslatedBox(id=2, box_type=TextBoxType.DIALOGUE, src="b", vi="Tớ ổn mà, đừng lo!"),
    )
    out_bytes, statuses, _ = renderer.render_page_with_report(png_bytes, boxes, translations)
    assert statuses == {1: "fits", 2: "fits"}

    with Image.open(BytesIO(out_bytes)) as rendered_im:
        rendered_rgb = np.array(rendered_im.convert("RGB"), dtype=np.uint8)
    # Dark gray canvas outside both bubbles must remain 100% untouched
    unowned = coverage == 0
    assert np.array_equal(rendered_rgb[unowned], rgb[unowned])


def test_transactional_renderer_preserves_original_pixels_on_overflow_or_missing() -> None:
    # Build a tiny speech bubble that cannot fit a huge paragraph even at min font size
    im = Image.new("RGB", (260, 200), color=(245, 245, 245))
    draw = ImageDraw.Draw(im)
    draw.ellipse([20, 40, 82, 86], fill=(255, 255, 255), outline=(0, 0, 0), width=3)
    draw.rectangle([38, 55, 64, 70], fill=(20, 20, 20))  # Original glyphs in tiny bubble
    draw.ellipse([130, 40, 235, 155], fill=(255, 255, 255), outline=(0, 0, 0), width=3)
    draw.rectangle([165, 75, 200, 120], fill=(20, 20, 20))  # Original glyphs in second bubble

    orig_rgb = np.array(im, dtype=np.uint8)
    png_bytes = _encode_png(im)
    boxes = (
        DetectedBox(id=1, bbox=BoundingBox(36, 53, 30, 19)),
        DetectedBox(id=2, bbox=BoundingBox(163, 73, 39, 49)),
    )
    # Box 1 gets an absurdly long string that must overflow; Box 2 is missing translation
    translations = (
        TranslatedBox(
            id=1,
            box_type=TextBoxType.DIALOGUE,
            src="x",
            vi="Đây là một đoạn thoại cực kỳ dài không thể nào nhét vừa cái bong bóng tí xíu này!",
        ),
    )

    renderer = OpenCvPillowRenderer(AdaptiveRendererConfig(min_font_size=12))
    out_bytes, statuses, _ = renderer.render_page_with_report(png_bytes, boxes, translations)
    assert statuses[1] in {"overflow", "unsafe_geometry"}
    assert statuses[2] == "skipped"

    with Image.open(BytesIO(out_bytes)) as rendered_im:
        rendered_rgb = np.array(rendered_im.convert("RGB"), dtype=np.uint8)

    # Transactional safety: neither box was erased, so original glyphs remain 100% intact
    assert np.array_equal(rendered_rgb[53:72, 36:66], orig_rgb[53:72, 36:66])
    assert np.array_equal(rendered_rgb[73:122, 163:202], orig_rgb[73:122, 163:202])


def test_fit_text_in_mask_respects_circular_mask_without_overflow() -> None:
    mask = np.zeros((120, 120), dtype=np.uint8)
    yy, xx = np.ogrid[:120, :120]
    mask[((xx - 60) ** 2 + (yy - 60) ** 2) <= 48**2] = 255

    layout = fit_text_in_mask("Xin chào cậu nhé!", mask, min_font_size=8, max_font_size=24)
    assert layout.status == "fits"
    assert len(layout.placements) >= 1


def test_refine_text_boxes_splits_dark_wall_and_shrinks_nested_wrapper() -> None:
    # Synthetic scene with:
    # (A) Two distinct bubbles separated by a dark vertical wall at x=160, merged into 1 raw box
    # (B) One outer wrapper box containing an already-detected smaller nested box
    im = Image.new("RGB", (400, 300), color=(255, 255, 255))
    draw = ImageDraw.Draw(im)
    # Dark structural wall between left bubble (x=30..150) and right bubble (x=170..290)
    draw.rectangle([156, 20, 164, 150], fill=(10, 10, 10))
    rgb = np.array(im, dtype=np.uint8)

    seg_u8 = np.zeros((300, 400), dtype=np.uint8)
    det_u8 = np.zeros((300, 400), dtype=np.uint8)
    # Left text cluster
    det_u8[55:80, 50:130] = 255
    seg_u8[55:80, 50:130] = 255
    # Right text cluster
    det_u8[65:95, 185:265] = 255
    seg_u8[65:95, 185:265] = 255
    # Nested pair in bottom region: small box at y=185..205, main text at y=225..265
    det_u8[185:205, 60:115] = 255
    seg_u8[185:205, 60:115] = 255
    det_u8[225:265, 55:175] = 255
    seg_u8[225:265, 55:175] = 255

    raw_boxes = (
        DetectedBox(id=1, bbox=BoundingBox(45, 50, 225, 50), confidence=0.9),
        DetectedBox(id=2, bbox=BoundingBox(58, 183, 60, 25), confidence=0.88),
        DetectedBox(id=3, bbox=BoundingBox(50, 180, 130, 90), confidence=0.85),
    )

    refined = _refine_text_boxes(rgb, raw_boxes, seg_u8, det_u8)
    # Raw box 1 must split across the dark wall into 2 boxes; raw box 3 must shrink off box 2
    assert len(refined) == 4
    top_boxes = sorted((b for b in refined if b.bbox.y < 140), key=lambda b: b.bbox.x)
    assert len(top_boxes) == 2
    assert top_boxes[0].bbox.x2 < 160
    assert top_boxes[1].bbox.x > 160

    bottom_boxes = sorted((b for b in refined if b.bbox.y >= 160), key=lambda b: b.bbox.y)
    assert len(bottom_boxes) == 2
    # Nested small box and shrunk lower box should no longer overlap vertically
    assert bottom_boxes[0].bbox.y2 <= bottom_boxes[1].bbox.y + 5


def test_detector_fingerprint_is_deterministic_and_config_sensitive(tmp_path: Path) -> None:
    model_file = tmp_path / "fake_ctd.onnx"
    model_file.write_bytes(b"fake-onnx-model-v1")

    d1 = ComicTextDetectorOnnx(ComicTextDetectorConfig(model_path=model_file))
    d2 = ComicTextDetectorOnnx(ComicTextDetectorConfig(model_path=model_file))
    d3 = ComicTextDetectorOnnx(
        ComicTextDetectorConfig(model_path=model_file, det_line_thresh=0.50)
    )
    assert d1.detector_fingerprint == d2.detector_fingerprint
    assert len(d1.detector_fingerprint) == 16
    assert d1.detector_fingerprint != d3.detector_fingerprint


def test_sqlite_v3_to_v4_migration_fingerprint_isolation_and_use_case(tmp_path: Path) -> None:
    db_path = tmp_path / "v3_upgrade.db"
    with sqlite3.connect(db_path) as raw:
        raw.executescript(
            """
            PRAGMA user_version = 3;
            CREATE TABLE page_detections (
                page_hash TEXT PRIMARY KEY,
                boxes_json TEXT NOT NULL,
                mask_png_bytes BLOB,
                image_width INTEGER NOT NULL,
                image_height INTEGER NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO page_detections VALUES (
                'hash_legacy',
                '[{"id":1,"x":10,"y":20,"width":30,"height":40,"type":"dialogue","is_vertical":true,"confidence":0.9}]',
                X'89504E47',
                500,
                700,
                1000.0
            );
            CREATE TABLE reading_progress (
                series_id TEXT PRIMARY KEY,
                series_title TEXT NOT NULL,
                chapter_id TEXT NOT NULL,
                chapter_label TEXT NOT NULL,
                page_index INTEGER NOT NULL,
                total_pages INTEGER NOT NULL,
                cover_url TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO reading_progress VALUES (
                's1', 'Manga Test', 'c1', 'Ch 1', 4, 20, '', CURRENT_TIMESTAMP
            );
            """
        )

    with SqliteMangaRepository(db_path) as repo:
        user_ver = repo._conn.execute("PRAGMA user_version").fetchone()[0]
        assert user_ver == CURRENT_SCHEMA_VERSION

        # Legacy detection row is preserved under detector_fingerprint=''
        legacy = repo.get_detection("hash_legacy")
        assert legacy is not None
        assert len(legacy.boxes) == 1
        assert legacy.detector_fingerprint == ""

        # Reading progress preserved intact
        prog = repo.get_reading_progress("s1")
        assert prog is not None and prog.page_index == 4

        # New fingerprint coexists on the same page_hash without colliding with legacy row
        det_v4 = DetectionOutput(
            boxes=(
                DetectedBox(id=1, bbox=BoundingBox(1, 2, 10, 20)),
                DetectedBox(id=2, bbox=BoundingBox(50, 60, 15, 25)),
            ),
            mask_png_bytes=b"mask_v4",
            image_width=500,
            image_height=700,
            detector_fingerprint="fp_new_m16",
        )
        repo.save_detection("hash_legacy", det_v4)

        assert repo.get_detection("hash_legacy", detector_fingerprint="fp_new_m16") == det_v4
        assert len(repo.get_detection("hash_legacy", detector_fingerprint="").boxes) == 1
        assert repo.get_detection("hash_legacy", detector_fingerprint="fp_other") is None

        # Prune works cleanly on composite PK table
        deleted = repo.prune_detections(max_rows=1)
        assert deleted == 1
        assert repo.get_detection("hash_legacy", detector_fingerprint="fp_new_m16") is not None

        # Verify TranslatePageUseCase bypasses mismatched fingerprint cache
        detect_calls = 0

        class _FakeDetector:
            detector_fingerprint = "fp_fresh_2026"

            def detect(self, image_bytes: bytes) -> DetectionOutput:
                nonlocal detect_calls
                detect_calls += 1
                return DetectionOutput(
                    boxes=(DetectedBox(id=1, bbox=BoundingBox(10, 10, 50, 50)),),
                    mask_png_bytes=None,
                    image_width=100,
                    image_height=100,
                    detector_fingerprint=self.detector_fingerprint,
                )

        class _FakeSom:
            def annotate_to_file(self, image_bytes, boxes, page_hash):
                p = tmp_path / f"som_{page_hash[:8]}.png"
                p.write_bytes(image_bytes)
                return str(p)

        class _FakeTranslator:
            def translate_page(
                self, som_path, boxes, context, page_hash, *, high_quality=False
            ):
                return PageTranslationResult(
                    page_hash=page_hash,
                    boxes=(
                        TranslatedBox(id=1, box_type=TextBoxType.DIALOGUE, src="hi", vi="chào"),
                    ),
                    summary="",
                    model_used="fake",
                )

        class _FakeRenderer:
            def render_page(
                self, original_image_bytes, detected_boxes, translated_boxes, mask=None
            ):
                return original_image_bytes

        sample_img = _encode_png(Image.new("RGB", (100, 100), color=(255, 255, 255)))
        uc = TranslatePageUseCase(
            detector=_FakeDetector(),
            som_annotator=_FakeSom(),
            translator=_FakeTranslator(),
            renderer=_FakeRenderer(),
            translation_cache=repo,
            glossary_repo=repo,
            detection_cache=repo,
        )
        page_in = PageInput(
            image_bytes=sample_img,
            series_id="s1",
            series_title="Test",
            chapter_id="c1",
            chapter_label="Ch 1",
            page_index=0,
        )
        # First call misses cache and stores under fp_fresh_2026
        uc.execute(page_in)
        assert detect_calls == 1
        # Second call with same fingerprint hits detection cache (force_retranslate bypasses tr)
        uc.execute(page_in, force_retranslate=True)
        assert detect_calls == 1
        # Switching detector fingerprint misses cache and re-runs detection
        uc._detector.detector_fingerprint = "fp_changed_v5"
        uc.execute(page_in, force_retranslate=True)
        assert detect_calls == 2

def test_free_text_overflow_keeps_original_pixels(monkeypatch) -> None:
    from nelmantrans.infrastructure.renderers import adaptive_renderer

    monkeypatch.setattr(adaptive_renderer, "compute_disjoint_bubble_ownership", lambda *a, **k: {})
    im = Image.new("RGB", (100, 100), "gray")
    ImageDraw.Draw(im).rectangle((30, 30, 40, 40), fill="black")
    box = DetectedBox(1, BoundingBox(30, 30, 15, 15))
    translation = TranslatedBox(1, TextBoxType.NARRATION, "a", "overflow " * 12)
    rendered, statuses, _ = OpenCvPillowRenderer().render_page_with_report(
        _encode_png(im), (box,), (translation,),
    )
    assert statuses[1] == "overflow"
    assert np.array_equal(np.array(Image.open(BytesIO(rendered)).convert("RGB")), np.array(im))
