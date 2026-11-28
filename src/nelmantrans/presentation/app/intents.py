"""Immutable MVI intents for app-wide navigation, MangaDex catalog, and library actions."""

from __future__ import annotations

from dataclasses import dataclass

from nelmantrans.application.catalog_use_cases import MangaDetailResult
from nelmantrans.domain.catalog_models import (
    CatalogQuery,
    ChapterInfo,
    MangaSeries,
    ReadingProgress,
)
from nelmantrans.presentation.app.state import AppScreen, AppSettings


@dataclass(frozen=True)
class NavigateScreenIntent:
    screen: AppScreen


@dataclass(frozen=True)
class SearchMangaIntent:
    query: CatalogQuery


@dataclass(frozen=True)
class ExploreLoadedIntent:
    items: tuple[MangaSeries, ...]


@dataclass(frozen=True)
class ExploreFailedIntent:
    error: str


@dataclass(frozen=True)
class OpenMangaDetailIntent:
    series_id: str


@dataclass(frozen=True)
class DetailLoadedIntent:
    detail: MangaDetailResult


@dataclass(frozen=True)
class DetailFailedIntent:
    error: str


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


@dataclass(frozen=True)
class RemoteChapterLoadedIntent:
    chapter: ChapterInfo
    page_images: tuple[bytes, ...]
    initial_index: int = 0


@dataclass(frozen=True)
class RemoteChapterFailedIntent:
    error: str


@dataclass(frozen=True)
class SaveReadingProgressIntent:
    progress: ReadingProgress


@dataclass(frozen=True)
class UpdateSettingsIntent:
    settings: AppSettings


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
    | SaveReadingProgressIntent
    | UpdateSettingsIntent
    | BackFromReaderIntent
    | NextChapterIntent
    | PrevChapterIntent
    | ClearErrorIntent
)
