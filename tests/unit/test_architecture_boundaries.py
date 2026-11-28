"""Automated AST-based Clean Architecture & MVI dependency boundary tests."""

from __future__ import annotations

import ast
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "nelmantrans"

LAYER_FORBIDDEN_PACKAGES: dict[str, set[str]] = {
    "domain": {
        "application",
        "infrastructure",
        "presentation",
        "composition",
        "PySide6",
        "cv2",
        "onnxruntime",
        "PIL",
        "fastapi",
        "aiohttp",
        "sqlite3",
        "subprocess",
    },
    "application": {
        "infrastructure",
        "presentation",
        "composition",
        "PySide6",
        "cv2",
        "onnxruntime",
        "fastapi",
        "aiohttp",
    },
    "infrastructure": {
        "presentation",
        "composition",
        "PySide6",
    },
    "presentation": {
        "infrastructure",
        "composition",
        "cv2",
        "onnxruntime",
        "sqlite3",
        "subprocess",
    },
}


def _extract_import_targets(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    targets: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                targets.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            targets.add(node.module)

    return targets


def _normalize_to_forbidden_key(module_name: str) -> set[str]:
    parts = module_name.split(".")
    keys = {parts[0]}
    if len(parts) >= 2 and parts[0] == "nelmantrans":
        keys.add(parts[1])
    return keys


def test_clean_architecture_import_boundaries() -> None:
    violations: list[str] = []

    for layer, forbidden in LAYER_FORBIDDEN_PACKAGES.items():
        layer_dir = SRC_ROOT / layer
        assert layer_dir.exists(), f"Missing Clean Architecture layer directory: {layer_dir}"

        for py_file in sorted(layer_dir.rglob("*.py")):
            imports = _extract_import_targets(py_file)
            for mod in sorted(imports):
                keys = _normalize_to_forbidden_key(mod)
                matched = keys & forbidden
                if matched:
                    rel = py_file.relative_to(SRC_ROOT.parent.parent)
                    violations.append(f"{rel} imports forbidden '{mod}' (rule: {sorted(matched)})")

    assert not violations, "Clean Architecture boundary violations found:\n" + "\n".join(violations)


def test_mvi_core_is_qt_independent() -> None:
    targets = [SRC_ROOT / "presentation" / "mvi.py"]
    for sub in ("reader", "app"):
        sub_dir = SRC_ROOT / "presentation" / sub
        if sub_dir.exists():
            targets.extend(sorted(sub_dir.rglob("*.py")))
    for py_file in targets:
        imports = _extract_import_targets(py_file)
        for mod in imports:
            assert not mod.startswith(("PySide6", "qfluentwidgets")), (
                f"{py_file.name} must not depend on Qt/Fluent: {mod}"
            )
