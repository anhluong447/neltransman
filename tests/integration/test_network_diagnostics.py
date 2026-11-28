from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from nelmantrans.domain.catalog_models import CatalogQuery
from nelmantrans.infrastructure.bridge.http_server import create_bridge_app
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
