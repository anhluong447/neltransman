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


def test_merge_glossary_protects_user_entries_sanitizes_and_caps_llm_additions() -> None:
    from nelmantrans.domain.glossary import select_relevant_glossary

    user_entry = GlossaryEntry(
        src="麻美",
        vi="Asami (chốt)",
        category=GlossaryCategory.CHARACTER,
        note="Khóa",
        origin="user",
    )
    llm_overwrite = GlossaryEntry(
        src="麻美",
        vi="Á Mỹ",
        category=GlossaryCategory.CHARACTER,
        note="Ghi đè",
        origin="llm",
    )
    long_poison = GlossaryEntry(
        src="X" * 120,
        vi="V" * 220 + "\x00\x07",
        category=GlossaryCategory.TERM,
        note="N" * 260,
        origin="llm",
    )
    extra_llm = tuple(
        GlossaryEntry(src=f"term{i}", vi=f"nghĩa{i}", origin="llm") for i in range(15)
    )

    merged = merge_glossary(
        (user_entry,),
        (llm_overwrite, long_poison, *extra_llm),
        max_new_from_llm=5,
    )
    assert merged[0].vi == "Asami (chốt)"
    assert merged[0].origin == "user"
    assert len(merged) == 1 + 5
    assert len(merged[1].src) <= 80
    assert "\x00" not in merged[1].vi
    assert len(merged[1].vi) <= 160
    assert len(merged[1].note) <= 200

    many = tuple(
        GlossaryEntry(src=f"item{i}", vi=f"v{i}", origin=("user" if i == 55 else "llm"))
        for i in range(60)
    )
    selected = select_relevant_glossary(many, hints=("Đây là câu chứa item48 rồi",), limit=40)
    selected_srcs = {g.src for g in selected}
    assert "item48" in selected_srcs
    assert "item55" in selected_srcs
    assert len(selected) == 40
