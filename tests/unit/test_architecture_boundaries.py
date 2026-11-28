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


def _resolve_relative_module(
    py_file: Path, src_root: Path, level: int, module: str | None
) -> str:
    try:
        rel_parts = py_file.resolve().relative_to(src_root.resolve()).parts
    except ValueError:
        rel_parts = py_file.parts
    # Package parts of the directory containing py_file (e.g. ["nelmantrans", "application"])
    pkg_parts = ["nelmantrans", *rel_parts[:-1]]
    trim = max(0, level - 1)
    anchor = pkg_parts[: len(pkg_parts) - trim] if trim <= len(pkg_parts) else []
    if module:
        return ".".join([*anchor, module])
    return ".".join(anchor)


def _extract_import_targets(py_file: Path, *, src_root: Path = SRC_ROOT) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    targets: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                targets.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            base = (
                _resolve_relative_module(py_file, src_root, node.level, node.module)
                if node.level > 0
                else (node.module or "")
            )
            if base:
                targets.add(base)
                for alias in node.names:
                    if alias.name != "*":
                        targets.add(f"{base}.{alias.name}")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "import_module"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            targets.add(node.args[0].value)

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


def test_boundary_scanner_catches_package_relative_and_dynamic_imports(tmp_path: Path) -> None:
    fake_src = tmp_path / "src" / "nelmantrans"
    app_pkg = fake_src / "application" / "nested"
    app_pkg.mkdir(parents=True)
    (fake_src / "__init__.py").write_text("", encoding="utf-8")
    (fake_src / "application" / "__init__.py").write_text("", encoding="utf-8")
    (app_pkg / "__init__.py").write_text("", encoding="utf-8")

    # 1) from nelmantrans import infrastructure
    f1 = fake_src / "application" / "bad1.py"
    f1.write_text("from nelmantrans import infrastructure\n", encoding="utf-8")
    t1 = _extract_import_targets(f1, src_root=fake_src)
    assert any("infrastructure" in _normalize_to_forbidden_key(m) for m in t1)

    # 2) relative import from ..infrastructure import x
    f2 = fake_src / "application" / "bad2.py"
    f2.write_text("from ..infrastructure import bridge\n", encoding="utf-8")
    t2 = _extract_import_targets(f2, src_root=fake_src)
    assert any("infrastructure" in _normalize_to_forbidden_key(m) for m in t2)

    # 3) nested relative import from ...presentation import views
    f3 = app_pkg / "bad3.py"
    f3.write_text("from ...presentation import views\n", encoding="utf-8")
    t3 = _extract_import_targets(f3, src_root=fake_src)
    assert any("presentation" in _normalize_to_forbidden_key(m) for m in t3)

    # 4) direct submodule import & importlib.import_module
    f4 = fake_src / "application" / "bad4.py"
    f4.write_text(
        'import importlib\nimport nelmantrans.infrastructure.bridge\n'
        'mod = importlib.import_module("nelmantrans.infrastructure.storage")\n',
        encoding="utf-8",
    )
    t4 = _extract_import_targets(f4, src_root=fake_src)
    assert any("bridge" in m for m in t4)
    assert any("storage" in m for m in t4)
