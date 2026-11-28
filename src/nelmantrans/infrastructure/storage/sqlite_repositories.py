"""SQLite repositories implementing TranslationCachePort and GlossaryRepositoryPort."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from nelmantrans.domain.glossary import merge_glossary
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

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS page_translations (
    page_hash TEXT PRIMARY KEY,
    boxes_json TEXT NOT NULL,
    summary TEXT NOT NULL,
    glossary_updates_json TEXT NOT NULL,
    model_used TEXT NOT NULL,
    warnings_json TEXT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS page_detections (
    page_hash TEXT PRIMARY KEY,
    boxes_json TEXT NOT NULL,
    mask_png_bytes BLOB,
    image_width INTEGER NOT NULL,
    image_height INTEGER NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS series_glossary (
    series_id TEXT NOT NULL,
    norm_key TEXT NOT NULL,
    src TEXT NOT NULL,
    vi TEXT NOT NULL,
    category TEXT NOT NULL,
    note TEXT NOT NULL,
    sort_order INTEGER NOT NULL,
    PRIMARY KEY (series_id, norm_key)
);

CREATE TABLE IF NOT EXISTS chapter_summaries (
    chapter_id TEXT PRIMARY KEY,
    summary TEXT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""


class SqliteMangaRepository:
    """Thread-safe SQLite (WAL) repository for translations, detections, and glossaries."""

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(_SCHEMA_SQL)
            self._conn.commit()

    def get_translation(self, page_hash: str) -> PageTranslationResult | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM page_translations WHERE page_hash = ?",
                (page_hash,),
            ).fetchone()

        if row is None:
            return None

        boxes = tuple(
            TranslatedBox(
                id=int(b["id"]),
                box_type=TextBoxType(b["type"]),
                src=str(b["src"]),
                vi=str(b["vi"]),
            )
            for b in json.loads(row["boxes_json"])
        )
        glossary_updates = tuple(
            GlossaryEntry(
                src=str(g["src"]),
                vi=str(g["vi"]),
                category=GlossaryCategory(g["category"]),
                note=str(g.get("note", "")),
            )
            for g in json.loads(row["glossary_updates_json"])
        )
        warnings = tuple(str(w) for w in json.loads(row["warnings_json"]))
        return PageTranslationResult(
            page_hash=str(row["page_hash"]),
            boxes=boxes,
            summary=str(row["summary"]),
            glossary_updates=glossary_updates,
            model_used=str(row["model_used"]),
            warnings=warnings,
        )

    def save_translation(self, result: PageTranslationResult) -> None:
        boxes_json = json.dumps(
            [
                {
                    "id": b.id,
                    "type": b.box_type.value,
                    "src": b.src,
                    "vi": b.vi,
                }
                for b in result.boxes
            ],
            ensure_ascii=False,
        )
        glossary_json = json.dumps(
            [
                {
                    "src": g.src,
                    "vi": g.vi,
                    "category": g.category.value,
                    "note": g.note,
                }
                for g in result.glossary_updates
            ],
            ensure_ascii=False,
        )
        warnings_json = json.dumps(list(result.warnings), ensure_ascii=False)

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO page_translations (
                    page_hash, boxes_json, summary, glossary_updates_json, model_used, warnings_json
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(page_hash) DO UPDATE SET
                    boxes_json = excluded.boxes_json,
                    summary = excluded.summary,
                    glossary_updates_json = excluded.glossary_updates_json,
                    model_used = excluded.model_used,
                    warnings_json = excluded.warnings_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    result.page_hash,
                    boxes_json,
                    result.summary,
                    glossary_json,
                    result.model_used,
                    warnings_json,
                ),
            )
            self._conn.commit()

    def get_detection(self, page_hash: str) -> DetectionOutput | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM page_detections WHERE page_hash = ?",
                (page_hash,),
            ).fetchone()

        if row is None:
            return None

        boxes = tuple(
            DetectedBox(
                id=int(b["id"]),
                bbox=BoundingBox(
                    x=int(b["x"]),
                    y=int(b["y"]),
                    width=int(b["width"]),
                    height=int(b["height"]),
                ),
                box_type=TextBoxType(b["type"]),
                is_vertical=bool(b["is_vertical"]),
                confidence=float(b["confidence"]),
            )
            for b in json.loads(row["boxes_json"])
        )
        mask = bytes(row["mask_png_bytes"]) if row["mask_png_bytes"] is not None else None
        return DetectionOutput(
            boxes=boxes,
            mask_png_bytes=mask,
            image_width=int(row["image_width"]),
            image_height=int(row["image_height"]),
        )

    def save_detection(self, page_hash: str, detection: DetectionOutput) -> None:
        boxes_json = json.dumps(
            [
                {
                    "id": b.id,
                    "x": b.bbox.x,
                    "y": b.bbox.y,
                    "width": b.bbox.width,
                    "height": b.bbox.height,
                    "type": b.box_type.value,
                    "is_vertical": b.is_vertical,
                    "confidence": b.confidence,
                }
                for b in detection.boxes
            ],
            ensure_ascii=False,
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO page_detections (
                    page_hash, boxes_json, mask_png_bytes, image_width, image_height
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(page_hash) DO UPDATE SET
                    boxes_json = excluded.boxes_json,
                    mask_png_bytes = excluded.mask_png_bytes,
                    image_width = excluded.image_width,
                    image_height = excluded.image_height,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    page_hash,
                    boxes_json,
                    detection.mask_png_bytes,
                    detection.image_width,
                    detection.image_height,
                ),
            )
            self._conn.commit()

    def get_glossary(self, series_id: str) -> tuple[GlossaryEntry, ...]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT src, vi, category, note
                FROM series_glossary
                WHERE series_id = ?
                ORDER BY sort_order ASC
                """,
                (series_id,),
            ).fetchall()

        return tuple(
            GlossaryEntry(
                src=str(r["src"]),
                vi=str(r["vi"]),
                category=GlossaryCategory(r["category"]),
                note=str(r["note"]),
            )
            for r in rows
        )

    def merge_glossary(
        self, series_id: str, updates: tuple[GlossaryEntry, ...]
    ) -> tuple[GlossaryEntry, ...]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT src, vi, category, note
                FROM series_glossary
                WHERE series_id = ?
                ORDER BY sort_order ASC
                """,
                (series_id,),
            ).fetchall()
            existing = tuple(
                GlossaryEntry(
                    src=str(r["src"]),
                    vi=str(r["vi"]),
                    category=GlossaryCategory(r["category"]),
                    note=str(r["note"]),
                )
                for r in rows
            )
            merged = merge_glossary(existing, updates)

            self._conn.execute("DELETE FROM series_glossary WHERE series_id = ?", (series_id,))
            self._conn.executemany(
                """
                INSERT INTO series_glossary (
                    series_id, norm_key, src, vi, category, note, sort_order
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        series_id,
                        entry.src.casefold(),
                        entry.src,
                        entry.vi,
                        entry.category.value,
                        entry.note,
                        idx,
                    )
                    for idx, entry in enumerate(merged)
                ],
            )
            self._conn.commit()
            return merged

    def get_chapter_summary(self, chapter_id: str) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT summary FROM chapter_summaries WHERE chapter_id = ?",
                (chapter_id,),
            ).fetchone()
        return str(row["summary"]) if row is not None else ""

    def save_chapter_summary(self, chapter_id: str, summary: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO chapter_summaries (chapter_id, summary)
                VALUES (?, ?)
                ON CONFLICT(chapter_id) DO UPDATE SET
                    summary = excluded.summary,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (chapter_id, summary),
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> SqliteMangaRepository:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
