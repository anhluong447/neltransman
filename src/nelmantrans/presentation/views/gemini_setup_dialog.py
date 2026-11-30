"""First-run / settings dialog for pasting Gemini API keys (keys never enter AppState)."""

from __future__ import annotations

import re
from collections.abc import Callable

from qfluentwidgets import BodyLabel, MessageBoxBase, PlainTextEdit, SubtitleLabel

_KEY_SPLIT_RE = re.compile(r"[\s,;]+")

AI_STUDIO_URL = "https://aistudio.google.com/apikey"


def parse_api_keys(text: str) -> tuple[str, ...]:
    """Split pasted text on commas/semicolons/whitespace; drop blanks and duplicates, keep order."""
    return tuple(dict.fromkeys(part for part in _KEY_SPLIT_RE.split(text) if part))


class GeminiSetupDialog(MessageBoxBase):
    """Collect one or more Gemini API keys and hand them to the composition callback."""

    def __init__(self, parent, on_submit: Callable[[tuple[str, ...]], None]) -> None:
        super().__init__(parent)
        self._on_submit = on_submit
        self.title_label = SubtitleLabel("Bắt đầu với Gemini API", self.widget)
        self.body_label = BodyLabel(self.widget)
        self.body_label.setWordWrap(True)
        self.body_label.setOpenExternalLinks(True)
        self.body_label.setText(
            "NelManTrans dịch truyện bằng Gemini API. Tạo key miễn phí tại "
            f'<a href="{AI_STUDIO_URL}">{AI_STUDIO_URL}</a> rồi dán vào ô bên dưới '
            "(nhiều key: mỗi dòng một key, app sẽ tự xoay vòng khi hết quota).<br><br>"
            "Key chỉ lưu trong file .env trên máy này. Người dùng nâng cao có thể chọn "
            "Antigravity CLI trong Cài đặt → Dịch."
        )
        self.keys_edit = PlainTextEdit(self.widget)
        self.keys_edit.setPlaceholderText("AIza...")
        self.keys_edit.setFixedHeight(96)
        self.keys_edit.textChanged.connect(self._sync_submit_enabled)

        self.viewLayout.addWidget(self.title_label)
        self.viewLayout.addWidget(self.body_label)
        self.viewLayout.addWidget(self.keys_edit)
        self.widget.setMinimumWidth(520)

        self.yesButton.setText("Lưu và kiểm tra")
        self.cancelButton.setText("Để sau")
        self._sync_submit_enabled()

    def _keys(self) -> tuple[str, ...]:
        return parse_api_keys(self.keys_edit.toPlainText())

    def _sync_submit_enabled(self) -> None:
        self.yesButton.setEnabled(bool(self._keys()))

    def validate(self) -> bool:
        keys = self._keys()
        if not keys:
            return False
        self._on_submit(keys)
        return True
