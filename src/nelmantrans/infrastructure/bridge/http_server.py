"""Localhost FastAPI bridge server receiving MangaDex chapter & page focus sync events."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from urllib.parse import urlparse

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

ChapterSyncCallback = Callable[[str, str, str, str, tuple[bytes, ...], int], None]
PageFocusCallback = Callable[[str, int], None]
ImageFetcher = Callable[[list[str]], Awaitable[tuple[bytes, ...]]]

_ALLOWED_ORIGIN_REGEX = r"^https://([a-z0-9-]+\.)?mangadex\.org$|^http://(127\.0\.0\.1|localhost)(:\d+)?$"


class ChapterSyncPayload(BaseModel):
    """Payload posted by the MangaDex userscript when a chapter opens or reloads."""

    series_id: str = Field(min_length=1)
    series_title: str = Field(min_length=1)
    chapter_id: str = Field(min_length=1)
    chapter_label: str = Field(min_length=1)
    current_page: int = Field(ge=0)
    page_urls: list[str] = Field(min_length=1)


class PageFocusPayload(BaseModel):
    """Payload posted when the reader navigates to another page inside the active chapter."""

    chapter_id: str = Field(min_length=1)
    current_page: int = Field(ge=0)


async def default_fetch_images(urls: list[str]) -> tuple[bytes, ...]:
    """Download raw manga page images concurrently from valid HTTP/HTTPS URLs."""
    for url in urls:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Unsupported page URL: {url}")

    headers = {
        "User-Agent": "NelManTrans/0.1 (local desktop manga reader)",
        "Referer": "https://mangadex.org/",
    }
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, headers=headers) as client:

        async def _get_one(u: str) -> bytes:
            resp = await client.get(u)
            resp.raise_for_status()
            return resp.content

        results = await asyncio.gather(*(_get_one(u) for u in urls))
        return tuple(results)


def create_bridge_app(
    *,
    on_chapter_sync: ChapterSyncCallback,
    on_page_focus: PageFocusCallback,
    image_fetcher: ImageFetcher | None = None,
) -> FastAPI:
    """Create the FastAPI app with strict localhost/MangaDex CORS and validation."""
    app = FastAPI(title="NelManTrans Local Bridge", version="0.1.0")
    fetcher = image_fetcher or default_fetch_images

    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=_ALLOWED_ORIGIN_REGEX,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type"],
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "nelmantrans-bridge"}

    @app.post("/v1/chapter/sync")
    async def sync_chapter(payload: ChapterSyncPayload) -> dict[str, object]:
        try:
            images = await fetcher(payload.page_urls)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail=f"Failed fetching MangaDex page images: {exc}"
            ) from exc

        clamped_idx = max(0, min(len(images) - 1, payload.current_page))
        on_chapter_sync(
            payload.series_id,
            payload.series_title,
            payload.chapter_id,
            payload.chapter_label,
            images,
            clamped_idx,
        )
        return {
            "status": "synced",
            "chapter_id": payload.chapter_id,
            "pages": len(images),
            "current_page": clamped_idx,
        }

    @app.post("/v1/page/focus")
    async def focus_page(payload: PageFocusPayload) -> dict[str, object]:
        on_page_focus(payload.chapter_id, payload.current_page)
        return {
            "status": "focused",
            "chapter_id": payload.chapter_id,
            "current_page": payload.current_page,
        }

    return app


class LocalBridgeServer:
    """Runs the FastAPI bridge server on 127.0.0.1 in a background thread."""

    def __init__(
        self,
        *,
        on_chapter_sync: ChapterSyncCallback,
        on_page_focus: PageFocusCallback,
        host: str = "127.0.0.1",
        port: int = 18765,
        image_fetcher: ImageFetcher | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._app = create_bridge_app(
            on_chapter_sync=on_chapter_sync,
            on_page_focus=on_page_focus,
            image_fetcher=image_fetcher,
        )
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://{self._host}:{self._port}"

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        config = uvicorn.Config(
            self._app,
            host=self._host,
            port=self._port,
            log_level="warning",
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
