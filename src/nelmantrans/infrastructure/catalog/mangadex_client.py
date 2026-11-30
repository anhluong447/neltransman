"""Direct MangaDex REST API client implementing MangaCatalogPort."""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from PIL import Image

from nelmantrans.domain.catalog_models import CatalogQuery, ChapterInfo, MangaSeries
from nelmantrans.infrastructure.diagnostics.records import log_event

_LOG = logging.getLogger(__name__)


def _check_cancelled(is_cancelled: Callable[[], bool] | None) -> None:
    if is_cancelled is not None and is_cancelled():
        raise CancelledError()


def _pause(delay: float, is_cancelled: Callable[[], bool] | None) -> None:
    if is_cancelled is None:
        time.sleep(delay)
        return
    deadline = time.monotonic() + delay
    while True:
        _check_cancelled(is_cancelled)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.05, remaining))


@dataclass(frozen=True)
class MangaDexClientConfig:
    """Configuration for MangaDex REST API requests and separated cover/page caches."""

    base_url: str = "https://api.mangadex.org"
    uploads_url: str = "https://uploads.mangadex.org"
    user_agent: str = "NelManTrans/0.2 (personal desktop manga reader)"
    timeout_seconds: float = 20.0
    max_requests_per_second: float = 4.0
    max_retries: int = 3
    cache_dir: Path | None = None
    cover_cache_dir: Path | None = None
    max_cover_cache_bytes: int = 200 * 1024 * 1024
    max_page_mem_bytes: int = 128 * 1024 * 1024
    max_image_concurrency: int = 4
    report_at_home: bool = True
    report_url: str = "https://api.mangadex.network/report"
    max_feed_chapters: int = 5000

    @property
    def resolved_cover_dir(self) -> Path | None:
        return self.cover_cache_dir if self.cover_cache_dir is not None else self.cache_dir


def _pick_localized_text(
    mapping: dict[str, Any] | None,
    *,
    preferred: tuple[str, ...] = ("vi", "en", "ja-ro", "ko-ro", "ja", "zh", "ko"),
    fallback: str = "",
) -> str:
    if not isinstance(mapping, dict) or not mapping:
        return fallback
    for key in preferred:
        val = mapping.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for val in mapping.values():
        if isinstance(val, str) and val.strip():
            return val.strip()
    return fallback


def _parse_manga_object(raw: dict[str, Any], uploads_url: str) -> MangaSeries:
    series_id = str(raw.get("id", ""))
    attrs = raw.get("attributes") or {}
    rels = raw.get("relationships") or []

    title = _pick_localized_text(attrs.get("title"), fallback="Untitled")
    if title == "Untitled":
        for alt in attrs.get("altTitles") or ():
            picked = _pick_localized_text(alt)
            if picked:
                title = picked
                break

    description = _pick_localized_text(attrs.get("description"), fallback="")
    author = ""
    cover_filename = ""
    for rel in rels:
        if not isinstance(rel, dict):
            continue
        rel_type = rel.get("type")
        rel_attrs = rel.get("attributes") or {}
        if rel_type == "author" and not author:
            author = str(rel_attrs.get("name", "")).strip()
        elif rel_type == "cover_art" and not cover_filename:
            cover_filename = str(rel_attrs.get("fileName", "")).strip()

    cover_url = (
        f"{uploads_url.rstrip('/')}/covers/{series_id}/{cover_filename}.512.jpg"
        if series_id and cover_filename
        else ""
    )

    tags: list[str] = []
    for tag in attrs.get("tags") or ():
        tag_attrs = (tag or {}).get("attributes") or {}
        tag_name = _pick_localized_text(tag_attrs.get("name"))
        if tag_name:
            tags.append(tag_name)

    avail_langs = tuple(
        str(lang) for lang in (attrs.get("availableTranslatedLanguages") or ()) if lang
    )
    year_val = attrs.get("year")
    year = int(year_val) if isinstance(year_val, int) else None

    return MangaSeries(
        series_id=series_id,
        title=title,
        description=description,
        author=author,
        status=str(attrs.get("status") or ""),
        original_language=str(attrs.get("originalLanguage") or "ja"),
        available_languages=avail_langs,
        cover_url=cover_url,
        tags=tuple(tags),
        year=year,
    )


class MangaDexApiClient:
    """Thread-safe, rate-limited MangaCatalogPort backed by api.mangadex.org."""

    def __init__(
        self,
        config: MangaDexClientConfig | None = None,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._config = config or MangaDexClientConfig()
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=self._config.timeout_seconds,
            follow_redirects=True,
            headers={"User-Agent": self._config.user_agent},
        )
        self._rate_lock = threading.Lock()
        self._last_request_ts = 0.0
        self._image_sem = threading.Semaphore(max(1, self._config.max_image_concurrency))
        self._mem_lock = threading.Lock()
        self._cover_disk_lock = threading.Lock()
        self._cover_mem_images: OrderedDict[str, bytes] = OrderedDict()
        self._page_mem_images: OrderedDict[str, bytes] = OrderedDict()
        self._page_mem_bytes = 0
        self._cover_dir = self._config.resolved_cover_dir
        if self._cover_dir is not None:
            self._cover_dir.mkdir(parents=True, exist_ok=True)
        self._closed = False
        self._report_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="md_report"
        )
        self._report_lock = threading.Lock()
        self._report_backoff_until = 0.0
        self._report_futures: set[Future[None]] = set()

    def _throttle(self, is_cancelled: Callable[[], bool] | None) -> None:
        min_interval = 1.0 / max(0.5, self._config.max_requests_per_second)
        with self._rate_lock:
            _check_cancelled(is_cancelled)
            now = time.monotonic()
            wait_s = min_interval - (now - self._last_request_ts)
            if wait_s > 0:
                _pause(wait_s, is_cancelled)
            self._last_request_ts = time.monotonic()

    def _request_with_retry(
        self,
        url: str,
        *,
        params: list[tuple[str, str]] | None = None,
        throttle: bool = True,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> httpx.Response:
        last_exc: Exception | None = None
        path = urlparse(url).path.rstrip("/")
        route = (
            "image" if not throttle else "feed" if path.endswith("/feed")
            else "at_home" if "/at-home/server/" in path else "search" if path.endswith("/manga")
            else "detail"
        )
        for attempt in range(self._config.max_retries + 1):
            _check_cancelled(is_cancelled)
            if throttle:
                self._throttle(is_cancelled)
            started = time.perf_counter()
            fields = {"attempt": attempt + 1, "route": route, "target": "mangadex"}
            try:
                resp = self._client.get(
                    url,
                    params=params,
                    headers={"User-Agent": self._config.user_agent},
                )
            except httpx.HTTPError as exc:
                _check_cancelled(is_cancelled)
                last_exc = exc
                if attempt >= self._config.max_retries:
                    log_event(
                        _LOG, "catalog.http.failed", level=logging.WARNING, exc_info=True,
                        reason="transport", **fields,
                    )
                    raise
                delay = 0.2 * (attempt + 1)
                log_event(
                    _LOG, "catalog.http.retry", level=logging.WARNING,
                    retry_delay_ms=int(delay * 1000), reason="transport", **fields,
                )
                _pause(delay, is_cancelled)
                continue

            _check_cancelled(is_cancelled)
            if resp.status_code == 429 and attempt < self._config.max_retries:
                retry_after = resp.headers.get("Retry-After", "1.0")
                try:
                    delay = max(0.01, min(10.0, float(retry_after)))
                except ValueError:
                    delay = 1.0
                log_event(
                    _LOG, "catalog.http.retry", level=logging.WARNING,
                    status_code=429, retry_delay_ms=int(delay * 1000),
                    reason="rate_limit", **fields,
                )
                _pause(delay, is_cancelled)
                continue

            log_event(
                _LOG, "catalog.http.finished",
                level=logging.WARNING if resp.is_error else logging.DEBUG,
                **fields, status_code=resp.status_code,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            resp.raise_for_status()
            return resp

        assert last_exc is not None
        raise last_exc

    def search_manga(self, query: CatalogQuery) -> tuple[MangaSeries, ...]:
        params: list[tuple[str, str]] = [
            ("limit", str(max(1, min(100, query.limit)))),
            ("offset", str(max(0, query.offset))),
            ("includes[]", "cover_art"),
            ("includes[]", "author"),
            (f"order[{query.sort.value}]", "desc"),
            ("contentRating[]", "safe"),
            ("contentRating[]", "suggestive"),
        ]
        if query.search_text.strip():
            params.append(("title", query.search_text.strip()))
        for lang in query.original_languages:
            params.append(("originalLanguage[]", lang))
        if query.status.strip():
            params.append(("status[]", query.status.strip()))

        resp = self._request_with_retry(
            f"{self._config.base_url.rstrip('/')}/manga",
            params=params,
        )
        payload = resp.json()
        items = payload.get("data") or []
        return tuple(_parse_manga_object(item, self._config.uploads_url) for item in items)

    def get_manga_detail(self, series_id: str) -> MangaSeries:
        params = [("includes[]", "cover_art"), ("includes[]", "author")]
        resp = self._request_with_retry(
            f"{self._config.base_url.rstrip('/')}/manga/{series_id}",
            params=params,
        )
        data = resp.json().get("data") or {}
        return _parse_manga_object(data, self._config.uploads_url)

    def get_chapter_feed(
        self,
        series_id: str,
        *,
        languages: tuple[str, ...] = (),
        limit: int = 100,
        offset: int = 0,
        include_external: bool = False,
    ) -> tuple[ChapterInfo, ...]:
        page_limit = 500 if (limit == 100 and offset == 0) else max(1, min(500, limit))
        cur_offset = max(0, offset)
        cap = max(1, self._config.max_feed_chapters)
        chapters: list[ChapterInfo] = []

        while len(chapters) < cap:
            batch_limit = min(page_limit, cap - len(chapters))
            params: list[tuple[str, str]] = [
                ("limit", str(batch_limit)),
                ("offset", str(cur_offset)),
                ("order[volume]", "asc"),
                ("order[chapter]", "asc"),
                ("includes[]", "scanlation_group"),
            ]
            if not include_external:
                # MangaDex treats includeExternalUrl=1 as external-only;
                # omit both flags when fetching all chapters.
                params.extend([("includeExternalUrl", "0"), ("includeEmptyPages", "0")])
            for lang in languages:
                params.append(("translatedLanguage[]", lang))

            resp = self._request_with_retry(
                f"{self._config.base_url.rstrip('/')}/manga/{series_id}/feed",
                params=params,
            )
            payload = resp.json()
            raw_items = payload.get("data") or ()
            log_event(
                _LOG, "catalog.feed.batch", offset=cur_offset, limit=batch_limit,
                page_count=len(raw_items), total=payload.get("total"),
            )
            chapters.extend(self._parse_chapter_item(series_id, item) for item in raw_items)

            raw_total = payload.get("total")
            if raw_total is None or not raw_items:
                break
            total = int(raw_total)
            cur_offset += len(raw_items)
            if cur_offset >= total:
                break

        if len(chapters) >= cap:
            _LOG.warning(
                "MangaDex chapter feed for %s reached max_feed_chapters cap (%d)", series_id, cap
            )
        return tuple(chapters)

    def get_chapter_info(self, series_id: str, chapter_id: str) -> ChapterInfo:
        response = self._request_with_retry(
            f"{self._config.base_url.rstrip('/')}/chapter/{chapter_id}",
            params=[("includes[]", "scanlation_group")],
        )
        item = response.json().get("data") or {}
        relationships = item.get("relationships") or ()
        if item.get("id") != chapter_id or not any(
            relation.get("type") == "manga" and relation.get("id") == series_id
            for relation in relationships if isinstance(relation, dict)
        ):
            raise ValueError(f"MangaDex chapter {chapter_id} does not belong to series {series_id}")
        return self._parse_chapter_item(series_id, item)

    @staticmethod
    def _parse_chapter_item(series_id: str, item: dict[str, Any]) -> ChapterInfo:
        attrs = item.get("attributes") or {}
        group_name = ""
        for relation in item.get("relationships") or ():
            if isinstance(relation, dict) and relation.get("type") == "scanlation_group":
                group_name = str((relation.get("attributes") or {}).get("name") or "").strip()
                break
        return ChapterInfo(
            chapter_id=str(item.get("id") or ""),
            series_id=series_id,
            chapter_number=str(attrs.get("chapter") or ""),
            title=str(attrs.get("title") or ""),
            volume=str(attrs.get("volume") or ""),
            language=str(attrs.get("translatedLanguage") or ""),
            scanlation_group=group_name,
            pages_count=int(attrs.get("pages") or 0),
            published_at=str(attrs.get("publishAt") or ""),
            external_url=str(attrs.get("externalUrl") or ""),
        )

    def get_chapter_page_urls(
        self, chapter_id: str, *, is_cancelled: Callable[[], bool] | None = None,
    ) -> tuple[str, ...]:
        resp = self._request_with_retry(
            f"{self._config.base_url.rstrip('/')}/at-home/server/{chapter_id}",
            is_cancelled=is_cancelled,
        )
        payload = resp.json()
        base_url = str(payload.get("baseUrl") or "").rstrip("/")
        chap = payload.get("chapter") or {}
        ch_hash = str(chap.get("hash") or "")
        files = chap.get("data") or []
        if not base_url or not ch_hash or not files:
            return ()
        return tuple(f"{base_url}/data/{ch_hash}/{fname}" for fname in files)

    @staticmethod
    def _is_cover_url(url: str) -> bool:
        parsed = urlparse(url)
        return "/covers/" in parsed.path

    @staticmethod
    def _needs_at_home_report(url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return bool(host) and not (host == "mangadex.org" or host.endswith(".mangadex.org"))

    def _post_at_home_report(
        self,
        *,
        url: str,
        success: bool,
        cached: bool,
        num_bytes: int,
        duration_ms: int,
    ) -> None:
        if (
            self._closed
            or not self._config.report_at_home
            or not self._needs_at_home_report(url)
        ):
            return
        with self._report_lock:
            if time.monotonic() < self._report_backoff_until:
                return

        def _send() -> None:
            if self._closed:
                return
            try:
                self._client.post(
                    self._config.report_url,
                    json={
                        "url": url,
                        "success": success,
                        "cached": cached,
                        "bytes": num_bytes,
                        "duration": max(1, duration_ms),
                    },
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": self._config.user_agent,
                    },
                    timeout=2.0,
                )
            except Exception:
                with self._report_lock:
                    self._report_backoff_until = time.monotonic() + 60.0
                log_event(_LOG, "catalog.at_home.report_failed", exc_info=True)

        try:
            fut = self._report_executor.submit(_send)
        except RuntimeError:
            return
        with self._report_lock:
            self._report_futures.add(fut)
        fut.add_done_callback(self._on_report_done)

    def _on_report_done(self, fut: Future[None]) -> None:
        with self._report_lock:
            self._report_futures.discard(fut)

    def flush_reports(self, timeout: float = 5.0) -> None:
        """Wait for queued asynchronous MangaDex@Home health reports to settle."""
        with self._report_lock:
            pending = list(self._report_futures)
        deadline = time.monotonic() + max(0.0, timeout)
        for fut in pending:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            try:
                fut.result(timeout=rem)
            except Exception:
                continue

    def _write_cover_disk_cache(self, url: str, data: bytes) -> None:
        if self._cover_dir is None or not data:
            return
        key = hashlib.sha256(url.encode("utf-8")).hexdigest()
        target = self._cover_dir / f"{key}.bin"
        with self._cover_disk_lock:
            try:
                fd, tmp_name = tempfile.mkstemp(prefix="cov_", suffix=".tmp", dir=self._cover_dir)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                os.replace(tmp_name, target)
                self._evict_cover_disk_cache(preserve=target)
            except OSError as exc:
                _LOG.warning("Failed writing cover cache for %s: %s", url, exc)

    def _cover_cache_files(self) -> tuple[Path, ...]:
        if self._cover_dir is None:
            return ()
        return tuple(
            path for path in self._cover_dir.glob("*.bin")
            if len(path.stem) == 64 and all(ch in "0123456789abcdef" for ch in path.stem)
            and not path.is_symlink() and path.is_file()
        )

    def cover_cache_bytes(self) -> int:
        """Size of disposable cover files on disk."""
        with self._cover_disk_lock:
            return sum(path.stat().st_size for path in self._cover_cache_files())

    def clear_cover_cache(self) -> None:
        """Remove cover bytes while leaving chapter images and other files alone."""
        with self._cover_disk_lock, self._mem_lock:
            self._cover_mem_images.clear()
            for path in self._cover_cache_files():
                path.unlink(missing_ok=True)

    def _evict_cover_disk_cache(self, *, preserve: Path | None = None) -> None:
        if self._cover_dir is None:
            return
        cap = max(0, int(self._config.max_cover_cache_bytes))
        files = sorted(
            self._cover_cache_files(),
            key=lambda p: p.stat().st_mtime,
        )
        total = sum(p.stat().st_size for p in files)
        for p in files:
            if total <= cap:
                break
            if preserve is not None and p == preserve and len(files) > 1:
                continue
            try:
                sz = p.stat().st_size
                p.unlink(missing_ok=True)
                total -= sz
            except OSError:
                continue

    def _put_page_mem_lru(self, url: str, data: bytes) -> None:
        size = len(data)
        cap = max(0, int(self._config.max_page_mem_bytes))
        with self._mem_lock:
            prev = self._page_mem_images.pop(url, None)
            if prev is not None:
                self._page_mem_bytes -= len(prev)
            while self._page_mem_images and self._page_mem_bytes + size > cap:
                _, evicted = self._page_mem_images.popitem(last=False)
                self._page_mem_bytes -= len(evicted)
            if size <= cap:
                self._page_mem_images[url] = data
                self._page_mem_bytes += size

    @staticmethod
    def _verify_image(data: bytes) -> None:
        try:
            with Image.open(BytesIO(data)) as image:
                image.verify()
        except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
            raise ValueError("Dữ liệu tải về không phải ảnh hợp lệ.") from exc

    @contextmanager
    def _image_slot(self, is_cancelled: Callable[[], bool] | None) -> Iterator[None]:
        if is_cancelled is None:
            with self._image_sem:
                yield
            return
        while True:
            _check_cancelled(is_cancelled)
            if self._image_sem.acquire(timeout=0.05):
                break
        try:
            _check_cancelled(is_cancelled)
            yield
        finally:
            self._image_sem.release()

    def fetch_image(
        self, url: str, *, is_cancelled: Callable[[], bool] | None = None,
    ) -> bytes:
        _check_cancelled(is_cancelled)
        is_cover = self._is_cover_url(url)
        if is_cover:
            with self._mem_lock:
                cached_cov = self._cover_mem_images.get(url)
                if cached_cov is not None:
                    self._cover_mem_images.move_to_end(url)
                    log_event(
                        _LOG, "catalog.image.cache", target="cover", cache_status="memory_hit"
                    )
                    return cached_cov
            if self._cover_dir is not None:
                key = hashlib.sha256(url.encode("utf-8")).hexdigest()
                cache_file = self._cover_dir / f"{key}.bin"
                with self._cover_disk_lock:
                    try:
                        data = cache_file.read_bytes()
                    except FileNotFoundError:
                        data = None
                    if data is not None:
                        try:
                            self._verify_image(data)
                        except ValueError:
                            with suppress(OSError):
                                cache_file.unlink()
                            data = None
                        else:
                            with self._mem_lock:
                                self._cover_mem_images[url] = data
                if data is not None:
                    log_event(_LOG, "catalog.image.cache", target="cover", cache_status="disk_hit")
                    return data
        else:
            with self._mem_lock:
                cached_page = self._page_mem_images.get(url)
                if cached_page is not None:
                    self._page_mem_images.move_to_end(url)
                    log_event(
                        _LOG, "catalog.image.cache", target="page", cache_status="memory_hit"
                    )
                    return cached_page

        with self._image_slot(is_cancelled):
            t0 = time.monotonic()
            try:
                resp = self._request_with_retry(url, throttle=False, is_cancelled=is_cancelled)
                data = resp.content
                self._verify_image(data)
            except CancelledError:
                raise
            except Exception:
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                if not is_cover:
                    self._post_at_home_report(
                        url=url, success=False, cached=False, num_bytes=0, duration_ms=elapsed_ms
                    )
                raise

            elapsed_ms = int((time.monotonic() - t0) * 1000)
            log_event(
                _LOG, "catalog.image.fetched", target="cover" if is_cover else "page",
                cache_status="miss", bytes_count=len(data), duration_ms=elapsed_ms,
            )
            xcache = str(resp.headers.get("X-Cache", "")).strip().upper()
            if not is_cover:
                self._post_at_home_report(
                    url=url,
                    success=True,
                    cached=xcache.startswith("HIT"),
                    num_bytes=len(data),
                    duration_ms=elapsed_ms,
                )

        if is_cover:
            with self._mem_lock:
                while len(self._cover_mem_images) >= 256:
                    self._cover_mem_images.popitem(last=False)
                self._cover_mem_images[url] = data
            self._write_cover_disk_cache(url, data)
        else:
            self._put_page_mem_lru(url, data)
        return data

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._report_executor.shutdown(wait=True, cancel_futures=True)
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> MangaDexApiClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
