from __future__ import annotations

import logging
from threading import Event, Thread

from PySide6.QtCore import QTimer

from nelmantrans.infrastructure.diagnostics import start_diagnostics


def test_live_filters_pause_and_overflow(qtbot, tmp_path):
    from nelmantrans.presentation.views.diagnostics_dialog import DiagnosticsDialog

    with start_diagnostics(tmp_path, "DEBUG", ring_size=3) as runtime:
        view = DiagnosticsDialog(
            runtime.read_since, runtime.set_level, lambda: None, lambda path: path,
            lambda: (runtime.level, runtime.file_available),
        )
        qtbot.addWidget(view)
        view.show()
        view.pause.setChecked(True)
        logger = logging.getLogger("nelmantrans.test")
        for index in range(5):
            logger.warning(
                "warn",
                extra={"event": "reader.page.failed", "context": {"trace_id": f"trace-{index}"}},
            )
        assert runtime.flush()
        qtbot.waitUntil(lambda: view.table.rowCount() == 3)
        assert "2" in view.status.text()
        view.search.setText("trace-4")
        assert view.table.rowCount() == 1
        assert view.table.item(0, 3).text() == "trace-4"


def test_worker_burst_keeps_dialog_responsive_and_bounded(qtbot, tmp_path, monkeypatch):
    from nelmantrans.presentation.views.diagnostics_dialog import DiagnosticsDialog

    with start_diagnostics(tmp_path, "DEBUG") as runtime:
        monkeypatch.setattr(runtime, "_terminal", lambda _: None)
        view = DiagnosticsDialog(
            runtime.read_since, runtime.set_level, lambda: None, lambda path: path,
            lambda: (runtime.level, runtime.file_available),
        )
        qtbot.addWidget(view)
        view.show()
        logger = logging.getLogger("nelmantrans.test")
        started_rendering, rolled_over = Event(), Event()
        heartbeat = QTimer(view, interval=20)

        def observe():
            if view.table.rowCount() > 0:
                started_rendering.set()
            if producer.is_alive() and view._cursor > 2000 and view.table.rowCount() == 2000:
                rolled_over.set()

        def emit_many():
            for batch in range(100):
                for _ in range(100):
                    logger.debug("job", extra={"event": "scheduler.job.started"})
                if not runtime.flush(3):
                    return
                if batch == 0 and not started_rendering.wait(3):
                    return
                if batch == 22 and not rolled_over.wait(5):
                    return

        producer = Thread(target=emit_many)
        heartbeat.timeout.connect(observe)
        heartbeat.start()
        producer.start()
        qtbot.waitUntil(lambda: not producer.is_alive(), timeout=12000)
        assert started_rendering.is_set()
        assert rolled_over.is_set()
        qtbot.waitUntil(lambda: view._cursor == 10_000, timeout=5000)
        assert view.table.rowCount() == 2000
        assert len(runtime.read_since(0, limit=10_000).records) == 2000
