"""Unit tests for packaged schema resource resolution and user-writable data directories."""

from __future__ import annotations

import json
from pathlib import Path

from nelmantrans.composition.container import resolve_default_data_dir, resolve_default_model_path
from nelmantrans.resources import get_batch_translation_schema_path, get_translation_schema_path


def test_packaged_translation_schema_loads_from_resources() -> None:
    schema_path = get_translation_schema_path()
    assert schema_path.exists()
    data = json.loads(schema_path.read_text(encoding="utf-8"))
    assert data["title"] == "MangaPageTranslation"
    assert "boxes" in data["properties"]

    batch_path = get_batch_translation_schema_path()
    assert batch_path.exists()
    batch_data = json.loads(batch_path.read_text(encoding="utf-8"))
    assert "pages" in batch_data["properties"]


def test_resolve_default_data_and_model_paths_respect_env_and_fallback(
    monkeypatch, tmp_path: Path
) -> None:
    custom_data = tmp_path / "custom_data"
    custom_model = tmp_path / "custom.onnx"
    monkeypatch.setenv("NELMANTRANS_DATA_DIR", str(custom_data))
    monkeypatch.setenv("NELMANTRANS_MODEL_PATH", str(custom_model))
    assert resolve_default_data_dir() == custom_data
    assert resolve_default_model_path() == custom_model

    # Simulate installed wheel outside checkout (no pyproject.toml beside package)
    monkeypatch.delenv("NELMANTRANS_DATA_DIR", raising=False)
    monkeypatch.delenv("NELMANTRANS_MODEL_PATH", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    out_dir = resolve_default_data_dir(repo_root=tmp_path / "missing_repo")
    assert out_dir == tmp_path / "LocalAppData" / "NelManTrans"
    out_model = resolve_default_model_path(repo_root=tmp_path / "missing_repo")
    assert out_model == out_dir / "models" / "comictextdetector.pt.onnx"
