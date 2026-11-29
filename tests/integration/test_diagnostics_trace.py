from __future__ import annotations

import logging
from concurrent.futures import Future
from threading import Event
from types import SimpleNamespace

from nelmantrans.application.diagnostic_context import get_diagnostic_context
from nelmantrans.application.dtos import PageInput
from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.infrastructure.diagnostics import start_diagnostics
from nelmantrans.presentation.reader.intents import EditBoxIntent, LoadChapterIntent
from nelmantrans.presentation.reader.store import ReaderStore


def test_trace_survives_worker_and_dedup_links_to_job(tmp_path):
    active, release = Event(), Event()

    class Translate:
        def execute(self, page, **kwargs):
            logging.getLogger("nelmantrans.test").debug(
                "detected", extra={"event": "detector.completed"},
            )
            active.set()
            assert release.wait(5)
            return page.page_index

    with start_diagnostics(tmp_path, "DEBUG", context_provider=get_diagnostic_context) as rt:
        scheduler = PrefetchScheduler(Translate())
        try:
            page = PageInput("s", "s", "c", "c", 0, b"image", trace_id="origin-test")
            first = scheduler.submit(page)
            assert active.wait(3)
            assert scheduler.submit(page) is first
            release.set()
            assert first.result(5) == 0
        finally:
            release.set()
            scheduler.shutdown()
        assert rt.flush()
        rows = {row.event: row.context for row in rt.read_since(0).records}
        event = rows["detector.completed"]
        assert event["trace_id"] == "origin-test"
        assert event["job_id"] == rows["scheduler.job.deduplicated"]["job_id"]
        assert event["job_id"] == rows["scheduler.job.finished"]["job_id"]


def test_reader_logs_failed_box_edit_at_info(tmp_path):
    called = Event()

    def failed_edit(**kwargs):
        called.set()
        raise KeyError("TOP_SECRET")

    with start_diagnostics(tmp_path, "INFO", context_provider=get_diagnostic_context) as rt:
        reader = ReaderStore(
            scheduler=SimpleNamespace(
                set_active_chapter=lambda _, **kwargs: None,
                submit=lambda *args, **kwargs: Future(),
            ),
            edit_box_use_case=SimpleNamespace(execute=failed_edit),
            glossary_use_case=SimpleNamespace(get_glossary=lambda _: ()),
        )
        try:
            reader.dispatch(LoadChapterIntent("s", "s", "c", "c", (b"page",)))
            reader.dispatch(EditBoxIntent(0, 1, "TOP_SECRET"))
            assert called.wait(2)
        finally:
            reader.shutdown()
        assert rt.flush()
        records = rt.read_since(0).records
        failure = next(row for row in records if row.event == "reader.operation.failed")
        assert failure.context["operation"] == "edit_box"
        assert failure.context["page_index"] == 0
        assert failure.context["trace_id"]
        assert failure.errors[0]["type"] == "KeyError"
        assert "TOP_SECRET" not in str(records)
