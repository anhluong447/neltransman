"""Thread-safe byte-capped LRU image buffer kept outside immutable MVI ReaderState."""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from pathlib import Path
from tempfile import TemporaryDirectory

from nelmantrans.application.diagnostic_context import log_event

_LOG = logging.getLogger(__name__)


class PageImageStore:
    """Stores original and translated page bytes off-state under a strict byte budget."""

    def __init__(self, max_bytes: int = 128 * 1024 * 1024, *, spill: bool = False) -> None:
        self._max_bytes = max(65_536, int(max_bytes))
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, str], bytes] = OrderedDict()
        self._current_bytes = 0
        self._spill = spill
        self._directory: TemporaryDirectory[str] | None = None
        self._spilled: dict[tuple[str, str], Path] = {}
        self._next_file = 0

    def _write_spill(self, key: tuple[str, str], data: bytes) -> None:
        if not self._spill:
            return
        try:
            if self._directory is None:
                self._directory = TemporaryDirectory(prefix="nelmantrans-pages-")
            path = self._spilled.get(key)
            if path is None:
                path = Path(self._directory.name) / str(self._next_file)
                self._next_file += 1
            path.write_bytes(data)
            self._spilled[key] = path
        except OSError:
            self._spilled.pop(key, None)
            log_event(_LOG, "reader.image_spill.failed", level=logging.ERROR, operation="write")

    def _put(self, kind: str, page_hash: str, data: bytes) -> None:
        if not page_hash or not data:
            return
        key = (kind, page_hash)
        size = len(data)
        with self._lock:
            prev = self._entries.pop(key, None)
            if prev is not None:
                self._current_bytes -= len(prev)

            if size > self._max_bytes:
                self._write_spill(key, data)
                return

            # Evict oldest entries until byte budget can accommodate the new payload.
            while self._entries and self._current_bytes + size > self._max_bytes:
                evicted_key, evicted = self._entries.popitem(last=False)
                self._write_spill(evicted_key, evicted)
                self._current_bytes -= len(evicted)

            self._entries[key] = data
            self._current_bytes += size

    def _get(self, kind: str, page_hash: str) -> bytes | None:
        if not page_hash:
            return None
        key = (kind, page_hash)
        with self._lock:
            val = self._entries.get(key)
            if val is not None:
                self._entries.move_to_end(key)
                return val
            path = self._spilled.get(key)
            if path is not None:
                try:
                    return path.read_bytes()
                except OSError:
                    log_event(
                        _LOG, "reader.image_spill.failed", level=logging.ERROR, operation="read"
                    )
            return None

    def put_original(self, page_hash: str, data: bytes) -> None:
        self._put("orig", page_hash, data)

    def get_original(self, page_hash: str) -> bytes | None:
        return self._get("orig", page_hash)

    def put_translated(self, page_hash: str, data: bytes) -> None:
        self._put("trans", page_hash, data)

    def get_translated(self, page_hash: str) -> bytes | None:
        return self._get("trans", page_hash)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._current_bytes = 0
            self._spilled.clear()
            self._next_file = 0
            if self._directory is not None:
                try:
                    self._directory.cleanup()
                except OSError:
                    log_event(
                        _LOG, "reader.image_spill.failed", level=logging.WARNING, operation="clear"
                    )
                finally:
                    self._directory = None
