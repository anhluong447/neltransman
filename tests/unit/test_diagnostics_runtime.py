from __future__ import annotations

import json
import logging
import os
from threading import Event, Thread

from nelmantrans.infrastructure.diagnostics import start_diagnostics

LOG = logging.getLogger("nelmantrans.test")


def emit(event: str, *, level: int = logging.INFO, **fields: object) -> None:
    LOG.log(level, "Nội dung chẩn đoán", extra={"event": event, "context": fields})


def read_file(runtime):
    return [
        json.loads(line)
        for line in (runtime.session_dir / "nelmantrans.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]


def test_structured_log_redacts_all_sinks(tmp_path, capsys):
    context = {"trace_id": "task-7"}
    with start_diagnostics(tmp_path, "DEBUG", context_provider=lambda: context) as rt:
        try:
            raise RuntimeError("TOP_SECRET source title and token")
        except RuntimeError:
            LOG.exception(
                "TOP_SECRET should not pass as a generic exception message",
                extra={
                    "event": "pipeline.stage.failed",
                    "context": {
                        "token": "TOP_SECRET", "request_id": "request-1",
                        "source_language": "TOP_SECRET",
                    },
                },
            )
        emit("pipeline.stage.success")
        assert rt.flush()
        rows = read_file(rt)
        assert rows[0]["schema_version"] == 1
        assert rows[0]["trace_id"] == "task-7"
        assert rows[0]["request_id"] == "request-1"
        assert rows[0]["source_language"] == "other"
        assert rows[0]["error"][0]["type"] == "RuntimeError"
        assert rows[0]["error"][0]["frames"]
        assert rows[1]["message"] == "Hoàn tất bước xử lý"
        assert "TOP_SECRET" not in str(rt.read_since(0).records)
        assert "TOP_SECRET" not in str(rows)
    assert "TOP_SECRET" not in capsys.readouterr().err


def test_rotation_and_session_isolation(tmp_path):
    with start_diagnostics(tmp_path, "DEBUG", segment_bytes=500) as first:
        with start_diagnostics(tmp_path, "DEBUG", segment_bytes=500) as second:
            for _ in range(20):
                emit("runtime.test")
            assert first.flush() and second.flush()
            assert first.session_dir != second.session_dir
            for runtime in (first, second):
                logs = list(runtime.session_dir.glob("*.jsonl*"))
                assert 2 <= len(logs) <= 4
                assert all(path.stat().st_size <= 500 for path in logs)


def test_backpressure_and_unwritable_sink(tmp_path, capsys, monkeypatch):
    bad_dir = tmp_path / "file"
    bad_dir.write_text("exists")
    started, release = Event(), Event()
    with start_diagnostics(bad_dir, "DEBUG", queue_size=5, reserved=2) as rt:
        original = rt._write

        def hold_first(record):
            if record.event == "runtime.hold":
                started.set()
                assert release.wait(3)
            original(record)

        monkeypatch.setattr(rt, "_write", hold_first)
        emit("runtime.hold")
        assert started.wait(2)
        try:
            for _ in range(20):
                emit("runtime.debug", level=logging.DEBUG)
            emit("runtime.important", level=logging.ERROR)
        finally:
            release.set()
        assert rt.flush()
        events = {row.event for row in rt.read_since(0).records}
        assert {"diagnostics.file_unavailable", "diagnostics.queue_overflow"} <= events
        assert "runtime.important" in events
        assert "runtime.important" in capsys.readouterr().err


def test_ring_cursor_reports_gap(tmp_path):
    with start_diagnostics(tmp_path, "INFO", ring_size=3) as rt:
        for _ in range(5):
            emit("runtime.test")
        assert rt.flush()
        batch = rt.read_since(0, limit=2)
        assert [row.seq for row in batch.records] == [3, 4]
        assert batch.dropped == 2
        assert rt.read_since(batch.next_seq).records[0].seq == 5


def test_close_does_not_wait_on_blocked_terminal_after_timeout(tmp_path, monkeypatch):
    rt = start_diagnostics(tmp_path, "DEBUG")
    writing, release, finished = Event(), Event(), Event()

    def blocked(_):
        writing.set()
        release.wait(8)

    def close():
        rt.close()
        finished.set()

    monkeypatch.setattr(rt, "_terminal", blocked)
    emit("runtime.test")
    assert writing.wait(2)
    closer = Thread(target=close)
    closer.start()
    try:
        assert finished.wait(3)
        assert any(row.event == "diagnostics.drain_timeout" for row in rt.read_since(0).records)
    finally:
        release.set()
        closer.join(2)


def test_retention_leaves_unrecognized_folders_alone(tmp_path):
    unrelated = tmp_path / "session-not-owned-by-nelmantrans"
    unrelated.mkdir()
    marker = unrelated / ".closed"
    marker.touch()
    os.utime(marker, (1, 1))
    data = unrelated / "nelmantrans.jsonl"
    data.write_bytes(b"other data")
    with start_diagnostics(tmp_path, "DEBUG"):
        assert data.read_bytes() == b"other data"
