"""One-shot MVI effects emitted by the pure app reducer."""

from __future__ import annotations

from dataclasses import dataclass

from nelmantrans.domain.catalog_models import (
    CatalogQuery,
    ChapterInfo,
    MangaSeries,
    ReadingProgress,
)


@dataclass(frozen=True)
class RunSearchEffect:
    query: CatalogQuery


@dataclass(frozen=True)
class FetchDetailEffect:
    series_id: str
    languages: tuple[str, ...] = ()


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


@dataclass(frozen=True)
class SaveReadingProgressEffect:
    progress: ReadingProgress


@dataclass(frozen=True)
class DispatchLoadChapterToReaderEffect:
    series: MangaSeries | None
    chapter: ChapterInfo
    page_images: tuple[bytes, ...]
    initial_index: int = 0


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
    | SaveReadingProgressEffect
    | DispatchLoadChapterToReaderEffect
    | ShowInfoBannerEffect
)
