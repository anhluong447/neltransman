"""Application use cases for remote MangaDex catalog browsing and library state."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import dataclass, field, replace

from nelmantrans.application.diagnostic_context import bind_diagnostic_context, log_event
from nelmantrans.domain.catalog_models import (
    CatalogQuery,
    ChapterInfo,
    MangaSeries,
    ReadingProgress,
)
from nelmantrans.domain.ports import LibraryRepositoryPort, MangaCatalogPort


@dataclass(frozen=True)
class MangaDetailResult:
    """Bundled manga metadata, chapter feed, bookmark flag, and resume progress."""

    series: MangaSeries
    chapters: tuple[ChapterInfo, ...]
    is_bookmarked: bool
    progress: ReadingProgress | None


@dataclass(frozen=True)
class LoadedRemoteChapter:
    """Downloaded raw page images, metadata, and per-page failures ready for the MVI reader."""

    chapter: ChapterInfo
    page_images: tuple[bytes, ...]
    page_errors: dict[int, str] = field(default_factory=dict)


class SearchMangaUseCase:
    """Search or browse popular/latest manga from MangaCatalogPort."""

    def __init__(self, catalog: MangaCatalogPort) -> None:
        self._catalog = catalog

    def execute(self, query: CatalogQuery) -> tuple[MangaSeries, ...]:
        return self._catalog.search_manga(query)


class GetMangaDetailUseCase:
    """Load manga details, chapter feed, bookmark state, and saved reading progress."""

    def __init__(self, catalog: MangaCatalogPort, library_repo: LibraryRepositoryPort) -> None:
        self._catalog = catalog
        self._library_repo = library_repo

    def execute(
        self,
        series_id: str,
        *,
        languages: tuple[str, ...] = (),
    ) -> MangaDetailResult:
        series = self._catalog.get_manga_detail(series_id)
        chapters = self._catalog.get_chapter_feed(
            series_id, languages=languages, include_external=True,
        )
        is_bookmarked = self._library_repo.is_bookmarked(series_id)
        progress = self._library_repo.get_reading_progress(series_id)
        return MangaDetailResult(
            series=series,
            chapters=chapters,
            is_bookmarked=is_bookmarked,
            progress=progress,
        )

    def execute_for_resume(self, progress: ReadingProgress) -> MangaDetailResult:
        detail = self.execute(progress.series_id)
        if any(chapter.chapter_id == progress.chapter_id for chapter in detail.chapters):
            return detail
        chapter = self._catalog.get_chapter_info(progress.series_id, progress.chapter_id)
        return replace(detail, chapters=(*detail.chapters, chapter))


_LOG = logging.getLogger(__name__)


class LoadRemoteChapterUseCase:
    """Resolve MangaDex@Home page URLs and download page images concurrently."""

    def __init__(self, catalog: MangaCatalogPort, *, max_workers: int = 4) -> None:
        self._catalog = catalog
        self._max_workers = max(1, max_workers)

    def execute(
        self,
        chapter: ChapterInfo,
        *,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> LoadedRemoteChapter:
        if chapter.external_url.strip():
            raise ValueError(
                f"Chapter {chapter.display_label} is hosted on an external site: "
                f"{chapter.external_url}"
            )
        def check_active() -> None:
            if is_cancelled is not None and is_cancelled():
                raise CancelledError()

        def await_result[T](future: Future[T]) -> T:
            if is_cancelled is not None:
                while not future.done():
                    check_active()
                    wait((future,), timeout=0.05)
                check_active()
            return future.result()

        def get_urls() -> tuple[str, ...]:
            check_active()
            return self._catalog.get_chapter_page_urls(
                chapter.chapter_id, is_cancelled=is_cancelled,
            )

        fallback_lock = threading.Lock()
        fallback_urls: tuple[str, ...] | None = None

        def _get_fallback_url(idx: int) -> str | None:
            nonlocal fallback_urls
            with fallback_lock:
                check_active()
                if fallback_urls is None:
                    try:
                        fallback_urls = get_urls()
                    except CancelledError:
                        raise
                    except Exception:
                        fallback_urls = ()
            if fallback_urls and idx < len(fallback_urls):
                return fallback_urls[idx]
            return None

        def _fetch_one(idx: int, url: str) -> tuple[bytes, str | None]:
            last_exc: Exception | None = None
            for attempt in range(2):
                check_active()
                try:
                    return self._catalog.fetch_image(url, is_cancelled=is_cancelled), None
                except CancelledError:
                    raise
                except Exception as exc:
                    last_exc = exc
                    log_event(
                        _LOG, "catalog.page.fetch_failed", level=logging.WARNING,
                        page_index=idx, attempt=attempt + 1, reason=type(exc).__name__,
                    )
                    if attempt == 0:
                        continue
            fb = _get_fallback_url(idx)
            if fb and fb != url:
                check_active()
                log_event(_LOG, "catalog.page.fallback", page_index=idx)
                try:
                    return self._catalog.fetch_image(fb, is_cancelled=is_cancelled), None
                except CancelledError:
                    raise
                except Exception as exc:
                    last_exc = exc
            return b"", str(last_exc or "Unknown page download error")

        def _fetch_traced(idx: int, url: str) -> tuple[bytes, str | None]:
            with bind_diagnostic_context(page_index=idx, chapter_id=chapter.chapter_id):
                return _fetch_one(idx, url)

        check_active()
        pool = ThreadPoolExecutor(max_workers=self._max_workers, thread_name_prefix="chapter_http")
        cancelled = False
        try:
            urls = await_result(pool.submit(copy_context().run, get_urls))
            if not urls:
                raise ValueError(
                    f"No readable pages returned for chapter {chapter.display_label}"
                )
            futures = [
                pool.submit(copy_context().run, _fetch_traced, index, url)
                for index, url in enumerate(urls)
            ]
            outcomes = [await_result(future) for future in futures]
        except CancelledError:
            cancelled = True
            raise
        finally:
            # Running synchronous requests close on response/timeout. Release the app worker
            # immediately and discard the remaining work when this chapter is abandoned.
            pool.shutdown(wait=not cancelled, cancel_futures=True)

        images = tuple(img for img, _ in outcomes)
        errors = {idx: err for idx, (_, err) in enumerate(outcomes) if err is not None}
        if errors and not any(images):
            raise RuntimeError(f"Failed downloading chapter pages: {next(iter(errors.values()))}")

        return LoadedRemoteChapter(chapter=chapter, page_images=images, page_errors=errors)


class ManageLibraryUseCase:
    """Manage series bookmarks and per-series reading history."""

    def __init__(self, library_repo: LibraryRepositoryPort) -> None:
        self._repo = library_repo

    def toggle_bookmark(self, series: MangaSeries) -> bool:
        if self._repo.is_bookmarked(series.series_id):
            self._repo.remove_bookmark(series.series_id)
            return False
        self._repo.save_bookmark(series)
        return True

    def is_bookmarked(self, series_id: str) -> bool:
        return self._repo.is_bookmarked(series_id)

    def list_bookmarks(self) -> tuple[MangaSeries, ...]:
        return self._repo.list_bookmarks()

    def save_progress(self, progress: ReadingProgress) -> None:
        self._repo.save_reading_progress(progress)

    def get_progress(self, series_id: str) -> ReadingProgress | None:
        return self._repo.get_reading_progress(series_id)

    def list_history(self, limit: int = 50) -> tuple[ReadingProgress, ...]:
        return self._repo.list_reading_history(limit=limit)
