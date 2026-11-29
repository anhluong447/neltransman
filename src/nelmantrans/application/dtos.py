"""Application layer DTOs for page translation and scheduling."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import IntEnum

from nelmantrans.domain.models import PageTranslationResult
from nelmantrans.domain.ports import DetectionOutput


class JobPriority(IntEnum):
    """Scheduling priorities (smaller value executes first)."""

    HIGH = 0
    PREFETCH = 10


@dataclass(frozen=True)
class PageInput:
    """Input payload describing a single manga page to detect, translate, and render."""

    series_id: str
    series_title: str
    chapter_id: str
    chapter_label: str
    page_index: int
    image_bytes: bytes
    page_hash: str = ""
    source_language: str = "auto"
    reading_direction: str = "rtl"
    recent_lines: tuple[str, ...] = ()
    trace_id: str = ""
    generation: int = 0
    chapter_generation: int = 0
    is_cancelled: Callable[[], bool] | None = field(default=None, repr=False, compare=False)

    def resolved_hash(self) -> str:
        return self.page_hash or hashlib.sha256(self.image_bytes).hexdigest()


@dataclass(frozen=True)
class TranslatedPageArtifact:
    """Complete output artifact produced by translation/re-render use cases."""

    page_hash: str
    rendered_image_bytes: bytes
    detection: DetectionOutput
    translation: PageTranslationResult
    from_cache: bool = False
