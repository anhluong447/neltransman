"""Packaged runtime resources bundled inside the installed nelmantrans wheel."""

from __future__ import annotations

from importlib.resources import as_file, files
from pathlib import Path


def get_translation_schema_path() -> Path:
    """Return a filesystem Path to the bundled manga translation JSON schema."""
    res = files("nelmantrans.resources").joinpath("manga_page_translation.schema.json")
    with as_file(res) as path:
        return Path(path)


def get_batch_translation_schema_path() -> Path:
    """Return a filesystem Path to the bundled batch manga translation JSON schema."""
    res = files("nelmantrans.resources").joinpath("manga_batch_translation.schema.json")
    with as_file(res) as path:
        return Path(path)
