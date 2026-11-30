from __future__ import annotations

import json
import logging
from zipfile import ZipFile

from nelmantrans.infrastructure.diagnostics import start_diagnostics


def test_export_contains_only_approved_files(tmp_path):
    from nelmantrans.infrastructure.diagnostics.export import export_diagnostics

    with start_diagnostics(tmp_path, "DEBUG") as runtime:
        (runtime.session_dir / "nelmantrans.jsonl.secret").write_text("TOP_SECRET")
        logging.getLogger("nelmantrans.test").warning(
            "TOP_SECRET",
            extra={"event": "app.request.failed", "context": {"prompt": "TOP_SECRET"}},
        )
        assert runtime.flush()
        destination = export_diagnostics(runtime, tmp_path / "support.zip", model_present=True)
    with ZipFile(destination) as archive:
        assert sorted(archive.namelist()) == ["logs/nelmantrans.jsonl", "manifest.json"]
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["model_present"] is True
        assert manifest["session_id"] == runtime.session_id
        assert b"TOP_SECRET" not in archive.read("logs/nelmantrans.jsonl")
