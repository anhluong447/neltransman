"""Pure domain models for MangaDex catalog browsing, chapters, and library tracking."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class CatalogSort(StrEnum):
    """Supported MangaDex catalog sort modes."""

    FOLLOWED_DESC = "followedCount"
    LATEST_UPLOAD = "latestUploadedChapter"
    RELEVANCE = "relevance"


class ReadingDirection(StrEnum):
    """Reading order / layout hint derived from publication format."""

    RTL = "rtl"
    LTR = "ltr"


@dataclass(frozen=True)
class CatalogQuery:
    """Search and filter parameters for querying remote manga catalogs."""

    search_text: str = ""
    original_languages: tuple[str, ...] = ()
    status: str = ""
    sort: CatalogSort = CatalogSort.FOLLOWED_DESC
    limit: int = 24
    offset: int = 0


_RTL_LANGUAGES = frozenset({"ja"})


@dataclass(frozen=True)
class MangaSeries:
    """Normalized manga series metadata independent of remote API schema."""

    series_id: str
    title: str
    description: str = ""
    author: str = ""
    status: str = ""
    original_language: str = "ja"
    available_languages: tuple[str, ...] = ()
    cover_url: str = ""
    tags: tuple[str, ...] = ()
    year: int | None = None

    @property
    def default_reading_direction(self) -> ReadingDirection:
        if self.original_language.strip().lower() in _RTL_LANGUAGES:
            return ReadingDirection.RTL
        return ReadingDirection.LTR


@dataclass(frozen=True)
class ChapterInfo:
    """Normalized chapter entry returned by a manga catalog feed."""

    chapter_id: str
    series_id: str
    chapter_number: str
    title: str = ""
    volume: str = ""
    language: str = "ja"
    scanlation_group: str = ""
    pages_count: int = 0
    published_at: str = ""
    external_url: str = ""

    @property
    def display_label(self) -> str:
        num = self.chapter_number.strip() or "?"
        base = f"Ch. {num}"
        if self.title.strip():
            return f"{base} — {self.title.strip()}"
        return base

    @property
    def is_readable(self) -> bool:
        return not self.external_url.strip() and self.pages_count > 0


@dataclass(frozen=True)
class ReadingProgress:
    """Persisted reading position for Continue Reading / History screens."""

    series_id: str
    series_title: str
    chapter_id: str
    chapter_label: str
    page_index: int
    total_pages: int = 0
    cover_url: str = ""
    updated_at: str = ""
