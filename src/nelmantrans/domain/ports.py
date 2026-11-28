"""Domain boundary ports (interfaces) implemented by infrastructure adapters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from nelmantrans.domain.models import (
    DetectedBox,
    GlossaryEntry,
    PageTranslationResult,
    TranslatedBox,
    TranslationContext,
)


@dataclass(frozen=True)
class DetectionOutput:
    """Result returned by local text/mask detection on an image."""

    boxes: tuple[DetectedBox, ...]
    mask_png_bytes: bytes | None = None
    image_width: int = 0
    image_height: int = 0


class TextDetectorPort(Protocol):
    """Detects manga text boxes and produces an optional pixel mask."""

    def detect(self, image_bytes: bytes) -> DetectionOutput: ...


class PageTranslatorPort(Protocol):
    """Translates a Set-of-Mark annotated manga page into structured Vietnamese output."""

    def translate_page(
        self,
        annotated_image_path: str,
        boxes: tuple[DetectedBox, ...],
        context: TranslationContext,
        page_hash: str,
        *,
        high_quality: bool = False,
    ) -> PageTranslationResult: ...


class PageRendererPort(Protocol):
    """Renders Vietnamese translations cleanly onto an original manga page."""

    def render_page(
        self,
        original_image_bytes: bytes,
        detected_boxes: tuple[DetectedBox, ...],
        translated_boxes: tuple[TranslatedBox, ...],
        mask_png_bytes: bytes | None = None,
    ) -> bytes: ...


class DetectionCachePort(Protocol):
    """Stores and retrieves local text detection artifacts keyed by raw image SHA-256."""

    def get_detection(self, page_hash: str) -> DetectionOutput | None: ...

    def save_detection(self, page_hash: str, detection: DetectionOutput) -> None: ...


class SomAnnotatorPort(Protocol):
    """Creates a Set-of-Mark annotated image file for VLM translation."""

    def annotate_to_file(
        self,
        image_bytes: bytes,
        boxes: tuple[DetectedBox, ...],
        page_hash: str,
    ) -> str: ...


class TranslationCachePort(Protocol):
    """Stores and retrieves translated page artifacts keyed by raw image SHA-256."""

    def get_translation(self, page_hash: str) -> PageTranslationResult | None: ...

    def save_translation(self, result: PageTranslationResult) -> None: ...


class GlossaryRepositoryPort(Protocol):
    """Persists per-series glossaries and per-chapter rolling summaries."""

    def get_glossary(self, series_id: str) -> tuple[GlossaryEntry, ...]: ...

    def merge_glossary(
        self, series_id: str, updates: tuple[GlossaryEntry, ...]
    ) -> tuple[GlossaryEntry, ...]: ...

    def get_chapter_summary(self, chapter_id: str) -> str: ...

    def save_chapter_summary(self, chapter_id: str, summary: str) -> None: ...
