"""Build a local support archive from an immutable copy of sanitized records."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from nelmantrans import __version__
from nelmantrans.infrastructure.diagnostics.runtime import DiagnosticsRuntime


def export_diagnostics(
    runtime: DiagnosticsRuntime,
    destination: Path,
    *,
    model_present: bool = False,
    cli_present: bool = False,
) -> Path:
    runtime.flush()
    with TemporaryDirectory(prefix="nelmantrans-support-", dir=destination.parent) as temp:
        scratch = Path(temp)
        logs = runtime.snapshot_segments(scratch)
        first: str | None = None
        last: str | None = None
        for path in logs:
            with path.open(encoding="utf-8") as source:
                for line in source:
                    ts = json.loads(line)["ts"]
                    first = min(first, ts) if first else ts
                    last = max(last, ts) if last else ts
        manifest = {
            "schema_version": 1,
            "session_id": runtime.session_id,
            "app_version": __version__,
            "platform": sys.platform,
            "level": runtime.level,
            "model_present": model_present,
            "cli_present": cli_present,
            "dropped": runtime.dropped_counts,
            "first_ts": first,
            "last_ts": last,
            "file_available": runtime.file_available,
        }
        archive = scratch / "support.zip"
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as output:
            output.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            for path in logs:
                output.write(path, f"logs/{path.name}")
        archive.replace(destination)
    return destination
