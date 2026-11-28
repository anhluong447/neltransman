from __future__ import annotations

import asyncio

import httpx
from fastapi.testclient import TestClient

from nelmantrans.domain.catalog_models import CatalogQuery
from nelmantrans.infrastructure.bridge.http_server import (
    BridgeConfig,
    create_bridge_app,
    default_fetch_images,
)
from nelmantrans.infrastructure.catalog import MangaDexApiClient
from nelmantrans.infrastructure.diagnostics import start_diagnostics


def test_catalog_429_logs_attempt_delay_and_outcome(tmp_path):
    statuses = iter((429, 200))

    def handler(request):
        return httpx.Response(
            next(statuses), headers={"Retry-After": "0.01"}, json={"data": []}
        )

    with (
        start_diagnostics(tmp_path, "DEBUG") as runtime,
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        MangaDexApiClient(http_client=client) as catalog,
    ):
        assert catalog.search_manga(CatalogQuery(search_text="TOP_SECRET")) == ()
        assert runtime.flush()
        records = runtime.read_since(0).records
        retry = next(row for row in records if row.event == "catalog.http.retry")
        assert retry.context["status_code"] == 429 and retry.context["retry_delay_ms"] == 10
        assert any(row.event == "catalog.http.finished" for row in records)
        assert "TOP_SECRET" not in str(records)


def test_bridge_trace_has_safe_rejection_and_success_metadata(tmp_path):
    async def fetch(urls):
        return (b"image",)

    app = create_bridge_app(
        on_chapter_sync=lambda *args: None, on_page_focus=lambda *args: None,
        image_fetcher=fetch, auth_token="TOP_SECRET",
    )
    payload = {
        "series_id": "series", "series_title": "TOP_SECRET", "chapter_id": "chapter",
        "chapter_label": "Ch. 1", "current_page": 0, "page_urls": ["https://fixture.invalid/p"],
    }
    with start_diagnostics(tmp_path, "DEBUG") as runtime, TestClient(app) as client:
        assert client.post("/v1/chapter/sync", json=payload).status_code in (401, 403)
        response = client.post(
            "/v1/chapter/sync", json=payload, headers={"X-NelManTrans-Token": "TOP_SECRET"},
        )
        assert response.status_code == 200
        request_id = response.json()["request_id"]
        assert runtime.flush()
        records = runtime.read_since(0).records
        assert any(row.event == "bridge.request.rejected" for row in records)
        sync = next(row for row in records if row.event == "bridge.sync.completed")
        assert sync.context["request_id"] == request_id
        assert "TOP_SECRET" not in str(records)


def test_bridge_trace_identifies_failed_page_in_a_partial_download(tmp_path):
    def handler(request):
        if request.url.path.endswith("ok.png"):
            return httpx.Response(200, content=b"image", headers={"Content-Type": "image/png"})
        return httpx.Response(404)

    async def fetch():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await default_fetch_images(
                ["https://fixture.invalid/ok.png", "https://fixture.invalid/TOP_SECRET.png"],
                config=BridgeConfig(
                    allowed_hosts=("fixture.invalid",),
                    allow_private_ips=True,
                    report_at_home=False,
                ),
                http_client=client, request_id="bridge-partial",
            )

    with start_diagnostics(tmp_path, "INFO") as runtime:
        assert asyncio.run(fetch()) == (b"image", b"")
        assert runtime.flush()
        rows = runtime.read_since(0).records
        failed = next(row for row in rows if row.event == "bridge.page.failed")
        assert failed.context["trace_id"] == "bridge-partial"
        assert failed.context["page_index"] == 1
        assert failed.context["status_code"] == 404
        assert "TOP_SECRET" not in str(rows)
