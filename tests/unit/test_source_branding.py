"""User-facing copy must not brand the app as a MangaDex client (attribution line excepted)."""

from __future__ import annotations

import ast
from pathlib import Path

_SRC = Path(__file__).resolve().parents[2] / "src" / "nelmantrans"
_EXPECTED_ATTRIBUTION = (
    "Dữ liệu truyện lấy từ MangaDex API. NelManTrans không liên kết với MangaDex; "
    "bản quyền truyện thuộc tác giả và nhóm dịch."
)


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def _user_facing_files() -> list[Path]:
    files = sorted((_SRC / "presentation").rglob("*.py"))
    files += sorted((_SRC / "domain").rglob("*.py"))
    files.append(_SRC / "composition" / "main.py")
    return files


def test_no_mangadex_branding_in_user_facing_strings() -> None:
    offenders: list[str] = []
    for path in _user_facing_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and "MangaDex" in node.value
                and "không liên kết" not in node.value
            ):
                offenders.append(f"{path.relative_to(_SRC)}:{node.lineno}: {node.value!r}")
    assert offenders == []


def test_source_attribution_text_is_exact() -> None:
    from nelmantrans.presentation.views.settings_interface import SOURCE_ATTRIBUTION

    assert SOURCE_ATTRIBUTION == _EXPECTED_ATTRIBUTION
