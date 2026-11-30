"""Gemini key onboarding: parsing pasted keys, persisting them to .env, hot-swapping the rotator."""

from __future__ import annotations

from pathlib import Path

import httpx

from nelmantrans.composition.env_loader import GeminiEnvSettings, load_gemini_env, save_gemini_keys
from nelmantrans.composition.gemini_setup import gemini_status_text, key_target_path
from nelmantrans.infrastructure.translators import GeminiApiConfig, GeminiApiTranslator
from nelmantrans.presentation.views.gemini_setup_dialog import parse_api_keys


def test_parse_api_keys_splits_mixed_separators_and_dedupes_in_order() -> None:
    assert parse_api_keys(" k1, k2\n\nk1\tk3 ") == ("k1", "k2", "k3")


def test_parse_api_keys_blank_text_is_empty() -> None:
    assert parse_api_keys("  \n ,, ") == ()


def test_save_gemini_keys_replaces_key_lines_and_preserves_others(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("# c\nGEMINI_MODELS=a,b\nGEMINI_API_KEY=old\n", encoding="utf-8")

    assert save_gemini_keys(env, ("x", "y")) == env

    lines = env.read_text(encoding="utf-8").splitlines()
    assert "# c" in lines
    assert "GEMINI_MODELS=a,b" in lines
    assert "GEMINI_API_KEYS=x,y" in lines
    assert "GEMINI_API_KEY=old" not in lines
    loaded = load_gemini_env(data_dir=tmp_path, environ={})
    assert loaded.api_keys == ("x", "y")
    assert loaded.models_priority == ("a", "b")


def test_save_gemini_keys_overwrites_existing_keys_line_once(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEYS=a\nOTHER=1\n", encoding="utf-8")
    save_gemini_keys(env, ("b",))
    assert env.read_text(encoding="utf-8").splitlines() == ["GEMINI_API_KEYS=b", "OTHER=1"]


def test_os_single_key_overrides_a_saved_list(tmp_path: Path) -> None:
    save_gemini_keys(tmp_path / ".env", ("file-key", "backup"))
    loaded = load_gemini_env(data_dir=tmp_path, environ={"GEMINI_API_KEY": "os-key"})
    assert loaded.api_keys == ("os-key",)
    assert loaded.source == "env"


def test_save_gemini_keys_creates_missing_parent_dirs(tmp_path: Path) -> None:
    env = tmp_path / "nested" / "dir" / ".env"
    save_gemini_keys(env, ("k",))
    assert env.read_text(encoding="utf-8").splitlines() == ["GEMINI_API_KEYS=k"]


def test_key_target_path_prefers_loaded_env_file(tmp_path: Path) -> None:
    found = tmp_path / "repo" / ".env"
    assert key_target_path(GeminiEnvSettings(env_file_path=found), tmp_path) == found
    assert key_target_path(GeminiEnvSettings(), tmp_path) == tmp_path / ".env"


def test_gemini_status_text_without_keys() -> None:
    assert gemini_status_text((), "none") == "Chưa có key Gemini"


def test_gemini_status_text_previews_and_counts() -> None:
    text = gemini_status_text(("a...1", "b...2", "c...3"), "dotenv")
    assert text == "3 key · a...1, b...2 (+1)"


def test_gemini_status_text_warns_when_os_env_overrides_file() -> None:
    assert "biến môi trường" in gemini_status_text(("a...1",), "env")


def test_translator_replace_keys_hot_swaps_rotator() -> None:
    translator = GeminiApiTranslator(GeminiApiConfig(api_keys=()))
    try:
        assert not translator.has_keys
        translator.replace_keys(("key-number-one",))
        assert translator.has_keys
        assert translator.rotator.key_count == 1
        assert translator.rotator.active_key_index == 0
    finally:
        translator.close()


def test_test_connection_probes_replaced_keys() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Authorization"])
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"ok": true}'}}]}
        )

    translator = GeminiApiTranslator(
        GeminiApiConfig(api_keys=("old-key-0000000",), models_priority=("m",)),
        transport=httpx.MockTransport(handler),
    )
    try:
        translator.replace_keys(("new-key-1111111",))
        probes = translator.test_connection()
    finally:
        translator.close()
    assert [p.ok for p in probes] == [True]
    assert seen == ["Bearer new-key-1111111"]


def test_empty_key_error_points_to_in_app_entry() -> None:
    import pytest

    from nelmantrans.infrastructure.translators.key_rotation import (
        KeyModelRotator,
        KeyRotationConfig,
        KeyRotationExhaustedError,
    )

    rotator = KeyModelRotator(KeyRotationConfig(api_keys=(), models_priority=("m",)))
    with pytest.raises(KeyRotationExhaustedError) as err:
        rotator.execute(lambda key, model: None)
    assert "Nhập key" in str(err.value)
    assert ".env" not in str(err.value)


def test_save_notice_warns_only_when_os_env_overrides() -> None:
    from nelmantrans.composition.gemini_setup import key_save_notice

    assert key_save_notice("dotenv") is None
    assert key_save_notice("none") is None
    notice = key_save_notice("env")
    assert notice is not None and "GEMINI_API_KEYS" in notice


def test_probe_status_keeps_override_suffix() -> None:
    from nelmantrans.composition.gemini_setup import probe_status_text

    plain = probe_status_text(2, 3, "gemini-x", 120.4, "dotenv")
    assert plain == "2/3 key sẵn sàng · gemini-x (120 ms)"
    assert probe_status_text(1, 1, "gemini-x", 5.0, "env").endswith(
        " · biến môi trường hệ thống ghi đè .env"
    )
