"""Immutable MVI intents for app-wide navigation, MangaDex catalog, and library actions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nelmantrans.application.catalog_use_cases import MangaDetailResult
from nelmantrans.domain.catalog_models import (
    CatalogQuery,
    ChapterInfo,
    MangaSeries,
    ReadingProgress,
)
from nelmantrans.presentation.app.state import AppScreen, AppSettings, ThemeMode


@dataclass(frozen=True)
class NavigateScreenIntent:
    screen: AppScreen


@dataclass(frozen=True)
class SearchMangaIntent:
    query: CatalogQuery


@dataclass(frozen=True)
class ExploreLoadedIntent:
    items: tuple[MangaSeries, ...]
    request_id: int = 0


@dataclass(frozen=True)
class ExploreFailedIntent:
    error: str
    request_id: int = 0


@dataclass(frozen=True)
class OpenMangaDetailIntent:
    series_id: str


@dataclass(frozen=True)
class DetailLoadedIntent:
    detail: MangaDetailResult
    request_id: int = 0
    direction_override: str = ""


@dataclass(frozen=True)
class DetailFailedIntent:
    error: str
    request_id: int = 0


@dataclass(frozen=True)
class FilterDetailLanguageIntent:
    language: str


@dataclass(frozen=True)
class ToggleBookmarkIntent:
    series: MangaSeries


@dataclass(frozen=True)
class BookmarkUpdatedIntent:
    series_id: str
    bookmarked: bool


@dataclass(frozen=True)
class RefreshLibraryIntent:
    pass


@dataclass(frozen=True)
class LibraryLoadedIntent:
    bookmarks: tuple[MangaSeries, ...]
    history: tuple[ReadingProgress, ...]


@dataclass(frozen=True)
class OpenRemoteChapterIntent:
    chapter: ChapterInfo
    initial_index: int = 0
    series: MangaSeries | None = None


@dataclass(frozen=True)
class RemoteChapterLoadedIntent:
    chapter: ChapterInfo
    page_images: tuple[bytes, ...]
    initial_index: int = 0
    series: MangaSeries | None = None
    request_id: int = 0
    page_errors: tuple[tuple[int, str], ...] = ()
    pre_translated: tuple[tuple[int, Any], ...] = ()


@dataclass(frozen=True)
class UpdateChapterLoadingIntent:
    stage: str
    done: int = 0
    total: int = 0
    request_id: int = 0
    phase: str = ""


@dataclass(frozen=True)
class CancelChapterLoadingIntent:
    pass


@dataclass(frozen=True)
class RetryChapterLoadingIntent:
    pass


@dataclass(frozen=True)
class ResumeReadingIntent:
    progress: ReadingProgress


@dataclass(frozen=True)
class ReadingProgressResolvedIntent:
    detail: MangaDetailResult
    direction_override: str
    request_id: int


@dataclass(frozen=True)
class RemoteChapterFailedIntent:
    error: str
    request_id: int = 0


@dataclass(frozen=True)
class SaveReadingProgressIntent:
    progress: ReadingProgress


@dataclass(frozen=True)
class UpdateSettingsIntent:
    settings: AppSettings


@dataclass(frozen=True)
class SetThemeModeIntent:
    theme_mode: ThemeMode


@dataclass(frozen=True)
class SetSeriesReadingDirectionIntent:
    series_id: str
    direction: str


@dataclass(frozen=True)
class SeriesDirectionLoadedIntent:
    series_id: str
    direction: str


@dataclass(frozen=True)
class BackFromReaderIntent:
    pass


@dataclass(frozen=True)
class NextChapterIntent:
    pass


@dataclass(frozen=True)
class PrevChapterIntent:
    pass


@dataclass(frozen=True)
class SyncBridgeChapterIntent:
    series: MangaSeries
    chapter: ChapterInfo
    chapters: tuple[ChapterInfo, ...]
    page_images: tuple[bytes, ...]
    initial_index: int = 0


@dataclass(frozen=True)
class ClearErrorIntent:
    pass


type AppIntent = (
    NavigateScreenIntent
    | SearchMangaIntent
    | ExploreLoadedIntent
    | ExploreFailedIntent
    | OpenMangaDetailIntent
    | DetailLoadedIntent
    | DetailFailedIntent
    | FilterDetailLanguageIntent
    | ToggleBookmarkIntent
    | BookmarkUpdatedIntent
    | RefreshLibraryIntent
    | LibraryLoadedIntent
    | OpenRemoteChapterIntent
    | RemoteChapterLoadedIntent
    | RemoteChapterFailedIntent
    | UpdateChapterLoadingIntent
    | CancelChapterLoadingIntent
    | RetryChapterLoadingIntent
    | ResumeReadingIntent
    | ReadingProgressResolvedIntent
    | SaveReadingProgressIntent
    | UpdateSettingsIntent
    | SetThemeModeIntent
    | BackFromReaderIntent
    | NextChapterIntent
    | PrevChapterIntent
    | SetSeriesReadingDirectionIntent
    | SeriesDirectionLoadedIntent
    | SyncBridgeChapterIntent
    | ClearErrorIntent
)
