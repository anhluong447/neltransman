from __future__ import annotations

import json
import sys
import threading

from nelmantrans.composition import main


def test_startup_failure_precedes_qt(tmp_path, monkeypatch):
    def unavailable(*args):
        raise RuntimeError("private path /TOP_SECRET")

    monkeypatch.setattr(main, "_run_app", unavailable, raising=False)
    assert main.main(["--log-dir", str(tmp_path), "--log-level", "DEBUG"]) == 1
    logs = list(tmp_path.glob("session-*/nelmantrans.jsonl"))
    assert len(logs) == 1
    data = logs[0].read_text(encoding="utf-8")
    rows = [json.loads(line) for line in data.splitlines()]
    assert [row["event"] for row in rows] == ["startup.begin", "startup.failed"]
    assert rows[-1]["error"][0]["type"] == "RuntimeError"
    assert "TOP_SECRET" not in data


def test_worker_hooks_are_restored(tmp_path, monkeypatch):
    main_hook, thread_hook = sys.excepthook, threading.excepthook

    def run_app(*args):
        def fail():
            raise ValueError("TOP_SECRET")

        worker = threading.Thread(target=fail)
        worker.start()
        worker.join()
        return 0

    monkeypatch.setattr(main, "_run_app", run_app, raising=False)
    assert main.main(["--log-dir", str(tmp_path)]) == 0
    assert sys.excepthook is main_hook
    assert threading.excepthook is thread_hook
    data = next(tmp_path.glob("session-*/nelmantrans.jsonl")).read_text(encoding="utf-8")
    assert data.count('"event":"runtime.worker_exception"') == 1
    assert "TOP_SECRET" not in data


def test_failed_cleanup_reports_nonzero_and_runs_remaining_components(tmp_path, monkeypatch):
    completed = []

    def fails():
        raise OSError("TOP_SECRET")

    def run_app(*args):
        main._close_components((
            ("bridge", fails), ("window", lambda: completed.append("window")),
        ))
        return 0

    monkeypatch.setattr(main, "_run_app", run_app)
    assert main.main(["--log-dir", str(tmp_path)]) == 1
    assert completed == ["window"]
    log_file = next(tmp_path.glob("session-*/nelmantrans.jsonl"))
    rows = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    assert [row["event"] for row in rows] == [
        "startup.begin", "shutdown.component_failed", "shutdown.component_closed",
        "shutdown.failed",
    ]
