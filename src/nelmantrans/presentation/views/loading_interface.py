"""Chapter download and first translation batch progress."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    IndeterminateProgressRing,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    StrongBodyLabel,
    TitleLabel,
)

from nelmantrans.presentation.app.intents import CancelChapterLoadingIntent
from nelmantrans.presentation.app.state import AppScreen, AppState
from nelmantrans.presentation.app.store import AppStore
from nelmantrans.presentation.theme import ThemePalette, set_secondary_text, style_with_palette

_CENTER = Qt.AlignmentFlag.AlignCenter
_STAGES = (
    ("resolve", "Tìm chương"),
    ("download", "Tải ảnh"),
    ("translate", "Phân tích và dịch"),
)


def _panel_style(palette: ThemePalette) -> str:
    return (
        f"#loadingInterface {{ background: {palette.canvas_bg}; }}"
        f"#loadingPanel {{ background: {palette.card_bg}; "
        f"border: 1px solid {palette.border_subtle}; border-radius: 20px; }}"
        "#loadingMark { border-radius: 21px; font-size: 24px; font-weight: 700; }"
        f"QLabel[stage] {{ color: {palette.text_secondary}; background: {palette.elevated_bg}; "
        "border-radius: 12px; padding: 6px 10px; }"
        f"#loadingMark, QLabel[stage='active'] {{ color: {palette.on_accent}; "
        f"background: {palette.accent}; }}"
        f"QLabel[stage='done'] {{ color: {palette.accent}; }}"
    )


class LoadingInterface(QWidget):
    """Focused preparation screen with the active stage and completed batch pages."""

    def __init__(
        self,
        app_store: AppStore,
        parent=None,
        *,
        on_retry: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("loadingInterface")
        self._store = app_store
        self._can_retry = on_retry is not None

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 24, 18, 24)
        root.addStretch(1)

        card = QFrame(self)
        card.setObjectName("loadingPanel")
        card.setMaximumWidth(620)
        style_with_palette(self, _panel_style)
        box = QVBoxLayout(card)
        box.setContentsMargins(26, 28, 26, 28)
        box.setSpacing(12)

        self.mark_label = StrongBodyLabel("◇", card)
        self.mark_label.setObjectName("loadingMark")
        self.mark_label.setAlignment(_CENTER)
        self.mark_label.setFixedSize(58, 58)
        box.addWidget(self.mark_label, alignment=_CENTER)

        self.title_label = TitleLabel("Đang chuẩn bị chương truyện", card)
        self.title_label.setAlignment(_CENTER)
        self.title_label.setWordWrap(True)
        box.addWidget(self.title_label)

        self.series_label = StrongBodyLabel("", card)
        self.series_label.setAlignment(_CENTER)
        self.series_label.setWordWrap(True)
        box.addWidget(self.series_label)

        self.stage_label = BodyLabel("", card)
        self.stage_label.setAlignment(_CENTER)
        self.stage_label.setWordWrap(True)
        self.stage_label.setTextFormat(Qt.TextFormat.PlainText)
        set_secondary_text(self.stage_label)
        box.addWidget(self.stage_label)

        self.progress_bar = ProgressBar(card)
        self.progress_bar.setFixedHeight(8)
        self.progress_bar.setAccessibleName("Số trang đã xử lý trong lượt dịch đầu")
        box.addWidget(self.progress_bar)

        self.count_label = CaptionLabel("", card)
        self.count_label.setAlignment(_CENTER)
        set_secondary_text(self.count_label)
        box.addWidget(self.count_label)

        pipeline = QHBoxLayout()
        pipeline.setSpacing(8)
        pipeline.addStretch(1)
        self._stage_indicators = []
        for _, text in _STAGES:
            label = CaptionLabel(text, card)
            label.setAlignment(_CENTER)
            label.setProperty("stage", "pending")
            self._stage_indicators.append(label)
            pipeline.addWidget(label)
        pipeline.addStretch(1)
        box.addLayout(pipeline)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.ring = IndeterminateProgressRing(card)
        self.ring.setFixedSize(22, 22)
        buttons.addWidget(self.ring)
        self.cancel_btn = PushButton("Hủy tải chương", card)
        self.cancel_btn.clicked.connect(
            lambda: self._store.dispatch(CancelChapterLoadingIntent())
        )
        buttons.addWidget(self.cancel_btn)
        self.retry_btn = PrimaryPushButton("Thử tải lại", card)
        self.retry_btn.hide()
        if on_retry is not None:
            self.retry_btn.clicked.connect(on_retry)
        buttons.addWidget(self.retry_btn)
        buttons.addStretch(1)
        box.addLayout(buttons)

        centered = QHBoxLayout()
        centered.addStretch(1)
        centered.addWidget(card, 4)
        centered.addStretch(1)
        root.addLayout(centered)
        root.addStretch(1)

    def render_state(self, state: AppState) -> None:
        phase = state.loading_phase
        failed = state.screen == AppScreen.LOADING and phase == "error"
        translating = phase == "translate"
        self.mark_label.setText("!" if failed else "◇")
        title = "Không tải được chương" if failed else "Đang chuẩn bị chương truyện"
        self.title_label.setText(title)
        self.series_label.setText(state.loading_title)
        self.series_label.setVisible(bool(state.loading_title))
        self.stage_label.setText(
            state.loading_error if failed else state.loading_stage or "Đang mở chương…"
        )

        total = max(1, state.loading_total)
        done = max(0, min(total, state.loading_done))
        self.progress_bar.setMaximum(total)
        self.progress_bar.setValue(done)
        self.progress_bar.setVisible(translating)
        self.count_label.setVisible(translating)
        self.count_label.setText(f"Đã xử lý {done} / {total} trang trong lượt đầu")
        self.ring.setVisible(state.chapter_loading and not translating)
        self.cancel_btn.setText("Quay lại" if failed else "Hủy tải chương")
        self.retry_btn.setVisible(failed and self._can_retry)

        current = next((i for i, (key, _) in enumerate(_STAGES) if key == phase), -1)
        indicators = zip(self._stage_indicators, _STAGES, strict=True)
        for index, (label, (_, text)) in enumerate(indicators):
            status = "done" if index < current else "active" if index == current else "pending"
            if label.property("stage") == status:
                continue
            label.setProperty("stage", status)
            label.setText(f"✓ {text}" if status == "done" else text)
            label.style().unpolish(label)
            label.style().polish(label)
