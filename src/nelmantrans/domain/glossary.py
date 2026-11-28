"""Pure domain rules for non-destructive delta merging of series glossaries."""

from __future__ import annotations

from collections.abc import Iterable

from nelmantrans.domain.models import GlossaryCategory, GlossaryEntry


def merge_glossary(
    existing: Iterable[GlossaryEntry],
    updates: Iterable[GlossaryEntry],
) -> tuple[GlossaryEntry, ...]:
    """Merge delta glossary updates into an existing glossary without dropping prior terms."""
    ordered_keys: list[str] = []
    by_key: dict[str, GlossaryEntry] = {}

    for entry in existing:
        src = entry.src.strip()
        vi = entry.vi.strip()
        if not src or not vi:
            continue
        key = src.casefold()
        if key not in by_key:
            ordered_keys.append(key)
        by_key[key] = GlossaryEntry(
            src=src,
            vi=vi,
            category=entry.category,
            note=entry.note.strip(),
        )

    for update in updates:
        src = update.src.strip()
        vi = update.vi.strip()
        if not src or not vi:
            continue
        key = src.casefold()
        if key in by_key:
            prev = by_key[key]
            category = (
                update.category
                if update.category != GlossaryCategory.OTHER
                else prev.category
            )
            note = update.note.strip() or prev.note
            by_key[key] = GlossaryEntry(
                src=prev.src,
                vi=vi,
                category=category,
                note=note,
            )
        else:
            ordered_keys.append(key)
            by_key[key] = GlossaryEntry(
                src=src,
                vi=vi,
                category=update.category,
                note=update.note.strip(),
            )

    return tuple(by_key[k] for k in ordered_keys)
