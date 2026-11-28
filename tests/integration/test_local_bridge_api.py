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

    # Valid chapter sync
    resp = client.post(
        "/v1/chapter/sync",
        json={
            "series_id": "s1",
            "series_title": "Test Manga",
            "chapter_id": "ch1",
            "chapter_label": "Ch. 1",
            "current_page": 1,
            "page_urls": ["https://example.org/1.jpg", "https://example.org/2.jpg"],
        },
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "synced",
        "chapter_id": "ch1",
        "pages": 2,
        "current_page": 1,
    }
    assert len(synced) == 1
    assert synced[0][4] == (b"bytes:https://example.org/1.jpg", b"bytes:https://example.org/2.jpg")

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
