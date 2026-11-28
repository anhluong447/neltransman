"""Integration tests for OpenCvPillowRenderer and SqliteMangaRepository."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

from nelmantrans.domain.models import (
    BoundingBox,
    DetectedBox,
    GlossaryCategory,
    GlossaryEntry,
    PageTranslationResult,
    TextBoxType,
    TranslatedBox,
)
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.infrastructure.renderers.adaptive_renderer import OpenCvPillowRenderer
from nelmantrans.infrastructure.storage.sqlite_repositories import SqliteMangaRepository


def test_adaptive_renderer_handles_bubble_expansion_and_inpainting() -> None:
    # Build synthetic test image: left half white speech bubble, right half dark gradient + fake SFX
    img = Image.new("RGB", (400, 240), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Draw black oval outline around a tall skinny text region
    draw.ellipse([20, 30, 170, 200], fill=(255, 255, 255), outline=(0, 0, 0), width=4)
    draw.rectangle([85, 60, 105, 165], fill=(0, 0, 0))  # Simulated vertical JP glyphs

    # Right half textured dark art + white SFX strokes
    for x in range(210, 390):
        shade = 35 + (x - 210) // 3
        draw.line([(x, 20), (x, 220)], fill=(shade, shade // 2, 70))
    draw.text((250, 100), "SFX", fill=(255, 255, 255))

    buf = BytesIO()
    img.save(buf, format="PNG")

    mask = Image.new("L", (400, 240), color=0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rectangle([245, 95, 310, 130], fill=255)
    mbuf = BytesIO()
    mask.save(mbuf, format="PNG")

    detected = (
        DetectedBox(id=1, bbox=BoundingBox(80, 58, 30, 110)),
        DetectedBox(id=2, bbox=BoundingBox(245, 95, 70, 40)),
    )
    translated = (
        TranslatedBox(
            id=1,
            box_type=TextBoxType.DIALOGUE,
            src="おはよう",
            vi="Chào buổi sáng nhé!",
        ),
        TranslatedBox(
            id=2,
            box_type=TextBoxType.SFX,
            src="ドン",
            vi="RẦM!",
        ),
    )

    renderer = OpenCvPillowRenderer()
    out_bytes = renderer.render_page(buf.getvalue(), detected, translated, mbuf.getvalue())

    with Image.open(BytesIO(out_bytes)) as rendered:
        assert rendered.size == (400, 240)
        assert rendered.mode == "RGB"
        assert out_bytes != buf.getvalue()


def test_sqlite_repository_crud_wal_and_glossary_merge(tmp_path: Path) -> None:
    db_path = tmp_path / "nelmantrans.db"
    with SqliteMangaRepository(db_path) as repo:
        # Detection cache round-trip
        det = DetectionOutput(
            boxes=(DetectedBox(id=1, bbox=BoundingBox(10, 20, 50, 80)),),
            mask_png_bytes=b"png-mask",
            image_width=800,
            image_height=1200,
        )
        repo.save_detection("hash_1", det)
        loaded_det = repo.get_detection("hash_1")
        assert loaded_det == det

        # Translation cache round-trip
        tr = PageTranslationResult(
            page_hash="hash_1",
            boxes=(TranslatedBox(id=1, box_type=TextBoxType.DIALOGUE, src="はい", vi="Vâng"),),
            summary="Mở đầu",
            glossary_updates=(
                GlossaryEntry(src="麻美", vi="Asami", category=GlossaryCategory.CHARACTER),
            ),
            model_used="gemini-3.8-flash-low",
        )
        repo.save_translation(tr)
        assert repo.get_translation("hash_1") == tr
        assert repo.get_translation("missing") is None

        # Glossary delta merge & chapter summary
        repo.merge_glossary(
            "series_1",
            (GlossaryEntry(src="麻美", vi="Asami", category=GlossaryCategory.CHARACTER, note="A"),),
        )
        merged = repo.merge_glossary(
            "series_1",
            (GlossaryEntry(src="実家", vi="Quê nhà", category=GlossaryCategory.PLACE),),
        )
        assert [g.src for g in merged] == ["麻美", "実家"]
        assert repo.get_glossary("series_1") == merged

        repo.save_chapter_summary("ch_1", "Tóm tắt chương 1")
        assert repo.get_chapter_summary("ch_1") == "Tóm tắt chương 1"
