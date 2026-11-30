"""Headless sanity check for packaged builds: `NelManTrans.exe --self-check` exits 0 or 1."""

from __future__ import annotations

import json
import logging
import os
import ssl
from pathlib import Path

from nelmantrans.application.diagnostic_context import log_event
from nelmantrans.composition.paths import resolve_default_data_dir

_LOG = logging.getLogger(__name__)


def _check_schemas() -> None:
    from nelmantrans.resources import (
        get_batch_translation_schema_path,
        get_translation_schema_path,
    )

    for path in (get_translation_schema_path(), get_batch_translation_schema_path()):
        json.loads(Path(path).read_text(encoding="utf-8"))


def _check_fonts() -> None:
    from nelmantrans.infrastructure.renderers.font_registry import bundled_fonts_dir

    if not any(bundled_fonts_dir().glob("*.ttf")):
        raise FileNotFoundError(f"no bundled fonts in {bundled_fonts_dir()}")


def _check_onnxruntime() -> str:
    import onnxruntime as ort

    providers = ort.get_available_providers()
    if not providers:
        raise RuntimeError("onnxruntime reports no execution providers")
    return ",".join(providers)


def _check_tls() -> None:
    import certifi

    ssl.create_default_context(cafile=certifi.where())


def _check_qt() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    import qfluentwidgets  # noqa: F401 - import side effects load bundled QSS/icons

    from nelmantrans.presentation.views.gemini_setup_dialog import GeminiSetupDialog  # noqa: F401

    del app


def _check_data_dir() -> None:
    data_dir = resolve_default_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    probe = data_dir / ".self-check"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink()


def run_self_check() -> list[str]:
    """Return human-readable failures (empty list means the build is healthy)."""
    failures: list[str] = []
    checks = (
        ("schemas", _check_schemas),
        ("fonts", _check_fonts),
        ("onnxruntime", _check_onnxruntime),
        ("tls", _check_tls),
        ("qt", _check_qt),
        ("data_dir", _check_data_dir),
    )
    for name, check in checks:
        try:
            detail = check()
        except Exception as exc:  # noqa: BLE001 - report every failing subsystem
            failures.append(f"{name}: {type(exc).__name__}: {exc}")
            log_event(_LOG, "self_check.failed", level=logging.ERROR, reason=name)
        else:
            print(f"{name}: ok{f' ({detail})' if detail else ''}")
    print("SELF-CHECK OK" if not failures else "SELF-CHECK FAILED\n" + "\n".join(failures))
    return failures
