"""--self-check verifies a (frozen) build headlessly; agy never flashes a console window."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest


def test_self_check_passes_in_dev_env(tmp_path: Path, monkeypatch) -> None:
    from nelmantrans.composition.self_check import run_self_check

    monkeypatch.setenv("NELMANTRANS_DATA_DIR", str(tmp_path / "data"))
    assert run_self_check() == []


def test_self_check_reports_unwritable_data_dir(tmp_path: Path, monkeypatch) -> None:
    from nelmantrans.composition.self_check import run_self_check

    blocker = tmp_path / "file-not-dir"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("NELMANTRANS_DATA_DIR", str(blocker / "data"))
    failures = run_self_check()
    assert any(f.startswith("data_dir:") for f in failures)


def test_main_self_check_exit_code(tmp_path: Path, monkeypatch) -> None:
    from nelmantrans.composition.main import main

    monkeypatch.setenv("NELMANTRANS_DATA_DIR", str(tmp_path / "data"))
    assert main(["--self-check", "--log-dir", str(tmp_path / "logs")]) == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only console flag")
def test_agy_worker_spawns_without_console_window(tmp_path: Path, monkeypatch) -> None:
    from nelmantrans.infrastructure.translators import agy_cli_translator as mod

    captured: dict[str, object] = {}

    class _Stop(Exception):
        pass

    def fake_popen(*args, **kwargs):
        captured.update(kwargs)
        raise _Stop

    monkeypatch.setattr(mod.subprocess, "Popen", fake_popen)
    with pytest.raises(_Stop):
        mod._StreamWorker(
            command=("agy",), model="m", effort="low",
            schema_path=tmp_path / "s.json", allowed_dir=tmp_path,
        )
    assert captured.get("creationflags") == subprocess.CREATE_NO_WINDOW
