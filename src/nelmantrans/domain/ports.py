"""Domain boundary ports (interfaces) implemented by infrastructure adapters."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from nelmantrans.domain.catalog_models import (
    CatalogQuery,
    ChapterInfo,
    MangaSeries,
    ReadingProgress,
)
from nelmantrans.domain.models import (
    BubbleInstance,
    DetectedBox,
    DetectedRegion,
    GlossaryEntry,
    OcrTranslationInput,
    PageOcrResult,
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
    detector_fingerprint: str = ""
    regions: tuple[DetectedRegion, ...] = ()


class TextDetectorPort(Protocol):
    """Detects manga text boxes and produces an optional pixel mask."""

    def detect(self, image_bytes: bytes) -> DetectionOutput: ...


class BubbleDetectorPort(Protocol):
    """Segments non-overlapping speech-bubble ownership masks for detected text units."""

    def detect_bubbles(
        self,
        image_bytes: bytes,
        text_boxes: tuple[DetectedBox, ...],
        text_mask_png_bytes: bytes | None = None,
    ) -> tuple[BubbleInstance, ...]: ...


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


class MangaCatalogPort(Protocol):
    """Fetches remote manga metadata, chapter feeds, and page images."""

    def search_manga(self, query: CatalogQuery) -> tuple[MangaSeries, ...]: ...

    def get_manga_detail(self, series_id: str) -> MangaSeries: ...

    def get_chapter_feed(
        self,
        series_id: str,
        *,
        languages: tuple[str, ...] = (),
        limit: int = 100,
        offset: int = 0,
        include_external: bool = False,
    ) -> tuple[ChapterInfo, ...]: ...

    def get_chapter_info(self, series_id: str, chapter_id: str) -> ChapterInfo: ...

    def get_chapter_page_urls(
        self, chapter_id: str, *, is_cancelled: Callable[[], bool] | None = None,
    ) -> tuple[str, ...]: ...

    def fetch_image(
        self, url: str, *, is_cancelled: Callable[[], bool] | None = None,
    ) -> bytes: ...


class LibraryRepositoryPort(Protocol):
    """Persists bookmarked manga series and per-series reading history."""

    def save_bookmark(self, series: MangaSeries) -> None: ...

    def remove_bookmark(self, series_id: str) -> None: ...

    def list_bookmarks(self) -> tuple[MangaSeries, ...]: ...

    def is_bookmarked(self, series_id: str) -> bool: ...

    def save_reading_progress(self, progress: ReadingProgress) -> None: ...

    def get_reading_progress(self, series_id: str) -> ReadingProgress | None: ...

    def list_reading_history(self, limit: int = 50) -> tuple[ReadingProgress, ...]: ...

    def count_cached_pages(self, page_hashes: tuple[str, ...]) -> int: ...


class OcrPort(Protocol):
    """Recognizes source-language text across detected regions of a manga page."""

    @property
    def ocr_fingerprint(self) -> str: ...

    def recognize_page(
        self,
        image_bytes: bytes,
        regions: tuple[DetectedRegion, ...],
        *,
        page_hash: str = "",
        source_language: str = "auto",
        reading_direction: str = "rtl",
        is_cancelled: Callable[[], bool] | None = None,
    ) -> PageOcrResult: ...


class OcrCachePort(Protocol):
    """Caches page OCR results keyed by page + detector + OCR fingerprints."""

    def get_ocr(
        self,
        page_hash: str,
        *,
        detector_fingerprint: str,
        ocr_fingerprint: str,
        source_language: str,
    ) -> PageOcrResult | None: ...

    def save_ocr(
        self,
        result: PageOcrResult,
        *,
        detector_fingerprint: str,
        source_language: str,
    ) -> None: ...


class TextTranslatorPort(Protocol):
    """Translates OCR-extracted text regions into structured Vietnamese output."""

    def translate_regions(
        self,
        items: tuple[OcrTranslationInput, ...],
        context: TranslationContext,
        page_hash: str,
        *,
        high_quality: bool = False,
    ) -> PageTranslationResult: ...
