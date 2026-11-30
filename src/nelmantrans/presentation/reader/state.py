"""Immutable MVI state definitions for the manga reader presentation layer."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from enum import StrEnum
from io import BytesIO

from PIL import Image

from nelmantrans.domain.models import DetectedBox, GlossaryEntry, TranslatedBox


class ReaderMode(StrEnum):
    """Display layout modes supported by the reader."""

    SINGLE = "single"
    DOUBLE = "double"
    LONG_STRIP = "long_strip"


class PageStatus(StrEnum):
    """Translation lifecycle status of a single page in the reader."""

    IDLE = "idle"
    TRANSLATING = "translating"
    READY = "ready"
    ERROR = "error"


@dataclass(frozen=True)
class PageViewModel:
    """Immutable UI view-model for one manga page (image buffers live in PageImageStore)."""

    page_index: int
    page_hash: str
    has_translated: bool = False
    detected_boxes: tuple[DetectedBox, ...] = ()
    image_size: tuple[int, int] = (0, 0)
    boxes: tuple[TranslatedBox, ...] = ()
    status: PageStatus = PageStatus.IDLE
    from_cache: bool = False
    warnings: tuple[str, ...] = ()
    error_message: str = ""
    generation: int = 0
    original_size: tuple[int, int] = (0, 0)

    @classmethod
    def from_raw(cls, page_index: int, raw_bytes: bytes) -> PageViewModel:
        try:
            with Image.open(BytesIO(raw_bytes)) as image:
                size = image.size
        except (OSError, ValueError, Image.DecompressionBombError):
            size = (0, 0)
        return cls(
            page_index=page_index,
            original_size=size,
            page_hash=hashlib.sha256(raw_bytes).hexdigest(),
        )


@dataclass(frozen=True)
class ReaderState:
    """Single immutable state tree rendered by the reader view."""

    series_id: str = ""
    series_title: str = "NelManTrans"
    chapter_id: str = ""
    chapter_label: str = ""
    chapter_generation: int = 0
    source_language: str = "auto"
    reading_direction: str = "rtl"
    prefer_high_quality: bool = False
    pages: tuple[PageViewModel, ...] = ()
    current_index: int = 0
    mode: ReaderMode = ReaderMode.SINGLE
    peek_original: bool = False
    sidebar_open: bool = False
    fullscreen: bool = True
    glossary: tuple[GlossaryEntry, ...] = ()
    chapter_summary: str = ""
    toast_message: str = ""
    original_selected: bool = False
    display_direction: str | None = None
    focus_mode: bool = False
    batch_size: int = 5

    @property
    def viewing_original(self) -> bool:
        return self.original_selected or self.peek_original

    @property
    def page_direction(self) -> str:
        return self.display_direction or self.reading_direction.strip().lower()

    @property
    def total_pages(self) -> int:
        return len(self.pages)

    @property
    def can_advance(self) -> bool:
        step = 2 if self.mode == ReaderMode.DOUBLE else 1
        return self.current_index + step < self.total_pages

    @property
    def current_page(self) -> PageViewModel | None:
        if 0 <= self.current_index < len(self.pages):
            return self.pages[self.current_index]
        return None

    @property
    def visible_pages(self) -> tuple[PageViewModel, ...]:
        if not self.pages:
            return ()
        if self.mode == ReaderMode.LONG_STRIP:
            return self.pages
        if self.mode == ReaderMode.DOUBLE:
            end = min(len(self.pages), self.current_index + 2)
            return self.pages[self.current_index : end]
        page = self.current_page
        return (page,) if page is not None else ()

    def with_page(self, index: int, updated: PageViewModel) -> ReaderState:
        if not (0 <= index < len(self.pages)):
            return self
        new_pages = list(self.pages)
        new_pages[index] = updated
        return replace(self, pages=tuple(new_pages))
