"""One-shot side effects emitted by the pure reader reducer."""

from __future__ import annotations

from dataclasses import dataclass

from nelmantrans.application.dtos import JobPriority, PageInput
from nelmantrans.domain.models import GlossaryEntry


@dataclass(frozen=True)
class SwitchChapterSchedulerEffect:
    chapter_id: str


@dataclass(frozen=True)
class TranslatePageEffect:
    page_index: int
    page: PageInput
    priority: JobPriority
    force_retranslate: bool = False
    high_quality: bool = False


@dataclass(frozen=True)
class EditBoxEffect:
    page_index: int
    page_hash: str
    original_bytes: bytes
    box_id: int
    new_vi_text: str


@dataclass(frozen=True)
class UpsertGlossaryEffect:
    series_id: str
    entry: GlossaryEntry


@dataclass(frozen=True)
class LoadGlossaryEffect:
    series_id: str


@dataclass(frozen=True)
class ShowToastEffect:
    message: str


type ReaderEffect = (
    SwitchChapterSchedulerEffect
    | TranslatePageEffect
    | EditBoxEffect
    | UpsertGlossaryEffect
    | LoadGlossaryEffect
    | ShowToastEffect
)
