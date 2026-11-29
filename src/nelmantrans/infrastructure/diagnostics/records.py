"""Normalize logging records before they enter any diagnostics sink."""

from __future__ import annotations

import json
import logging
import re
import traceback
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from math import isfinite
from types import MappingProxyType

_ATOM = re.compile(r"^[a-zA-Z0-9_.:+-]{1,96}$", re.ASCII)
_EVENT = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,6}$", re.ASCII)
_TEXT_FIELDS = frozenset({
    "trace_id", "request_id", "chapter_id", "job_id", "component_name", "operation", "outcome",
    "reason", "priority", "model", "model_tier", "effort", "provider", "platform",
    "python_version", "app_version", "route", "target", "cache_status", "source_language",
    "reading_direction", "stage", "intent", "screen", "related_job_id", "level_name", "selection",
    "related_trace_id",
})
_NUMBER_FIELDS = frozenset({
    "page_index", "generation", "chapter_generation", "duration_ms", "queue_wait_ms",
    "attempt", "status_code",
    "retry_delay_ms", "limit", "offset", "total", "page_count", "bytes_count", "box_count",
    "slice_count", "width", "height", "input_tokens", "cached_tokens", "output_tokens",
    "thinking_tokens", "stdout_lines", "stderr_lines", "exit_code", "schema_from", "schema_to",
    "changed_count", "pending_count", "running_count", "dropped_debug", "dropped_info",
    "cli_duration_ms", "inpaint_count",
    "dropped_warning", "dropped_error", "ring_gap", "missing_count", "rendered_count",
})
_BOOL_FIELDS = frozenset({
    "model_present", "cli_present", "bridge_enabled", "from_cache", "force", "high_quality",
    "schema_valid", "cacheable", "session_reused", "partial", "translation_available",
})
_SOURCE_LANGUAGES = frozenset(
    "auto all ar az bg bn ca cs da de el en es es-la et fa fi fr he hi hu id it "
    "ja ja-ro ka kk ko ko-ro lt mn ms my ne nl no pl pt pt-br ro ru sk sl sr sv ta "
    "th tl tr uk ur vi zh zh-hk zh-ro".split()
)
_ENUM_FIELDS = {
    "source_language": _SOURCE_LANGUAGES,
    "reading_direction": frozenset({"rtl", "ltr"}),
    "cache_status": frozenset({
        "hit", "miss", "partial", "bypassed", "incompatible", "memory_hit", "disk_hit",
    }),
}

_MESSAGES = {
    "pipeline.stage.success": "Hoàn tất bước xử lý",
    "diagnostics.file_unavailable": "Không ghi được file log",
    "diagnostics.queue_overflow": "Hàng đợi log đã bỏ bớt sự kiện",
    "diagnostics.drain_timeout": "Hết thời gian chờ ghi log",
    "diagnostics.level_changed": "Đã đổi mức log",
}


@dataclass(frozen=True, slots=True)
class DiagnosticRecord:
    ts: str
    level: str
    component: str
    event: str
    session_id: str
    message: str
    context: Mapping[str, object]
    errors: tuple[Mapping[str, object], ...] = ()
    seq: int = 0

    def json_line(self) -> bytes:
        row = {
            "schema_version": 1, "ts": self.ts, "seq": self.seq, "level": self.level,
            "component": self.component, "event": self.event, "session_id": self.session_id,
            "message": self.message, **self.context,
        }
        if self.errors:
            row["error"] = [dict(error) for error in self.errors]
        return (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")

    def terminal_line(self) -> str:
        fields = " ".join(f"{name}={value}" for name, value in self.context.items())
        stack = ""
        if self.errors:
            stack = " " + " <- ".join(
                f"{error['type']} ({' > '.join(error['frames'])})" for error in self.errors
            )
        return f"{self.ts} {self.level:<8} {self.event} {self.message} {fields}{stack}".rstrip()


@dataclass(frozen=True, slots=True)
class LogBatch:
    records: tuple[DiagnosticRecord, ...]
    next_seq: int
    dropped: int = 0


def log_event(
    logger: logging.Logger, event: str, *, level: int = logging.DEBUG,
    exc_info: bool = False, **fields: object,
) -> None:
    logger.log(level, event, extra={"event": event, "context": fields}, exc_info=exc_info)


def _atom(value: object) -> str | None:
    return value if isinstance(value, str) and _ATOM.fullmatch(value) else None


def _safe_context(fields: Mapping[str, object]) -> Mapping[str, object]:
    safe: dict[str, object] = {}
    for name, value in fields.items():
        if name == "chapter_id" and isinstance(value, str):
            if re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value):
                safe[name] = value.lower()
            elif value:
                safe[name] = sha256(value[:512].encode("utf-8", "replace")).hexdigest()[:16]
        elif name in _ENUM_FIELDS and isinstance(value, str):
            key = value.lower() if len(value) <= 20 else ""
            safe[name] = key if key in _ENUM_FIELDS[name] else "other"
        elif name in _TEXT_FIELDS and (atom := _atom(value)) is not None:
            safe[name] = atom
        elif name in _BOOL_FIELDS and isinstance(value, bool):
            safe[name] = value
        elif name in _NUMBER_FIELDS and isinstance(value, int | float):
            if not isinstance(value, bool) and abs(value) <= 10**15 and isfinite(value):
                safe[name] = value
    return MappingProxyType(safe)


def _safe_exception(record: logging.LogRecord) -> tuple[Mapping[str, object], ...]:
    if not record.exc_info:
        return ()
    exc, tb = record.exc_info[1:]
    seen: set[int] = set()
    result: list[Mapping[str, object]] = []
    while exc is not None and len(result) < 4 and id(exc) not in seen:
        seen.add(id(exc))
        stack = traceback.StackSummary.extract(traceback.walk_tb(tb), lookup_lines=False)
        frames = []
        for frame in stack[-12:]:
            name = frame.filename.replace("\\", "/").rsplit("/", 1)[-1]
            frames.append(f"{_atom(name) or 'module'}:{frame.lineno}:{_atom(frame.name) or 'call'}")
        details: dict[str, object] = {
            "type": _atom(type(exc).__name__) or "Exception", "frames": tuple(frames),
        }
        for attr in ("errno", "winerror", "sqlite_errorcode"):
            value = getattr(exc, attr, None)
            if isinstance(value, int):
                details[attr] = value
        result.append(MappingProxyType(details))
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
        tb = exc.__traceback__ if exc else None
    return tuple(result)


def normalize_record(
    record: logging.LogRecord, session_id: str, context: Mapping[str, object]
) -> DiagnosticRecord:
    raw_event = getattr(record, "event", None)
    event = (
        raw_event
        if isinstance(raw_event, str) and len(raw_event) <= 96 and _EVENT.fullmatch(raw_event)
        else "runtime.dependency_message"
    )
    explicit = getattr(record, "context", None)
    fields = {**context, **explicit} if isinstance(explicit, Mapping) else context
    component = event.split(".", 1)[0]
    return DiagnosticRecord(
        ts=datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
        level=logging.getLevelName(record.levelno),
        component=component,
        event=event,
        session_id=session_id,
        message=_MESSAGES.get(event, event.replace(".", " ").replace("_", " ")),
        context=_safe_context(fields),
        errors=_safe_exception(record),
    )
