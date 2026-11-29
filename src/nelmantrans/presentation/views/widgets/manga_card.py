"""Cover previews and keyboard-accessible catalog tiles."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QKeyEvent,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtWidgets import QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import isDarkTheme, qconfig

from nelmantrans.domain.catalog_models import MangaSeries
from nelmantrans.presentation.theme import DREAM_PALETTE, NIGHT_PALETTE, style_with_palette
from nelmantrans.presentation.views.widgets.cover_loader import AsyncCoverLoader

_STATUS_LABELS = {
    "ongoing": "Đang phát hành",
    "completed": "Đã hoàn thành",
    "hiatus": "Tạm ngưng",
    "cancelled": "Đã dừng",
}

GENRE_LABELS = {
    "fantasy": "Kỳ ảo",
    "slice of life": "Đời thường",
    "romance": "Lãng mạn",
    "action": "Hành động",
    "adventure": "Phiêu lưu",
    "comedy": "Hài hước",
    "drama": "Tâm lý",
    "mystery": "Bí ẩn",
    "supernatural": "Siêu nhiên",
}


class MangaArtwork(QWidget):
    """Paint a real cover with a rounded crop and a themed missing-cover surface."""

    def __init__(
        self,
        cover_loader: AsyncCoverLoader,
        parent: QWidget,
        *,
        featured: bool = False,
    ) -> None:
        super().__init__(parent)
        self._loader = cover_loader
        self._featured = featured
        self._cover_url = ""
        self._initial = ""
        self._pixmap = QPixmap()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        cover_loader.cover_loaded.connect(self._on_cover_loaded)
        qconfig.themeChangedFinished.connect(self.update)

    def set_cover(self, url: str, title: str) -> None:
        initial = title.lstrip()[:1].upper()
        if url == self._cover_url and initial == self._initial:
            return
        self._cover_url = url
        self._initial = initial
        self._pixmap = self._loader.get_or_fetch(url) or QPixmap()
        self.update()

    def _on_cover_loaded(self, url: str, pixmap: QPixmap) -> None:
        if url == self._cover_url:
            self._pixmap = pixmap
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        palette = NIGHT_PALETTE if isDarkTheme() else DREAM_PALETTE
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        bounds = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = 20 if self._featured else 9
        path = QPainterPath()
        path.addRoundedRect(bounds, radius, radius)
        painter.setClipPath(path)

        wash = QColor(palette.zen_bg if self._featured else palette.elevated_bg)
        accent = QColor(palette.accent)
        accent.setAlpha(48 if self._featured else 29)
        gradient = QLinearGradient(bounds.topLeft(), bounds.bottomRight())
        gradient.setColorAt(0, QColor(palette.elevated_bg))
        gradient.setColorAt(1, accent)
        painter.fillPath(path, wash)
        painter.fillPath(path, gradient)

        if not self._pixmap.isNull():
            image = QRectF(bounds)
            if self._featured:
                image.setLeft(bounds.width() * 0.36)
            self._draw_cover(painter, image)
            if self._featured:
                fade = QLinearGradient(bounds.left(), 0, bounds.right(), 0)
                transparent = QColor(wash)
                transparent.setAlpha(0)
                fade.setColorAt(0.36, wash)
                fade.setColorAt(0.53, wash)
                fade.setColorAt(0.93, transparent)
                painter.fillPath(path, fade)
        elif not self._featured and self._initial:
            font = painter.font()
            font.setPixelSize(max(16, round(bounds.width() * 0.28)))
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor(palette.text_muted))
            painter.drawText(bounds, Qt.AlignmentFlag.AlignCenter, self._initial)

        if self._featured:
            painter.setClipping(False)
            painter.strokePath(path, QColor(palette.border_subtle))

    def _draw_cover(self, painter: QPainter, target: QRectF) -> None:
        width, height = self._pixmap.width(), self._pixmap.height()
        scale = max(target.width() / width, target.height() / height)
        crop_width = target.width() / scale
        crop_height = target.height() / scale
        # In the wide banner, keep the crop near the top of portrait cover art.
        vertical_bias = 0.22 if self._featured else 0.5
        crop = QRectF(
            (width - crop_width) / 2,
            (height - crop_height) * vertical_bias,
            crop_width,
            crop_height,
        )
        painter.drawPixmap(target, self._pixmap, crop)


class ElidedLabel(QLabel):
    """Display a single line while retaining the full text for accessibility and tools."""

    def __init__(self, text: str, parent: QWidget) -> None:
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        bounds = self.contentsRect()
        text = self.fontMetrics().elidedText(
            self.text(), Qt.TextElideMode.ElideRight, bounds.width()
        )
        painter.drawText(bounds, Qt.AlignmentFlag.AlignVCenter, text)


class MangaCoverCard(QPushButton):
    """A cover tile opening the same detail route by mouse, Enter, or Space."""

    series_selected = Signal(str)

    def __init__(
        self,
        series: MangaSeries,
        cover_loader: AsyncCoverLoader,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.series_id = series.series_id
        self.setObjectName("mangaCoverCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(series.title)
        self.setToolTip(series.title)
        self.clicked.connect(lambda: self.series_selected.emit(self.series_id))

        style_with_palette(
            self,
            lambda palette: (
                f"QPushButton#mangaCoverCard {{ background: {palette.card_bg}; "
                f"border: 1px solid {palette.border_subtle}; border-radius: 14px; }}"
                "QPushButton#mangaCoverCard:hover, QPushButton#mangaCoverCard:focus {"
                f"border-color: {palette.accent}; }}"
                f"QPushButton#mangaCoverCard:pressed {{ background: {palette.elevated_bg}; }}"
                f"QLabel#coverLanguage {{ color: {palette.on_accent}; "
                f"background-color: {palette.accent}; border-radius: 8px; padding: 2px 6px; "
                "font-size: 10px; font-weight: 700; }"
                f"QLabel#coverTitle {{ color: {palette.text_primary}; "
                "font-size: 13px; font-weight: 650; }"
                f"QLabel#coverMetadata {{ color: {palette.text_secondary}; font-size: 11px; }}"
            ),
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(7, 7, 7, 9)
        layout.setSpacing(4)
        self.cover_label = MangaArtwork(cover_loader, self)
        self.cover_label.set_cover(series.cover_url, series.title)
        layout.addWidget(self.cover_label)

        if series.original_language:
            cover_overlay = QVBoxLayout(self.cover_label)
            cover_overlay.setContentsMargins(6, 6, 6, 6)
            cover_overlay.addStretch(1)
            language = QLabel(series.original_language.upper(), self.cover_label)
            language.setObjectName("coverLanguage")
            cover_overlay.addWidget(language, alignment=Qt.AlignmentFlag.AlignLeft)

        self.title_label = ElidedLabel(series.title, self)
        self.title_label.setObjectName("coverTitle")
        layout.addWidget(self.title_label)

        genre = next(
            (GENRE_LABELS[tag.casefold()] for tag in series.tags if tag.casefold() in GENRE_LABELS),
            "",
        )
        status = _STATUS_LABELS.get(series.status.casefold(), series.status)
        metadata = " · ".join(part for part in (genre, status) if part)
        meta = ElidedLabel(metadata, self)
        meta.setObjectName("coverMetadata")
        layout.addWidget(meta)
        self.set_card_width(172)

    def set_card_width(self, width: int) -> None:
        cover_height = round((width - 14) / 0.76)
        self.cover_label.setFixedHeight(cover_height)
        self.setFixedSize(width, cover_height + 60)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)
