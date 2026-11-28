"""Thread-safe asynchronous cover thumbnail loader with in-memory QPixmap cache."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QPixmap


class AsyncCoverLoader(QObject):
    """Fetches cover images in a background pool and emits QPixmaps on the Qt main thread."""

    cover_loaded = Signal(str, QPixmap)

    def __init__(
        self,
        fetcher: Callable[[str], bytes],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._fetcher = fetcher
        self._cache: dict[str, QPixmap] = {}
        self._inflight: set[str] = set()
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="cover_fetch")
        self._bytes_ready = _CoverBytesRelay(self)
        self._bytes_ready.ready.connect(self._on_bytes_ready)
        self._closed = False

    def get_or_fetch(self, url: str) -> QPixmap | None:
        if not url or self._closed:
            return None
        cached = self._cache.get(url)
        if cached is not None:
            return cached
        if url in self._inflight:
            return None
        self._inflight.add(url)

        def _load() -> None:
            if self._closed:
                return
            try:
                raw = self._fetcher(url)
            except Exception:
                raw = b""
            if not self._closed:
                self._bytes_ready.ready.emit(url, raw)

        self._pool.submit(_load)
        return None

    def _on_bytes_ready(self, url: str, raw: bytes) -> None:
        if self._closed:
            return
        self._inflight.discard(url)
        if not raw:
            return
        pix = QPixmap()
        if pix.loadFromData(raw):
            if len(self._cache) > 256:
                self._cache.clear()
            self._cache[url] = pix
            self.cover_loaded.emit(url, pix)

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._pool.shutdown(wait=True, cancel_futures=True)


class _CoverBytesRelay(QObject):
    ready = Signal(str, bytes)
