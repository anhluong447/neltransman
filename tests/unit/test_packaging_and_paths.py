"""Unit tests for packaged schema resource resolution and user-writable data directories."""

from __future__ import annotations

import inspect
import json
import tomllib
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


_REPO = Path(__file__).resolve().parents[2]


def test_bridge_and_userscript_are_removed() -> None:
    assert not (_REPO / "userscripts").exists()
    assert not (_REPO / "src" / "nelmantrans" / "infrastructure" / "bridge").exists()
    pyproject = tomllib.loads((_REPO / "pyproject.toml").read_text("utf-8"))
    deps = pyproject["project"]["dependencies"]
    assert not any(d.startswith(("fastapi", "uvicorn")) for d in deps)


def test_cli_has_no_bridge_flag() -> None:
    from nelmantrans.composition import main as main_mod

    assert "--no-bridge" not in inspect.getsource(main_mod)


def test_readme_is_end_user_facing() -> None:
    readme = (_REPO / "README.md").read_text(encoding="utf-8")
    lowered = readme.casefold()
    for banned in ("userscript", "tampermonkey", "bridge", "18765"):
        assert banned not in lowered, banned
    for line in readme.splitlines():
        if "MangaDex" in line:
            assert "không liên kết" in line, line
    assert "https://aistudio.google.com/apikey" in readme
    assert (_REPO / "docs" / "DEVELOPMENT.md").is_file()


def test_readme_install_keeps_checkout_paths() -> None:
    # Non-editable installs resolve the repo root to site-packages, moving models/ and data/
    # to the user data dir; the README tells users to use the checkout's models/ folder.
    readme = (_REPO / "README.md").read_text(encoding="utf-8")
    assert r"uv pip install --python .\.venv\Scripts\python.exe -e ." in readme
    assert r"models\comictextdetector.pt.onnx" in readme
    assert resolve_default_model_path(repo_root=_REPO) == (
        _REPO / "models" / "comictextdetector.pt.onnx"
    )



def test_pyinstaller_spec_builds_windowed_onedir_app() -> None:
    spec = (_REPO / "packaging" / "nelmantrans.spec").read_text(encoding="utf-8")
    assert "name=\"NelManTrans\"" in spec
    assert "COLLECT(" in spec  # onedir, not onefile
    assert "console=False" in spec
    assert "collect_data_files(\"nelmantrans\")" in spec
    build = (_REPO / "packaging" / "build.ps1").read_text(encoding="utf-8")
    assert "--self-check" in build
    assert "Compress-Archive" in build
    dev_extra = tomllib.loads((_REPO / "pyproject.toml").read_text("utf-8"))["project"][
        "optional-dependencies"
    ]["dev"]
    assert any(d.startswith("pyinstaller") for d in dev_extra)


def test_release_workflow_builds_zip_on_version_tags() -> None:
    wf = (_REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "tags:" in wf and '"v*"' in wf
    assert "workflow_dispatch" in wf
    assert "runs-on: windows-latest" in wf
    assert r"packaging\build.ps1" in wf
    assert "gh release create" in wf
    assert "startsWith(github.ref, 'refs/tags/v')" in wf
    # Tag must match the package version so the zip name is right.
    assert "nelmantrans.__version__" in wf


def test_docs_cover_portable_windows_download_and_release() -> None:
    readme = (_REPO / "README.md").read_text(encoding="utf-8")
    assert "https://github.com/anhluong447/neltransman/releases/latest" in readme
    assert "NelManTrans.exe" in readme
    assert "Run anyway" in readme
    assert r"%LOCALAPPDATA%\NelManTrans" in readme

    dev_doc = (_REPO / "docs" / "DEVELOPMENT.md").read_text(encoding="utf-8")
    assert r"packaging\build.ps1" in dev_doc
    assert "git tag" in dev_doc


def test_readme_showcase_screenshots_exist() -> None:
    import re

    readme = (_REPO / "README.md").read_text(encoding="utf-8")
    refs = set(re.findall(r"docs/screenshots/[A-Za-z0-9_.-]+\.png", readme))
    assert len(refs) >= 4
    for rel in sorted(refs):
        path = _REPO / rel
        assert path.is_file(), f"Missing README screenshot: {rel}"
        assert path.stat().st_size > 10_000, f"Empty/corrupt screenshot: {rel}"
