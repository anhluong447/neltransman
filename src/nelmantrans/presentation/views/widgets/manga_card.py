"""MangaDex-inspired Fluent CardWidget displaying cover thumbnail, title, and language pill."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QMouseEvent, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout
from qfluentwidgets import BodyLabel, CaptionLabel, CardWidget

from nelmantrans.domain.catalog_models import MangaSeries
from nelmantrans.presentation.theme import set_secondary_text, style_with_palette
from nelmantrans.presentation.views.widgets.cover_loader import AsyncCoverLoader


class MangaCoverCard(CardWidget):
    """Clickable manga card with 2:3 cover preview, title, and origin language tag."""

    series_selected = Signal(str)

    def __init__(
        self,
        series: MangaSeries,
        cover_loader: AsyncCoverLoader,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.series_id = series.series_id
        self._cover_url = series.cover_url
        self.setFixedSize(184, 312)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        self.cover_label = QLabel(self)
        self.cover_label.setFixedSize(164, 224)
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        style_with_palette(
            self.cover_label, lambda palette: (
                f"QLabel {{ background-color: {palette.elevated_bg}; border-radius: 6px; "
                f"color: {palette.text_muted}; font-size: 28px; font-weight: 700; }}"
            ),
        )
        initial = series.title[:1].upper() if series.title else "M"
        self.cover_label.setText(initial)

        self.title_label = BodyLabel(series.title, self)
        self.title_label.setWordWrap(True)
        self.title_label.setMaximumHeight(38)

        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        lang_pill = CaptionLabel(series.original_language.upper() or "?", self)
        style_with_palette(
            lang_pill, lambda palette: (
                f"QLabel {{ background-color: {palette.accent}; color: {palette.on_accent}; "
                "padding: 1px 6px; border-radius: 4px; font-weight: 600; }"
            ),
        )
        status_txt = series.status.capitalize() if series.status else ""
        status_lbl = CaptionLabel(status_txt, self)
        set_secondary_text(status_lbl)
        meta_row.addWidget(lang_pill)
        meta_row.addStretch(1)
        meta_row.addWidget(status_lbl)

        layout.addWidget(self.cover_label)
        layout.addWidget(self.title_label)
        layout.addLayout(meta_row)

        if self._cover_url:
            cover_loader.cover_loaded.connect(self._on_cover_loaded)
            cached = cover_loader.get_or_fetch(self._cover_url)
            if cached is not None:
                self._apply_pixmap(cached)

    def _on_cover_loaded(self, url: str, pixmap: QPixmap) -> None:
        if url == self._cover_url:
            self._apply_pixmap(pixmap)

    def _apply_pixmap(self, pixmap: QPixmap) -> None:
        scaled = pixmap.scaled(
            self.cover_label.size(),
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.cover_label.setPixmap(scaled)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self.series_selected.emit(self.series_id)
