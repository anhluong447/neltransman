"""One-shot side effects emitted by the pure reader reducer."""

from __future__ import annotations

from dataclasses import dataclass

from nelmantrans.application.dtos import JobPriority
from nelmantrans.domain.models import GlossaryEntry


@dataclass(frozen=True)
class SwitchChapterSchedulerEffect:
    chapter_id: str
    chapter_generation: int = 0


@dataclass(frozen=True)
class PromotePagesEffect:
    chapter_id: str
    chapter_generation: int
    pages: tuple[tuple[int, int], ...]  # (page_index, generation)


@dataclass(frozen=True)
class TranslatePageEffect:
    page_index: int
    page_hash: str
    series_id: str
    series_title: str
    chapter_id: str
    chapter_label: str
    source_language: str
    reading_direction: str
    recent_lines: tuple[str, ...]
    priority: JobPriority
    generation: int = 1
    force_retranslate: bool = False
    high_quality: bool = False
    chapter_generation: int = 0


@dataclass(frozen=True)
class TranslateBatchEffect:
    pages: tuple[tuple[int, str, int], ...]  # (page_index, page_hash, generation)
    series_id: str
    series_title: str
    chapter_id: str
    chapter_label: str
    source_language: str
    reading_direction: str
    recent_lines: tuple[str, ...]
    priority: JobPriority
    force_retranslate: bool = False
    high_quality: bool = False
    chapter_generation: int = 0


@dataclass(frozen=True)
class EditBoxEffect:
    page_index: int
    page_hash: str
    box_id: int
    new_vi_text: str
    reading_direction: str = "rtl"
    chapter_id: str = ""
    generation: int = 0
    chapter_generation: int = 0


@dataclass(frozen=True)
class UpsertGlossaryEffect:
    series_id: str
    entry: GlossaryEntry
    chapter_generation: int = 0


@dataclass(frozen=True)
class LoadGlossaryEffect:
    series_id: str
    chapter_generation: int = 0


@dataclass(frozen=True)
class ShowToastEffect:
    message: str


type ReaderEffect = (
    SwitchChapterSchedulerEffect
    | PromotePagesEffect
    | TranslatePageEffect
    | TranslateBatchEffect
    | EditBoxEffect
    | UpsertGlossaryEffect
    | LoadGlossaryEffect
    | ShowToastEffect
)
