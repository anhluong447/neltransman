"""Direct MangaDex REST API client implementing MangaCatalogPort."""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from nelmantrans.domain.catalog_models import CatalogQuery, ChapterInfo, MangaSeries


@dataclass(frozen=True)
class MangaDexClientConfig:
    """Configuration for MangaDex REST API requests and disk image caching."""

    base_url: str = "https://api.mangadex.org"
    uploads_url: str = "https://uploads.mangadex.org"
    user_agent: str = "NelManTrans/0.2 (personal desktop manga reader)"
    timeout_seconds: float = 20.0
    max_requests_per_second: float = 4.0
    max_retries: int = 3
    cache_dir: Path | None = None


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
        self._mem_images: dict[str, bytes] = {}
        if self._config.cache_dir is not None:
            self._config.cache_dir.mkdir(parents=True, exist_ok=True)

    def _throttle(self) -> None:
        min_interval = 1.0 / max(0.5, self._config.max_requests_per_second)
        with self._rate_lock:
            now = time.monotonic()
            wait_s = min_interval - (now - self._last_request_ts)
            if wait_s > 0:
                time.sleep(wait_s)
            self._last_request_ts = time.monotonic()

    def _request_with_retry(
        self,
        url: str,
        *,
        params: list[tuple[str, str]] | None = None,
    ) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(self._config.max_retries + 1):
            self._throttle()
            try:
                resp = self._client.get(
                    url,
                    params=params,
                    headers={"User-Agent": self._config.user_agent},
                )
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt >= self._config.max_retries:
                    raise
                time.sleep(0.2 * (attempt + 1))
                continue

            if resp.status_code == 429 and attempt < self._config.max_retries:
                retry_after = resp.headers.get("Retry-After", "1.0")
                try:
                    delay = max(0.01, min(10.0, float(retry_after)))
                except ValueError:
                    delay = 1.0
                time.sleep(delay)
                continue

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
    ) -> tuple[ChapterInfo, ...]:
        params: list[tuple[str, str]] = [
            ("limit", str(max(1, min(500, limit)))),
            ("offset", str(max(0, offset))),
            ("order[volume]", "asc"),
            ("order[chapter]", "asc"),
            ("includes[]", "scanlation_group"),
            ("includeExternalUrl", "1"),
        ]
        for lang in languages:
            params.append(("translatedLanguage[]", lang))

        resp = self._request_with_retry(
            f"{self._config.base_url.rstrip('/')}/manga/{series_id}/feed",
            params=params,
        )
        chapters: list[ChapterInfo] = []
        for item in resp.json().get("data") or ():
            attrs = item.get("attributes") or {}
            rels = item.get("relationships") or ()
            group_name = ""
            for rel in rels:
                if isinstance(rel, dict) and rel.get("type") == "scanlation_group":
                    group_name = str((rel.get("attributes") or {}).get("name") or "").strip()
                    break

            chapters.append(
                ChapterInfo(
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
            )
        return tuple(chapters)

    def get_chapter_page_urls(self, chapter_id: str) -> tuple[str, ...]:
        resp = self._request_with_retry(
            f"{self._config.base_url.rstrip('/')}/at-home/server/{chapter_id}"
        )
        payload = resp.json()
        base_url = str(payload.get("baseUrl") or "").rstrip("/")
        chap = payload.get("chapter") or {}
        ch_hash = str(chap.get("hash") or "")
        files = chap.get("data") or []
        if not base_url or not ch_hash or not files:
            return ()
        return tuple(f"{base_url}/data/{ch_hash}/{fname}" for fname in files)

    def fetch_image(self, url: str) -> bytes:
        cached = self._mem_images.get(url)
        if cached is not None:
            return cached

        cache_file: Path | None = None
        if self._config.cache_dir is not None:
            key = hashlib.sha256(url.encode("utf-8")).hexdigest()
            cache_file = self._config.cache_dir / f"{key}.bin"
            if cache_file.exists():
                data = cache_file.read_bytes()
                self._mem_images[url] = data
                return data

        resp = self._request_with_retry(url)
        data = resp.content
        if len(self._mem_images) > 256:
            self._mem_images.clear()
        self._mem_images[url] = data
        if cache_file is not None:
            cache_file.write_bytes(data)
        return data

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> MangaDexApiClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
