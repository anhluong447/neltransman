"""Pure domain parsing, validation, and resilient fallback for page translations."""

from __future__ import annotations

import json
import re
from typing import Any

from nelmantrans.domain.models import (
    GlossaryCategory,
    GlossaryEntry,
    PageTranslationResult,
    TextBoxType,
    TranslatedBox,
)

_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n\s*```\s*$", re.DOTALL | re.IGNORECASE)


def extract_json_from_text(raw_text: str) -> Any:
    """Parse JSON from raw agent output, stripping optional Markdown fences or surrounding prose."""
    cleaned = raw_text.strip()
    if not cleaned:
        raise ValueError("Empty translator response")

    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            return json.loads(cleaned[start : end + 1])
        raise


def _normalize_box_type(raw_type: Any) -> TextBoxType:
    if isinstance(raw_type, str):
        norm = raw_type.strip().lower()
        for member in (TextBoxType.DIALOGUE, TextBoxType.SFX, TextBoxType.NARRATION):
            if norm == member.value:
                return member
    return TextBoxType.UNKNOWN


def _normalize_glossary_category(raw_cat: Any) -> GlossaryCategory:
    if isinstance(raw_cat, str):
        norm = raw_cat.strip().lower()
        for member in GlossaryCategory:
            if norm == member.value:
                return member
    return GlossaryCategory.OTHER


def _clean_translated_text(text: str, box_type: TextBoxType) -> str:
    cleaned = text.strip()
    if box_type == TextBoxType.SFX:
        # Strip accidental markdown emphasis like *Roẹt!* observed in flash runs.
        if len(cleaned) >= 2 and cleaned.startswith("*") and cleaned.endswith("*"):
            cleaned = cleaned.strip("*").strip()
    return cleaned


def _parse_boxes_map(
    raw_boxes: Any,
    *,
    expected_box_ids: tuple[int, ...] | list[int],
    warnings: list[str],
    prefix: str = "",
) -> tuple[tuple[TranslatedBox, ...], str]:
    expected_set = set(expected_box_ids)
    parsed_by_id: dict[int, TranslatedBox] = {}

    if not isinstance(raw_boxes, list):
        warnings.append(f"{prefix}Missing or non-list 'boxes' field in translator output")
    else:
        for idx, item in enumerate(raw_boxes):
            if not isinstance(item, dict):
                warnings.append(f"{prefix}Skipping non-object box entry at index {idx}")
                continue
            raw_id = item.get("id")
            if isinstance(raw_id, bool) or not isinstance(raw_id, int):
                warnings.append(
                    f"{prefix}Skipping box entry at index {idx} with invalid id={raw_id!r}"
                )
                continue
            if expected_set and raw_id not in expected_set:
                warnings.append(f"{prefix}Ignoring unexpected box id={raw_id}")
                continue
            raw_vi = item.get("vi")
            raw_src = item.get("src", "")
            if not isinstance(raw_vi, str):
                warnings.append(f"{prefix}Box id={raw_id} missing string 'vi' translation")
                continue
            box_type = _normalize_box_type(item.get("type"))
            if box_type == TextBoxType.UNKNOWN:
                warnings.append(
                    f"{prefix}Box id={raw_id} had unrecognized type={item.get('type')!r}"
                )
            vi_text = _clean_translated_text(raw_vi, box_type)
            if not vi_text:
                continue
            src_text = raw_src.strip() if isinstance(raw_src, str) else ""
            parsed_by_id[raw_id] = TranslatedBox(
                id=raw_id,
                box_type=box_type,
                src=src_text,
                vi=vi_text,
            )

    missing_ids = [bid for bid in expected_box_ids if bid not in parsed_by_id]
    if missing_ids:
        warnings.append(f"{prefix}Missing translations for box IDs: {missing_ids}")

    ordered_boxes = tuple(parsed_by_id[bid] for bid in expected_box_ids if bid in parsed_by_id)
    if not expected_box_ids and parsed_by_id:
        ordered_boxes = tuple(parsed_by_id[bid] for bid in sorted(parsed_by_id))

    status = "partial" if missing_ids or (expected_box_ids and not ordered_boxes) else "complete"
    return ordered_boxes, status


def _parse_glossary_updates(raw_glossary: Any, warnings: list[str]) -> tuple[GlossaryEntry, ...]:
    glossary_updates: list[GlossaryEntry] = []
    if isinstance(raw_glossary, list):
        for entry in raw_glossary:
            if not isinstance(entry, dict):
                continue
            src = entry.get("src")
            vi = entry.get("vi")
            if not isinstance(src, str) or not isinstance(vi, str):
                continue
            src_clean, vi_clean = src.strip(), vi.strip()
            if not src_clean or not vi_clean:
                continue
            note = entry.get("note", "")
            glossary_updates.append(
                GlossaryEntry(
                    src=src_clean,
                    vi=vi_clean,
                    category=_normalize_glossary_category(entry.get("category")),
                    note=note.strip() if isinstance(note, str) else "",
                )
            )
    elif raw_glossary is not None:
        warnings.append("Ignoring non-list 'glossary_updates' field")
    return tuple(glossary_updates)


def parse_translation_payload(
    raw_data: Any,
    *,
    expected_box_ids: tuple[int, ...] | list[int],
    page_hash: str,
    model_used: str,
) -> PageTranslationResult:
    """Validate and normalize raw structured translator output into a PageTranslationResult.

    Missing or malformed individual boxes are recorded as warnings rather than discarding valid
    boxes on the same page.
    """
    warnings: list[str] = []

    if isinstance(raw_data, str):
        try:
            raw_data = extract_json_from_text(raw_data)
        except Exception as exc:
            return PageTranslationResult(
                page_hash=page_hash,
                boxes=(),
                summary="",
                glossary_updates=(),
                model_used=model_used,
                warnings=(f"Failed to parse translator JSON: {exc}",),
            )

    if not isinstance(raw_data, dict):
        return PageTranslationResult(
            page_hash=page_hash,
            boxes=(),
            summary="",
            glossary_updates=(),
            model_used=model_used,
            warnings=(f"Expected JSON object, got {type(raw_data).__name__}",),
        )

    ordered_boxes, status = _parse_boxes_map(
        raw_data.get("boxes"),
        expected_box_ids=expected_box_ids,
        warnings=warnings,
    )
    raw_summary = raw_data.get("summary", "")
    summary = raw_summary.strip() if isinstance(raw_summary, str) else ""
    glossary_updates = _parse_glossary_updates(raw_data.get("glossary_updates", []), warnings)

    return PageTranslationResult(
        page_hash=page_hash,
        boxes=ordered_boxes,
        summary=summary,
        glossary_updates=glossary_updates,
        model_used=model_used,
        warnings=tuple(warnings),
        status=status,
    )


def parse_batch_translation_payload(
    raw_data: Any,
    *,
    page_specs: (
        tuple[tuple[int, str, tuple[int, ...]], ...]
        | list[tuple[int, str, tuple[int, ...]]]
    ),
    model_used: str,
) -> dict[int, PageTranslationResult]:
    """Validate and map a multi-page batch payload onto per-page PageTranslationResult objects."""
    if isinstance(raw_data, str):
        try:
            raw_data = extract_json_from_text(raw_data)
        except Exception as exc:
            return {
                idx: PageTranslationResult(
                    page_hash=ph,
                    boxes=(),
                    model_used=model_used,
                    warnings=(f"Failed to parse batch translator JSON: {exc}",),
                    status="partial",
                )
                for idx, ph, _ in page_specs
            }

    if not isinstance(raw_data, dict):
        return {
            idx: PageTranslationResult(
                page_hash=ph,
                boxes=(),
                model_used=model_used,
                warnings=(f"Expected batch JSON object, got {type(raw_data).__name__}",),
                status="partial",
            )
            for idx, ph, _ in page_specs
        }

    shared_warnings: list[str] = []
    glossary_updates = _parse_glossary_updates(
        raw_data.get("glossary_updates", []), shared_warnings
    )
    raw_ch_summary = raw_data.get("chapter_summary", "")
    chapter_summary = raw_ch_summary.strip() if isinstance(raw_ch_summary, str) else ""

    raw_pages = raw_data.get("pages")
    pages_by_idx: dict[int, dict[str, Any]] = {}
    if isinstance(raw_pages, list):
        for entry in raw_pages:
            if not isinstance(entry, dict):
                continue
            pidx = entry.get("page_index")
            if isinstance(pidx, int) and not isinstance(pidx, bool):
                pages_by_idx[pidx] = entry

    results: dict[int, PageTranslationResult] = {}
    for pos, (pidx, ph, expected_ids) in enumerate(page_specs):
        entry = pages_by_idx.get(pidx)
        page_glossary = glossary_updates if pos == len(page_specs) - 1 else ()
        if entry is None:
            results[pidx] = PageTranslationResult(
                page_hash=ph,
                boxes=(),
                summary=chapter_summary,
                glossary_updates=page_glossary,
                model_used=model_used,
                warnings=(f"Missing page_index={pidx} in batch response",),
                status="partial",
            )
            continue

        page_warnings: list[str] = list(shared_warnings) if pos == 0 else []
        ordered_boxes, status = _parse_boxes_map(
            entry.get("boxes"),
            expected_box_ids=expected_ids,
            warnings=page_warnings,
            prefix=f"[p.{pidx}] ",
        )
        raw_p_sum = entry.get("summary", "")
        p_sum = raw_p_sum.strip() if isinstance(raw_p_sum, str) else ""
        results[pidx] = PageTranslationResult(
            page_hash=ph,
            boxes=ordered_boxes,
            summary=p_sum or chapter_summary,
            glossary_updates=page_glossary,
            model_used=model_used,
            warnings=tuple(page_warnings),
            status=status,
        )
    return results
