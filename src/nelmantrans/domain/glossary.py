"""Pure domain rules for non-destructive delta merging, protection, and selection of glossaries."""

from __future__ import annotations

import re
from collections.abc import Iterable

from nelmantrans.domain.models import GlossaryCategory, GlossaryEntry

_MAX_SRC_LEN = 80
_MAX_VI_LEN = 160
_MAX_NOTE_LEN = 200
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


def _sanitize_field(value: str, max_len: int) -> str:
    cleaned = _CONTROL_CHARS_RE.sub(" ", value).strip()
    return cleaned[:max_len].strip()


def _normalize_origin(origin: str) -> str:
    return "user" if str(origin).strip().lower() == "user" else "llm"


def merge_glossary(
    existing: Iterable[GlossaryEntry],
    updates: Iterable[GlossaryEntry],
    *,
    max_new_from_llm: int | None = None,
) -> tuple[GlossaryEntry, ...]:
    """Merge delta glossary updates into an existing glossary without dropping prior terms.

    Entries with ``origin='user'`` are protected from being overwritten by ``origin='llm'``
    updates. Field lengths and control characters are sanitized against prompt poisoning.
    """
    ordered_keys: list[str] = []
    by_key: dict[str, GlossaryEntry] = {}

    for entry in existing:
        src = _sanitize_field(entry.src, _MAX_SRC_LEN)
        vi = _sanitize_field(entry.vi, _MAX_VI_LEN)
        if not src or not vi:
            continue
        key = src.casefold()
        if key not in by_key:
            ordered_keys.append(key)
        by_key[key] = GlossaryEntry(
            src=src,
            vi=vi,
            category=entry.category,
            note=_sanitize_field(entry.note, _MAX_NOTE_LEN),
            origin=_normalize_origin(entry.origin),
        )

    new_llm_added = 0
    for update in updates:
        src = _sanitize_field(update.src, _MAX_SRC_LEN)
        vi = _sanitize_field(update.vi, _MAX_VI_LEN)
        if not src or not vi:
            continue
        upd_origin = _normalize_origin(update.origin)
        note_clean = _sanitize_field(update.note, _MAX_NOTE_LEN)
        key = src.casefold()

        if key in by_key:
            prev = by_key[key]
            # Never allow LLM suggestions to overwrite user-locked entries.
            if prev.origin == "user" and upd_origin == "llm":
                continue
            category = (
                update.category
                if update.category != GlossaryCategory.OTHER
                else prev.category
            )
            note = note_clean or prev.note
            merged_origin = "user" if (prev.origin == "user" or upd_origin == "user") else "llm"
            by_key[key] = GlossaryEntry(
                src=prev.src,
                vi=vi,
                category=category,
                note=note,
                origin=merged_origin,
            )
        else:
            if upd_origin == "llm" and max_new_from_llm is not None:
                if new_llm_added >= max_new_from_llm:
                    continue
                new_llm_added += 1
            ordered_keys.append(key)
            by_key[key] = GlossaryEntry(
                src=src,
                vi=vi,
                category=update.category,
                note=note_clean,
                origin=upd_origin,
            )

    return tuple(by_key[k] for k in ordered_keys)


def select_relevant_glossary(
    glossary: Iterable[GlossaryEntry],
    *,
    hints: Iterable[str] = (),
    limit: int = 40,
) -> tuple[GlossaryEntry, ...]:
    """Select up to ``limit`` glossary entries prioritizing relevance, user lock, and recency."""
    entries = list(glossary)
    if limit <= 0 or not entries:
        return ()

    haystack = "\n".join(h for h in hints if h).casefold()
    chosen: list[GlossaryEntry] = []
    seen_keys: set[str] = set()

    def _try_add(entry: GlossaryEntry) -> bool:
        key = entry.src.casefold()
        if key in seen_keys:
            return False
        seen_keys.add(key)
        chosen.append(entry)
        return len(chosen) >= limit

    # 1. Relevant terms appearing in summary / recent lines / page text hints
    if haystack:
        for entry in entries:
            if entry.src.casefold() in haystack and _try_add(entry):
                return tuple(chosen)

    # 2. User-curated entries
    for entry in entries:
        if entry.origin == "user" and _try_add(entry):
            return tuple(chosen)

    # 3. Most recently added entries
    for entry in reversed(entries):
        if _try_add(entry):
            break

    return tuple(chosen)
