"""agy is opt-in: its absence only matters when the user picked the agy backend."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from nelmantrans.composition.container import AppConfig, AppContainer
from nelmantrans.composition.startup_checks import (
    AGY_MISSING_MESSAGE,
    AGY_MISSING_TITLE,
    startup_warnings,
)
from nelmantrans.presentation.app.intents import UpdateSettingsIntent

_MODEL = Path("C:/models/comictextdetector.pt.onnx")


def test_gemini_user_without_agy_gets_no_warning() -> None:
    assert startup_warnings(
        backend="ocr_gemini_api", model_present=True, cli_present=False, model_path=_MODEL
    ) == ()


def test_agy_user_without_agy_is_told_how_to_fix_it() -> None:
    warnings = startup_warnings(
        backend="agy_cli", model_present=True, cli_present=False, model_path=_MODEL
    )
    assert warnings == ((AGY_MISSING_TITLE, AGY_MISSING_MESSAGE),)


def test_agy_user_with_agy_gets_no_warning() -> None:
    assert startup_warnings(
        backend="agy_cli", model_present=True, cli_present=True, model_path=_MODEL
    ) == ()


def test_missing_model_warns_for_every_backend() -> None:
    for backend in ("ocr_gemini_api", "agy_cli"):
        warnings = startup_warnings(
            backend=backend, model_present=False, cli_present=True, model_path=_MODEL
        )
        assert len(warnings) == 1
        assert str(_MODEL) in warnings[0][1]


def test_container_notifies_backend_listeners_on_switch(tmp_path: Path) -> None:
    cfg = AppConfig(
        db_path=tmp_path / "s.db", work_dir=tmp_path / "work", cover_cache_dir=tmp_path / "c"
    )
    container = AppContainer(cfg)
    try:
        seen: list[str] = []
        container.add_backend_listener(seen.append)
        settings = container.app_store.state.settings
        container.app_store.dispatch(
            UpdateSettingsIntent(replace(settings, translation_backend="agy_cli"))
        )
        assert seen == ["agy_cli"]
        assert container.get_active_backend() == "agy_cli"
    finally:
        container.close()


def test_missing_model_is_silent_when_auto_download_runs() -> None:
    assert startup_warnings(
        backend="ocr_gemini_api", model_present=False, cli_present=True, model_path=_MODEL,
        model_auto_download=True,
    ) == ()
