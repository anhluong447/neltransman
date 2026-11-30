"""Local .env secret loader for Gemini API keys (never stored in SQLite or logs)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from nelmantrans.infrastructure.translators.gemini_api_translator import DEFAULT_GEMINI_BASE_URL
from nelmantrans.infrastructure.translators.key_rotation import DEFAULT_GEMINI_MODELS


@dataclass(frozen=True)
class GeminiEnvSettings:
    """Sanitized runtime settings loaded from OS environment or local .env file."""

    base_url: str = DEFAULT_GEMINI_BASE_URL
    api_keys: tuple[str, ...] = ()
    active_key_index: int = 0
    models_priority: tuple[str, ...] = DEFAULT_GEMINI_MODELS
    env_file_path: Path | None = None
    source: str = "none"  # "env" | "dotenv" | "none"


def _parse_dotenv_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        k = key.strip()
        v = val.strip()
        if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
            v = v[1:-1]
        if k:
            values[k] = v
    return values


def _split_csv(raw: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def load_gemini_env(
    *,
    repo_root: Path | None = None,
    data_dir: Path | None = None,
    environ: dict[str, str] | None = None,
) -> GeminiEnvSettings:
    """Load Gemini API settings from OS env first, then local .env (checkout or user data dir)."""
    env_map = dict(os.environ) if environ is None else dict(environ)
    dotenv_values: dict[str, str] = {}
    found_path: Path | None = None

    candidates: list[Path] = []
    if repo_root is not None:
        candidates.append(Path(repo_root) / ".env")
    if data_dir is not None:
        candidates.append(Path(data_dir) / ".env")

    for cand in candidates:
        if cand.is_file():
            dotenv_values = _parse_dotenv_file(cand)
            found_path = cand
            break

    def _get(name: str, default: str = "") -> str:
        val = env_map.get(name, "").strip()
        if val:
            return val
        return dotenv_values.get(name, default).strip()

    def _keys(values: dict[str, str]) -> tuple[str, ...]:
        return _split_csv(values.get("GEMINI_API_KEYS", "")) or _split_csv(
            values.get("GEMINI_API_KEY", "")
        )

    os_keys = _keys(env_map)
    api_keys = os_keys or _keys(dotenv_values)

    base_url = _get("GEMINI_BASE_URL", DEFAULT_GEMINI_BASE_URL) or DEFAULT_GEMINI_BASE_URL
    models_raw = _get("GEMINI_MODELS")
    models = _split_csv(models_raw) if models_raw else DEFAULT_GEMINI_MODELS

    try:
        active_idx = int(_get("GEMINI_ACTIVE_KEY_INDEX", "0"))
    except ValueError:
        active_idx = 0
    if api_keys:
        active_idx = active_idx % len(api_keys)
    else:
        active_idx = 0

    if os_keys:
        source = "env"
    elif api_keys and found_path is not None:
        source = "dotenv"
    else:
        source = "none"

    return GeminiEnvSettings(
        base_url=base_url,
        api_keys=api_keys,
        active_key_index=active_idx,
        models_priority=models,
        env_file_path=found_path,
        source=source,
    )


_KEY_VARS = ("GEMINI_API_KEYS", "GEMINI_API_KEY")


def save_gemini_keys(env_path: Path, keys: tuple[str, ...]) -> Path:
    """Write keys as GEMINI_API_KEYS into env_path, keeping every unrelated line intact."""
    existing: list[str] = []
    if env_path.is_file():
        existing = env_path.read_text(encoding="utf-8", errors="replace").splitlines()
    new_line = f"GEMINI_API_KEYS={','.join(keys)}"
    out: list[str] = []
    written = False
    for line in existing:
        name = line.split("=", 1)[0].strip() if "=" in line else ""
        if name in _KEY_VARS and not line.lstrip().startswith("#"):
            if not written:
                out.append(new_line)
                written = True
            continue
        out.append(line)
    if not written:
        out.append(new_line)
    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return env_path
