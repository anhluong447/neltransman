"""Floating progress toast shown while the text-detector model downloads on first run."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject
from qfluentwidgets import StateToolTip

_MB = 1024 * 1024


class _ReanchorOnResize(QObject):
    def __init__(self, toast: ModelDownloadToast) -> None:
        super().__init__(toast.widget)
        self._toast = toast

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Resize:
            self._toast.reanchor()
        return False


class ModelDownloadToast:
    """Thin wrapper over StateToolTip; text formatting lives here, I/O stays in composition."""

    def __init__(self, parent) -> None:
        self.widget = StateToolTip("Đang tải model nhận diện chữ", "0%", parent)
        self._tip = self.widget
        self.content_text = "0%"
        self._last_percent = -1
        parent.installEventFilter(_ReanchorOnResize(self))

    def reanchor(self) -> None:
        parent = self.widget.parentWidget()
        if parent is not None:
            self.widget.move(max(0, parent.width() - self.widget.width() - 24), 50)

    def show(self) -> None:
        self.reanchor()
        self.widget.show()
        self.widget.raise_()

    def _set(self, text: str) -> None:
        self.content_text = text
        self._tip.setContent(text)
        self.widget.adjustSize()
        self.reanchor()

    def set_progress(self, done: int, total: int) -> None:
        if total <= 0:
            self._set("0%")
            return
        percent = min(100, done * 100 // total)
        if percent == self._last_percent:
            return
        self._last_percent = percent
        self._set(f"{percent}% · {done // _MB}/{total // _MB} MB")

    def finish(self) -> None:
        self._set("Đã tải xong, sẵn sàng dịch.")
        self._tip.setState(True)

    def close(self) -> None:
        self._tip.close()
