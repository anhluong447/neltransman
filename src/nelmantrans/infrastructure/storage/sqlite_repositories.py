"""SQLite repositories implementing TranslationCachePort and GlossaryRepositoryPort."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter

from nelmantrans.domain.catalog_models import MangaSeries, ReadingProgress
from nelmantrans.domain.glossary import merge_glossary
from nelmantrans.domain.models import (
    BoundingBox,
    DetectedBox,
    GlossaryCategory,
    GlossaryEntry,
    OcrSegment,
    PageOcrResult,
    PageTranslationResult,
    RegionOcrResult,
    TextBoxType,
    TranslatedBox,
)
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.infrastructure.diagnostics.records import log_event

_LOG = logging.getLogger(__name__)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS page_translations (
    page_hash TEXT NOT NULL,
    backend TEXT NOT NULL DEFAULT 'agy_cli',
    boxes_json TEXT NOT NULL,
    summary TEXT NOT NULL,
    glossary_updates_json TEXT NOT NULL,
    model_used TEXT NOT NULL,
    warnings_json TEXT NOT NULL,
    pipeline_version INTEGER NOT NULL DEFAULT 1,
    model_tier TEXT NOT NULL DEFAULT 'live',
    source_language TEXT NOT NULL DEFAULT 'auto',
    reading_direction TEXT NOT NULL DEFAULT 'rtl',
    status TEXT NOT NULL DEFAULT 'complete',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (page_hash, backend)
);

CREATE TABLE IF NOT EXISTS page_detections (
    page_hash TEXT NOT NULL,
    detector_fingerprint TEXT NOT NULL DEFAULT '',
    boxes_json TEXT NOT NULL,
    mask_png_bytes BLOB,
    image_width INTEGER NOT NULL,
    image_height INTEGER NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (page_hash, detector_fingerprint)
);

CREATE TABLE IF NOT EXISTS series_glossary (
    series_id TEXT NOT NULL,
    norm_key TEXT NOT NULL,
    src TEXT NOT NULL,
    vi TEXT NOT NULL,
    category TEXT NOT NULL,
    note TEXT NOT NULL,
    sort_order INTEGER NOT NULL,
    origin TEXT NOT NULL DEFAULT 'llm',
    PRIMARY KEY (series_id, norm_key)
);

CREATE TABLE IF NOT EXISTS chapter_summaries (
    chapter_id TEXT PRIMARY KEY,
    summary TEXT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS library_series (
    series_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    author TEXT NOT NULL,
    status TEXT NOT NULL,
    original_language TEXT NOT NULL,
    available_languages_json TEXT NOT NULL,
    cover_url TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    year INTEGER,
    saved_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS reading_progress (
    series_id TEXT PRIMARY KEY,
    series_title TEXT NOT NULL,
    chapter_id TEXT NOT NULL,
    chapter_label TEXT NOT NULL,
    page_index INTEGER NOT NULL,
    total_pages INTEGER NOT NULL,
    cover_url TEXT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS series_preferences (
    series_id TEXT PRIMARY KEY,
    reading_direction TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS page_ocr_cache (
    page_hash TEXT NOT NULL,
    detector_fingerprint TEXT NOT NULL,
    ocr_fingerprint TEXT NOT NULL,
    source_language TEXT NOT NULL,
    detected_language TEXT NOT NULL,
    regions_json TEXT NOT NULL,
    raw_segments_json TEXT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (page_hash, detector_fingerprint, ocr_fingerprint, source_language)
);
"""

CURRENT_SCHEMA_VERSION = 6


class SqliteMangaRepository:
    """Thread-safe SQLite (WAL) repository with atomic transactions and sequential migrations."""

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._run_migrations()

    @contextmanager
    def _transaction(self, operation: str) -> Iterator[None]:
        started = perf_counter()
        try:
            with self._conn:
                yield
        except Exception:
            log_event(
                _LOG, "storage.transaction.failed", level=logging.ERROR,
                operation=operation, exc_info=True,
                duration_ms=round((perf_counter() - started) * 1000, 2),
            )
            raise
        else:
            log_event(
                _LOG, "storage.transaction.committed", operation=operation,
                duration_ms=round((perf_counter() - started) * 1000, 2),
            )

    def _column_names(self, table: str) -> set[str]:
        rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        return {str(r["name"]) for r in rows}

    def _run_migrations(self) -> None:
        self._conn.executescript(_SCHEMA_SQL)
        version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        log_event(
            _LOG, "storage.schema.checked", level=logging.INFO,
            schema_from=version, schema_to=CURRENT_SCHEMA_VERSION,
        )

        if version < 2:
            with self._transaction("migration_v2"):
                tr_cols = self._column_names("page_translations")
                alter_defs = (
                    ("pipeline_version", "INTEGER NOT NULL DEFAULT 1"),
                    ("model_tier", "TEXT NOT NULL DEFAULT 'live'"),
                    ("source_language", "TEXT NOT NULL DEFAULT 'auto'"),
                    ("reading_direction", "TEXT NOT NULL DEFAULT 'rtl'"),
                    ("status", "TEXT NOT NULL DEFAULT 'complete'"),
                )
                for col_name, col_sql in alter_defs:
                    if col_name not in tr_cols:
                        self._conn.execute(
                            f"ALTER TABLE page_translations ADD COLUMN {col_name} {col_sql}"
                        )
            self._conn.execute("PRAGMA user_version = 2")
            self._conn.commit()
            version = 2

        if version < 3:
            with self._transaction("migration_v3"):
                gl_cols = self._column_names("series_glossary")
                if "origin" not in gl_cols:
                    self._conn.execute(
                        "ALTER TABLE series_glossary ADD COLUMN origin TEXT NOT NULL DEFAULT 'llm'"
                    )
            self._conn.execute("PRAGMA user_version = 3")
            self._conn.commit()
            version = 3

        if version < 4:
            with self._transaction("migration_v4"):
                det_cols = self._column_names("page_detections")
                if "detector_fingerprint" not in det_cols:
                    self._conn.executescript(
                        """
                        CREATE TABLE page_detections_v4 (
                            page_hash TEXT NOT NULL,
                            detector_fingerprint TEXT NOT NULL DEFAULT '',
                            boxes_json TEXT NOT NULL,
                            mask_png_bytes BLOB,
                            image_width INTEGER NOT NULL,
                            image_height INTEGER NOT NULL,
                            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                            PRIMARY KEY (page_hash, detector_fingerprint)
                        );
                        INSERT INTO page_detections_v4 (
                            page_hash, detector_fingerprint, boxes_json,
                            mask_png_bytes, image_width, image_height, updated_at
                        )
                        SELECT
                            page_hash, '', boxes_json,
                            mask_png_bytes, image_width, image_height, updated_at
                        FROM page_detections;
                        DROP TABLE page_detections;
                        ALTER TABLE page_detections_v4 RENAME TO page_detections;
                        """
                    )
            self._conn.execute("PRAGMA user_version = 4")
            self._conn.commit()
            version = 4

        if version < 5:
            with self._transaction("migration_v5"):
                self._conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS page_ocr_cache (
                        page_hash TEXT NOT NULL,
                        detector_fingerprint TEXT NOT NULL,
                        ocr_fingerprint TEXT NOT NULL,
                        source_language TEXT NOT NULL,
                        detected_language TEXT NOT NULL,
                        regions_json TEXT NOT NULL,
                        raw_segments_json TEXT NOT NULL,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (
                            page_hash, detector_fingerprint, ocr_fingerprint, source_language
                        )
                    )
                    """
                )
            self._conn.execute("PRAGMA user_version = 5")
            self._conn.commit()
            version = 5

        if version < 6:
            with self._transaction("migration_v6"):
                tr_cols = self._column_names("page_translations")
                if "backend" not in tr_cols:
                    updated_expr = "updated_at" if "updated_at" in tr_cols else "CURRENT_TIMESTAMP"
                    self._conn.executescript(
                        f"""
                        CREATE TABLE page_translations_v6 (
                            page_hash TEXT NOT NULL,
                            backend TEXT NOT NULL DEFAULT 'agy_cli',
                            boxes_json TEXT NOT NULL,
                            summary TEXT NOT NULL,
                            glossary_updates_json TEXT NOT NULL,
                            model_used TEXT NOT NULL,
                            warnings_json TEXT NOT NULL,
                            pipeline_version INTEGER NOT NULL DEFAULT 1,
                            model_tier TEXT NOT NULL DEFAULT 'live',
                            source_language TEXT NOT NULL DEFAULT 'auto',
                            reading_direction TEXT NOT NULL DEFAULT 'rtl',
                            status TEXT NOT NULL DEFAULT 'complete',
                            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                            PRIMARY KEY (page_hash, backend)
                        );
                        INSERT INTO page_translations_v6 (
                            page_hash, backend, boxes_json, summary, glossary_updates_json,
                            model_used, warnings_json, pipeline_version, model_tier,
                            source_language, reading_direction, status, updated_at
                        )
                        SELECT
                            page_hash, 'agy_cli', boxes_json, summary, glossary_updates_json,
                            model_used, warnings_json, pipeline_version, model_tier,
                            source_language, reading_direction, status, {updated_expr}
                        FROM page_translations;
                        DROP TABLE page_translations;
                        ALTER TABLE page_translations_v6 RENAME TO page_translations;
                        """
                    )
            self._conn.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")
            self._conn.commit()

    def get_translation(
        self, page_hash: str, *, backend: str = "agy_cli"
    ) -> PageTranslationResult | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM page_translations WHERE page_hash = ? AND backend = ?",
                (page_hash, backend),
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
                origin=str(g.get("origin", "llm")),
            )
            for g in json.loads(row["glossary_updates_json"])
        )
        warnings = tuple(str(w) for w in json.loads(row["warnings_json"]))
        row_keys = set(row.keys())
        return PageTranslationResult(
            page_hash=str(row["page_hash"]),
            boxes=boxes,
            summary=str(row["summary"]),
            glossary_updates=glossary_updates,
            model_used=str(row["model_used"]),
            warnings=warnings,
            pipeline_version=int(row["pipeline_version"]) if "pipeline_version" in row_keys else 1,
            model_tier=str(row["model_tier"]) if "model_tier" in row_keys else "live",
            source_language=(
                str(row["source_language"]) if "source_language" in row_keys else "auto"
            ),
            reading_direction=(
                str(row["reading_direction"]) if "reading_direction" in row_keys else "rtl"
            ),
            status=str(row["status"]) if "status" in row_keys else "complete",
            backend=str(row["backend"]) if "backend" in row_keys else "agy_cli",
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
                    "origin": g.origin,
                }
                for g in result.glossary_updates
            ],
            ensure_ascii=False,
        )
        warnings_json = json.dumps(list(result.warnings), ensure_ascii=False)

        with self._lock:
            with self._transaction("save_translation"):
                self._conn.execute(
                    """
                    INSERT INTO page_translations (
                        page_hash, backend, boxes_json, summary, glossary_updates_json,
                        model_used, warnings_json, pipeline_version, model_tier,
                        source_language, reading_direction, status
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(page_hash, backend) DO UPDATE SET
                        boxes_json = excluded.boxes_json,
                        summary = excluded.summary,
                        glossary_updates_json = excluded.glossary_updates_json,
                        model_used = excluded.model_used,
                        warnings_json = excluded.warnings_json,
                        pipeline_version = excluded.pipeline_version,
                        model_tier = excluded.model_tier,
                        source_language = excluded.source_language,
                        reading_direction = excluded.reading_direction,
                        status = excluded.status,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        result.page_hash,
                        result.backend or "agy_cli",
                        boxes_json,
                        result.summary,
                        glossary_json,
                        result.model_used,
                        warnings_json,
                        int(result.pipeline_version),
                        result.model_tier,
                        result.source_language,
                        result.reading_direction,
                        result.status,
                    ),
                )

    def get_detection(
        self, page_hash: str, *, detector_fingerprint: str = ""
    ) -> DetectionOutput | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM page_detections
                WHERE page_hash = ? AND detector_fingerprint = ?
                """,
                (page_hash, detector_fingerprint),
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
        row_keys = set(row.keys())
        fp = str(row["detector_fingerprint"]) if "detector_fingerprint" in row_keys else ""
        return DetectionOutput(
            boxes=boxes,
            mask_png_bytes=mask,
            image_width=int(row["image_width"]),
            image_height=int(row["image_height"]),
            detector_fingerprint=fp,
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
            with self._transaction("save_detection"):
                self._conn.execute(
                    """
                    INSERT INTO page_detections (
                        page_hash, detector_fingerprint, boxes_json,
                        mask_png_bytes, image_width, image_height
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(page_hash, detector_fingerprint) DO UPDATE SET
                        boxes_json = excluded.boxes_json,
                        mask_png_bytes = excluded.mask_png_bytes,
                        image_width = excluded.image_width,
                        image_height = excluded.image_height,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        page_hash,
                        detection.detector_fingerprint,
                        boxes_json,
                        detection.mask_png_bytes,
                        detection.image_width,
                        detection.image_height,
                    ),
                )

    def get_glossary(self, series_id: str) -> tuple[GlossaryEntry, ...]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT src, vi, category, note, origin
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
                origin=str(r["origin"]) if "origin" in r.keys() else "llm",
            )
            for r in rows
        )

    def merge_glossary(
        self, series_id: str, updates: tuple[GlossaryEntry, ...]
    ) -> tuple[GlossaryEntry, ...]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT src, vi, category, note, origin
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
                    origin=str(r["origin"]) if "origin" in r.keys() else "llm",
                )
                for r in rows
            )
            merged = merge_glossary(existing, updates)
            params = [
                (
                    series_id,
                    entry.src.casefold(),
                    entry.src,
                    entry.vi,
                    entry.category.value,
                    entry.note,
                    entry.origin,
                    idx,
                )
                for idx, entry in enumerate(merged)
            ]

            with self._transaction("merge_glossary"):
                self._conn.execute(
                    "DELETE FROM series_glossary WHERE series_id = ?", (series_id,)
                )
                self._conn.executemany(
                    """
                    INSERT INTO series_glossary (
                        series_id, norm_key, src, vi, category, note, origin, sort_order
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    params,
                )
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
            with self._transaction("save_chapter_summary"):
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

    def save_bookmark(self, series: MangaSeries) -> None:
        with self._lock:
            with self._transaction("save_bookmark"):
                self._conn.execute(
                    """
                    INSERT INTO library_series (
                        series_id, title, description, author, status, original_language,
                        available_languages_json, cover_url, tags_json, year
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(series_id) DO UPDATE SET
                        title = excluded.title,
                        description = excluded.description,
                        author = excluded.author,
                        status = excluded.status,
                        original_language = excluded.original_language,
                        available_languages_json = excluded.available_languages_json,
                        cover_url = excluded.cover_url,
                        tags_json = excluded.tags_json,
                        year = excluded.year,
                        saved_at = CURRENT_TIMESTAMP
                    """,
                    (
                        series.series_id,
                        series.title,
                        series.description,
                        series.author,
                        series.status,
                        series.original_language,
                        json.dumps(list(series.available_languages), ensure_ascii=False),
                        series.cover_url,
                        json.dumps(list(series.tags), ensure_ascii=False),
                        series.year,
                    ),
                )

    def remove_bookmark(self, series_id: str) -> None:
        with self._lock:
            with self._transaction("remove_bookmark"):
                self._conn.execute(
                    "DELETE FROM library_series WHERE series_id = ?", (series_id,)
                )

    def list_bookmarks(self) -> tuple[MangaSeries, ...]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM library_series ORDER BY saved_at DESC"
            ).fetchall()
        return tuple(
            MangaSeries(
                series_id=str(r["series_id"]),
                title=str(r["title"]),
                description=str(r["description"]),
                author=str(r["author"]),
                status=str(r["status"]),
                original_language=str(r["original_language"]),
                available_languages=tuple(json.loads(r["available_languages_json"])),
                cover_url=str(r["cover_url"]),
                tags=tuple(json.loads(r["tags_json"])),
                year=int(r["year"]) if r["year"] is not None else None,
            )
            for r in rows
        )

    def is_bookmarked(self, series_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM library_series WHERE series_id = ?",
                (series_id,),
            ).fetchone()
        return row is not None

    def save_reading_progress(self, progress: ReadingProgress) -> None:
        with self._lock:
            with self._transaction("save_progress"):
                self._conn.execute(
                    """
                    INSERT INTO reading_progress (
                        series_id, series_title, chapter_id, chapter_label,
                        page_index, total_pages, cover_url
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(series_id) DO UPDATE SET
                        series_title = excluded.series_title,
                        chapter_id = excluded.chapter_id,
                        chapter_label = excluded.chapter_label,
                        page_index = excluded.page_index,
                        total_pages = excluded.total_pages,
                        cover_url = excluded.cover_url,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        progress.series_id,
                        progress.series_title,
                        progress.chapter_id,
                        progress.chapter_label,
                        progress.page_index,
                        progress.total_pages,
                        progress.cover_url,
                    ),
                )

    def prune_detections(self, max_rows: int = 500) -> int:
        keep = max(0, int(max_rows))
        with self._lock:
            with self._transaction("prune_detections"):
                cur = self._conn.execute(
                    """
                    DELETE FROM page_detections
                    WHERE rowid NOT IN (
                        SELECT rowid FROM page_detections
                        ORDER BY updated_at DESC, rowid DESC
                        LIMIT ?
                    )
                    """,
                    (keep,),
                )
                return int(cur.rowcount or 0)

    def get_app_settings(self) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM app_settings").fetchall()
        return {str(r["key"]): str(r["value"]) for r in rows}

    def save_app_settings(self, values: dict[str, str]) -> None:
        items = [(str(k), str(v)) for k, v in values.items()]
        with self._lock:
            with self._transaction("save_settings"):
                self._conn.executemany(
                    """
                    INSERT INTO app_settings (key, value)
                    VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    items,
                )

    def get_series_reading_direction(self, series_id: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT reading_direction FROM series_preferences WHERE series_id = ?",
                (series_id,),
            ).fetchone()
        return str(row["reading_direction"]) if row is not None else None

    def save_series_reading_direction(self, series_id: str, direction: str) -> None:
        norm = direction.strip().lower()
        with self._lock:
            with self._transaction("save_reading_direction"):
                if not norm:
                    self._conn.execute(
                        "DELETE FROM series_preferences WHERE series_id = ?",
                        (series_id,),
                    )
                else:
                    self._conn.execute(
                        """
                        INSERT INTO series_preferences (series_id, reading_direction)
                        VALUES (?, ?)
                        ON CONFLICT(series_id) DO UPDATE SET
                            reading_direction = excluded.reading_direction
                        """,
                        (series_id, norm),
                    )

    def get_reading_progress(self, series_id: str) -> ReadingProgress | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM reading_progress WHERE series_id = ?",
                (series_id,),
            ).fetchone()
        if row is None:
            return None
        return ReadingProgress(
            series_id=str(row["series_id"]),
            series_title=str(row["series_title"]),
            chapter_id=str(row["chapter_id"]),
            chapter_label=str(row["chapter_label"]),
            page_index=int(row["page_index"]),
            total_pages=int(row["total_pages"]),
            cover_url=str(row["cover_url"]),
            updated_at=str(row["updated_at"]),
        )

    def list_reading_history(self, limit: int = 50) -> tuple[ReadingProgress, ...]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM reading_progress ORDER BY updated_at DESC LIMIT ?",
                (max(1, limit),),
            ).fetchall()
        return tuple(
            ReadingProgress(
                series_id=str(r["series_id"]),
                series_title=str(r["series_title"]),
                chapter_id=str(r["chapter_id"]),
                chapter_label=str(r["chapter_label"]),
                page_index=int(r["page_index"]),
                total_pages=int(r["total_pages"]),
                cover_url=str(r["cover_url"]),
                updated_at=str(r["updated_at"]),
            )
            for r in rows
        )

    def count_cached_pages(self, page_hashes: tuple[str, ...]) -> int:
        if not page_hashes:
            return 0
        placeholders = ",".join("?" for _ in page_hashes)
        with self._lock:
            sql = (
                "SELECT COUNT(DISTINCT page_hash) AS cnt FROM page_translations "
                f"WHERE page_hash IN ({placeholders})"
            )
            row = self._conn.execute(sql, page_hashes).fetchone()
        return int(row["cnt"]) if row is not None else 0

    def get_ocr(
        self,
        page_hash: str,
        *,
        detector_fingerprint: str,
        ocr_fingerprint: str,
        source_language: str,
    ) -> PageOcrResult | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM page_ocr_cache
                WHERE page_hash = ?
                  AND detector_fingerprint = ?
                  AND ocr_fingerprint = ?
                  AND source_language = ?
                """,
                (page_hash, detector_fingerprint, ocr_fingerprint, source_language),
            ).fetchone()
        if row is None:
            return None

        def _dec_seg(item: dict) -> OcrSegment:
            return OcrSegment(
                text=str(item["text"]),
                bbox=BoundingBox(
                    x=int(item["x"]),
                    y=int(item["y"]),
                    width=int(item["width"]),
                    height=int(item["height"]),
                ),
                rotation_rad=float(item.get("rotation_rad", 0.0)),
                writing_direction=int(item.get("writing_direction", 0)),
                confidence=float(item.get("confidence", 1.0)),
            )

        regions = tuple(
            RegionOcrResult(
                region_id=str(r["region_id"]),
                raw_text=str(r["raw_text"]),
                detected_language=str(r.get("detected_language", "")),
                status=str(r.get("status", "ok")),
                segments=tuple(_dec_seg(s) for s in r.get("segments", ())),
            )
            for r in json.loads(row["regions_json"])
        )
        raw_segments = tuple(_dec_seg(s) for s in json.loads(row["raw_segments_json"]))
        return PageOcrResult(
            page_hash=str(row["page_hash"]),
            ocr_fingerprint=str(row["ocr_fingerprint"]),
            detected_language=str(row["detected_language"]),
            regions=regions,
            raw_segments=raw_segments,
        )

    def save_ocr(
        self,
        result: PageOcrResult,
        *,
        detector_fingerprint: str,
        source_language: str,
    ) -> None:
        def _enc_seg(s: OcrSegment) -> dict:
            return {
                "text": s.text,
                "x": s.bbox.x,
                "y": s.bbox.y,
                "width": s.bbox.width,
                "height": s.bbox.height,
                "rotation_rad": s.rotation_rad,
                "writing_direction": s.writing_direction,
                "confidence": s.confidence,
            }

        regions_json = json.dumps(
            [
                {
                    "region_id": r.region_id,
                    "raw_text": r.raw_text,
                    "detected_language": r.detected_language,
                    "status": r.status,
                    "segments": [_enc_seg(s) for s in r.segments],
                }
                for r in result.regions
            ],
            ensure_ascii=False,
        )
        raw_segments_json = json.dumps(
            [_enc_seg(s) for s in result.raw_segments],
            ensure_ascii=False,
        )
        with self._lock:
            with self._transaction("save_ocr"):
                self._conn.execute(
                    """
                    INSERT INTO page_ocr_cache (
                        page_hash, detector_fingerprint, ocr_fingerprint, source_language,
                        detected_language, regions_json, raw_segments_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(
                        page_hash, detector_fingerprint, ocr_fingerprint, source_language
                    ) DO UPDATE SET
                        detected_language = excluded.detected_language,
                        regions_json = excluded.regions_json,
                        raw_segments_json = excluded.raw_segments_json,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        result.page_hash,
                        detector_fingerprint,
                        result.ocr_fingerprint,
                        source_language,
                        result.detected_language,
                        regions_json,
                        raw_segments_json,
                    ),
                )

    def prune_ocr_cache(self, max_rows: int = 1000) -> int:
        keep = max(0, int(max_rows))
        with self._lock:
            with self._transaction("prune_ocr_cache"):
                cur = self._conn.execute(
                    """
                    DELETE FROM page_ocr_cache
                    WHERE rowid NOT IN (
                        SELECT rowid FROM page_ocr_cache
                        ORDER BY updated_at DESC, rowid DESC
                        LIMIT ?
                    )
                    """,
                    (keep,),
                )
                return int(cur.rowcount or 0)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> SqliteMangaRepository:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
