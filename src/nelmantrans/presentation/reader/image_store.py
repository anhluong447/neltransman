"""Thread-safe byte-capped LRU image buffer kept outside immutable MVI ReaderState."""

from __future__ import annotations

import threading
from collections import OrderedDict


class PageImageStore:
    """Stores original and translated page bytes off-state under a strict byte budget."""

    def __init__(self, max_bytes: int = 128 * 1024 * 1024) -> None:
        self._max_bytes = max(65_536, int(max_bytes))
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, str], bytes] = OrderedDict()
        self._current_bytes = 0

    def _put(self, kind: str, page_hash: str, data: bytes) -> None:
        if not page_hash or not data:
            return
        key = (kind, page_hash)
        size = len(data)
        with self._lock:
            prev = self._entries.pop(key, None)
            if prev is not None:
                self._current_bytes -= len(prev)

            # Evict oldest entries until byte budget can accommodate the new payload.
            while self._entries and self._current_bytes + size > self._max_bytes:
                _, evicted = self._entries.popitem(last=False)
                self._current_bytes -= len(evicted)

            if size <= self._max_bytes:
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
