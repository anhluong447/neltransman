"""Pure domain chapter sorting and per-language canonical grouping rules."""

from __future__ import annotations

import re
from collections.abc import Iterable

from nelmantrans.domain.catalog_models import ChapterInfo

_NUMERIC_PARTS_RE = re.compile(r"\d+(?:\.\d+)?")


def chapter_sort_key(chapter: ChapterInfo) -> tuple[int, tuple[float, ...], str, str]:
    """Return a deterministic sort key placing numeric chapters ascending and oneshots last."""
    raw = chapter.chapter_number.strip()
    if not raw:
        return (1, (), "", chapter.chapter_id)
    nums = tuple(float(m.group(0)) for m in _NUMERIC_PARTS_RE.finditer(raw))
    if nums:
        return (0, nums, raw.casefold(), chapter.chapter_id)
    return (1, (), raw.casefold(), chapter.chapter_id)


def _pick_canonical(
    candidates: list[ChapterInfo],
    *,
    preferred_group: str,
) -> ChapterInfo:
    pref = preferred_group.strip().casefold()

    def _rank(ch: ChapterInfo) -> tuple[int, int, str]:
        group_match = 1 if (pref and ch.scanlation_group.strip().casefold() == pref) else 0
        return (group_match, ch.pages_count, ch.published_at)

    return max(candidates, key=_rank)


def group_chapters(
    chapters: Iterable[ChapterInfo],
    *,
    preferred_language: str = "",
    preferred_group: str = "",
    readable_only: bool = False,
) -> tuple[ChapterInfo, ...]:
    """Group duplicate scanlations into one canonical entry per chapter number in reading order."""
    pref_lang = preferred_language.strip().casefold()
    filtered = [
        ch
        for ch in chapters
        if (not pref_lang or ch.language.strip().casefold() == pref_lang)
        and (not readable_only or ch.is_readable)
    ]

    by_number: dict[str, list[ChapterInfo]] = {}
    oneshots: list[ChapterInfo] = []
    for ch in filtered:
        num = ch.chapter_number.strip()
        if not num:
            oneshots.append(ch)
        else:
            by_number.setdefault(num, []).append(ch)

    chosen = [
        _pick_canonical(group, preferred_group=preferred_group)
        for group in by_number.values()
    ]
    chosen.extend(oneshots)
    chosen.sort(key=chapter_sort_key)
    return tuple(chosen)
