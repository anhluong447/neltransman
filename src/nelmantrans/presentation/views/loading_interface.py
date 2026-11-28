"""Loading screen displayed while downloading and preparing the initial 5-page batch."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    IndeterminateProgressRing,
    ProgressBar,
    PushButton,
    StrongBodyLabel,
    TitleLabel,
)

from nelmantrans.presentation.app.intents import CancelChapterLoadingIntent
from nelmantrans.presentation.app.state import AppState
from nelmantrans.presentation.app.store import AppStore
from nelmantrans.presentation.theme import PALETTE


class LoadingInterface(QWidget):
    """Focused progress screen for preparing the initial 5-page translated batch."""

    def __init__(self, app_store: AppStore, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("loadingInterface")
        self._store = app_store

        root = QVBoxLayout(self)
        root.setContentsMargins(36, 36, 36, 36)
        root.addStretch(1)

        card = CardWidget(self)
        card.setMaximumWidth(560)
        card.setMinimumWidth(420)
        box = QVBoxLayout(card)
        box.setContentsMargins(28, 26, 28, 26)
        box.setSpacing(14)

        head_row = QHBoxLayout()
        head_row.setSpacing(12)
        self.ring = IndeterminateProgressRing(card)
        self.ring.setFixedSize(28, 28)
        self.title_label = TitleLabel("Đang chuẩn bị chương truyện", card)
        self.title_label.setWordWrap(True)
        head_row.addWidget(self.ring)
        head_row.addWidget(self.title_label, 1)
        box.addLayout(head_row)

        self.series_label = StrongBodyLabel("", card)
        self.series_label.setWordWrap(True)
        box.addWidget(self.series_label)

        self.stage_label = BodyLabel("Đang tải và xử lý 5 trang đầu tiên...", card)
        self.stage_label.setWordWrap(True)
        self.stage_label.setStyleSheet(f"color: {PALETTE.text_secondary};")
        box.addWidget(self.stage_label)

        self.progress_bar = ProgressBar(card)
        self.progress_bar.setMinimum(0)
        self.progress_bar.setMaximum(5)
        self.progress_bar.setValue(0)
        box.addWidget(self.progress_bar)

        self.count_label = CaptionLabel("0 / 5 trang", card)
        self.count_label.setStyleSheet(f"color: {PALETTE.text_secondary};")
        box.addWidget(self.count_label)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.cancel_btn = PushButton("◀ Hủy và quay lại", card)
        self.cancel_btn.clicked.connect(
            lambda: self._store.dispatch(CancelChapterLoadingIntent())
        )
        btn_row.addWidget(self.cancel_btn)
        box.addLayout(btn_row)

        root.addWidget(card, alignment=Qt.AlignmentFlag.AlignCenter)
        root.addStretch(1)

    def render_state(self, state: AppState) -> None:
        self.series_label.setText(state.loading_title or "Đang mở chương...")
        self.stage_label.setText(
            state.loading_stage or "Đang tải trang và áp bản dịch tiếng Việt..."
        )
        total = max(1, state.loading_total)
        done = max(0, min(total, state.loading_done))
        self.progress_bar.setMaximum(total)
        self.progress_bar.setValue(done)
        self.count_label.setText(f"{done} / {total} trang đầu đã sẵn sàng")
