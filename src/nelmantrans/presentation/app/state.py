"""Immutable MVI state definitions for the MangaDex desktop application shell."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from nelmantrans.application.catalog_use_cases import MangaDetailResult
from nelmantrans.domain.catalog_models import (
    CatalogQuery,
    ChapterInfo,
    MangaSeries,
    ReadingProgress,
)


class AppScreen(StrEnum):
    """Top-level navigation routes inside the FluentWindow shell."""

    EXPLORE = "explore"
    LIBRARY = "library"
    HISTORY = "history"
    DETAIL = "detail"
    LOADING = "loading"
    READER = "reader"
    SETTINGS = "settings"


class ThemeMode(StrEnum):
    DREAM = "dream"
    NIGHT = "night"

    @classmethod
    def from_saved(cls, raw: str | None) -> ThemeMode:
        return cls.NIGHT if raw == cls.NIGHT else cls.DREAM


@dataclass(frozen=True)
class AppSettings:
    """User-configurable runtime preferences."""

    default_source_language: str = "all"
    prefer_high_quality: bool = False
    default_reader_mode: str = "single"
    theme_mode: ThemeMode = ThemeMode.DREAM
    default_reading_direction: str = "auto"
    reduce_motion: bool = False
    translation_backend: str = "ocr_gemini_api"
    reader_gate_size: int = 1
    ocr_gemini_batch_size: int = 3


@dataclass(frozen=True)
class ChapterRequest:
    chapter: ChapterInfo
    initial_index: int
    series: MangaSeries | None


@dataclass(frozen=True)
class AppState:
    """Single immutable state tree driving navigation, catalog, detail, and library views."""

    screen: AppScreen = AppScreen.EXPLORE
    previous_screen: AppScreen = AppScreen.EXPLORE
    query: CatalogQuery = CatalogQuery()
    explore_items: tuple[MangaSeries, ...] = ()
    explore_loading: bool = False
    explore_error: str = ""
    search_request_id: int = 0
    selected_detail: MangaDetailResult | None = None
    detail_loading: bool = False
    detail_request_id: int = 0
    detail_series_id: str = ""
    detail_language_filter: str = ""
    chapter_loading: bool = False
    chapter_request_id: int = 0
    loading_title: str = ""
    loading_stage: str = ""
    loading_phase: str = ""
    loading_error: str = ""
    loading_done: int = 0
    loading_total: int = 0
    loading_request: ChapterRequest | None = None
    loading_resume: ReadingProgress | None = None
    active_series: MangaSeries | None = None
    active_chapter: ChapterInfo | None = None
    active_chapter_list: tuple[ChapterInfo, ...] = ()
    series_direction_override: str = ""
    bookmarks: tuple[MangaSeries, ...] = ()
    history: tuple[ReadingProgress, ...] = ()
    settings: AppSettings = AppSettings()
    last_error: str = ""
