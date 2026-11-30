from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from nelmantrans.application.diagnostic_context import (
    bind_diagnostic_context,
    get_diagnostic_context,
)
from nelmantrans.application.dtos import PageInput
from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.application.use_cases import TranslateBatchUseCase, TranslatePageUseCase
from nelmantrans.domain.models import (
    BoundingBox,
    DetectedBox,
    PageTranslationResult,
    TextBoxType,
    TranslatedBox,
)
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


def test_batch_isolates_failed_pages_and_logs_their_own_identity(tmp_path):
    box = DetectedBox(1, BoundingBox(0, 0, 8, 8))

    def detect(data):
        if data == b"bad-detect":
            raise ValueError("broken image")
        return DetectionOutput(()) if data == b"cover" else DetectionOutput((box,))

    def annotate(data, boxes, page_hash):
        path = tmp_path / f"{page_hash}.som"
        path.touch()
        return str(path)

    def translate(items, context, **kwargs):
        return {
            item.page_index: PageTranslationResult(
                item.page_hash, (TranslatedBox(1, TextBoxType.DIALOGUE, "a", "b"),),
            )
            for item in items
        }

    def render(data, *args):
        if data == b"bad-render":
            raise ValueError("failed render")
        return b"rendered"

    pages = tuple(
        PageInput(
            "s", "s", "c", "c", index, data, trace_id="batch-trial",
            generation=index + 20, chapter_generation=3,
        )
        for index, data in enumerate((b"cover", b"bad-detect", b"bad-render", b"valid"), start=10)
    )
    with (
        start_diagnostics(tmp_path, "DEBUG", context_provider=get_diagnostic_context) as runtime,
        SqliteMangaRepository(tmp_path / "db.sqlite3") as repository,
    ):
        batch = TranslateBatchUseCase(
            detector=SimpleNamespace(detect=detect),
            som_annotator=SimpleNamespace(annotate_to_file=annotate),
            translator=SimpleNamespace(translate_batch=translate),
            renderer=SimpleNamespace(render_page=render),
            translation_cache=repository, glossary_repo=repository,
        )
        scheduler = PrefetchScheduler(None, batch_use_case=batch)
        progress = {}
        try:
            results = scheduler.submit_batch(
                pages, on_page_done=progress.__setitem__,
            ).result(timeout=3)
        finally:
            scheduler.shutdown()

        assert set(progress) == {10, 11, 12, 13}
        assert results[0].rendered_image_bytes == b"cover"
        assert results[1].translation.warnings and results[2].translation.warnings
        assert results[3].rendered_image_bytes == b"rendered"
        assert repository.get_translation(pages[2].resolved_hash()) is None
        assert list(tmp_path.glob("*.som")) == []
        assert runtime.flush()
        rows = runtime.read_since(0).records
        job = next(row for row in rows if row.event == "scheduler.job.started")
        failed = [
            row.context for row in rows if row.event == "pipeline.stage.failed"
        ]
        assert [(row["stage"], row["page_index"], row["generation"]) for row in failed] == [
            ("detector", 11, 31), ("render", 12, 32),
        ]
        assert all(row["job_id"] == job.context["job_id"] for row in failed)
        request = next(
            row for row in rows if row.event == "pipeline.stage.success"
            and row.context["stage"] == "translate_batch"
        )
        assert "page_index" not in request.context
        assert request.context["chapter_generation"] == 3
