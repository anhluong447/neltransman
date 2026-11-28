"""Contract tests for MangaDexApiClient using httpx.MockTransport."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from nelmantrans.domain.catalog_models import CatalogQuery
from nelmantrans.infrastructure.catalog.mangadex_client import (
    MangaDexApiClient,
    MangaDexClientConfig,
)


def test_mangadex_search_detail_feed_at_home_and_title_fallback(tmp_path: Path) -> None:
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
