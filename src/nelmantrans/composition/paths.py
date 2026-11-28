"""Resolve application directories without importing optional adapters."""

from __future__ import annotations

import os
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]


def resolve_default_data_dir(*, repo_root: Path | None = None) -> Path:
    """Resolve user-writable data dir (preserves repo ./data in editable checkouts)."""
    env_dir = os.environ.get("NELMANTRANS_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    root = _REPO_ROOT if repo_root is None else Path(repo_root)
    if (root / "pyproject.toml").exists():
        return root / "data"
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_app) if local_app else (Path.home() / "AppData" / "Local")
        return base / "NelManTrans"
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data) if xdg_data else (Path.home() / ".local" / "share")
    return base / "nelmantrans"
