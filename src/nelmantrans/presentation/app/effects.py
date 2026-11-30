"""One-shot MVI effects emitted by the pure app reducer."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nelmantrans.domain.catalog_models import (
    CatalogQuery,
    ChapterInfo,
    MangaSeries,
    ReadingProgress,
)


@dataclass(frozen=True)
class RunSearchEffect:
    query: CatalogQuery
    request_id: int = 0


@dataclass(frozen=True)
class FetchDetailEffect:
    series_id: str
    languages: tuple[str, ...] = ()
    request_id: int = 0


@dataclass(frozen=True)
class ToggleBookmarkEffect:
    series: MangaSeries


@dataclass(frozen=True)
class LoadLibraryAndHistoryEffect:
    pass


@dataclass(frozen=True)
class DownloadChapterEffect:
    chapter: ChapterInfo
    initial_index: int = 0
    series: MangaSeries | None = None
    request_id: int = 0


@dataclass(frozen=True)
class ResolveReadingProgressEffect:
    progress: ReadingProgress
    request_id: int


@dataclass(frozen=True)
class SaveReadingProgressEffect:
    progress: ReadingProgress


@dataclass(frozen=True)
class DispatchLoadChapterToReaderEffect:
    series: MangaSeries | None
    chapter: ChapterInfo
    page_images: tuple[bytes, ...]
    initial_index: int = 0
    reading_direction: str = "rtl"
    prefer_high_quality: bool = False
    fallback_source_language: str = "auto"
    page_errors: tuple[tuple[int, str], ...] = ()
    pre_translated: tuple[tuple[int, Any], ...] = ()


@dataclass(frozen=True)
class CancelChapterPipelineEffect:
    pass


@dataclass(frozen=True)
class UnloadReaderChapterEffect:
    pass


@dataclass(frozen=True)
class SaveSettingsEffect:
    settings: object


@dataclass(frozen=True)
class SaveSeriesDirectionEffect:
    series_id: str
    direction: str


@dataclass(frozen=True)
class ShowInfoBannerEffect:
    level: str  # "info" | "success" | "warning" | "error"
    title: str
    message: str


type AppEffect = (
    RunSearchEffect
    | FetchDetailEffect
    | ToggleBookmarkEffect
    | LoadLibraryAndHistoryEffect
    | DownloadChapterEffect
    | ResolveReadingProgressEffect
    | SaveReadingProgressEffect
    | DispatchLoadChapterToReaderEffect
    | CancelChapterPipelineEffect
    | UnloadReaderChapterEffect
    | SaveSettingsEffect
    | SaveSeriesDirectionEffect
    | ShowInfoBannerEffect
)
