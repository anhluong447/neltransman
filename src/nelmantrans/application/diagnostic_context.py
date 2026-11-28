"""Thread-local diagnostic correlation for application work."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

_CONTEXT: ContextVar[Mapping[str, object] | None] = ContextVar(
    "nelmantrans_diagnostic_context", default=None
)


def get_diagnostic_context() -> Mapping[str, object]:
    return _CONTEXT.get() or {}


@contextmanager
def bind_diagnostic_context(**fields: str | int) -> Iterator[None]:
    token = _CONTEXT.set({**get_diagnostic_context(), **fields})
    try:
        yield
    finally:
        _CONTEXT.reset(token)


def log_event(
    logger: logging.Logger, event: str, *, level: int = logging.DEBUG,
    exc_info: bool = False, **fields: object,
) -> None:
    logger.log(level, event, extra={"event": event, "context": fields}, exc_info=exc_info)
