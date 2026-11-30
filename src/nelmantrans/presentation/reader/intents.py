"""Immutable MVI intents representing user actions and async translation events."""

from __future__ import annotations

from dataclasses import dataclass

from nelmantrans.application.dtos import TranslatedPageArtifact
from nelmantrans.domain.models import GlossaryEntry
from nelmantrans.presentation.reader.state import ReaderMode


@dataclass(frozen=True)
class LoadChapterIntent:
    series_id: str
    series_title: str
    chapter_id: str
    chapter_label: str
    page_images: tuple[bytes, ...]
    initial_index: int = 0
    source_language: str = "auto"
    reading_direction: str = "rtl"
    glossary: tuple[GlossaryEntry, ...] = ()
    chapter_summary: str = ""
    prefer_high_quality: bool | None = None
    page_errors: tuple[tuple[int, str], ...] = ()
    pre_translated: tuple[tuple[int, TranslatedPageArtifact], ...] = ()
    batch_size: int | None = None


@dataclass(frozen=True)
class UnloadChapterIntent:
    pass


@dataclass(frozen=True)
class NavigateToPageIntent:
    page_index: int


@dataclass(frozen=True)
class NextPageIntent:
    pass


@dataclass(frozen=True)
class PrevPageIntent:
    pass


@dataclass(frozen=True)
class SetPeekOriginalIntent:
    peeking: bool


@dataclass(frozen=True)
class ToggleOriginalIntent:
    pass


@dataclass(frozen=True)
class SetDisplayDirectionIntent:
    direction: str


@dataclass(frozen=True)
class ToggleFocusModeIntent:
    pass


@dataclass(frozen=True)
class ToggleSidebarIntent:
    pass


@dataclass(frozen=True)
class ToggleFullscreenIntent:
    pass


@dataclass(frozen=True)
class SwitchModeIntent:
    mode: ReaderMode


@dataclass(frozen=True)
class RetranslateCurrentPageIntent:
    pass


@dataclass(frozen=True)
class RetranslatePageIntent:
    page_index: int


@dataclass(frozen=True)
class SetPreferHighQualityIntent:
    prefer_high_quality: bool


@dataclass(frozen=True)
class SetBatchSizeIntent:
    batch_size: int


@dataclass(frozen=True)
class EditBoxIntent:
    page_index: int
    box_id: int
    new_vi_text: str


@dataclass(frozen=True)
class UpsertGlossaryIntent:
    entry: GlossaryEntry


@dataclass(frozen=True)
class PageTranslationCompletedIntent:
    page_index: int
    artifact: TranslatedPageArtifact
    chapter_id: str = ""
    generation: int = 0
    chapter_generation: int = 0


@dataclass(frozen=True)
class PageTranslationFailedIntent:
    page_index: int
    error: str
    chapter_id: str = ""
    generation: int = 0
    chapter_generation: int = 0


@dataclass(frozen=True)
class GlossaryLoadedIntent:
    entries: tuple[GlossaryEntry, ...]
    chapter_generation: int = 0


@dataclass(frozen=True)
class DismissToastIntent:
    pass


type ReaderIntent = (
    LoadChapterIntent
    | UnloadChapterIntent
    | NavigateToPageIntent
    | NextPageIntent
    | PrevPageIntent
    | SetPeekOriginalIntent
    | ToggleOriginalIntent
    | SetDisplayDirectionIntent
    | ToggleFocusModeIntent
    | ToggleSidebarIntent
    | ToggleFullscreenIntent
    | SwitchModeIntent
    | RetranslateCurrentPageIntent
    | RetranslatePageIntent
    | SetPreferHighQualityIntent
    | SetBatchSizeIntent
    | EditBoxIntent
    | UpsertGlossaryIntent
    | PageTranslationCompletedIntent
    | PageTranslationFailedIntent
    | GlossaryLoadedIntent
    | DismissToastIntent
)
