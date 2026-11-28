from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from nelmantrans.application.diagnostic_context import (
    bind_diagnostic_context,
    get_diagnostic_context,
)
from nelmantrans.application.dtos import PageInput
from nelmantrans.application.use_cases import TranslatePageUseCase
from nelmantrans.domain.models import BoundingBox, DetectedBox, PageTranslationResult
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.infrastructure.diagnostics import start_diagnostics
from nelmantrans.infrastructure.storage import SqliteMangaRepository


def test_pipeline_trace_covers_cache_miss_then_hit(tmp_path):
    with (
        start_diagnostics(tmp_path, "DEBUG", context_provider=get_diagnostic_context) as runtime,
        SqliteMangaRepository(tmp_path / "db.sqlite3") as repository,
        bind_diagnostic_context(trace_id="trial"),
    ):
        use_case = TranslatePageUseCase(
            detector=SimpleNamespace(detect=lambda _: DetectionOutput((), image_width=8)),
            som_annotator=None, translator=None, renderer=None,
            translation_cache=repository, glossary_repo=repository, detection_cache=repository,
        )
        page = PageInput("s", "s", "c", "c", 0, b"original")
        assert not use_case.execute(page).from_cache
        assert use_case.execute(page).from_cache
        assert runtime.flush()
        records = runtime.read_since(0).records
        assert {
            row.context["cache_status"] for row in records if row.event == "cache.translation"
        } == {"miss", "hit"}
        stages = [row for row in records if row.event == "pipeline.stage.success"]
        assert any(row.context["stage"] == "detector" for row in stages)
        assert all(row.context["trace_id"] == "trial" for row in stages)


def test_original_fallback_omits_raw_translator_warning(tmp_path):
    with (
        start_diagnostics(tmp_path, "DEBUG") as runtime,
        SqliteMangaRepository(tmp_path / "db.sqlite3") as repository,
    ):
        box = DetectedBox(1, BoundingBox(0, 0, 8, 8))
        som_path = tmp_path / "som.png"
        som_path.touch()
        use_case = TranslatePageUseCase(
            detector=SimpleNamespace(detect=lambda _: DetectionOutput((box,), image_width=8)),
            som_annotator=SimpleNamespace(annotate_to_file=lambda *args: str(som_path)),
            translator=SimpleNamespace(translate_page=lambda *args, **kw: PageTranslationResult(
                page_hash=args[3], boxes=(), warnings=("TOP_SECRET",)
            )),
            renderer=None, translation_cache=repository, glossary_repo=repository,
        )
        page = PageInput("s", "s", "c", "c", 0, b"original")
        assert use_case.execute(page).rendered_image_bytes == b"original"
        assert runtime.flush()
        records = runtime.read_since(0).records
        assert any(row.event == "pipeline.original_fallback" for row in records)
        assert "TOP_SECRET" not in str(records)


def test_sqlite_failure_emits_transaction_outcome_without_values(tmp_path):
    with start_diagnostics(tmp_path, "DEBUG") as runtime:
        repository = SqliteMangaRepository(tmp_path / "db.sqlite3")
        repository.close()
        with pytest.raises(sqlite3.ProgrammingError):
            repository.save_app_settings({"secret": "TOP_SECRET"})
        assert runtime.flush()
        rows = runtime.read_since(0).records
        transaction = next(row for row in rows if row.event == "storage.transaction.failed")
        assert transaction.context["operation"] == "save_settings"
        assert transaction.errors[0]["type"] == "ProgrammingError"
        assert "TOP_SECRET" not in str(rows)
