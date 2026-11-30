"""Pure domain chapter sorting and per-language canonical grouping rules."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from nelmantrans.domain.catalog_models import ChapterInfo

_NUMERIC_PARTS_RE = re.compile(r"\d+(?:\.\d+)?")
_LANG_ORDER = (
    "vi",
    "en",
    "ja",
    "zh",
    "zh-hk",
    "ko",
    "fr",
    "es",
    "es-la",
    "pt-br",
    "ru",
    "id",
    "th",
)


@dataclass(frozen=True)
class ChapterVariantGroup:
    """All available language/scanlation translations sharing the same chapter number."""

    chapter_number: str
    title: str
    variants: tuple[ChapterInfo, ...]

    @property
    def display_label(self) -> str:
        num = self.chapter_number.strip() or "?"
        base = f"Ch. {num}"
        volume = self.variants[0].volume.strip()
        if volume:
            base = f"Vol. {volume} · {base}"
        if self.title.strip():
            return f"{base} — {self.title.strip()}"
        return base


def format_chapter_variant_label(chapter: ChapterInfo) -> str:
    """Format a chapter variant concisely for selection dropdowns (e.g. 'EN - Nhóm A')."""
    lang = (chapter.language.strip() or "?").upper()
    group = chapter.scanlation_group.strip() or "Không rõ nhóm dịch"
    suffix = f" ({chapter.pages_count} tr)" if chapter.is_readable else " (Trang ngoài)"
    return f"{lang} - {group}{suffix}"


def _number_key(raw: str) -> tuple[int, tuple[float, ...], str]:
    numbers = tuple(float(m.group(0)) for m in _NUMERIC_PARTS_RE.finditer(raw))
    return (0 if numbers else 1, numbers, raw.casefold())


def chapter_sort_key(
    chapter: ChapterInfo,
) -> tuple[tuple[int, tuple[float, ...], str], tuple[int, tuple[float, ...], str], str]:
    """Sort numbered volumes and their chapters naturally, followed by unassigned volumes."""
    return (
        _number_key(chapter.volume.strip()),
        _number_key(chapter.chapter_number.strip()),
        chapter.chapter_id,
    )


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

    by_number: dict[tuple[str, str], list[ChapterInfo]] = {}
    oneshots: list[ChapterInfo] = []
    for ch in filtered:
        num = ch.chapter_number.strip()
        if not num:
            oneshots.append(ch)
        else:
            by_number.setdefault((ch.volume.strip(), num), []).append(ch)

    chosen = [
        _pick_canonical(group, preferred_group=preferred_group)
        for group in by_number.values()
    ]
    chosen.extend(oneshots)
    chosen.sort(key=chapter_sort_key)
    return tuple(chosen)


def _variant_sort_key(
    ch: ChapterInfo,
    *,
    preferred_language: str,
    preferred_group: str,
) -> tuple[object, ...]:
    lang = ch.language.strip().casefold()
    pref_l = preferred_language.strip().casefold()
    pref_g = preferred_group.strip().casefold()
    lang_rank = (
        0
        if (pref_l and lang == pref_l)
        else (1 + _LANG_ORDER.index(lang) if lang in _LANG_ORDER else 1 + len(_LANG_ORDER))
    )
    group_name = ch.scanlation_group.strip().casefold()
    group_pref = 0 if (pref_g and group_name == pref_g) else 1
    return (
        0 if ch.is_readable else 1,
        lang_rank,
        lang,
        group_pref,
        group_name,
        -ch.pages_count,
        ch.chapter_id,
    )


def group_chapters_with_variants(
    chapters: Iterable[ChapterInfo],
    *,
    preferred_language: str = "",
    preferred_group: str = "",
    readable_only: bool = False,
) -> tuple[ChapterVariantGroup, ...]:
    """Group all translations of the same chapter number while keeping variant choices."""
    pref_lang = preferred_language.strip().casefold()
    filtered = [
        ch
        for ch in chapters
        if (not pref_lang or ch.language.strip().casefold() == pref_lang)
        and (not readable_only or ch.is_readable)
    ]

    by_number: dict[tuple[str, str], list[ChapterInfo]] = {}
    oneshots: list[ChapterInfo] = []
    for ch in filtered:
        num = ch.chapter_number.strip()
        if not num:
            oneshots.append(ch)
        else:
            by_number.setdefault((ch.volume.strip(), num), []).append(ch)

    groups: list[ChapterVariantGroup] = []
    for (_, num), raw_variants in by_number.items():
        ordered = tuple(
            sorted(
                raw_variants,
                key=lambda c: _variant_sort_key(
                    c, preferred_language=preferred_language, preferred_group=preferred_group
                ),
            )
        )
        title = next((c.title.strip() for c in ordered if c.title.strip()), "")
        groups.append(
            ChapterVariantGroup(
                chapter_number=num,
                title=title,
                variants=ordered,
            )
        )

    for ch in oneshots:
        groups.append(
            ChapterVariantGroup(
                chapter_number=ch.chapter_number,
                title=ch.title.strip(),
                variants=(ch,),
            )
        )

    groups.sort(key=lambda g: chapter_sort_key(g.variants[0]))
    return tuple(groups)
