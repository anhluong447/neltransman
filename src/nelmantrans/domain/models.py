"""Pure domain entities and value objects for manga translation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum


class TextBoxType(StrEnum):
    """Semantic category of a detected text region."""

    DIALOGUE = "dialogue"
    SFX = "sfx"
    NARRATION = "narration"
    UNKNOWN = "unknown"


class GlossaryCategory(StrEnum):
    """Category of a persistent series glossary entry."""

    CHARACTER = "character"
    TERM = "term"
    PLACE = "place"
    OTHER = "other"


@dataclass(frozen=True)
class BoundingBox:
    """Axis-aligned pixel bounding box in original image coordinates."""

    x: int
    y: int
    width: int
    height: int

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise ValueError(f"BoundingBox dimensions must be positive: {self}")

    @property
    def x2(self) -> int:
        return self.x + self.width

    @property
    def y2(self) -> int:
        return self.y + self.height

    @property
    def center_x(self) -> float:
        return self.x + self.width / 2.0

    @property
    def center_y(self) -> float:
        return self.y + self.height / 2.0


@dataclass(frozen=True)
class DetectedBox:
    """A text region detected locally before translation."""

    id: int
    bbox: BoundingBox
    box_type: TextBoxType = TextBoxType.UNKNOWN
    is_vertical: bool = True
    confidence: float = 1.0


@dataclass(frozen=True)
class TranslatedBox:
    """A translated text region paired with its original reading-order ID."""

    id: int
    box_type: TextBoxType
    src: str
    vi: str


@dataclass(frozen=True)
class GlossaryEntry:
    """Consistent series-level term/character translation rule."""

    src: str
    vi: str
    category: GlossaryCategory = GlossaryCategory.OTHER
    note: str = ""
    origin: str = "llm"


@dataclass(frozen=True)
class TranslationContext:
    """Bounded contextual window passed to the translator for a single page."""

    series_id: str
    series_title: str
    chapter_id: str
    chapter_label: str
    page_index: int
    source_language: str = "auto"
    reading_direction: str = "rtl"
    glossary: tuple[GlossaryEntry, ...] = ()
    chapter_summary: str = ""
    recent_lines: tuple[str, ...] = ()
    is_cancelled: Callable[[], bool] | None = field(default=None, repr=False, compare=False)
    generation: int = 0


@dataclass(frozen=True)
class PageTranslationResult:
    """Structured translation output produced for a single manga page."""

    page_hash: str
    boxes: tuple[TranslatedBox, ...] = ()
    summary: str = ""
    glossary_updates: tuple[GlossaryEntry, ...] = ()
    model_used: str = ""
    warnings: tuple[str, ...] = field(default_factory=tuple)
    pipeline_version: int = 1
    model_tier: str = "live"
    source_language: str = "auto"
    reading_direction: str = "rtl"
    status: str = "complete"
    backend: str = "agy_cli"


class TranslationBackend(StrEnum):
    """Supported translation execution backends."""

    AGY_CLI = "agy_cli"
    OCR_GEMINI_API = "ocr_gemini_api"


@dataclass(frozen=True)
class OcrTranslationInput:
    """Single OCR-extracted region handed to a text-only translator."""

    box_id: int
    region_id: str
    src: str
    box_type: TextBoxType = TextBoxType.DIALOGUE


@dataclass(frozen=True)
class BatchOcrPageInput:
    """Single page of OCR-extracted regions bundled into a multi-page text-batch call."""

    page_index: int
    page_hash: str
    items: tuple[OcrTranslationInput, ...]


@dataclass(frozen=True)
class BatchTranslationItem:
    """Single page entry bundled into a multi-page batch translation command."""

    page_index: int
    page_hash: str
    annotated_image_path: str
    boxes: tuple[DetectedBox, ...]
    generation: int = 0


@dataclass(frozen=True)
class MaskArtifact:
    """Encoded binary mask cropped to its bounding box in original page coordinates."""

    bbox: BoundingBox
    mask_png_bytes: bytes


@dataclass(frozen=True)
class BubbleInstance:
    """A locally segmented speech-bubble interior owned by a single dialogue unit."""

    bubble_id: str
    bbox: BoundingBox
    mask: MaskArtifact | None = None
    is_dark: bool = False
    confidence: float = 1.0
    is_closed: bool = True
    interior_art_ratio: float = 0.0


@dataclass(frozen=True)
class DetectedRegion:
    """Unified dialogue/free-text unit fusing text geometry and bubble ownership."""

    region_id: str
    reading_order: int
    text_boxes: tuple[BoundingBox, ...]
    bubble_bbox: BoundingBox | None = None
    text_mask: MaskArtifact | None = None
    bubble_mask: MaskArtifact | None = None
    box_type: TextBoxType = TextBoxType.UNKNOWN
    is_vertical: bool = True
    confidence: float = 1.0
    geometry_status: str = "reliable"
    panel_id: int | None = None

    @property
    def primary_bbox(self) -> BoundingBox:
        if self.text_boxes:
            x1 = min(b.x for b in self.text_boxes)
            y1 = min(b.y for b in self.text_boxes)
            x2 = max(b.x2 for b in self.text_boxes)
            y2 = max(b.y2 for b in self.text_boxes)
            return BoundingBox(x=x1, y=y1, width=x2 - x1, height=y2 - y1)
        if self.bubble_bbox is not None:
            return self.bubble_bbox
        raise ValueError(f"DetectedRegion {self.region_id} has neither text_boxes nor bubble_bbox")


@dataclass(frozen=True)
class OcrSegment:
    """Single OCR text line/word segment with pixel-space bounding box and angle."""

    text: str
    bbox: BoundingBox
    rotation_rad: float = 0.0
    writing_direction: int = 0  # 0=LTR, 1=RTL, 2=TTB (vertical)
    confidence: float = 1.0


@dataclass(frozen=True)
class RegionOcrResult:
    """OCR text assembled for a single DetectedRegion."""

    region_id: str
    raw_text: str
    detected_language: str = ""
    status: str = "ok"  # "ok" | "empty" | "failed"
    segments: tuple[OcrSegment, ...] = ()


@dataclass(frozen=True)
class PageOcrResult:
    """Complete OCR output for a manga page keyed to a detector + OCR fingerprint."""

    page_hash: str
    ocr_fingerprint: str
    detected_language: str = ""
    regions: tuple[RegionOcrResult, ...] = ()
    raw_segments: tuple[OcrSegment, ...] = ()
