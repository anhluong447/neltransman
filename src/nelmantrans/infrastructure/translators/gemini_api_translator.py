"""Gemini OpenAI-compatible text translator powered by KeyModelRotator."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from concurrent.futures import CancelledError
from dataclasses import dataclass, replace

import httpx

from nelmantrans.domain.models import (
    BatchOcrPageInput,
    GlossaryEntry,
    OcrTranslationInput,
    PageTranslationResult,
    TextBoxType,
    TranslatedBox,
    TranslationBackend,
    TranslationContext,
)
from nelmantrans.domain.validation import extract_json_from_text, parse_translation_payload
from nelmantrans.infrastructure.diagnostics.records import log_event
from nelmantrans.infrastructure.translators.key_rotation import (
    DEFAULT_GEMINI_MODELS,
    KeyModelRotator,
    KeyRotationConfig,
    RotatorCallError,
    mask_key,
)

_LOG = logging.getLogger(__name__)
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"

_SYSTEM_PROMPT = (
    "You are an expert Vietnamese manga/comic translator. "
    "Translate dialogue naturally, matching character tone, relationships, and comic pacing. "
    "NEVER alter, invent, drop, or renumber box IDs. "
    "Preserve source meaning faithfully without adding commentary. "
    "Return ONLY valid JSON with exact keys: "
    '{"boxes": [{"id": <int>, "type": "dialogue"|"sfx"|"narration", '
    '"src": "<original>", "vi": "<Vietnamese>"}], '
    '"summary": "<1-2 concise Vietnamese sentences updating chapter plot>", '
    '"glossary_updates": [{"src": "...", "vi": "...", '
    '"category": "character"|"place"|"term"|"other", "note": "..."}]}.'
)

_BATCH_SYSTEM_PROMPT = (
    "You are an expert Vietnamese manga/comic translator translating consecutive pages "
    "as one coherent scene. Maintain consistent character pronouns (xưng hô), tone, names, "
    "and dialogue continuity across all pages. "
    "NEVER alter, invent, drop, merge, or renumber `page_index` or box `id`. "
    "Preserve source meaning faithfully without adding commentary. "
    "Return ONLY valid JSON with exact keys: "
    '{"pages": [{"page_index": <int>, "boxes": [{"id": <int>, '
    '"type": "dialogue"|"sfx"|"narration", "src": "<original>", "vi": "<Vietnamese>"}]}], '
    '"summary": "<1-2 concise Vietnamese sentences updating chapter plot across these pages>", '
    '"glossary_updates": [{"src": "...", "vi": "...", '
    '"category": "character"|"place"|"term"|"other", "note": "..."}]}.'
)


@dataclass(frozen=True)
class GeminiApiConfig:
    """Configuration for GeminiApiTranslator."""

    base_url: str = DEFAULT_GEMINI_BASE_URL
    api_keys: tuple[str, ...] = ()
    models_priority: tuple[str, ...] = DEFAULT_GEMINI_MODELS
    active_key_index: int = 0
    timeout_seconds: float = 35.0
    rate_limit_cooldown_seconds: float = 45.0
    temperature: float = 0.25
    max_glossary_entries: int = 32


@dataclass(frozen=True)
class KeyConnectionProbe:
    """Sanitized result of probing a single configured Gemini key."""

    key_index: int
    masked_key: str
    ok: bool
    model_used: str = ""
    latency_ms: float = 0.0
    error: str = ""


def _filter_relevant_glossary(
    glossary: tuple[GlossaryEntry, ...],
    items: tuple[OcrTranslationInput, ...],
    max_entries: int,
) -> tuple[GlossaryEntry, ...]:
    if not glossary:
        return ()
    corpus = "\n".join(it.src for it in items).lower()
    matched = [g for g in glossary if g.src and g.src.lower() in corpus]
    if len(matched) < max_entries:
        seen = {g.src.lower() for g in matched}
        for g in glossary:
            if g.src.lower() not in seen:
                matched.append(g)
                seen.add(g.src.lower())
            if len(matched) >= max_entries:
                break
    return tuple(matched[:max_entries])


def _build_user_payload(
    items: tuple[OcrTranslationInput, ...],
    context: TranslationContext,
    max_glossary: int,
) -> str:
    relevant_glossary = _filter_relevant_glossary(context.glossary, items, max_glossary)
    payload = {
        "series_title": context.series_title,
        "chapter_label": context.chapter_label,
        "page_index": context.page_index,
        "source_language": context.source_language,
        "target_language": "vi",
        "reading_direction": context.reading_direction,
        "chapter_summary": context.chapter_summary,
        "recent_dialogues": list(context.recent_lines[-8:]),
        "glossary": [
            {"src": g.src, "vi": g.vi, "category": g.category.value, "note": g.note}
            for g in relevant_glossary
        ],
        "regions": [
            {"id": it.box_id, "type": it.box_type.value, "src": it.src}
            for it in items
        ],
    }
    return (
        "Translate every region in `regions` into natural Vietnamese. "
        "Keep every `id` exact. Return ONLY the JSON object.\n"
        + json.dumps(payload, ensure_ascii=False)
    )


def _build_batch_user_payload(
    pages: tuple[tuple[BatchOcrPageInput, tuple[OcrTranslationInput, ...]], ...],
    context: TranslationContext,
    max_glossary: int,
) -> str:
    all_items = tuple(it for _page, non_empty in pages for it in non_empty)
    relevant_glossary = _filter_relevant_glossary(context.glossary, all_items, max_glossary)
    payload = {
        "series_title": context.series_title,
        "chapter_label": context.chapter_label,
        "source_language": context.source_language,
        "target_language": "vi",
        "reading_direction": context.reading_direction,
        "chapter_summary": context.chapter_summary,
        "recent_dialogues": list(context.recent_lines[-8:]),
        "glossary": [
            {"src": g.src, "vi": g.vi, "category": g.category.value, "note": g.note}
            for g in relevant_glossary
        ],
        "pages": [
            {
                "page_index": page.page_index,
                "regions": [
                    {"id": it.box_id, "type": it.box_type.value, "src": it.src}
                    for it in non_empty
                ],
            }
            for page, non_empty in pages
        ],
    }
    return (
        "Translate every region of every page in `pages` into natural Vietnamese. "
        "Keep every `page_index`, box `id`, and original `src` exact. "
        "Return ONLY the JSON object.\n"
        + json.dumps(payload, ensure_ascii=False)
    )


def _parse_retry_after(header_val: str | None) -> float | None:
    if not header_val:
        return None
    try:
        return max(0.0, float(header_val.strip()))
    except ValueError:
        return None


def _classify_http_status(status_code: int) -> str:
    if status_code in (401, 403):
        return "auth"
    if status_code == 429:
        return "quota"
    if status_code == 404:
        return "not_found"
    if status_code >= 500 or status_code == 408:
        return "transient"
    return "other"


class GeminiApiTranslator:
    """TextTranslatorPort adapter calling Gemini OpenAI-compatible API with key/model rotation."""

    def __init__(
        self,
        config: GeminiApiConfig,
        *,
        client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._config = config
        self._endpoint = f"{config.base_url.rstrip('/')}/chat/completions"
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=config.timeout_seconds,
            transport=transport,
        )
        self._clock = clock
        self._api_keys = config.api_keys
        self._rotator = self._build_rotator(config.api_keys, config.active_key_index)

    def _build_rotator(self, api_keys: tuple[str, ...], active_key_index: int) -> KeyModelRotator:
        return KeyModelRotator(
            KeyRotationConfig(
                api_keys=api_keys,
                models_priority=self._config.models_priority,
                active_key_index=active_key_index,
                rate_limit_cooldown_seconds=self._config.rate_limit_cooldown_seconds,
            ),
            clock=self._clock,
        )

    def replace_keys(self, api_keys: tuple[str, ...]) -> None:
        """Swap in a fresh rotator; in-flight calls keep the rotator they started with."""
        self._api_keys = api_keys
        self._rotator = self._build_rotator(api_keys, 0)

    @property
    def rotator(self) -> KeyModelRotator:
        return self._rotator

    @property
    def has_keys(self) -> bool:
        return self._rotator.key_count > 0

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> GeminiApiTranslator:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _call_chat_completions(
        self,
        api_key: str,
        model: str,
        user_content: str,
        *,
        system_prompt: str = _SYSTEM_PROMPT,
        max_tokens: int | None = None,
        timeout_seconds: float | None = None,
    ) -> str:
        body: dict[str, object] = {
            "model": model,
            "temperature": self._config.temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        }
        if max_tokens is not None:
            body["max_tokens"] = max_tokens

        try:
            resp = self._client.post(
                self._endpoint,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=timeout_seconds or self._config.timeout_seconds,
            )
        except httpx.HTTPError as exc:
            raise RotatorCallError(
                f"HTTP transport error: {type(exc).__name__}",
                category="transient",
            ) from exc

        if resp.status_code != 200:
            category = _classify_http_status(resp.status_code)
            retry_after = _parse_retry_after(resp.headers.get("retry-after"))
            snippet = resp.text[:160].replace("\n", " ").strip()
            raise RotatorCallError(
                f"HTTP {resp.status_code}: {snippet}",
                category=category,
                status_code=resp.status_code,
                retry_after=retry_after,
            )

        try:
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise RotatorCallError(
                f"Malformed OpenAI-compatible response envelope: {exc}",
                category="format",
                status_code=200,
            ) from exc

        if not isinstance(content, str) or not content.strip():
            raise RotatorCallError(
                "Empty content in Gemini completion response",
                category="format",
                status_code=200,
            )
        return content

    def translate_regions(
        self,
        items: tuple[OcrTranslationInput, ...],
        context: TranslationContext,
        page_hash: str,
        *,
        high_quality: bool = False,
    ) -> PageTranslationResult:
        """Translate OCR-extracted text regions using rotated Gemini API keys & models."""
        if context.is_cancelled is not None and context.is_cancelled():
            raise CancelledError("Gemini translation cancelled")

        non_empty = tuple(it for it in items if it.src.strip())
        if not non_empty:
            return PageTranslationResult(
                page_hash=page_hash,
                boxes=(),
                summary=context.chapter_summary,
                model_used="none",
                status="partial" if items else "complete",
                backend=TranslationBackend.OCR_GEMINI_API.value,
            )

        user_prompt = _build_user_payload(non_empty, context, self._config.max_glossary_entries)
        expected_ids = tuple(it.box_id for it in non_empty)
        src_by_id = {it.box_id: it.src for it in non_empty}
        type_by_id = {it.box_id: it.box_type for it in non_empty}

        def _attempt(api_key: str, model: str) -> PageTranslationResult:
            raw_text = self._call_chat_completions(api_key, model, user_prompt)
            try:
                parsed_json = extract_json_from_text(raw_text)
            except Exception as exc:
                raise RotatorCallError(
                    f"Invalid JSON from model: {exc}",
                    category="format",
                    status_code=200,
                ) from exc
            if not isinstance(parsed_json, dict) or not isinstance(parsed_json.get("boxes"), list):
                raise RotatorCallError(
                    "Model JSON missing 'boxes' list",
                    category="format",
                    status_code=200,
                )
            validated = parse_translation_payload(
                parsed_json,
                expected_box_ids=expected_ids,
                page_hash=page_hash,
                model_used=model,
            )
            if not validated.boxes:
                raise RotatorCallError(
                    "Model returned zero valid translated boxes",
                    category="format",
                    status_code=200,
                )
            # Preserve exact OCR source text — never allow LLM to silently mutate OCR `src`
            preserved_boxes = tuple(
                TranslatedBox(
                    id=b.id,
                    box_type=(
                        b.box_type
                        if b.box_type != TextBoxType.UNKNOWN
                        else type_by_id.get(b.id, TextBoxType.DIALOGUE)
                    ),
                    src=src_by_id.get(b.id, b.src),
                    vi=b.vi,
                )
                for b in validated.boxes
            )
            missing_ocr = len(items) - len(non_empty)
            all_warnings = list(validated.warnings)
            if missing_ocr > 0:
                all_warnings.append(f"OCR empty for {missing_ocr} region(s)")
            status = "partial" if missing_ocr > 0 or validated.status == "partial" else "complete"
            return PageTranslationResult(
                page_hash=page_hash,
                boxes=preserved_boxes,
                summary=validated.summary,
                glossary_updates=validated.glossary_updates,
                model_used=model,
                warnings=tuple(all_warnings),
                status=status,
                backend=TranslationBackend.OCR_GEMINI_API.value,
            )

        rot_result = self._rotator.execute(
            _attempt,
            high_quality=high_quality,
            is_cancelled=context.is_cancelled,
        )
        log_event(
            _LOG,
            "translator.gemini.page_translated",
            level=logging.INFO,
            model=rot_result.model,
            masked_key=rot_result.masked_key,
            attempts=rot_result.attempts,
            rotations=rot_result.rotations,
            boxes=len(rot_result.value.boxes),
        )
        return rot_result.value

    def translate_batch_regions(
        self,
        pages: tuple[BatchOcrPageInput, ...],
        context: TranslationContext,
        *,
        high_quality: bool = False,
    ) -> dict[int, PageTranslationResult]:
        """Translate 2..5 consecutive OCR-extracted pages in one coherent Gemini request."""
        if context.is_cancelled is not None and context.is_cancelled():
            raise CancelledError("Gemini batch translation cancelled")
        if not pages:
            return {}

        results: dict[int, PageTranslationResult] = {}
        active_pages: list[tuple[BatchOcrPageInput, tuple[OcrTranslationInput, ...]]] = []
        for page in pages:
            non_empty = tuple(it for it in page.items if it.src.strip())
            if not non_empty:
                results[page.page_index] = PageTranslationResult(
                    page_hash=page.page_hash,
                    boxes=(),
                    summary=context.chapter_summary,
                    model_used="none",
                    status="partial" if page.items else "complete",
                    backend=TranslationBackend.OCR_GEMINI_API.value,
                )
            else:
                active_pages.append((page, non_empty))

        if not active_pages:
            return results

        if len(active_pages) == 1:
            only_page, _ = active_pages[0]
            single_ctx = replace(context, page_index=only_page.page_index)
            results[only_page.page_index] = self.translate_regions(
                only_page.items,
                single_ctx,
                only_page.page_hash,
                high_quality=high_quality,
            )
            return results

        active_tuple = tuple(active_pages)
        user_prompt = _build_batch_user_payload(
            active_tuple, context, self._config.max_glossary_entries
        )
        batch_timeout = max(self._config.timeout_seconds, 45.0)
        last_active_idx = active_tuple[-1][0].page_index

        def _attempt(api_key: str, model: str) -> dict[int, PageTranslationResult]:
            raw_text = self._call_chat_completions(
                api_key,
                model,
                user_prompt,
                system_prompt=_BATCH_SYSTEM_PROMPT,
                timeout_seconds=batch_timeout,
            )
            try:
                parsed_json = extract_json_from_text(raw_text)
            except Exception as exc:
                raise RotatorCallError(
                    f"Invalid JSON from model: {exc}",
                    category="format",
                    status_code=200,
                ) from exc
            if not isinstance(parsed_json, dict) or not isinstance(parsed_json.get("pages"), list):
                raise RotatorCallError(
                    "Model batch JSON missing 'pages' list",
                    category="format",
                    status_code=200,
                )

            raw_by_page: dict[int, list[object]] = {}
            for entry in parsed_json["pages"]:
                if not isinstance(entry, dict):
                    continue
                try:
                    p_idx = int(entry.get("page_index"))
                except (TypeError, ValueError):
                    continue
                boxes_list = entry.get("boxes")
                if isinstance(boxes_list, list):
                    raw_by_page[p_idx] = boxes_list

            batch_summary = str(parsed_json.get("summary") or "").strip()
            batch_glossary = parsed_json.get("glossary_updates")
            if not isinstance(batch_glossary, list):
                batch_glossary = []

            parsed_pages: dict[int, PageTranslationResult] = {}
            for page, non_empty in active_tuple:
                raw_boxes = raw_by_page.get(page.page_index)
                if not raw_boxes:
                    continue
                expected_ids = tuple(it.box_id for it in non_empty)
                src_by_id = {it.box_id: it.src for it in non_empty}
                type_by_id = {it.box_id: it.box_type for it in non_empty}
                page_payload: dict[str, object] = {
                    "boxes": raw_boxes,
                    "summary": batch_summary if page.page_index == last_active_idx else "",
                    "glossary_updates": (
                        batch_glossary if page.page_index == last_active_idx else []
                    ),
                }
                validated = parse_translation_payload(
                    page_payload,
                    expected_box_ids=expected_ids,
                    page_hash=page.page_hash,
                    model_used=model,
                )
                if not validated.boxes:
                    continue
                preserved_boxes = tuple(
                    TranslatedBox(
                        id=b.id,
                        box_type=(
                            b.box_type
                            if b.box_type != TextBoxType.UNKNOWN
                            else type_by_id.get(b.id, TextBoxType.DIALOGUE)
                        ),
                        src=src_by_id.get(b.id, b.src),
                        vi=b.vi,
                    )
                    for b in validated.boxes
                )
                missing_ocr = len(page.items) - len(non_empty)
                all_warnings = list(validated.warnings)
                if missing_ocr > 0:
                    all_warnings.append(f"OCR empty for {missing_ocr} region(s)")
                status = (
                    "partial"
                    if missing_ocr > 0 or validated.status == "partial"
                    else "complete"
                )
                parsed_pages[page.page_index] = PageTranslationResult(
                    page_hash=page.page_hash,
                    boxes=preserved_boxes,
                    summary=validated.summary,
                    glossary_updates=validated.glossary_updates,
                    model_used=model,
                    warnings=tuple(all_warnings),
                    status=status,
                    backend=TranslationBackend.OCR_GEMINI_API.value,
                )

            if not parsed_pages:
                raise RotatorCallError(
                    "Model batch returned zero valid translated pages",
                    category="format",
                    status_code=200,
                )
            return parsed_pages

        rot_result = self._rotator.execute(
            _attempt,
            high_quality=high_quality,
            is_cancelled=context.is_cancelled,
        )
        results.update(rot_result.value)
        log_event(
            _LOG,
            "translator.gemini.batch_translated",
            level=logging.INFO,
            model=rot_result.model,
            masked_key=rot_result.masked_key,
            attempts=rot_result.attempts,
            rotations=rot_result.rotations,
            requested_pages=len(active_tuple),
            translated_pages=len(rot_result.value),
        )
        return results

    def test_connection(self) -> tuple[KeyConnectionProbe, ...]:
        """Probe each configured Gemini API key across priority models without exposing raw keys."""
        results: list[KeyConnectionProbe] = []
        ping_prompt = 'Return exact JSON: {"ok": true}'
        for idx, raw_key in enumerate(self._api_keys):
            key = raw_key.strip()
            if not key:
                continue
            m_key = mask_key(key)
            ok = False
            used_model = ""
            latency_ms = 0.0
            last_error = ""
            for model in self._rotator.models_priority:
                t0 = time.perf_counter()
                try:
                    self._call_chat_completions(key, model, ping_prompt, max_tokens=24)
                except RotatorCallError as err:
                    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    last_error = f"{model}: {err.category}({err.status_code})"
                    if err.category == "auth":
                        break
                    continue
                else:
                    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    ok = True
                    used_model = model
                    last_error = ""
                    break
            results.append(
                KeyConnectionProbe(
                    key_index=idx,
                    masked_key=m_key,
                    ok=ok,
                    model_used=used_model,
                    latency_ms=latency_ms,
                    error=last_error,
                )
            )
        return tuple(results)
