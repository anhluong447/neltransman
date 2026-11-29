"""Integration & UI tests for M23 bundled SIL OFL Vietnamese manga fonts & live selector."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

from nelmantrans.domain.models import BoundingBox, DetectedBox, TextBoxType, TranslatedBox
from nelmantrans.infrastructure.renderers.adaptive_renderer import (
    OpenCvPillowRenderer,
    load_comic_font,
)
from nelmantrans.infrastructure.renderers.font_registry import (
    DEFAULT_FONT_ID,
    bundled_fonts_dir,
    get_font_options,
    list_font_presets,
    resolve_font_spec,
)


def _sample_bubble_png() -> bytes:
    im = Image.new("RGB", (300, 220), color=(35, 35, 35))
    draw = ImageDraw.Draw(im)
    draw.ellipse([30, 25, 270, 195], fill=(255, 255, 255), outline=(10, 10, 10), width=4)
    buf = BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_all_10_bundled_ofl_fonts_load_vietnamese_and_default_is_patrick_hand() -> None:
    assert DEFAULT_FONT_ID == "patrick_hand"
    presets = list_font_presets()
    bundled_ids = [p.font_id for p in presets if p.file_name is not None]
    assert len(bundled_ids) == 10
    assert bundled_ids[0] == "patrick_hand"

    for preset in presets:
        resolved_id, candidates, variation = resolve_font_spec(preset.font_id)
        assert resolved_id == preset.font_id
        font = load_comic_font(20, candidates, variation)
        assert font is not None
        if preset.file_name is not None:
            assert (bundled_fonts_dir() / preset.file_name).is_file()


def test_renderer_set_font_changes_rendered_typography_and_discovers_custom_fonts(
    tmp_path: Path,
) -> None:
    # Copy PatrickHand into a fake user custom_fonts_dir to verify custom font discovery
    custom_dir = tmp_path / "fonts"
    custom_dir.mkdir()
    src_ttf = bundled_fonts_dir() / "PatrickHand-Regular.ttf"
    (custom_dir / "MyMangaCustom.ttf").write_bytes(src_ttf.read_bytes())

    opts = dict(get_font_options(custom_dir))
    assert "custom:MyMangaCustom.ttf" in opts
    assert "MyMangaCustom" in opts["custom:MyMangaCustom.ttf"]

    png = _sample_bubble_png()
    boxes = (DetectedBox(id=1, bbox=BoundingBox(80, 75, 140, 70)),)
    tr = (
        TranslatedBox(
            id=1,
            box_type=TextBoxType.DIALOGUE,
            src="HELLO!",
            vi="Xin chào, cậu ổn chứ?",
        ),
    )

    renderer = OpenCvPillowRenderer(custom_fonts_dir=custom_dir)
    assert renderer.active_font_id == "patrick_hand"
    out_patrick, st1, _ = renderer.render_page_with_report(png, boxes, tr)
    assert st1[1] == "fits"

    renderer.set_font("mali_bold")
    assert renderer.active_font_id == "mali_bold"
    out_mali, st2, _ = renderer.render_page_with_report(png, boxes, tr)
    assert st2[1] == "fits"
    assert out_patrick != out_mali

    renderer.set_font("playpen_bold")
    assert renderer.active_font_id == "playpen_bold"
    out_playpen, st3, _ = renderer.render_page_with_report(png, boxes, tr)
    assert st3[1] == "fits"
    assert out_playpen != out_mali
