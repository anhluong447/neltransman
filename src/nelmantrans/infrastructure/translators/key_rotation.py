"""Thread-safe circular multi-key & multi-model fallback rotation engine."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import CancelledError
from dataclasses import dataclass
from typing import TypeVar

from nelmantrans.infrastructure.diagnostics.records import log_event

_LOG = logging.getLogger(__name__)
T = TypeVar("T")

DEFAULT_GEMINI_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
)


def mask_key(key: str) -> str:
    """Return a non-sensitive masked preview of an API key for logs and UI."""
    clean = (key or "").strip()
    if len(clean) < 10:
        return "***"
    return f"{clean[:6]}...{clean[-5:]}"


class RotatorCallError(RuntimeError):
    """Typed failure raised by a single (api_key, model) attempt inside KeyModelRotator."""

    def __init__(
        self,
        message: str,
        *,
        category: str,  # "auth" | "quota" | "not_found" | "transient" | "format" | "other"
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.status_code = status_code
        self.retry_after = retry_after


class KeyRotationExhaustedError(RuntimeError):
    """Raised when every available (key, model) candidate has been exhausted."""

    def __init__(
        self,
        message: str,
        *,
        category: str,
        errors: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.category = category
        self.errors = errors


@dataclass(frozen=True)
class KeyRotationConfig:
    """Configuration for KeyModelRotator."""

    api_keys: tuple[str, ...]
    models_priority: tuple[str, ...] = DEFAULT_GEMINI_MODELS
    active_key_index: int = 0
    rate_limit_cooldown_seconds: float = 45.0
    transient_retry_delay_seconds: float = 0.5


@dataclass(frozen=True)
class RotationAttemptResult[T]:
    """Successful outcome of a rotated call with sanitized telemetry."""

    value: T
    key_index: int
    masked_key: str
    model: str
    attempts: int
    rotations: int


def _check_cancelled(is_cancelled: Callable[[], bool] | None) -> None:
    if is_cancelled is not None and is_cancelled():
        raise CancelledError("KeyModelRotator call cancelled")


def _sleep_cancellable(seconds: float, is_cancelled: Callable[[], bool] | None) -> None:
    deadline = time.monotonic() + max(0.0, seconds)
    while True:
        _check_cancelled(is_cancelled)
        rem = deadline - time.monotonic()
        if rem <= 0:
            return
        time.sleep(min(0.05, rem))


class KeyModelRotator:
    """Circular multi-key + multi-model fallback engine adapted from Nelir-Wolf.

    Rotation rules:
    - 401/403 (auth): mark key dead and immediately jump to the next key without retrying
      remaining models on the rejected key.
    - 429 (quota/rate limit): attach a timed cooldown to (key_idx, model) and immediately
      fall back to the next model on the same key; once all models on a key are rate-limited
      or failed, rotate circularly to the next key.
    - 404 (not_found): remember unavailable model and skip directly to the next model.
    - 5xx / network timeout (transient): retry once after a short cancellable delay, then
      fall back to the next model / key.
    - format (invalid JSON/schema): try next model without poisoning key health.
    """

    def __init__(
        self,
        config: KeyRotationConfig,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        clean_keys = tuple(k.strip() for k in config.api_keys if k and k.strip())
        clean_models = tuple(m.strip() for m in config.models_priority if m and m.strip())
        if not clean_models:
            clean_models = DEFAULT_GEMINI_MODELS
        self._keys = clean_keys
        self._models = clean_models
        self._cooldown_sec = max(1.0, float(config.rate_limit_cooldown_seconds))
        self._transient_delay = max(0.0, float(config.transient_retry_delay_seconds))
        self._clock = clock or time.monotonic

        self._lock = threading.Lock()
        self._active_key_idx = (
            config.active_key_index % len(clean_keys) if clean_keys else 0
        )
        self._dead_keys: set[int] = set()
        self._unavailable_models: set[str] = set()
        self._cooldowns: dict[tuple[int, str], float] = {}

    @property
    def key_count(self) -> int:
        return len(self._keys)

    @property
    def masked_keys(self) -> tuple[str, ...]:
        return tuple(mask_key(k) for k in self._keys)

    @property
    def models_priority(self) -> tuple[str, ...]:
        return self._models

    @property
    def active_key_index(self) -> int:
        with self._lock:
            return self._active_key_idx

    def _ordered_models(self, *, high_quality: bool) -> tuple[str, ...]:
        if not high_quality:
            return self._models
        # Prefer non-lite / higher capability models first when high_quality=True
        pro_first = [m for m in self._models if "lite" not in m.lower()]
        lite_rest = [m for m in self._models if "lite" in m.lower()]
        return tuple(pro_first + lite_rest)

    def _is_on_cooldown(self, key_idx: int, model: str, now: float) -> bool:
        exp = self._cooldowns.get((key_idx, model))
        if exp is None:
            return False
        if now >= exp:
            self._cooldowns.pop((key_idx, model), None)
            return False
        return True

    def execute(
        self,
        call_fn: Callable[[str, str], T],
        *,
        high_quality: bool = False,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> RotationAttemptResult[T]:
        """Run ``call_fn(api_key, model)`` with model fallback and circular key rotation."""
        _check_cancelled(is_cancelled)
        if not self._keys:
            raise KeyRotationExhaustedError(
                "Chưa có key Gemini — vào Cài đặt → Dịch → Nhập key…",
                category="auth",
            )

        models = self._ordered_models(high_quality=high_quality)
        n_keys = len(self._keys)
        with self._lock:
            start_key_idx = self._active_key_idx

        attempts = 0
        rotations = 0
        errors: list[str] = []
        seen_categories: list[str] = []

        # Pass 0 tries non-cooled-down pairs first; Pass 1 probes any cooled-down pairs not yet
        # attempted in Pass 0 so concurrent cooldowns never starve a caller prematurely.
        tried_pairs: set[tuple[int, str]] = set()
        for allow_cooldown_probe in (False, True):
            for k_offset in range(n_keys):
                _check_cancelled(is_cancelled)
                key_idx = (start_key_idx + k_offset) % n_keys
                with self._lock:
                    if key_idx in self._dead_keys:
                        continue
                key = self._keys[key_idx]
                m_key = mask_key(key)
                if k_offset > 0:
                    rotations += 1

                for model in models:
                    _check_cancelled(is_cancelled)
                    if (key_idx, model) in tried_pairs:
                        continue
                    now = self._clock()
                    with self._lock:
                        if model in self._unavailable_models:
                            continue
                        on_cd = self._is_on_cooldown(key_idx, model, now)
                    if on_cd and not allow_cooldown_probe:
                        continue
                    if not on_cd and allow_cooldown_probe:
                        continue

                    tried_pairs.add((key_idx, model))
                    max_local_tries = 2  # Allow 1 quick retry for transient 5xx/network errors
                    for local_try in range(max_local_tries):
                        _check_cancelled(is_cancelled)
                        attempts += 1
                        try:
                            value = call_fn(key, model)
                        except CancelledError:
                            raise
                        except RotatorCallError as err:
                            seen_categories.append(err.category)
                            err_tag = (
                                f"[{m_key} | {model}] "
                                f"{err.category}({err.status_code}): {err}"
                            )
                            errors.append(err_tag)
                            log_event(
                                _LOG,
                                "translator.rotation.attempt_failed",
                                level=logging.WARNING,
                                key_index=key_idx,
                                masked_key=m_key,
                                model=model,
                                category=err.category,
                                status_code=err.status_code,
                                attempt=attempts,
                            )
                            if err.category == "auth":
                                with self._lock:
                                    self._dead_keys.add(key_idx)
                                    self._active_key_idx = (key_idx + 1) % n_keys
                                # Jump immediately to next key!
                                break
                            if err.category == "quota":
                                cd = (
                                    float(err.retry_after)
                                    if err.retry_after is not None and err.retry_after > 0
                                    else self._cooldown_sec
                                )
                                with self._lock:
                                    self._cooldowns[(key_idx, model)] = self._clock() + cd
                                break
                            if err.category == "not_found":
                                with self._lock:
                                    self._unavailable_models.add(model)
                                break
                            if err.category == "transient" and local_try + 1 < max_local_tries:
                                _sleep_cancellable(self._transient_delay, is_cancelled)
                                continue
                            # format or exhausted transient -> next model
                            break
                        else:
                            with self._lock:
                                self._active_key_idx = key_idx
                                self._cooldowns.pop((key_idx, model), None)
                            log_event(
                                _LOG,
                                "translator.rotation.success",
                                level=logging.INFO,
                                key_index=key_idx,
                                masked_key=m_key,
                                model=model,
                                attempts=attempts,
                                rotations=rotations,
                            )
                            return RotationAttemptResult(
                                value=value,
                                key_index=key_idx,
                                masked_key=m_key,
                                model=model,
                                attempts=attempts,
                                rotations=rotations,
                            )
                    else:
                        continue
                    # If key was marked dead on auth error, stop trying more models on this key
                    with self._lock:
                        if key_idx in self._dead_keys:
                            break

        dominant_cat = _dominant_category(seen_categories)
        raise KeyRotationExhaustedError(
            f"Đã xoay hết {n_keys} API key và {len(models)} model Gemini "
            f"(nguyên nhân chính: {dominant_cat}).",
            category=dominant_cat,
            errors=tuple(errors[-8:]),
        )


def _dominant_category(categories: list[str]) -> str:
    if not categories:
        return "quota"
    for prio in ("format", "quota", "auth", "transient", "not_found"):
        if prio in categories:
            return prio
    return categories[-1]
