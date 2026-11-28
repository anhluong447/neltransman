from __future__ import annotations

from threading import Event

from nelmantrans.application.dtos import PageInput
from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.infrastructure.diagnostics import start_diagnostics


def test_trace_survives_worker_and_dedup_links_to_job(tmp_path):
    import logging

    active, release = Event(), Event()

    class Translate:
        def execute(self, page, **kwargs):
            logging.getLogger("nelmantrans.test").debug(
                "detected", extra={"event": "detector.completed"},
            )
            active.set()
            assert release.wait(5)
            return page.page_index

    from nelmantrans.application.diagnostic_context import get_diagnostic_context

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
