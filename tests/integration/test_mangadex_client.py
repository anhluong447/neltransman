"""Contract tests for MangaDexApiClient using httpx.MockTransport."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from nelmantrans.domain.catalog_models import CatalogQuery
from nelmantrans.infrastructure.catalog.mangadex_client import (
    MangaDexApiClient,
    MangaDexClientConfig,
)


def test_clear_cover_cache_keeps_unrelated_files_and_page_cache(tmp_path: Path) -> None:
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, content=b"image")

    unrelated = tmp_path / "keep.bin"
    unrelated.write_bytes(b"keep")
    cover = "https://uploads.mangadex.org/covers/series/cover.jpg"
    page = "https://uploads.mangadex.org/data/chapter/1.jpg"
    with (
        httpx.Client(transport=httpx.MockTransport(handle)) as client,
        MangaDexApiClient(
            MangaDexClientConfig(cover_cache_dir=tmp_path, report_at_home=False),
            http_client=client,
        ) as catalog,
    ):
        assert catalog.fetch_image(cover) == b"image"
        assert catalog.fetch_image(page) == b"image"
        assert catalog.cover_cache_bytes() == 5
        catalog.clear_cover_cache()
        assert catalog.cover_cache_bytes() == 0
        assert unrelated.read_bytes() == b"keep"
        catalog.fetch_image(page)
        catalog.fetch_image(cover)
        assert calls == [cover, page, cover]


def test_mangadex_search_detail_feed_at_home_and_title_fallback(tmp_path: Path) -> None:
    feed_params: list[httpx.QueryParams] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/manga":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "m-1",
                            "attributes": {
                                "title": {"ja-ro": "Boku no Manga"},
                                "description": {"en": "Story desc"},
                                "status": "ongoing",
                                "originalLanguage": "ja",
                                "availableTranslatedLanguages": ["ja", "en"],
                                "year": 2024,
                                "tags": [
                                    {"attributes": {"name": {"en": "Action"}}},
                                ],
                            },
                            "relationships": [
                                {"type": "author", "attributes": {"name": "Sensei"}},
                                {"type": "cover_art", "attributes": {"fileName": "cov1.jpg"}},
                            ],
                        }
                    ]
                },
            )
        if path == "/manga/m-1":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "m-1",
                        "attributes": {
                            "title": {"vi": "Truyện Của Tôi", "en": "My Manga"},
                            "description": {"vi": "Mô tả", "en": "Desc"},
                            "status": "completed",
                            "originalLanguage": "ja",
                            "availableTranslatedLanguages": ["ja", "en", "vi"],
                            "tags": [],
                        },
                        "relationships": [],
                    }
                },
            )
        if path == "/manga/m-1/feed":
            feed_params.append(request.url.params)
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "ch-1",
                            "attributes": {
                                "chapter": "1",
                                "volume": "1",
                                "title": "Start",
                                "translatedLanguage": "ja",
                                "pages": 18,
                                "publishAt": "2026-01-01T00:00:00Z",
                                "externalUrl": None,
                            },
                            "relationships": [
                                {"type": "scanlation_group", "attributes": {"name": "RawGroup"}}
                            ],
                        },
                        {
                            "id": "ch-ext",
                            "attributes": {
                                "chapter": "2",
                                "title": "External",
                                "translatedLanguage": "en",
                                "pages": 0,
                                "externalUrl": "https://mangaplus.example/2",
                            },
                            "relationships": [],
                        },
                    ]
                },
            )
        if path == "/at-home/server/ch-1":
            return httpx.Response(
                200,
                json={
                    "baseUrl": "https://node.mangadex.network",
                    "chapter": {"hash": "abc123", "data": ["01.jpg", "02.jpg"]},
                },
            )
        if path == "/chapter/ch-1":
            assert request.url.params.get_list("includes[]") == ["scanlation_group"]
            return httpx.Response(
                200,
                json={"data": {
                    "id": "ch-1",
                    "attributes": {"chapter": "1", "pages": 18},
                    "relationships": [
                        {"type": "manga", "id": "m-1"},
                        {"type": "scanlation_group", "attributes": {"name": "RawGroup"}},
                    ],
                }},
            )
        if path.endswith("cov1.jpg.512.jpg"):
            return httpx.Response(200, content=b"cover-bytes")
        return httpx.Response(404, json={"error": "not found"})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    cfg = MangaDexClientConfig(cache_dir=tmp_path / "cache", max_requests_per_second=100.0)
    with MangaDexApiClient(cfg, http_client=http_client) as client:
        results = client.search_manga(CatalogQuery(search_text="boku"))
        assert len(results) == 1
        assert results[0].title == "Boku no Manga"
        assert results[0].author == "Sensei"
        assert results[0].cover_url == "https://uploads.mangadex.org/covers/m-1/cov1.jpg.512.jpg"

        detail = client.get_manga_detail("m-1")
        assert detail.title == "Truyện Của Tôi"
        assert detail.cover_url == ""

        chapters = client.get_chapter_feed("m-1")
        assert len(chapters) == 2
        assert chapters[0].is_readable is True
        assert chapters[0].scanlation_group == "RawGroup"
        assert chapters[1].is_readable is False
        assert feed_params[0].get("includeExternalUrl") == "0"
        assert feed_params[0].get("includeEmptyPages") == "0"

        client.get_chapter_feed("m-1", include_external=True)
        assert feed_params[1].get("includeExternalUrl") == "1"
        assert "includeEmptyPages" not in feed_params[1]

        exact = client.get_chapter_info("m-1", "ch-1")
        assert exact.chapter_id == "ch-1" and exact.scanlation_group == "RawGroup"
        with pytest.raises(ValueError, match="ch-1"):
            client.get_chapter_info("different-series", "ch-1")

        urls = client.get_chapter_page_urls("ch-1")
        assert urls == (
            "https://node.mangadex.network/data/abc123/01.jpg",
            "https://node.mangadex.network/data/abc123/02.jpg",
        )

        # Fetch cover twice -> second read hits disk cache without HTTP call
        img1 = client.fetch_image(results[0].cover_url)
        img2 = client.fetch_image(results[0].cover_url)
        assert img1 == b"cover-bytes"
        assert img2 == b"cover-bytes"


def test_mangadex_429_retries_respecting_retry_after(tmp_path: Path) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "0.01"}, json={"result": "error"})
        return httpx.Response(200, content=json.dumps({"data": []}).encode("utf-8"))

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    cfg = MangaDexClientConfig(
        cache_dir=tmp_path / "cache",
        max_requests_per_second=100.0,
        max_retries=2,
    )
    with MangaDexApiClient(cfg, http_client=http_client) as client:
        res = client.search_manga(CatalogQuery(search_text="retry"))
        assert res == ()
        assert attempts == 2


def test_mangadex_pagination_at_home_reporting_and_separated_caches(tmp_path: Path) -> None:
    import concurrent.futures
    import time

    feed_offsets: list[int] = []
    reports: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/manga/m-long/feed":
            offset = int(request.url.params.get("offset", "0"))
            limit = int(request.url.params.get("limit", "100"))
            feed_offsets.append(offset)
            end = min(1100, offset + limit)
            data = [
                {
                    "id": f"ch-{i}",
                    "attributes": {
                        "chapter": str(i + 1),
                        "title": f"T{i + 1}",
                        "translatedLanguage": "ja",
                        "pages": 5,
                    },
                    "relationships": [],
                }
                for i in range(offset, end)
            ]
            return httpx.Response(200, json={"total": 1100, "data": data})
        if request.url.host == "api.mangadex.network" and path == "/report":
            reports.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"result": "ok"})
        if path.endswith("/fail.png"):
            return httpx.Response(500)
        if path.startswith("/data/"):
            headers = {"X-Cache": "HIT"} if path.endswith("/p0.png") else {"X-Cache": "MISS"}
            return httpx.Response(200, content=(b"P" * 400), headers=headers)
        if "/covers/" in path:
            return httpx.Response(200, content=(b"C" * 600))
        return httpx.Response(404)

    cover_dir = tmp_path / "covers"
    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    cfg = MangaDexClientConfig(
        cover_cache_dir=cover_dir,
        max_requests_per_second=4.0,  # Strict API throttle: must NOT throttle 40 page images!
        max_cover_cache_bytes=1000,
        max_page_mem_bytes=2000,
        max_image_concurrency=4,
        max_retries=0,
    )
    with MangaDexApiClient(cfg, http_client=http_client) as client:
        # 1) Paginated feed returns all 1100 chapters in 3 requests (500, 500, 100)
        feed = client.get_chapter_feed("m-long")
        assert len(feed) == 1100
        assert feed_offsets == [0, 500, 1000]

        # 2) 40 MangaDex@Home page images run unthrottled under concurrency=4 (< 2s)
        urls = [f"https://node1.mangadex.network/data/hash/p{i}.png" for i in range(40)]
        t0 = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            imgs = list(pool.map(client.fetch_image, urls))
        elapsed = time.monotonic() - t0
        assert elapsed < 2.0
        assert len(imgs) == 40

        # No page image written to cover_cache_dir, RAM LRU capped by bytes
        assert list(cover_dir.glob("*")) == []
        total_mem = sum(len(v) for v in client._page_mem_images.values())
        assert total_mem <= 2000

        # @Home reports posted for non-mangadex.org URLs with exact cached/bytes fields
        client.flush_reports()
        assert len(reports) == 40
        p0_rep = next(r for r in reports if str(r["url"]).endswith("/p0.png"))
        assert p0_rep["success"] is True
        assert p0_rep["cached"] is True
        assert p0_rep["bytes"] == 400

        # Failure also reports success=False
        try:
            client.fetch_image("https://node1.mangadex.network/data/hash/fail.png")
        except httpx.HTTPError:
            pass
        client.flush_reports()
        assert any(
            str(r["url"]).endswith("/fail.png") and r["success"] is False for r in reports
        )

        # Cover images go to disk cache & respect max_cover_cache_bytes (1000) without @Home report
        rep_before_covers = len(reports)
        client.fetch_image("https://uploads.mangadex.org/covers/m1/a.512.jpg")
        client.fetch_image("https://uploads.mangadex.org/covers/m1/b.512.jpg")
        cover_files = list(cover_dir.glob("*.bin"))
        assert len(cover_files) == 1
        assert sum(p.stat().st_size for p in cover_files) <= 1000
        client.flush_reports()
        assert len(reports) == rep_before_covers
