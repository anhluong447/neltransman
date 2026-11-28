"""Unit tests for non-destructive glossary delta merging."""

from __future__ import annotations

from nelmantrans.domain.glossary import merge_glossary
from nelmantrans.domain.models import GlossaryCategory, GlossaryEntry


def test_merge_glossary_preserves_existing_and_appends_new_entries() -> None:
    existing = (
        GlossaryEntry(src="麻美", vi="Asami", category=GlossaryCategory.CHARACTER, note="Tiền bối"),
        GlossaryEntry(src="パチンコ", vi="Pachinko", category=GlossaryCategory.TERM),
    )
    updates = (
        GlossaryEntry(src=" 実家 ", vi=" Quê nhà ", category=GlossaryCategory.PLACE, note="Nhà mẹ"),
        GlossaryEntry(src="", vi="Invalid"),
    )

    merged = merge_glossary(existing, updates)

    assert [e.src for e in merged] == ["麻美", "パチンコ", "実家"]
    assert merged[2] == GlossaryEntry(
        src="実家", vi="Quê nhà", category=GlossaryCategory.PLACE, note="Nhà mẹ"
    )


def test_merge_glossary_updates_matching_key_preserving_note_and_category() -> None:
    existing = (
        GlossaryEntry(src="Asami", vi="Chị Asami", category=GlossaryCategory.CHARACTER, note="Cũ"),
    )
    updates = (
        GlossaryEntry(src="asami", vi="Asami-san", category=GlossaryCategory.OTHER, note=""),
    )

    merged = merge_glossary(existing, updates)
    assert len(merged) == 1
    assert merged[0] == GlossaryEntry(
        src="Asami",
        vi="Asami-san",
        category=GlossaryCategory.CHARACTER,
        note="Cũ",
    )
