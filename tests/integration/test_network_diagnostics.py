from __future__ import annotations

import httpx

from nelmantrans.domain.catalog_models import CatalogQuery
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
