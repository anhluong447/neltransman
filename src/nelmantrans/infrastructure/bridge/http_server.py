"""Localhost FastAPI bridge server receiving MangaDex chapter & page focus sync events."""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import logging
import socket
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse
from uuid import uuid4

import httpx
import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from nelmantrans.infrastructure.diagnostics.records import log_event

_LOG = logging.getLogger(__name__)

ChapterSyncCallback = Callable[[str, str, str, str, tuple[bytes, ...], int], None]
ChapterSyncFullCallback = Callable[
    [str, str, str, str, tuple[bytes, ...], int, str, str], None
]
ChapterSyncTracedCallback = Callable[
    [str, str, str, str, tuple[bytes, ...], int, str, str, str], None
]
PageFocusCallback = Callable[[str, int], None]
ImageFetcher = Callable[[list[str]], Awaitable[tuple[bytes, ...]]]
DnsResolver = Callable[[str], list[str]]

DEFAULT_ALLOWED_IMAGE_HOSTS: tuple[str, ...] = (
    "mangadex.org",
    "uploads.mangadex.org",
    "*.mangadex.network",
)
_ALLOWED_ORIGIN_REGEX = (
    r"^https://([a-z0-9-]+\.)?mangadex\.org$|^http://(127\.0\.0\.1|localhost)(:\d+)?$"
)


class BridgeStartError(RuntimeError):
    """Raised when the local HTTP bridge fails to bind or start within timeout."""


@dataclass(frozen=True)
class BridgeConfig:
    """Security and resource-limit policy for the local MangaDex bridge."""

    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_IMAGE_HOSTS
    max_pages: int = 200
    max_image_bytes: int = 25 * 1024 * 1024
    max_concurrency: int = 4
    timeout_seconds: float = 20.0
    max_redirects: int = 3
    allow_private_ips: bool = False
    report_at_home: bool = True
    report_url: str = "https://api.mangadex.network/report"


class ChapterSyncPayload(BaseModel):
    """Payload posted by the MangaDex userscript when a chapter opens or reloads."""

    series_id: str = Field(min_length=1)
    series_title: str = Field(min_length=1)
    chapter_id: str = Field(min_length=1)
    chapter_label: str = Field(min_length=1)
    current_page: int = Field(ge=0)
    page_urls: list[str] = Field(min_length=1)
    source_language: str = "auto"
    original_language: str = ""


class PageFocusPayload(BaseModel):
    """Payload posted when the reader navigates to another page inside the active chapter."""

    chapter_id: str = Field(min_length=1)
    current_page: int = Field(ge=0)


def _default_dns_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return list({str(item[4][0]) for item in infos if item[4]})


def _host_matches_allowlist(host: str, allowed_hosts: tuple[str, ...]) -> bool:
    norm = host.strip().lower().rstrip(".")
    for pattern in allowed_hosts:
        pat = pattern.strip().lower().rstrip(".")
        if pat.startswith("*."):
            suffix = pat[2:]
            if norm == suffix or norm.endswith("." + suffix):
                return True
        elif norm == pat:
            return True
    return False


def _is_public_ip(ip_str: str) -> bool:
    addr = ipaddress.ip_address(ip_str.split("%", 1)[0])
    return bool(
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


def validate_image_url(
    url: str,
    config: BridgeConfig,
    dns_resolver: DnsResolver | None = None,
) -> str:
    """Validate URL scheme, host allowlist, and resolved IP addresses against SSRF."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Unsupported page URL: {url}")

    host = parsed.hostname
    if not _host_matches_allowlist(host, config.allowed_hosts):
        raise ValueError(f"Image host not in allowlist: {host}")

    if not config.allow_private_ips:
        # Check literal IP first without touching DNS
        try:
            if not _is_public_ip(host):
                raise ValueError(f"Disallowed non-public IP literal: {host}")
            return url
        except ValueError as exc:
            if str(exc).startswith("Disallowed"):
                raise

        resolver = dns_resolver or _default_dns_resolver
        try:
            resolved_ips = resolver(host)
        except OSError as exc:
            raise ValueError(f"Failed resolving image host {host}: {exc}") from exc
        if not resolved_ips:
            raise ValueError(f"Empty DNS resolution for image host: {host}")
        for ip_str in resolved_ips:
            if not _is_public_ip(ip_str):
                raise ValueError(f"Image host {host} resolved to disallowed IP: {ip_str}")

    return url


def _needs_at_home_report(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return bool(host) and not (host == "mangadex.org" or host.endswith(".mangadex.org"))


async def _fetch_single_image(
    client: httpx.AsyncClient,
    url: str,
    config: BridgeConfig,
    dns_resolver: DnsResolver | None,
) -> bytes:
    cur_url = validate_image_url(url, config, dns_resolver)
    t0 = time.monotonic()

    try:
        for _hop in range(config.max_redirects + 1):
            async with client.stream("GET", cur_url) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("Location")
                    if not location:
                        raise httpx.HTTPStatusError(
                            f"Redirect without Location from {cur_url}",
                            request=resp.request,
                            response=resp,
                        )
                    next_url = urljoin(cur_url, location)
                    cur_url = validate_image_url(next_url, config, dns_resolver)
                    continue

                resp.raise_for_status()
                cl_hdr = resp.headers.get("Content-Length")
                if cl_hdr and cl_hdr.isdigit() and int(cl_hdr) > config.max_image_bytes:
                    raise ValueError(
                        f"Image {cur_url} Content-Length {cl_hdr} exceeds {config.max_image_bytes}"
                    )

                chunks: list[bytes] = []
                total_len = 0
                async for chunk in resp.aiter_bytes():
                    total_len += len(chunk)
                    if total_len > config.max_image_bytes:
                        raise ValueError(
                            f"Image {cur_url} stream exceeded {config.max_image_bytes} bytes"
                        )
                    chunks.append(chunk)

                data = b"".join(chunks)
                elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
                if config.report_at_home and _needs_at_home_report(cur_url):
                    xcache = str(resp.headers.get("X-Cache", "")).strip().upper()
                    await _post_report_async(
                        client,
                        config.report_url,
                        url=cur_url,
                        success=True,
                        cached=xcache.startswith("HIT"),
                        num_bytes=len(data),
                        duration_ms=elapsed_ms,
                    )
                return data

        raise ValueError(f"Too many redirects for image: {url}")
    except ValueError:
        raise
    except Exception:
        elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
        if config.report_at_home and _needs_at_home_report(cur_url):
            await _post_report_async(
                client,
                config.report_url,
                url=cur_url,
                success=False,
                cached=False,
                num_bytes=0,
                duration_ms=elapsed_ms,
            )
        raise


async def _post_report_async(
    client: httpx.AsyncClient,
    report_url: str,
    *,
    url: str,
    success: bool,
    cached: bool,
    num_bytes: int,
    duration_ms: int,
) -> None:
    try:
        await client.post(
            report_url,
            json={
                "url": url,
                "success": success,
                "cached": cached,
                "bytes": num_bytes,
                "duration": duration_ms,
            },
            headers={"Content-Type": "application/json"},
            timeout=5.0,
        )
    except Exception:
        log_event(_LOG, "bridge.at_home.report_failed", exc_info=True)


async def default_fetch_images(
    urls: list[str],
    *,
    config: BridgeConfig | None = None,
    http_client: httpx.AsyncClient | None = None,
    dns_resolver: DnsResolver | None = None,
    request_id: str = "",
) -> tuple[bytes, ...]:
    """Download page images under allowlist/SSRF, redirect, size, and concurrency controls."""
    cfg = config or BridgeConfig()
    if len(urls) > cfg.max_pages:
        raise ValueError(f"Too many page URLs ({len(urls)} > {cfg.max_pages})")

    context = {"request_id": request_id, "trace_id": request_id} if request_id else {}
    for index, url in enumerate(urls):
        try:
            validate_image_url(url, cfg, dns_resolver)
        except ValueError:
            log_event(
                _LOG, "bridge.page.rejected", level=logging.WARNING, **context,
                page_index=index, reason="image_policy",
            )
            raise

    headers = {
        "User-Agent": "NelManTrans/0.2 (local desktop manga reader)",
        "Referer": "https://mangadex.org/",
    }
    sem = asyncio.Semaphore(max(1, cfg.max_concurrency))

    async def _run_with_client(client: httpx.AsyncClient) -> tuple[bytes, ...]:
        async def _guarded(index: int, url: str) -> tuple[bytes, str | None]:
            async with sem:
                started = time.perf_counter()
                try:
                    image = await _fetch_single_image(client, url, cfg, dns_resolver)
                except ValueError:
                    log_event(
                        _LOG, "bridge.page.rejected", level=logging.WARNING, **context,
                        page_index=index, reason="image_policy",
                    )
                    raise
                except Exception as exc:
                    status = (
                        exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                    )
                    log_event(
                        _LOG, "bridge.page.failed", level=logging.WARNING, **context,
                        page_index=index, status_code=status, reason=type(exc).__name__,
                        duration_ms=round((time.perf_counter() - started) * 1000, 2),
                    )
                    return b"", str(exc)
                log_event(
                    _LOG, "bridge.page.fetched", **context, page_index=index,
                    bytes_count=len(image),
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                )
                return image, None

        outcomes = await asyncio.gather(*(_guarded(index, url) for index, url in enumerate(urls)))
        images = tuple(img for img, _ in outcomes)
        errors = [err for _, err in outcomes if err is not None]
        if errors and not any(images):
            raise RuntimeError(f"Failed fetching all MangaDex page images: {errors[0]}")
        return images

    if http_client is not None:
        return await _run_with_client(http_client)

    async with httpx.AsyncClient(
        timeout=cfg.timeout_seconds, follow_redirects=False, headers=headers
    ) as owned_client:
        return await _run_with_client(owned_client)


def create_bridge_app(
    *,
    on_chapter_sync: ChapterSyncCallback,
    on_page_focus: PageFocusCallback,
    on_chapter_sync_full: ChapterSyncFullCallback | None = None,
    on_chapter_sync_traced: ChapterSyncTracedCallback | None = None,
    image_fetcher: ImageFetcher | None = None,
    config: BridgeConfig | None = None,
    auth_token: str | None = None,
) -> FastAPI:
    """Create the FastAPI app with token auth, SSRF guardrails, and MangaDex CORS."""
    cfg = config or BridgeConfig()
    app = FastAPI(title="NelManTrans Local Bridge", version="0.2.0")

    @app.middleware("http")
    async def trace_bridge(request: Request, call_next):
        route = {
            "/v1/chapter/sync": "chapter_sync",
            "/v1/page/focus": "page_focus",
        }.get(request.url.path)
        if route is None or request.method != "POST":
            return await call_next(request)
        request_id = f"bridge-{uuid4().hex}"
        request.state.diagnostics_id = request_id
        fields = {"request_id": request_id, "trace_id": request_id, "route": route}
        started = time.perf_counter()
        log_event(_LOG, "bridge.request.started", **fields)
        try:
            response = await call_next(request)
        except Exception:
            log_event(_LOG, "bridge.request.failed", level=logging.ERROR, exc_info=True, **fields)
            raise
        status = response.status_code
        rejected = status >= 400
        reason = {401: "authentication", 403: "policy", 422: "validation", 502: "upstream"}.get(
            status, "http_error" if rejected else "accepted"
        )
        log_event(
            _LOG, "bridge.request.rejected" if rejected else "bridge.request.finished",
            level=logging.WARNING if rejected else logging.DEBUG, **fields,
            status_code=status, reason=reason,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return response


    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=_ALLOWED_ORIGIN_REGEX,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "X-NelManTrans-Token"],
    )

    def _require_token(token: str | None) -> None:
        if not auth_token:
            return
        if not token or not hmac.compare_digest(token, auth_token):
            raise HTTPException(status_code=401, detail="Invalid or missing bridge token")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "nelmantrans-bridge"}

    @app.post("/v1/chapter/sync")
    async def sync_chapter(
        request: Request,
        payload: ChapterSyncPayload,
        x_nelmantrans_token: str | None = Header(default=None),
    ) -> dict[str, object]:
        _require_token(x_nelmantrans_token)
        request_id = request.state.diagnostics_id
        fields = {
            "request_id": request_id, "trace_id": request_id, "chapter_id": payload.chapter_id,
        }
        started = time.perf_counter()
        try:
            if image_fetcher is None:
                images = await default_fetch_images(
                    payload.page_urls, config=cfg, request_id=request_id,
                )
            else:
                images = await image_fetcher(payload.page_urls)
        except ValueError as exc:
            log_event(
                _LOG, "bridge.sync.rejected", level=logging.WARNING, reason="image_policy",
                exc_info=True, **fields,
            )
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            log_event(
                _LOG, "bridge.sync.failed", level=logging.ERROR, reason="image_fetch",
                exc_info=True, **fields,
            )
            raise HTTPException(
                status_code=502, detail=f"Failed fetching MangaDex page images: {exc}"
            ) from exc

        clamped_idx = max(0, min(len(images) - 1, payload.current_page))
        if on_chapter_sync_traced is not None:
            on_chapter_sync_traced(
                payload.series_id, payload.series_title, payload.chapter_id, payload.chapter_label,
                images, clamped_idx, payload.source_language, payload.original_language, request_id,
            )
        elif on_chapter_sync_full is not None:
            on_chapter_sync_full(
                payload.series_id,
                payload.series_title,
                payload.chapter_id,
                payload.chapter_label,
                images,
                clamped_idx,
                payload.source_language,
                payload.original_language,
            )
        else:
            on_chapter_sync(
                payload.series_id,
                payload.series_title,
                payload.chapter_id,
                payload.chapter_label,
                images,
                clamped_idx,
            )
        log_event(
            _LOG, "bridge.sync.completed", level=logging.INFO, **fields,
            page_count=len(images), missing_count=sum(not image for image in images),
            bytes_count=sum(len(image) for image in images), page_index=clamped_idx,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return {
            "status": "synced",
            "request_id": request_id,
            "chapter_id": payload.chapter_id,
            "pages": len(images),
            "current_page": clamped_idx,
        }

    @app.post("/v1/page/focus")
    async def focus_page(
        payload: PageFocusPayload,
        x_nelmantrans_token: str | None = Header(default=None),
    ) -> dict[str, object]:
        _require_token(x_nelmantrans_token)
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
        on_chapter_sync_full: ChapterSyncFullCallback | None = None,
        on_chapter_sync_traced: ChapterSyncTracedCallback | None = None,
        host: str = "127.0.0.1",
        port: int = 18765,
        image_fetcher: ImageFetcher | None = None,
        config: BridgeConfig | None = None,
        auth_token: str | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._app = create_bridge_app(
            on_chapter_sync=on_chapter_sync,
            on_page_focus=on_page_focus,
            on_chapter_sync_full=on_chapter_sync_full,
            on_chapter_sync_traced=on_chapter_sync_traced,
            image_fetcher=image_fetcher,
            config=config,
            auth_token=auth_token,
        )
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://{self._host}:{self._port}"

    def start(self, *, timeout_seconds: float = 3.0) -> None:
        if self._thread is not None and self._thread.is_alive():
            return

        # Pre-flight bind check fails immediately if port is already occupied.
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind((self._host, self._port))
        except OSError as exc:
            raise BridgeStartError(
                f"Cannot start LocalBridgeServer on {self._host}:{self._port}: {exc}"
            ) from exc

        config = uvicorn.Config(
            self._app,
            host=self._host,
            port=self._port,
            log_config=None,
            access_log=False,
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()

        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            if self._server.started:
                return
            if not self._thread.is_alive():
                raise BridgeStartError(
                    f"LocalBridgeServer exited prematurely on {self._host}:{self._port}"
                )
            time.sleep(0.02)
        raise BridgeStartError(
            f"LocalBridgeServer timed out starting on {self._host}:{self._port}"
        )

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
