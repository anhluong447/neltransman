"""Pure helpers for wiring the in-app Gemini key setup (where keys go, how status reads)."""

from __future__ import annotations

from pathlib import Path

from nelmantrans.composition.env_loader import GeminiEnvSettings


def key_target_path(env: GeminiEnvSettings, data_dir: Path) -> Path:
    """Save into the .env that was loaded, otherwise into the user data directory."""
    return env.env_file_path if env.env_file_path is not None else data_dir / ".env"


_ENV_OVERRIDE_SUFFIX = " · biến môi trường hệ thống ghi đè .env"


def key_save_notice(source: str) -> str | None:
    """Warn when an OS env var will keep overriding the keys just saved to .env."""
    if source != "env":
        return None
    return (
        "Đã lưu key vào file .env, nhưng biến môi trường hệ thống GEMINI_API_KEYS "
        "(hoặc GEMINI_API_KEY) vẫn được ưu tiên ở lần mở sau. Hãy xóa biến đó để dùng key mới."
    )


def probe_status_text(ok: int, total: int, model: str, latency_ms: float, source: str) -> str:
    """Status after a successful connection probe, keeping the env-override hint."""
    text = f"{ok}/{total} key sẵn sàng · {model} ({latency_ms:.0f} ms)"
    return text + _ENV_OVERRIDE_SUFFIX if source == "env" else text


def gemini_status_text(masked: tuple[str, ...], source: str) -> str:
    """Return a settings status line using only masked keys."""
    if not masked:
        return "Chưa có key Gemini"
    preview = ", ".join(masked[:2])
    if len(masked) > 2:
        preview += f" (+{len(masked) - 2})"
    text = f"{len(masked)} key · {preview}"
    if source == "env":
        text += _ENV_OVERRIDE_SUFFIX
    return text
