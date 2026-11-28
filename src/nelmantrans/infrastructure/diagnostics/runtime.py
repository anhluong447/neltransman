"""Non-blocking log collection for terminal, JSON Lines and the diagnostics UI."""

from __future__ import annotations

import logging
import re
import shutil
import sys
from collections import Counter, deque
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path
from threading import Condition, Lock, Thread
from time import time
from types import TracebackType
from typing import BinaryIO
from uuid import uuid4

from nelmantrans.infrastructure.diagnostics.records import (
    DiagnosticRecord,
    LogBatch,
    normalize_record,
)

_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR"}
_RECORD_LEVELS = logging.getLevelNamesMapping()
_LOGGERS = ("nelmantrans", "uvicorn", "httpx")
_LEVEL_LOCK = Lock()
_SAVED_LEVELS: dict[str, int] = {}
_SAVED_PROPAGATION: dict[str, bool] = {}
_SEGMENT_NAMES = ("nelmantrans.jsonl", *(f"nelmantrans.jsonl.{i}" for i in range(1, 4)))
_SESSION_NAME = re.compile(r"session-\d{8}T\d{6}-[0-9a-f]{32}")


class _DiagnosticsHandler(logging.Handler):
    def __init__(self, runtime: DiagnosticsRuntime) -> None:
        super().__init__()
        self.runtime = runtime

    def emit(self, record: logging.LogRecord) -> None:
        if hasattr(record, "event") or record.levelno >= logging.WARNING:
            self.runtime.enqueue(record)


def _refresh_logger_level(logger: logging.Logger) -> None:
    levels = [h.level for h in logger.handlers if isinstance(h, _DiagnosticsHandler)]
    if levels:
        floor = logging.NOTSET if logger.name == "nelmantrans" else logging.WARNING
        logger.setLevel(max(floor, min(levels)))
    else:
        logger.setLevel(_SAVED_LEVELS.pop(logger.name, logger.level))


class DiagnosticsRuntime:
    def __init__(
        self,
        log_dir: Path,
        level: str,
        *,
        context_provider: Callable[[], Mapping[str, object]] | None,
        queue_size: int,
        reserved: int,
        ring_size: int,
        segment_bytes: int,
    ) -> None:
        if not 0 <= reserved < queue_size or ring_size < 1 or segment_bytes < 256:
            raise ValueError("Invalid diagnostics capacity")
        self.session_id = uuid4().hex
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
        self.session_dir = log_dir / f"session-{stamp}-{self.session_id}"
        self._context_provider = context_provider
        self._queue_size, self._reserved = queue_size, reserved
        self._segment_bytes = segment_bytes
        self._cv = Condition()
        self._files_lock = Lock()
        self._pending: deque[DiagnosticRecord] = deque()
        self._ring: deque[DiagnosticRecord] = deque(maxlen=ring_size)
        self._dropped: Counter[str] = Counter()
        self._dropped_total: Counter[str] = Counter()
        self._busy = False
        self._closing = False
        self._seq = 0
        self._file: BinaryIO | None = None
        self._size = 0
        self.file_available = False
        self._handler = _DiagnosticsHandler(self)
        self._handler.setLevel(self._get_level(level))
        self._open_files(log_dir)
        self._worker = Thread(target=self._run, name="diagnostics_writer", daemon=True)
        self._worker.start()
        with _LEVEL_LOCK:
            for name in _LOGGERS:
                logger = logging.getLogger(name)
                _SAVED_LEVELS.setdefault(name, logger.level)
                _SAVED_PROPAGATION.setdefault(name, logger.propagate)
                logger.propagate = False
                logger.addHandler(self._handler)
                _refresh_logger_level(logger)

    @staticmethod
    def _get_level(level: str) -> int:
        if level not in _LEVELS:
            raise ValueError("Unsupported diagnostics level")
        return logging.getLevelNamesMapping()[level]

    @property
    def level(self) -> str:
        return logging.getLevelName(self._handler.level)

    @property
    def dropped_counts(self) -> dict[str, int]:
        with self._cv:
            return dict(self._dropped_total)

    def set_level(self, level: str) -> None:
        with _LEVEL_LOCK:
            self._handler.setLevel(self._get_level(level))
            for name in _LOGGERS:
                _refresh_logger_level(logging.getLogger(name))
        self._internal("diagnostics.level_changed", logging.WARNING, {"level_name": level})

    def _open_files(self, log_dir: Path) -> None:
        try:
            self.session_dir.mkdir(parents=True)
            self._file = (self.session_dir / "nelmantrans.jsonl").open("wb")
        except OSError as exc:
            self._file_failed(exc)
            return
        self.file_available = True
        try:
            self._prune_closed_sessions(log_dir)
        except OSError:
            self._internal("diagnostics.retention_failed", logging.WARNING)

    @staticmethod
    def _prune_closed_sessions(log_dir: Path) -> None:
        cutoff = time() - 7 * 24 * 60 * 60
        root = log_dir.resolve()
        for folder in log_dir.glob("session-*"):
            if not _SESSION_NAME.fullmatch(folder.name):
                continue
            if folder.is_symlink() or folder.is_junction() or folder.resolve().parent != root:
                continue
            marker = folder / ".closed"
            if not marker.is_file() or marker.is_symlink() or marker.stat().st_mtime >= cutoff:
                continue
            for name in _SEGMENT_NAMES:
                (folder / name).unlink(missing_ok=True)
            marker.unlink()
            try:
                folder.rmdir()
            except OSError:
                # Leave any unrelated files in a user-supplied directory intact.
                pass

    def enqueue(self, record: logging.LogRecord) -> None:
        context = self._context_provider() if self._context_provider else {}
        item = normalize_record(record, self.session_id, context)
        important = record.levelno >= logging.WARNING
        with self._cv:
            if self._closing:
                return
            if len(self._pending) >= self._queue_size - (0 if important else self._reserved):
                if not important or not self._evict_lower_priority(item.level):
                    self._count_drop(item.level)
                    self._cv.notify()
                    return
            self._pending.append(item)
            self._cv.notify()

    def _count_drop(self, level: str) -> None:
        level = level if level in _LEVELS else "ERROR"
        self._dropped[level] += 1
        self._dropped_total[level] += 1

    def _evict_lower_priority(self, level: str) -> bool:
        for index, queued in enumerate(self._pending):
            if _RECORD_LEVELS.get(queued.level, 40) < _RECORD_LEVELS.get(level, 40):
                del self._pending[index]
                self._count_drop(queued.level)
                return True
        return False

    def _make_internal(
        self, event: str, level: int, fields: Mapping[str, object] | None = None
    ) -> DiagnosticRecord:
        record = logging.LogRecord("nelmantrans.diagnostics", level, "", 0, "", (), None)
        record.event = event
        record.context = fields or {}
        return normalize_record(record, self.session_id, {})

    def _internal(
        self, event: str, level: int, fields: Mapping[str, object] | None = None
    ) -> None:
        item = self._make_internal(event, level, fields)
        with self._cv:
            if len(self._pending) < self._queue_size or self._evict_lower_priority(item.level):
                self._pending.append(item)
                self._cv.notify()
            else:
                self._count_drop(item.level)
                self._cv.notify()

    def _run(self) -> None:
        try:
            while (item := self._next()) is not None:
                try:
                    self._write(item)
                finally:
                    with self._cv:
                        self._busy = False
                        self._cv.notify_all()
        finally:
            with self._files_lock:
                if self._file:
                    try:
                        self._file.close()
                    except OSError:
                        self.file_available = False
                if self.file_available:
                    try:
                        (self.session_dir / ".closed").touch()
                    except OSError:
                        pass

    def _next(self) -> DiagnosticRecord | None:
        with self._cv:
            self._cv.wait_for(lambda: self._pending or self._dropped or self._closing)
            if self._pending:
                item = self._pending.popleft()
            elif self._dropped:
                fields = {f"dropped_{key.lower()}": value for key, value in self._dropped.items()}
                self._dropped.clear()
                item = self._make_internal("diagnostics.queue_overflow", logging.WARNING, fields)
            else:
                return None
            self._busy = True
            self._seq += 1
            return replace(item, seq=self._seq)

    def _write(self, item: DiagnosticRecord) -> None:
        with self._cv:
            self._ring.append(item)
        if self.file_available:
            self._write_file(item)
        self._terminal(item)

    def _write_file(self, item: DiagnosticRecord) -> None:
        try:
            line = item.json_line()
            if len(line) > self._segment_bytes:
                line = replace(item, errors=()).json_line()
            with self._files_lock:
                if self._size and self._size + len(line) > self._segment_bytes:
                    self._rotate()
                if self._file:
                    self._file.write(line)
                    self._file.flush()
                    self._size += len(line)
        except OSError as exc:
            self._file_failed(exc)

    def _file_failed(self, exc: OSError) -> None:
        self.file_available = False
        self._internal(
            "diagnostics.file_unavailable", logging.WARNING, {"reason": type(exc).__name__}
        )

    @staticmethod
    def _terminal(item: DiagnosticRecord) -> None:
        stream = sys.stderr
        if stream is None:
            return
        try:
            line = item.terminal_line() + "\n"
            try:
                stream.write(line)
            except UnicodeEncodeError:
                encoding = stream.encoding or "ascii"
                stream.write(line.encode(encoding, "backslashreplace").decode(encoding))
            stream.flush()
        except (OSError, ValueError):
            pass

    def _rotate(self) -> None:
        if self._file:
            self._file.close()
        current = self.session_dir / "nelmantrans.jsonl"
        for index in range(3, 1, -1):
            older = current.with_suffix(f".jsonl.{index - 1}")
            if older.exists():
                older.replace(current.with_suffix(f".jsonl.{index}"))
        current.replace(current.with_suffix(".jsonl.1"))
        self._file = current.open("wb")
        self._size = 0

    def read_since(self, after_seq: int, *, limit: int = 200) -> LogBatch:
        with self._cv:
            if not self._ring:
                return LogBatch((), after_seq)
            missing = max(0, self._ring[0].seq - after_seq - 1)
            rows = tuple(islice((row for row in self._ring if row.seq > after_seq), limit))
            return LogBatch(rows, rows[-1].seq if rows else after_seq, missing)

    def snapshot_segments(self, destination_dir: Path) -> tuple[Path, ...]:
        with self._files_lock:
            paths = [self.session_dir / name for name in _SEGMENT_NAMES]
            paths = [path for path in paths if path.is_file()]
            if paths and self.file_available:
                return tuple(
                    Path(shutil.copyfile(path, destination_dir / path.name)) for path in paths
                )
        # The in-memory ring remains usable when the file sink has failed.
        out = destination_dir / "nelmantrans.jsonl"
        with self._cv:
            rows = tuple(self._ring)
        out.write_bytes(b"".join(row.json_line() for row in rows))
        return (out,)

    def flush(self, timeout_s: float = 2.0) -> bool:
        with self._cv:
            return self._cv.wait_for(
                lambda: not self._pending and not self._dropped and not self._busy, timeout_s
            )

    def close(self) -> None:
        with self._cv:
            if self._closing:
                return
            self._closing = True
            self._cv.notify_all()
        with _LEVEL_LOCK:
            for name in _LOGGERS:
                logger = logging.getLogger(name)
                logger.removeHandler(self._handler)
                _refresh_logger_level(logger)
                if not any(isinstance(h, _DiagnosticsHandler) for h in logger.handlers):
                    logger.propagate = _SAVED_PROPAGATION.pop(name)
        self._worker.join(2.0)
        if self._worker.is_alive():
            # A blocked sink may be the reason for the timeout. Record it without sink I/O.
            item = self._make_internal("diagnostics.drain_timeout", logging.WARNING)
            with self._cv:
                self._seq += 1
                self._ring.append(replace(item, seq=self._seq))
        self._handler.close()

    def __enter__(self) -> DiagnosticsRuntime:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


def start_diagnostics(
    log_dir: Path, level: str, *,
    context_provider: Callable[[], Mapping[str, object]] | None = None,
    queue_size: int = 4096, reserved: int = 512, ring_size: int = 2000,
    segment_bytes: int = 5 * 1024 * 1024,
) -> DiagnosticsRuntime:
    return DiagnosticsRuntime(
        log_dir, level, context_provider=context_provider, queue_size=queue_size,
        reserved=reserved, ring_size=ring_size, segment_bytes=segment_bytes,
    )
