from __future__ import annotations

import logging
from threading import Thread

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

    with start_diagnostics(tmp_path, "DEBUG", queue_size=128, reserved=32) as runtime:
        monkeypatch.setattr(runtime, "_terminal", lambda _: None)
        view = DiagnosticsDialog(
            runtime.read_since, runtime.set_level, lambda: None, lambda path: path,
            lambda: (runtime.level, runtime.file_available),
        )
        qtbot.addWidget(view)
        view.show()
        logger = logging.getLogger("nelmantrans.test")
        ticks = []
        QTimer.singleShot(0, lambda: ticks.append(True))

        def emit_many():
            for _ in range(10_000):
                logger.debug("job", extra={"event": "scheduler.job.started"})

        producer = Thread(target=emit_many)
        producer.start()
        qtbot.waitUntil(lambda: bool(ticks), timeout=3000)
        producer.join(5)
        assert not producer.is_alive()
        assert runtime.flush()
        assert runtime.dropped_counts["DEBUG"] > 0
        qtbot.waitUntil(lambda: view.table.rowCount() > 0, timeout=3000)
        assert view.table.rowCount() <= 2000
        assert len(runtime.read_since(0, limit=10_000).records) <= 2000
