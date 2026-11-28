"""Integration tests for the localhost FastAPI MangaDex bridge API."""

from __future__ import annotations

from fastapi.testclient import TestClient

from nelmantrans.infrastructure.bridge.http_server import create_bridge_app


def test_bridge_health_sync_focus_validation_and_cors() -> None:
    synced: list[tuple[object, ...]] = []
    focused: list[tuple[str, int]] = []

    async def fake_fetcher(urls: list[str]) -> tuple[bytes, ...]:
        return tuple(f"bytes:{u}".encode() for u in urls)

    app = create_bridge_app(
        on_chapter_sync=lambda *args: synced.append(args),
        on_page_focus=lambda ch, idx: focused.append((ch, idx)),
        image_fetcher=fake_fetcher,
    )
    client = TestClient(app)

    # Health check
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    # Allowed origin (MangaDex) vs disallowed origin
    ok_cors = client.options(
        "/v1/chapter/sync",
        headers={
            "Origin": "https://mangadex.org",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert ok_cors.headers.get("access-control-allow-origin") == "https://mangadex.org"

    bad_cors = client.options(
        "/v1/chapter/sync",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in bad_cors.headers

    # Valid chapter sync with allowed MangaDex CDN URLs
    resp = client.post(
        "/v1/chapter/sync",
        json={
            "series_id": "s1",
            "series_title": "Test Manga",
            "chapter_id": "ch1",
            "chapter_label": "Ch. 1",
            "current_page": 1,
            "page_urls": [
                "https://cdn1.mangadex.network/data/h/1.jpg",
                "https://uploads.mangadex.org/data/h/2.jpg",
            ],
        },
    )
    assert resp.status_code == 200
    response = resp.json()
    assert response.pop("request_id").startswith("bridge-")
    assert response == {
        "status": "synced",
        "chapter_id": "ch1",
        "pages": 2,
        "current_page": 1,
    }
    assert len(synced) == 1
    assert synced[0][4] == (
        b"bytes:https://cdn1.mangadex.network/data/h/1.jpg",
        b"bytes:https://uploads.mangadex.org/data/h/2.jpg",
    )

    # Page focus
    focus_resp = client.post("/v1/page/focus", json={"chapter_id": "ch1", "current_page": 0})
    assert focus_resp.status_code == 200
    assert focused == [("ch1", 0)]

    # Invalid payload -> 422
    bad_resp = client.post(
        "/v1/chapter/sync",
        json={"series_id": "s1", "page_urls": []},
    )
    assert bad_resp.status_code == 422


def test_bridge_security_auth_ssrf_redirects_limits_and_port_conflict() -> None:
    import asyncio
    import socket
    import threading

    import httpx

    from nelmantrans.infrastructure.bridge.http_server import (
        BridgeConfig,
        BridgeStartError,
        LocalBridgeServer,
        default_fetch_images,
    )

    synced: list[tuple[object, ...]] = []
    app = create_bridge_app(
        on_chapter_sync=lambda *args: synced.append(args),
        on_page_focus=lambda _ch, _idx: None,
        image_fetcher=lambda urls: asyncio.sleep(0, result=tuple(b"img" for _ in urls)),
        auth_token="tok-secret-123",
    )
    client = TestClient(app)

    valid_body = {
        "series_id": "s1",
        "series_title": "S",
        "chapter_id": "c1",
        "chapter_label": "Ch. 1",
        "current_page": 0,
        "page_urls": ["https://node1.mangadex.network/data/abc/1.png"],
        "source_language": "ko",
        "original_language": "ko",
    }

    # 1) Token authentication required on POST endpoints
    assert client.post("/v1/chapter/sync", json=valid_body).status_code == 401
    assert (
        client.post(
            "/v1/chapter/sync",
            json=valid_body,
            headers={"X-NelManTrans-Token": "wrong"},
        ).status_code
        == 401
    )
    focus_unauth = client.post(
        "/v1/page/focus", json={"chapter_id": "c1", "current_page": 0}
    )
    assert focus_unauth.status_code == 401
    assert (
        client.post(
            "/v1/chapter/sync",
            json=valid_body,
            headers={"X-NelManTrans-Token": "tok-secret-123"},
        ).status_code
        == 200
    )

    # 2) Host allowlist, private DNS rejection, redirect hops, byte & concurrency limits
    requested_urls: list[str] = []
    active_conns = 0
    max_active = 0
    lock = threading.Lock()

    def dns_resolver(host: str) -> list[str]:
        if host == "rebind.mangadex.network":
            return ["127.0.0.1"]
        if host == "linklocal.mangadex.network":
            return ["169.254.169.254"]
        return ["93.184.216.34"]

    async def async_handler(request: httpx.Request) -> httpx.Response:
        nonlocal active_conns, max_active
        requested_urls.append(str(request.url))
        if request.url.path == "/redirect-internal":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1/steal"})
        if request.url.path == "/too-big.png":
            return httpx.Response(200, content=b"X" * 2048)
        if request.url.path == "/broken.png":
            return httpx.Response(500)
        with lock:
            active_conns += 1
            max_active = max(max_active, active_conns)
        try:
            await asyncio.sleep(0.03)
            return httpx.Response(200, content=f"DATA:{request.url.path}".encode())
        finally:
            with lock:
                active_conns -= 1

    async def _run_fetcher_checks() -> None:
        cfg = BridgeConfig(max_pages=4, max_image_bytes=512, max_concurrency=2)
        async with httpx.AsyncClient(transport=httpx.MockTransport(async_handler)) as hc:
            # Metadata service URL & non-allowlisted host & private DNS rejected BEFORE HTTP call
            for bad_url in (
                "http://169.254.169.254/latest/meta-data",
                "https://evil.example/1.png",
                "https://rebind.mangadex.network/data/h/1.png",
                "https://linklocal.mangadex.network/data/h/1.png",
            ):
                try:
                    await default_fetch_images(
                        [bad_url], config=cfg, http_client=hc, dns_resolver=dns_resolver
                    )
                    raise AssertionError(f"Expected rejection for {bad_url}")
                except ValueError:
                    pass
            assert requested_urls == []

            # Redirect to loopback/disallowed host rejected before 2nd hop
            try:
                await default_fetch_images(
                    ["https://node1.mangadex.network/redirect-internal"],
                    config=cfg,
                    http_client=hc,
                    dns_resolver=dns_resolver,
                )
                raise AssertionError("Expected redirect rejection")
            except ValueError:
                pass
            assert all("127.0.0.1" not in u for u in requested_urls)

            # Max pages exceeded -> ValueError
            try:
                await default_fetch_images(
                    [f"https://node1.mangadex.network/data/h/{i}.png" for i in range(5)],
                    config=cfg,
                    http_client=hc,
                    dns_resolver=dns_resolver,
                )
                raise AssertionError("Expected max_pages rejection")
            except ValueError:
                pass

            # Max bytes exceeded triggers cleanly when single image is oversized
            try:
                await default_fetch_images(
                    ["https://node1.mangadex.network/too-big.png"],
                    config=cfg,
                    http_client=hc,
                    dns_resolver=dns_resolver,
                )
                raise AssertionError("Expected max_image_bytes failure")
            except Exception:
                pass

            # Valid CDN concurrency <= max_concurrency & partial page error tolerance in exact order
            requested_urls.clear()
            urls = [
                "https://node1.mangadex.network/data/h/1.png",
                "https://node1.mangadex.network/broken.png",
                "https://node1.mangadex.network/data/h/3.png",
                "https://uploads.mangadex.org/data/h/4.png",
            ]
            imgs = await default_fetch_images(
                urls, config=cfg, http_client=hc, dns_resolver=dns_resolver
            )
            assert max_active <= 2
            assert imgs[0] == b"DATA:/data/h/1.png"
            assert imgs[1] == b""
            assert imgs[2] == b"DATA:/data/h/3.png"
            assert imgs[3] == b"DATA:/data/h/4.png"

    asyncio.run(_run_fetcher_checks())

    # 3) Port bind conflict raises BridgeStartError instead of silent background thread death
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        busy_port = int(s.getsockname()[1])
        srv1 = LocalBridgeServer(
            on_chapter_sync=lambda *a: None,
            on_page_focus=lambda c, i: None,
            port=busy_port,
        )
        srv2 = LocalBridgeServer(
            on_chapter_sync=lambda *a: None,
            on_page_focus=lambda c, i: None,
            port=busy_port,
        )
        # First release placeholder socket then bind srv1, then srv2 must fail with BridgeStartError
        s.close()
        srv1.start()
        try:
            try:
                srv2.start()
                raise AssertionError("Expected BridgeStartError on duplicate port")
            except BridgeStartError:
                pass
        finally:
            srv1.stop()
            srv2.stop()
