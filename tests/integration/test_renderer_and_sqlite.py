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


def test_sqlite_transaction_rollback_migrations_and_pruning(tmp_path: Path) -> None:
    import sqlite3

    # 1) Legacy v1 DB migrates cleanly to v3 while preserving rows
    legacy_db = tmp_path / "legacy_v1.db"
    with sqlite3.connect(legacy_db) as raw:
        raw.executescript(
            """
            CREATE TABLE page_translations (
                page_hash TEXT PRIMARY KEY,
                boxes_json TEXT NOT NULL,
                summary TEXT NOT NULL,
                glossary_updates_json TEXT NOT NULL,
                model_used TEXT NOT NULL,
                warnings_json TEXT NOT NULL
            );
            CREATE TABLE series_glossary (
                series_id TEXT NOT NULL,
                norm_key TEXT NOT NULL,
                src TEXT NOT NULL,
                vi TEXT NOT NULL,
                category TEXT NOT NULL,
                note TEXT NOT NULL,
                sort_order INTEGER NOT NULL,
                PRIMARY KEY (series_id, norm_key)
            );
            INSERT INTO series_glossary VALUES ('s1', 'k1', '麻美', 'Asami', 'character', '', 0);
            """
        )

    with SqliteMangaRepository(legacy_db) as repo:
        user_ver = repo._conn.execute("PRAGMA user_version").fetchone()[0]
        assert user_ver >= 3
        entries = repo.get_glossary("s1")
        assert len(entries) == 1
        assert entries[0].vi == "Asami"
        assert entries[0].origin == "llm"

        # 2) Failed merge_glossary rolls back DELETE even after a subsequent commit
        class _BadCategory:
            value = "term"

        class _BrokenEntry:
            src = "broken"
            vi = "bad"
            category = "not-an-enum"  # missing .value -> fails during SQLite param binding
            note = ""
            origin = "llm"

        # First store valid user glossary
        repo.merge_glossary(
            "s_tx",
            (GlossaryEntry(src="a", vi="1", origin="user"), GlossaryEntry(src="b", vi="2")),
        )
        try:
            repo.merge_glossary("s_tx", (_BrokenEntry(),))  # type: ignore[arg-type]
        except Exception:
            pass
        # Unrelated commit must NOT commit dangling DELETE from failed merge_glossary
        repo.save_chapter_summary("ch_other", "ok")
        assert [g.src for g in repo.get_glossary("s_tx")] == ["a", "b"]

        # 3) Detection pruning & settings persistence
        det = DetectionOutput(
            boxes=(DetectedBox(id=1, bbox=BoundingBox(0, 0, 10, 10)),),
            mask_png_bytes=b"x" * 100,
            image_width=100,
            image_height=100,
        )
        for i in range(5):
            repo.save_detection(f"h_{i}", det)
        removed = repo.prune_detections(max_rows=2)
        assert removed == 3
        remaining = repo._conn.execute("SELECT COUNT(*) FROM page_detections").fetchone()[0]
        assert remaining == 2

        repo.save_app_settings({"default_source_language": "zh", "prefer_high_quality": "1"})
        assert repo.get_app_settings()["default_source_language"] == "zh"
        repo.save_series_reading_direction("s_tx", "ltr")
        assert repo.get_series_reading_direction("s_tx") == "ltr"


def test_exif_transposed_jpeg_maintains_consistent_dimensions() -> None:
    from nelmantrans.infrastructure.detectors.som_annotator import annotate_som

    # Portrait buffer (200x300) with EXIF Orientation=6 (rotate 90deg -> 300x200)
    im = Image.new("RGB", (200, 300), color=(240, 240, 240))
    exif = im.getexif()
    exif[274] = 6  # Orientation tag: 90 CW / 270 CCW
    buf = BytesIO()
    im.save(buf, format="JPEG", exif=exif)
    raw = buf.getvalue()

    boxes = (DetectedBox(id=1, bbox=BoundingBox(20, 20, 80, 40)),)
    translated = (TranslatedBox(id=1, box_type=TextBoxType.DIALOGUE, src="a", vi="Xin chào"),)

    som_bytes = annotate_som(raw, boxes)
    rendered_bytes = OpenCvPillowRenderer().render_page(raw, boxes, translated)
    with Image.open(BytesIO(som_bytes)) as som_im, Image.open(BytesIO(rendered_bytes)) as ren_im:
        assert som_im.size == (300, 200)
        assert ren_im.size == (300, 200)
