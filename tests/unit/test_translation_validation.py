"""Unit tests for domain translation payload parsing, normalization, and fallback."""

from __future__ import annotations

import pytest

from nelmantrans.domain.models import GlossaryCategory, TextBoxType
from nelmantrans.domain.validation import extract_json_from_text, parse_translation_payload


def test_extract_json_strips_markdown_fence_and_prose() -> None:
    fenced = (
        'Here is the JSON:\n```json\n'
        '{"boxes": [], "summary": "ok", "glossary_updates": []}\n```'
    )
    parsed = extract_json_from_text(fenced)
    assert parsed == {"boxes": [], "summary": "ok", "glossary_updates": []}

    with pytest.raises(ValueError):
        extract_json_from_text("   ")


def test_parse_translation_payload_normalizes_sfx_and_preserves_reading_order() -> None:
    raw = {
        "boxes": [
            {"id": 2, "type": "sfx", "src": "ビリッ", "vi": " *Roẹt!* "},
            {"id": 1, "type": "dialogue", "src": "おはよう", "vi": "Chào buổi sáng"},
        ],
        "summary": "  Hai nhân vật chào nhau.  ",
        "glossary_updates": [
            {"src": " 麻美 ", "vi": " Asami ", "category": "character", "note": " Tiền bối "}
        ],
    }

    result = parse_translation_payload(
        raw,
        expected_box_ids=(1, 2),
        page_hash="abc123",
        model_used="gemini-3.8-flash-low",
    )

    assert result.warnings == ()
    assert [b.id for b in result.boxes] == [1, 2]
    assert result.boxes[0].vi == "Chào buổi sáng"
    assert result.boxes[1].box_type == TextBoxType.SFX
    assert result.boxes[1].vi == "Roẹt!"
    assert result.summary == "Hai nhân vật chào nhau."
    assert result.glossary_updates[0].category == GlossaryCategory.CHARACTER
    assert result.glossary_updates[0].src == "麻美"
    assert result.glossary_updates[0].vi == "Asami"


def test_parse_translation_payload_handles_partial_corruption_and_malformed_json() -> None:
    partial = {
        "boxes": [
            {"id": 1, "type": "dialogue", "src": "はい", "vi": "Vâng"},
            {"id": 99, "type": "dialogue", "src": "?", "vi": "extra"},
            {"id": 2, "type": "weird", "src": "おっ", "vi": 123},
        ],
        "summary": "Tóm tắt",
        "glossary_updates": [{"src": "", "vi": "Empty"}],
    }
    res = parse_translation_payload(
        partial,
        expected_box_ids=(1, 2),
        page_hash="h1",
        model_used="m1",
    )
    assert [b.id for b in res.boxes] == [1]
    assert len(res.warnings) == 3
    assert res.status == "partial"

    corrupt = parse_translation_payload(
        "not json at all",
        expected_box_ids=(1,),
        page_hash="h2",
        model_used="m1",
    )
    assert corrupt.boxes == ()
    assert corrupt.warnings

def test_whitespace_vi_is_missing() -> None:
    result = parse_translation_payload(
        {"boxes": [{"id": 1, "type": "dialogue", "vi": "  "}]},
        expected_box_ids=(1,), page_hash="blank", model_used="fake",
    )
    assert result.status == "partial"
    assert not result.boxes
