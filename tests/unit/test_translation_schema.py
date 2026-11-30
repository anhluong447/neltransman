"""Tests for the manga page translation JSON schema contract."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schemas" / "manga_page_translation.schema.json"


@pytest.fixture(scope="module")
def translation_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def test_valid_translation_payload_passes(translation_schema: dict) -> None:
    payload = {
        "boxes": [
            {"id": 1, "type": "dialogue", "src": "おはよう", "vi": "Chào buổi sáng"},
            {"id": 2, "type": "sfx", "src": "ドキッ", "vi": "Thình thịch"},
            {"id": 3, "type": "narration", "src": "その日", "vi": "Ngày hôm đó"},
        ],
        "summary": "Nhân vật chính chào buổi sáng và giật mình nhớ lại chuyện hôm đó.",
        "glossary_updates": [
            {
                "src": "佐藤",
                "vi": "Sato",
                "category": "character",
                "note": "Bạn cùng lớp",
            }
        ],
    }
    jsonschema.validate(instance=payload, schema=translation_schema)


def test_missing_required_fields_fails(translation_schema: dict) -> None:
    payload = {"boxes": [], "summary": "Trang trống"}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=payload, schema=translation_schema)


def test_invalid_enum_and_additional_properties_fail(translation_schema: dict) -> None:
    bad_type = {
        "boxes": [{"id": 1, "type": "thought", "src": "えっ", "vi": "Hả"}],
        "summary": "",
        "glossary_updates": [],
    }
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=bad_type, schema=translation_schema)

    extra_prop = {
        "boxes": [],
        "summary": "",
        "glossary_updates": [],
        "unexpected": True,
    }
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=extra_prop, schema=translation_schema)
