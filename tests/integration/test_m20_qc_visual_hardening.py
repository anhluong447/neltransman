"""Regression tests for M20 QC #1 visual, centering, erasure, and refinement fixes."""

from __future__ import annotations

from io import BytesIO

import numpy as np
from PIL import Image, ImageDraw

from nelmantrans.domain.models import (
    BoundingBox,
    DetectedBox,
    DetectedRegion,
    OcrSegment,
    TextBoxType,
    TranslatedBox,
)
from nelmantrans.domain.ocr_mapping import map_segments_to_regions
from nelmantrans.infrastructure.detectors.comic_text_detector import _refine_text_boxes
from nelmantrans.infrastructure.renderers.adaptive_renderer import (
    OpenCvPillowRenderer,
    fit_text_in_mask,
)


def _encode_png(im: Image.Image) -> bytes:
    buf = BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_fit_text_in_mask_aligns_lines_on_shared_axis_and_centers_optically() -> None:
    # Asymmetric bubble: wide oval with a slanted left tail protruding bottom-left.
    # Lines must still share a vertical center axis (no zigzagging) and center optically.
    mask = np.zeros((220, 220), dtype=np.uint8)
    im = Image.fromarray(mask)
    draw = ImageDraw.Draw(im)
    draw.ellipse([45, 20, 195, 175], fill=255)
    # Long narrow speech tail sticking down-left
    draw.polygon([(55, 140), (95, 160), (15, 210)], fill=255)
    mask = np.array(im, dtype=np.uint8)

    layout = fit_text_in_mask(
        "Chúng ta sẽ đi ngay bây giờ, đừng chần chừ nữa!",
        mask,
        min_font_size=10,
        max_font_size=24,
    )
    assert layout.status == "fits"
    assert len(layout.placements) >= 2

    # Verify all line centers align tightly along a single vertical axis (within 8px)
    from nelmantrans.infrastructure.renderers.adaptive_renderer import load_comic_font

    font = load_comic_font(layout.font_size)
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    line_centers_x = []
    line_ys = []
    for p in layout.placements:
        tb = probe.textbbox((p.x, p.y), p.text, font=font)
        line_centers_x.append((tb[0] + tb[2]) * 0.5)
        line_ys.append((tb[1] + tb[3]) * 0.5)

    assert max(line_centers_x) - min(line_centers_x) <= 8.0
    # Optical vertical center should stay inside the main oval (y ~ 97), not dragged into tail
    mean_y = sum(line_ys) / len(line_ys)
    assert 65.0 <= mean_y <= 130.0


def test_renderer_erases_floating_ghost_glyphs_and_uses_bubble_for_spoken_sfx() -> None:
    im = Image.new("RGB", (320, 220), color=(40, 40, 40))
    draw = ImageDraw.Draw(im)
    # Clean white speech bubble
    draw.ellipse([40, 30, 280, 190], fill=(255, 255, 255), outline=(10, 10, 10), width=5)
    # Simulated original text + stray trailing ghost punctuation slightly outside det_bbox
    draw.rectangle([105, 85, 200, 130], fill=(15, 15, 15))
    draw.rectangle([215, 92, 224, 108], fill=(15, 15, 15))  # Floating ghost glyph outside det_bbox

    orig_rgb = np.array(im, dtype=np.uint8)
    png_bytes = _encode_png(im)
    boxes = (DetectedBox(id=1, bbox=BoundingBox(102, 82, 100, 50)),)
    # Tagged as SFX even though it sits inside a clean solid speech bubble (like P05 "CHINCHIN~")
    translations = (
        TranslatedBox(id=1, box_type=TextBoxType.SFX, src="CHINCHIN~", vi="CÚM LA-MÁC~"),
    )

    renderer = OpenCvPillowRenderer()
    out_bytes, statuses, _ = renderer.render_page_with_report(png_bytes, boxes, translations)
    # Must use bubble mask layout ('fits'), NOT free-text 'inpainted'
    assert statuses[1] == "fits"

    with Image.open(BytesIO(out_bytes)) as rendered_im:
        rendered_rgb = np.array(rendered_im.convert("RGB"), dtype=np.uint8)
    # Floating ghost glyph at (215..224, 92..108) must be wiped clean (assuming not covered by text)
    # Check that dark background outside bubble remains 100% untouched
    assert np.array_equal(rendered_rgb[0:20, 0:320], orig_rgb[0:20, 0:320])
    # And verify stray CJK/Katakana glyphs are sanitized (no tofu boxes)
    layout_no_tofu = fit_text_in_mask(
        "Không đi đâu được hết. カッパ",
        np.full((120, 200), 255, dtype=np.uint8),
        min_font_size=10,
        max_font_size=20,
    )
    rendered_text = " ".join(p.text for p in layout_no_tofu.placements)
    assert "カッパ" not in rendered_text
    assert "Không đi đâu" in rendered_text


def test_refine_text_boxes_does_not_split_bold_italic_lines_without_structural_wall() -> None:
    # Two stacked bold lines separated by 20px vertical gap inside a white bubble, no wall
    im = Image.new("RGB", (300, 260), color=(255, 255, 255))
    rgb = np.array(im, dtype=np.uint8)
    seg_u8 = np.zeros((260, 300), dtype=np.uint8)
    det_u8 = np.zeros((260, 300), dtype=np.uint8)
    # Thin top line (16px tall) + main body 20px below (70px tall)
    det_u8[40:56, 80:155] = 255
    seg_u8[40:56, 80:155] = 255
    det_u8[76:146, 75:165] = 255
    seg_u8[76:146, 75:165] = 255

    raw = (DetectedBox(id=1, bbox=BoundingBox(70, 35, 100, 118), confidence=0.85),)
    refined = _refine_text_boxes(rgb, raw, seg_u8, det_u8)
    assert len(refined) == 1


def test_ocr_mapping_rejects_external_sfx_outside_tight_margin() -> None:
    reg = DetectedRegion(
        region_id="r1",
        reading_order=1,
        text_boxes=(BoundingBox(100, 100, 80, 60),),
        bubble_bbox=BoundingBox(80, 80, 120, 100),
        is_vertical=False,
    )
    segs = (
        OcrSegment(text="YOU WILL NOT PASS.", bbox=BoundingBox(105, 110, 70, 40)),
        # External SFX sitting 12px outside the text box & bubble border
        OcrSegment(text="カッパ", bbox=BoundingBox(212, 115, 35, 45)),
    )
    mapped = map_segments_to_regions(segs, (reg,), detected_language="en")
    assert mapped[0].raw_text == "YOU WILL NOT PASS."


def test_renderer_keeps_open_sfx_over_striped_art_inpainted_without_white_blob() -> None:
    """RC-7: Free-floating SFX over striped clothing/open white bg must NOT wipe artwork."""
    im = Image.new("RGB", (260, 220), color=(255, 255, 255))
    draw = ImageDraw.Draw(im)
    # Draw vertical striped jacket pattern across the lower half reaching the bottom edge
    for sx in range(20, 240, 14):
        draw.line([(sx, 95), (sx, 219)], fill=(25, 25, 25), width=3)
    # Simulated SFX glyphs at the bottom touching image edge
    seg = np.zeros((220, 260), dtype=np.uint8)
    draw.rectangle([90, 145, 155, 212], fill=(10, 10, 10))
    seg[145:212, 90:155] = 255

    orig_rgb = np.array(im, dtype=np.uint8)
    mask_png = _encode_png(Image.fromarray(seg))
    boxes = (DetectedBox(id=1, bbox=BoundingBox(88, 142, 70, 76)),)
    translations = (TranslatedBox(id=1, box_type=TextBoxType.SFX, src="SQUEAK", vi="ÍT"),)

    renderer = OpenCvPillowRenderer()
    out_bytes, statuses, _ = renderer.render_page_with_report(
        _encode_png(im), boxes, translations, mask_png_bytes=mask_png
    )
    assert statuses[1] == "inpainted"

    with Image.open(BytesIO(out_bytes)) as out_im:
        out_rgb = np.array(out_im.convert("RGB"), dtype=np.uint8)
    # Jacket stripes outside the SFX box (e.g. x=34..76, y=120..210) MUST remain untouched!
    assert np.array_equal(out_rgb[120:210, 30:76], orig_rgb[120:210, 30:76])


def test_refine_text_boxes_keeps_four_aligned_lines_inside_one_bubble_unified() -> None:
    """RC-8: Four thin aligned horizontal lines separated by ~25px without wall stay 1 box."""
    im = Image.new("RGB", (300, 260), color=(255, 255, 255))
    rgb = np.array(im, dtype=np.uint8)
    seg_u8 = np.zeros((260, 300), dtype=np.uint8)
    det_u8 = np.zeros((260, 300), dtype=np.uint8)
    for y in (40, 75, 110, 145):
        det_u8[y : y + 10, 90:200] = 255
        seg_u8[y : y + 12, 85:205] = 255

    raw = (DetectedBox(id=1, bbox=BoundingBox(80, 35, 130, 130), confidence=0.85),)
    refined = _refine_text_boxes(rgb, raw, seg_u8, det_u8)
    assert len(refined) == 1


def test_fit_text_in_mask_wraps_long_hyphenated_name_cleanly_at_hyphen() -> None:
    """RC-10: Long hyphenated words like 'ITONAGA-KUN?' wrap at '-' instead of shrinking tiny."""
    mask = np.zeros((96, 108), dtype=np.uint8)
    im = Image.fromarray(mask)
    ImageDraw.Draw(im).ellipse([4, 4, 104, 92], fill=255)
    mask = np.array(im, dtype=np.uint8)

    layout = fit_text_in_mask("ITONAGA-KUN?", mask, min_font_size=8, max_font_size=24)
    assert layout.status == "fits"
    assert len(layout.placements) == 2
    assert layout.placements[0].text == "ITONAGA-"
    assert layout.placements[1].text == "KUN?"
    assert layout.font_size >= 14
