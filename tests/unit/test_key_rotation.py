"""Unit tests for KeyModelRotator circular multi-key/model fallback and .env loader."""

from __future__ import annotations

import threading
from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path

import pytest

from nelmantrans.composition.env_loader import load_gemini_env
from nelmantrans.infrastructure.translators.key_rotation import (
    KeyModelRotator,
    KeyRotationConfig,
    KeyRotationExhaustedError,
    RotatorCallError,
    mask_key,
)


def test_mask_key_hides_middle_and_short_secrets() -> None:
    secret = "AQ.Ab8RN6L_FAKE_SECRET_TOKEN_4cm5Q"
    masked = mask_key(secret)
    assert masked == "AQ.Ab8...4cm5Q"
    assert "FAKE_SECRET" not in masked
    assert mask_key("short") == "***"
    assert mask_key("") == "***"


def test_rotator_rotates_models_and_keys_on_429_and_respects_cooldown() -> None:
    now = [100.0]
    rotator = KeyModelRotator(
        KeyRotationConfig(
            api_keys=("KEY_AAA_000001", "KEY_BBB_000002", "KEY_CCC_000003"),
            models_priority=("m1", "m2"),
            active_key_index=0,
            rate_limit_cooldown_seconds=30.0,
        ),
        clock=lambda: now[0],
    )
    calls: list[tuple[str, str]] = []

    def _call(key: str, model: str) -> str:
        calls.append((key, model))
        # Key 0 hits 429 on both m1 and m2 -> must rotate to Key 1, which succeeds on m1
        if key == "KEY_AAA_000001":
            raise RotatorCallError("quota", category="quota", status_code=429)
        return f"ok:{key}:{model}"

    res = rotator.execute(_call)
    assert res.key_index == 1
    assert res.model == "m1"
    assert res.rotations == 1
    assert calls == [
        ("KEY_AAA_000001", "m1"),
        ("KEY_AAA_000001", "m2"),
        ("KEY_BBB_000002", "m1"),
    ]
    # Next call starts directly at active healthy Key 1 (no wasted call on cooled-down Key 0)
    calls.clear()
    res2 = rotator.execute(_call)
    assert res2.key_index == 1
    assert calls == [("KEY_BBB_000002", "m1")]


def test_rotator_jumps_immediately_on_auth_401_and_skips_404_models() -> None:
    rotator = KeyModelRotator(
        KeyRotationConfig(
            api_keys=("DEAD_KEY_00001", "GOOD_KEY_00002"),
            models_priority=("missing-model", "good-model", "fallback-model"),
            active_key_index=0,
        )
    )
    calls: list[tuple[str, str]] = []

    def _call(key: str, model: str) -> str:
        calls.append((key, model))
        if key == "DEAD_KEY_00001":
            raise RotatorCallError("unauthorized", category="auth", status_code=401)
        if model == "missing-model":
            raise RotatorCallError("not found", category="not_found", status_code=404)
        return "ok"

    res = rotator.execute(_call)
    assert res.key_index == 1
    assert res.model == "good-model"
    # Dead key jumped immediately after first 401 (did NOT try good-model or fallback-model)
    assert calls == [
        ("DEAD_KEY_00001", "missing-model"),
        ("GOOD_KEY_00002", "missing-model"),
        ("GOOD_KEY_00002", "good-model"),
    ]

    # Subsequent call skips BOTH dead key AND 404 model
    calls.clear()
    res2 = rotator.execute(_call)
    assert res2.model == "good-model"
    assert calls == [("GOOD_KEY_00002", "good-model")]


def test_rotator_format_fallback_exhaustion_masks_secrets_and_thread_safety() -> None:
    secret_a = "SECRET_ALPHA_99999"
    secret_b = "SECRET_BETA_88888"
    rotator = KeyModelRotator(
        KeyRotationConfig(
            api_keys=(secret_a, secret_b),
            models_priority=("m_bad", "m_good"),
        )
    )

    # All fail -> error payload must NEVER expose raw keys
    with pytest.raises(KeyRotationExhaustedError) as exc_info:
        rotator.execute(
            lambda _k, _m: (_ for _ in ()).throw(
                RotatorCallError("bad json", category="format", status_code=200)
            )
        )
    joined_err = str(exc_info.value) + " ".join(exc_info.value.errors)
    assert secret_a not in joined_err
    assert secret_b not in joined_err
    assert mask_key(secret_a) in joined_err

    # Cancellation raises CancelledError immediately
    with pytest.raises(CancelledError):
        rotator.execute(lambda _k, _m: "x", is_cancelled=lambda: True)

    # Concurrent execution safety
    rotator2 = KeyModelRotator(
        KeyRotationConfig(
            api_keys=(secret_a, secret_b),
            models_priority=("m1", "m2"),
        )
    )
    counter = 0
    lock = threading.Lock()

    def _concurrent_call(key: str, model: str) -> str:
        nonlocal counter
        with lock:
            counter += 1
            c = counter
        if c % 3 == 0:
            raise RotatorCallError("rl", category="quota", status_code=429)
        return f"{mask_key(key)}:{model}"

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: rotator2.execute(_concurrent_call), range(12)))
    assert len(results) == 12


def test_load_gemini_env_prefers_os_env_over_dotenv_and_wraps_index(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "\n".join(
            [
                "# comment",
                "GEMINI_BASE_URL=https://example.invalid/v1beta/openai",
                "GEMINI_API_KEYS=KEY_ONE_111111, KEY_TWO_222222",
                "GEMINI_ACTIVE_KEY_INDEX=5",
                "GEMINI_MODELS=m-fast,m-smart",
            ]
        ),
        encoding="utf-8",
    )

    loaded = load_gemini_env(repo_root=tmp_path, environ={})
    assert loaded.source == "dotenv"
    assert loaded.base_url == "https://example.invalid/v1beta/openai"
    assert loaded.api_keys == ("KEY_ONE_111111", "KEY_TWO_222222")
    assert loaded.active_key_index == 1  # 5 % 2
    assert loaded.models_priority == ("m-fast", "m-smart")

    override = load_gemini_env(
        repo_root=tmp_path,
        environ={"GEMINI_API_KEYS": "ENV_KEY_999999"},
    )
    assert override.source == "env"
    assert override.api_keys == ("ENV_KEY_999999",)
