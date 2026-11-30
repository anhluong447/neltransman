"""Application use cases orchestrating detection, translation, rendering, and glossary."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterator
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from time import perf_counter

from nelmantrans.application.diagnostic_context import bind_diagnostic_context, log_event
from nelmantrans.application.dtos import PageInput, TranslatedPageArtifact
from nelmantrans.domain.models import (
    BatchOcrPageInput,
    BatchTranslationItem,
    DetectedBox,
    GlossaryEntry,
    OcrTranslationInput,
    PageOcrResult,
    PageTranslationResult,
    TextBoxType,
    TranslationBackend,
    TranslationContext,
)
from nelmantrans.domain.ocr_mapping import find_unmapped_ocr_clusters, map_segments_to_regions
from nelmantrans.domain.ports import (
    BubbleDetectorPort,
    DetectionCachePort,
    DetectionOutput,
    GlossaryRepositoryPort,
    OcrCachePort,
    OcrPort,
    PageRendererPort,
    PageTranslatorPort,
    SomAnnotatorPort,
    TextDetectorPort,
    TextTranslatorPort,
    TranslationCachePort,
)
from nelmantrans.domain.reading_order import resolve_reading_order
from nelmantrans.domain.region_fusion import fuse_regions

PIPELINE_VERSION = 4
VALID_OCR_BATCH_SIZES = (1, 3, 5)
DEFAULT_OCR_BATCH_SIZE = 3
_LOG = logging.getLogger(__name__)


def _raw_detection_key(page_hash: str) -> str:
    # Older releases also wrote Lens-rescued boxes into the shared CTD row.
    return f"ctd:{page_hash}"


def _geometry_key(tr: PageTranslationResult) -> str:
    # Manual edits change only vi, so they retain the geometry of the original source IDs.
    sources = sorted((box.id, box.src.strip()) for box in tr.boxes)
    source_key = hashlib.sha256(json.dumps(sources).encode("utf-8")).hexdigest()
    return (
        f"geometry:{tr.backend}:{tr.source_language}:{tr.reading_direction}:"
        f"{tr.page_hash}:{source_key}"
    )


def _translation_matches_geometry(
    translation: PageTranslationResult, geometry: DetectionOutput,
) -> bool:
    detected_ids = {box.id for box in geometry.boxes}
    translated_ids = {box.id for box in translation.boxes}
    if not translation.boxes:
        return translation.model_used == "none" and not detected_ids
    if len(translated_ids) != len(translation.boxes):
        return False
    if translation.status == "complete":
        return translated_ids == detected_ids
    return translated_ids <= detected_ids


def _lookup_cached_detection(
    detection_cache: DetectionCachePort | None,
    page_hash: str,
    detector: TextDetectorPort | None,
) -> DetectionOutput | None:
    if detection_cache is None:
        return None
    fp = None if detector is None else str(getattr(detector, "detector_fingerprint", "") or "")
    try:
        cached = detection_cache.get_detection(page_hash, detector_fingerprint=fp)  # type: ignore[call-arg]
    except TypeError:
        cached = detection_cache.get_detection(page_hash)
    if cached is None:
        return None
    if fp and cached.detector_fingerprint != fp:
        return None
    return cached


def _current_cached_geometry(
    cache: DetectionCachePort | None,
    translation: PageTranslationResult,
    detector: TextDetectorPort,
) -> DetectionOutput | None:
    if translation.backend != TranslationBackend.AGY_CLI.value:
        return _lookup_cached_detection(cache, _geometry_key(translation), detector)
    snapshot = _lookup_cached_detection(cache, _geometry_key(translation), None)
    fingerprint = str(getattr(detector, "detector_fingerprint", "") or "")
    if snapshot is None or fingerprint and snapshot.detector_fingerprint != fingerprint:
        return None
    return snapshot


def _agy_positions_match(
    cache: DetectionCachePort | None,
    translation: PageTranslationResult,
    geometry: DetectionOutput,
) -> bool:
    if cache is None or not translation.boxes:
        return True
    prior = _lookup_cached_detection(cache, _geometry_key(translation), None)
    if prior is None:
        prior = _lookup_cached_detection(cache, translation.page_hash, None)
    if prior is None:
        return False
    ordered = resolve_reading_order(prior.boxes, translation.reading_direction)
    return tuple((box.id, box.bbox) for box in ordered) == tuple(
        (box.id, box.bbox) for box in geometry.boxes
    )


@contextmanager
def _stage(name: str) -> Iterator[None]:
    started = perf_counter()
    log_event(_LOG, "pipeline.stage.started", stage=name)
    try:
        yield
    except CancelledError:
        log_event(_LOG, "pipeline.stage.cancelled", stage=name)
        raise
    except Exception:
        log_event(
            _LOG, "pipeline.stage.failed", stage=name, level=logging.ERROR, exc_info=True,
            duration_ms=round((perf_counter() - started) * 1000, 2),
        )
        raise
    else:
        log_event(
            _LOG, "pipeline.stage.success", stage=name,
            duration_ms=round((perf_counter() - started) * 1000, 2),
        )


def _check_cancelled(page: PageInput) -> None:
    if page.is_cancelled is not None and page.is_cancelled():
        raise CancelledError()


def _page_diagnostics(page: PageInput):
    return bind_diagnostic_context(
        page_index=page.page_index, generation=page.generation,
        chapter_generation=page.chapter_generation,
    )


def _cleanup_som(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        log_event(_LOG, "pipeline.som_cleanup_failed", level=logging.WARNING, exc_info=True)


def _lookup_cached_translation(
    translation_cache: TranslationCachePort,
    page_hash: str,
    backend: str,
) -> PageTranslationResult | None:
    try:
        cached = translation_cache.get_translation(page_hash, backend=backend)  # type: ignore[call-arg]
    except TypeError:
        cached = translation_cache.get_translation(page_hash)
    if cached is None:
        return None
    if getattr(cached, "backend", "agy_cli") != backend:
        return None
    return cached


class TranslatePageUseCase:
    """Detect text, translate via active backend (AGY CLI or Lens+Gemini), and render."""

    def __init__(
        self,
        *,
        detector: TextDetectorPort,
        som_annotator: SomAnnotatorPort,
        translator: PageTranslatorPort,
        renderer: PageRendererPort,
        translation_cache: TranslationCachePort,
        glossary_repo: GlossaryRepositoryPort,
        detection_cache: DetectionCachePort | None = None,
        ocr_port: OcrPort | None = None,
        ocr_cache: OcrCachePort | None = None,
        text_translator: TextTranslatorPort | None = None,
        backend_provider: Callable[[], str] | None = None,
        bubble_detector: BubbleDetectorPort | None = None,
    ) -> None:
        self._detector = detector
        self._som_annotator = som_annotator
        self._translator = translator
        self._renderer = renderer
        self._translation_cache = translation_cache
        self._glossary_repo = glossary_repo
        self._detection_cache = detection_cache
        self._ocr_port = ocr_port
        self._ocr_cache = ocr_cache
        self._text_translator = text_translator
        self._backend_provider = backend_provider
        self._bubble_detector = bubble_detector

    def _active_backend(self) -> str:
        if self._backend_provider is None:
            return TranslationBackend.AGY_CLI.value
        val = (self._backend_provider() or "").strip().lower()
        if val == TranslationBackend.OCR_GEMINI_API.value:
            return TranslationBackend.OCR_GEMINI_API.value
        return TranslationBackend.AGY_CLI.value

    def _cached(self, page: PageInput, high_quality: bool) -> PageTranslationResult | None:
        backend = self._active_backend()
        with _stage("lookup_translation"):
            cached = _lookup_cached_translation(
                self._translation_cache, page.resolved_hash(), backend
            )
        if (
            cached is not None and cached.status == "complete"
            and cached.pipeline_version == PIPELINE_VERSION
            and all(box.vi.strip() for box in cached.boxes)
            and cached.reading_direction == page.reading_direction
            and cached.source_language == page.source_language
            and (not high_quality or cached.model_tier == "hq")
        ):
            log_event(
                _LOG, "cache.translation", cache_status="hit", from_cache=True, backend=backend
            )
            return cached
        log_event(
            _LOG, "cache.translation", backend=backend,
            cache_status=cached.status if cached and cached.status != "complete" else
            ("incompatible" if cached else "miss"),
        )
        return None

    def _detect(self, page: PageInput) -> DetectionOutput:
        _check_cancelled(page)
        page_hash = page.resolved_hash()
        cached = _lookup_cached_detection(
            self._detection_cache, _raw_detection_key(page_hash), self._detector,
        )
        if cached is not None:
            log_event(_LOG, "cache.detection", cache_status="hit")
            raw = cached
        else:
            log_event(_LOG, "cache.detection", cache_status="miss")
            with _stage("detector"):
                raw = self._detector.detect(page.image_bytes)
            _check_cancelled(page)
            if self._detection_cache is not None:
                with _stage("save_detection"):
                    self._detection_cache.save_detection(_raw_detection_key(page_hash), raw)
        return replace(raw, boxes=resolve_reading_order(raw.boxes, page.reading_direction))

    def _cached_geometry(
        self,
        page: PageInput,
        cached: PageTranslationResult,
        *,
        detection: DetectionOutput | None = None,
        prepared_ocr: tuple[DetectionOutput, tuple[OcrTranslationInput, ...]] | None = None,
    ) -> DetectionOutput | None:
        geometry = _current_cached_geometry(self._detection_cache, cached, self._detector)
        if geometry is not None:
            return geometry if _translation_matches_geometry(cached, geometry) else None

        if cached.backend == TranslationBackend.OCR_GEMINI_API.value:
            if self._ocr_port is None:
                return None
            geometry, items = (
                prepared_ocr if prepared_ocr is not None else self._prepare_ocr_items(page)
            )
            source_by_id = {item.box_id: item.src for item in items}
            if any(
                not box.src.strip() or source_by_id.get(box.id) != box.src.strip()
                for box in cached.boxes
            ):
                return None
        else:
            geometry = detection if detection is not None else self._detect(page)
            if not _agy_positions_match(self._detection_cache, cached, geometry):
                return None

        if not _translation_matches_geometry(cached, geometry):
            return None
        self._save_geometry(cached, geometry)
        return geometry

    def _save_geometry(
        self, translation: PageTranslationResult, detection: DetectionOutput,
    ) -> None:
        if self._detection_cache is not None:
            with _stage("save_translation_geometry"):
                self._detection_cache.save_detection(_geometry_key(translation), detection)

    def _context(self, page: PageInput) -> TranslationContext:
        _check_cancelled(page)
        with _stage("load_context"):
            glossary = self._glossary_repo.get_glossary(page.series_id)
            chapter_summary = self._glossary_repo.get_chapter_summary(page.chapter_id)
        return TranslationContext(
            series_id=page.series_id, series_title=page.series_title,
            chapter_id=page.chapter_id, chapter_label=page.chapter_label,
            page_index=page.page_index,
            source_language=page.source_language, reading_direction=page.reading_direction,
            glossary=glossary, chapter_summary=chapter_summary, recent_lines=page.recent_lines,
            is_cancelled=page.is_cancelled,
            generation=page.generation,
        )

    def _annotate(self, page: PageInput, detection: DetectionOutput) -> str:
        _check_cancelled(page)
        with _stage("som"):
            return self._som_annotator.annotate_to_file(
                page.image_bytes, detection.boxes, page.resolved_hash(),
            )

    def _render(
        self, page: PageInput, detection: DetectionOutput, translation: PageTranslationResult,
    ) -> bytes:
        _check_cancelled(page)
        if not detection.boxes or not translation.boxes:
            return page.image_bytes
        with _stage("render"):
            return self._renderer.render_page(
                page.image_bytes, detection.boxes, translation.boxes, detection.mask_png_bytes,
            )

    def _no_text(
        self, page: PageInput, detection: DetectionOutput, tier: str,
    ) -> TranslatedPageArtifact:
        log_event(_LOG, "pipeline.page.no_text", level=logging.INFO, box_count=0)
        page_hash = page.resolved_hash()
        translation = PageTranslationResult(
            page_hash=page_hash, summary=self._glossary_repo.get_chapter_summary(page.chapter_id),
            model_used="none", pipeline_version=PIPELINE_VERSION, model_tier=tier,
            source_language=page.source_language, reading_direction=page.reading_direction,
            status="complete", backend=self._active_backend(),
        )
        _check_cancelled(page)
        self._save_geometry(translation, detection)
        with _stage("save_translation"):
            self._translation_cache.save_translation(translation)
        return TranslatedPageArtifact(page_hash, page.image_bytes, detection, translation)

    def _finish(
        self, page: PageInput, detection: DetectionOutput, raw: PageTranslationResult, tier: str,
    ) -> TranslatedPageArtifact:
        _check_cancelled(page)
        page_hash = page.resolved_hash()
        backend = self._active_backend()
        if raw.page_hash != page_hash:
            raise ValueError("Translation returned a different page hash")
        if not raw.boxes and raw.warnings:
            log_event(
                _LOG, "pipeline.original_fallback", level=logging.WARNING,
                reason="no_valid_translation", box_count=len(detection.boxes), cacheable=False,
            )
            return TranslatedPageArtifact(page_hash, page.image_bytes, detection, raw)

        partial = (
            raw.status == "partial" or len(raw.boxes) < len(detection.boxes)
            or any("Missing translations" in warning for warning in raw.warnings)
        )
        translation = replace(
            raw, glossary_updates=tuple(
                replace(entry, origin="llm") for entry in raw.glossary_updates[:12]
            ),
            pipeline_version=PIPELINE_VERSION, model_tier=tier,
            source_language=page.source_language, reading_direction=page.reading_direction,
            status="partial" if partial else "complete",
            backend=backend,
        )
        log_event(
            _LOG, "pipeline.translation.validated", partial=partial, backend=backend,
            box_count=len(translation.boxes),
            missing_count=max(0, len(detection.boxes) - len(translation.boxes)),
        )
        rendered = self._render(page, detection, translation)
        _check_cancelled(page)
        self._save_geometry(translation, detection)
        with _stage("save_translation"):
            self._translation_cache.save_translation(translation)
        if translation.glossary_updates:
            with _stage("merge_glossary"):
                self._glossary_repo.merge_glossary(page.series_id, translation.glossary_updates)
        if translation.summary:
            self._glossary_repo.save_chapter_summary(page.chapter_id, translation.summary)
        return TranslatedPageArtifact(page_hash, rendered, detection, translation)

    def _rescue_unmapped_ocr_bubbles(
        self,
        page: PageInput,
        detection: DetectionOutput,
        regions,
        raw_segments,
    ) -> DetectionOutput:
        """Promote unmapped OCR clusters sitting strictly inside clean closed speech bubbles."""
        if self._bubble_detector is None or not raw_segments:
            return detection

        page_size = (
            (detection.image_width, detection.image_height)
            if detection.image_width > 0 and detection.image_height > 0
            else None
        )
        clusters = find_unmapped_ocr_clusters(raw_segments, regions, page_size=page_size)
        if not clusters:
            return detection

        next_id = max((b.id for b in detection.boxes), default=0) + 1
        cand_boxes: list[DetectedBox] = []
        for bb, _txt in clusters:
            cand_boxes.append(
                DetectedBox(
                    id=next_id,
                    bbox=bb,
                    box_type=TextBoxType.DIALOGUE,
                    is_vertical=bb.height >= bb.width * 1.1,
                    confidence=0.45,
                )
            )
            next_id += 1

        all_boxes = detection.boxes + tuple(cand_boxes)
        bubbles = self._bubble_detector.detect_bubbles(
            page.image_bytes, all_boxes, detection.mask_png_bytes
        )
        by_bid = {b.bubble_id: b for b in bubbles}
        page_area = max(1, detection.image_width * detection.image_height)

        rescued: list[DetectedBox] = []
        for cb in cand_boxes:
            inst = by_bid.get(f"b{cb.id}")
            if inst is None or not inst.is_closed or inst.interior_art_ratio >= 0.10:
                continue
            inst_area = inst.bbox.width * inst.bbox.height
            if inst_area > int(page_area * 0.25):
                continue
            if (
                inst.bbox.width < cb.bbox.width + 10
                and inst.bbox.height < cb.bbox.height + 10
            ):
                continue
            rescued.append(cb)

        if not rescued:
            return detection

        ordered = resolve_reading_order(
            detection.boxes + tuple(rescued), page.reading_direction
        )
        updated = replace(detection, boxes=ordered)
        log_event(
            _LOG,
            "pipeline.ocr_bubble_rescue",
            level=logging.INFO,
            rescued_count=len(rescued),
            total_boxes=len(updated.boxes),
        )
        return updated

    def _prepare_ocr_items(
        self,
        page: PageInput,
        *,
        pre_detection: DetectionOutput | None = None,
    ) -> tuple[DetectionOutput, tuple[OcrTranslationInput, ...]]:
        """Detect text and run Lens OCR (overlapping both on cold cache), then map + rescue."""
        if self._ocr_port is None:
            raise RuntimeError(
                "Phương thức Google Lens OCR + Gemini API chưa được cấu hình sẵn sàng."
            )
        _check_cancelled(page)
        page_hash = page.resolved_hash()
        ocr_fp = str(getattr(self._ocr_port, "ocr_fingerprint", "") or "")
        detector_fp = str(getattr(self._detector, "detector_fingerprint", "") or "")

        cached_det = (
            pre_detection
            if pre_detection is not None
            else _lookup_cached_detection(
                self._detection_cache, _raw_detection_key(page_hash), self._detector,
            )
        )
        det_fp_for_lookup = str(
            (getattr(cached_det, "detector_fingerprint", "") if cached_det is not None else "")
            or detector_fp
        )
        cached_ocr = None
        if self._ocr_cache is not None:
            with _stage("lookup_ocr"):
                cached_ocr = self._ocr_cache.get_ocr(
                    page_hash,
                    detector_fingerprint=det_fp_for_lookup,
                    ocr_fingerprint=ocr_fp,
                    source_language=page.source_language,
                )

        # Mapped-only legacy rows contain order-dependent rN labels without geometry.
        if cached_ocr is not None and not cached_ocr.raw_segments:
            cached_ocr = None

        scan_raw_fn = getattr(self._ocr_port, "scan_raw_segments", None)
        assemble_fn = getattr(self._ocr_port, "assemble_page_ocr", None)

        if cached_det is None and cached_ocr is None and callable(scan_raw_fn):
            # Cold path: overlap local ONNX detection with network Lens HTTP round-trip
            # (zero accuracy trade-off — Lens only needs raw PNG image bytes).
            log_event(_LOG, "cache.detection", cache_status="miss")
            log_event(_LOG, "cache.ocr", cache_status="miss")

            def _run_detect() -> DetectionOutput:
                with _stage("detector"):
                    return self._detector.detect(page.image_bytes)

            def _run_scan() -> tuple[str, tuple]:
                with _stage("ocr"):
                    return scan_raw_fn(
                        page.image_bytes,
                        source_language=page.source_language,
                        is_cancelled=page.is_cancelled,
                    )

            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="det_ocr") as pool:
                fut_det = pool.submit(_run_detect)
                fut_ocr = pool.submit(_run_scan)
                raw_det = fut_det.result()
                detected_lang, raw_segments = fut_ocr.result()

            _check_cancelled(page)
            if self._detection_cache is not None:
                with _stage("save_detection"):
                    self._detection_cache.save_detection(_raw_detection_key(page_hash), raw_det)
            detection = replace(
                raw_det, boxes=resolve_reading_order(raw_det.boxes, page.reading_direction)
            )
            det_fp = str(getattr(detection, "detector_fingerprint", "") or detector_fp)
            regions = fuse_regions(detection.boxes, reading_direction=page.reading_direction)
            if callable(assemble_fn):
                page_ocr = assemble_fn(
                    regions,
                    raw_segments,
                    page_hash=page_hash,
                    detected_language=detected_lang,
                )
            else:
                mapped_regions = map_segments_to_regions(
                    raw_segments, regions, detected_language=detected_lang
                )
                page_ocr = PageOcrResult(
                    page_hash=page_hash,
                    ocr_fingerprint=ocr_fp,
                    detected_language=detected_lang,
                    regions=mapped_regions,
                    raw_segments=raw_segments,
                )
            if self._ocr_cache is not None:
                with _stage("save_ocr"):
                    self._ocr_cache.save_ocr(
                        page_ocr,
                        detector_fingerprint=det_fp,
                        source_language=page.source_language,
                    )
        else:
            if cached_det is not None:
                if pre_detection is None:
                    log_event(_LOG, "cache.detection", cache_status="hit")
                detection = (
                    cached_det
                    if pre_detection is not None
                    else replace(
                        cached_det,
                        boxes=resolve_reading_order(cached_det.boxes, page.reading_direction),
                    )
                )
            else:
                detection = self._detect(page)
            det_fp = str(getattr(detection, "detector_fingerprint", "") or detector_fp)
            regions = fuse_regions(detection.boxes, reading_direction=page.reading_direction)

            if cached_ocr is None and self._ocr_cache is not None and det_fp != det_fp_for_lookup:
                with _stage("lookup_ocr"):
                    cached_ocr = self._ocr_cache.get_ocr(
                        page_hash,
                        detector_fingerprint=det_fp,
                        ocr_fingerprint=ocr_fp,
                        source_language=page.source_language,
                    )

            if cached_ocr is not None and cached_ocr.raw_segments:
                log_event(_LOG, "cache.ocr", cache_status="hit")
                page_ocr = cached_ocr
            else:
                log_event(_LOG, "cache.ocr", cache_status="miss")
                _check_cancelled(page)
                with _stage("ocr"):
                    page_ocr = self._ocr_port.recognize_page(
                        page.image_bytes,
                        regions,
                        page_hash=page_hash,
                        source_language=page.source_language,
                        reading_direction=page.reading_direction,
                        is_cancelled=page.is_cancelled,
                    )
                _check_cancelled(page)
                if self._ocr_cache is not None:
                    with _stage("save_ocr"):
                        self._ocr_cache.save_ocr(
                            page_ocr,
                            detector_fingerprint=det_fp,
                            source_language=page.source_language,
                        )

        # Layer 2 Rescue: if Lens OCR found clean text inside an undetected closed bubble,
        # promote it into detection.boxes and remap segments across the updated regions.
        rescued_detection = self._rescue_unmapped_ocr_bubbles(
            page, detection, regions, page_ocr.raw_segments
        )
        if len(rescued_detection.boxes) > len(detection.boxes):
            detection = rescued_detection
            regions = fuse_regions(detection.boxes, reading_direction=page.reading_direction)
        if page_ocr.raw_segments:
            remapped = map_segments_to_regions(
                page_ocr.raw_segments,
                regions,
                detected_language=page_ocr.detected_language,
            )
            by_region_id = {r.region_id: r for r in remapped}
        else:
            by_region_id = {r.region_id: r for r in page_ocr.regions}

        items: list[OcrTranslationInput] = []
        for det_box, reg in zip(detection.boxes, regions, strict=False):
            ocr_reg = by_region_id.get(reg.region_id)
            src_text = ocr_reg.raw_text.strip() if ocr_reg is not None else ""
            items.append(
                OcrTranslationInput(
                    box_id=det_box.id,
                    region_id=reg.region_id,
                    src=src_text,
                    box_type=det_box.box_type,
                )
            )
        return detection, tuple(items)

    def _translate_via_ocr_gemini(
        self,
        page: PageInput,
        detection: DetectionOutput | None,
        context: TranslationContext,
        *,
        high_quality: bool,
    ) -> tuple[DetectionOutput, PageTranslationResult]:
        if self._ocr_port is None or self._text_translator is None:
            raise RuntimeError(
                "Phương thức Google Lens OCR + Gemini API chưa được cấu hình sẵn sàng."
            )
        page_hash = page.resolved_hash()
        detection, items = self._prepare_ocr_items(page, pre_detection=detection)
        if not detection.boxes:
            return detection, PageTranslationResult(
                page_hash=page_hash,
                summary=context.chapter_summary,
                model_used="none",
                status="complete",
                backend=TranslationBackend.OCR_GEMINI_API.value,
            )
        _check_cancelled(page)
        with _stage("translate_gemini"):
            translated = self._text_translator.translate_regions(
                items,
                context,
                page_hash,
                high_quality=high_quality,
            )
        return detection, translated

    def execute(
        self,
        page: PageInput,
        *,
        force_retranslate: bool = False,
        high_quality: bool = False,
    ) -> TranslatedPageArtifact:
        _check_cancelled(page)
        page_hash = page.resolved_hash()
        tier = "hq" if high_quality else "live"
        backend = self._active_backend()
        log_event(
            _LOG, "pipeline.page.started", source_language=page.source_language,
            reading_direction=page.reading_direction, model_tier=tier, backend=backend,
        )
        cached = None
        if force_retranslate:
            log_event(
                _LOG, "cache.translation", cache_status="bypassed", force=True, backend=backend
            )
        else:
            cached = self._cached(page, high_quality)

        detection = None
        prepared_ocr = None
        if cached is not None:
            geometry = _current_cached_geometry(self._detection_cache, cached, self._detector)
            if geometry is None:
                if backend == TranslationBackend.OCR_GEMINI_API.value and self._ocr_port:
                    prepared_ocr = self._prepare_ocr_items(page)
                elif backend != TranslationBackend.OCR_GEMINI_API.value:
                    detection = self._detect(page)
            geometry = self._cached_geometry(
                page, cached, detection=detection, prepared_ocr=prepared_ocr,
            )
            if geometry is not None:
                rendered = self._render(page, geometry, cached)
                return TranslatedPageArtifact(
                    page_hash, rendered, geometry, cached, from_cache=True,
                )

        if backend == TranslationBackend.OCR_GEMINI_API.value:
            if self._ocr_port is None or self._text_translator is None:
                raise RuntimeError(
                    "Phương thức Google Lens OCR + Gemini API chưa được cấu hình sẵn sàng."
                )
            detection, items = (
                prepared_ocr if prepared_ocr is not None else self._prepare_ocr_items(page)
            )
            if not detection.boxes:
                return self._no_text(page, detection, tier)
            context = self._context(page)
            _check_cancelled(page)
            with _stage("translate_gemini"):
                raw = self._text_translator.translate_regions(
                    items,
                    context,
                    page_hash,
                    high_quality=high_quality,
                )
            return self._finish(page, detection, raw, tier)

        if detection is None:
            detection = self._detect(page)
        if not detection.boxes:
            return self._no_text(page, detection, tier)
        context = self._context(page)
        path = self._annotate(page, detection)
        try:
            _check_cancelled(page)
            with _stage("translate"):
                raw = self._translator.translate_page(
                    path, detection.boxes, context, page_hash, high_quality=high_quality,
                )
        finally:
            _cleanup_som(Path(path))
        return self._finish(page, detection, raw, tier)


@dataclass(frozen=True)
class _PreparedPage:
    page: PageInput
    detection: DetectionOutput
    path: str

    def translation_item(self) -> BatchTranslationItem:
        return BatchTranslationItem(
            self.page.page_index, self.page.resolved_hash(), self.path, self.detection.boxes,
            self.page.generation,
        )


@dataclass(frozen=True)
class _PreparedOcrPage:
    page: PageInput
    detection: DetectionOutput
    items: tuple[OcrTranslationInput, ...]


class TranslateBatchUseCase:
    """Process a batch of 1..5 pages for AGY CLI or OCR+Gemini Text-Batch."""

    def __init__(
        self,
        *,
        detector: TextDetectorPort,
        som_annotator: SomAnnotatorPort,
        translator: PageTranslatorPort,
        renderer: PageRendererPort,
        translation_cache: TranslationCachePort,
        glossary_repo: GlossaryRepositoryPort,
        detection_cache: DetectionCachePort | None = None,
        ocr_port: OcrPort | None = None,
        ocr_cache: OcrCachePort | None = None,
        text_translator: TextTranslatorPort | None = None,
        backend_provider: Callable[[], str] | None = None,
        bubble_detector: BubbleDetectorPort | None = None,
        ocr_batch_size_provider: Callable[[], int] | None = None,
    ) -> None:
        self._ocr_batch_size_provider = ocr_batch_size_provider
        self._single = TranslatePageUseCase(
            detector=detector,
            som_annotator=som_annotator,
            translator=translator,
            renderer=renderer,
            translation_cache=translation_cache,
            glossary_repo=glossary_repo,
            detection_cache=detection_cache,
            ocr_port=ocr_port,
            ocr_cache=ocr_cache,
            text_translator=text_translator,
            backend_provider=backend_provider,
            bubble_detector=bubble_detector,
        )

    def _ocr_batch_size(self) -> int:
        if self._ocr_batch_size_provider is None:
            return DEFAULT_OCR_BATCH_SIZE
        try:
            val = int(self._ocr_batch_size_provider())
        except (TypeError, ValueError):
            return DEFAULT_OCR_BATCH_SIZE
        return val if val in VALID_OCR_BATCH_SIZES else DEFAULT_OCR_BATCH_SIZE

    @classmethod
    def from_single_use_case(
        cls,
        single: TranslatePageUseCase,
        *,
        ocr_batch_size_provider: Callable[[], int] | None = None,
    ) -> TranslateBatchUseCase:
        if not hasattr(single, "_detector"):
            return _SequentialBatchFallback(single)  # type: ignore[return-value]
        return cls(
            detector=single._detector,
            som_annotator=single._som_annotator,
            translator=single._translator,
            renderer=single._renderer,
            translation_cache=single._translation_cache,
            glossary_repo=single._glossary_repo,
            detection_cache=single._detection_cache,
            ocr_port=single._ocr_port,
            ocr_cache=single._ocr_cache,
            text_translator=single._text_translator,
            backend_provider=single._backend_provider,
            bubble_detector=single._bubble_detector,
            ocr_batch_size_provider=ocr_batch_size_provider,
        )

    def _prepare_page(
        self, page: PageInput, force: bool, high_quality: bool, tier: str,
    ) -> TranslatedPageArtifact | _PreparedPage:
        page_hash = page.resolved_hash()
        if page.source_language.strip().lower() == "vi":
            translation = PageTranslationResult(
                page_hash=page_hash, model_used="passthrough-vi", pipeline_version=PIPELINE_VERSION,
                model_tier=tier, source_language=page.source_language,
                reading_direction=page.reading_direction, status="complete",
            )
            return TranslatedPageArtifact(
                page_hash, page.image_bytes, DetectionOutput(boxes=()), translation,
            )
        cached = None if force else self._single._cached(page, high_quality)
        detection = self._single._detect(page)
        if cached is not None:
            geometry = self._single._cached_geometry(page, cached, detection=detection)
            if geometry is not None:
                rendered = self._single._render(page, geometry, cached)
                return TranslatedPageArtifact(
                    page_hash, rendered, geometry, cached, from_cache=True,
                )
        if not detection.boxes:
            return self._single._no_text(page, detection, tier)
        return _PreparedPage(page, detection, self._single._annotate(page, detection))

    @staticmethod
    def _failed_page(
        page: PageInput, operation: str, detection: DetectionOutput | None = None,
    ) -> TranslatedPageArtifact:
        log_event(_LOG, "pipeline.page.failed", level=logging.WARNING, operation=operation)
        page_hash = page.resolved_hash()
        return TranslatedPageArtifact(
            page_hash, page.image_bytes, detection or DetectionOutput(boxes=()),
            PageTranslationResult(
                page_hash, warnings=(f"Page {operation} failed. Original image shown.",),
                status="partial",
            ),
        )

    def _translate_pages(
        self, pending: list[_PreparedPage], high_quality: bool,
    ) -> dict[int, PageTranslationResult]:
        context = self._single._context(pending[0].page)
        translator = self._single._translator
        translate_batch = getattr(translator, "translate_batch", None)
        if callable(translate_batch) and len(pending) > 1:
            items = tuple(item.translation_item() for item in pending)
            with _stage("translate_batch"):
                return translate_batch(items, context, high_quality=high_quality)

        results = {}
        for item in pending:
            page = item.page
            with _page_diagnostics(page):
                _check_cancelled(page)
                page_context = replace(
                    context, page_index=page.page_index, generation=page.generation,
                )
                try:
                    with _stage("translate"):
                        results[page.page_index] = translator.translate_page(
                            item.path, item.detection.boxes, page_context,
                            page.resolved_hash(), high_quality=high_quality,
                        )
                except CancelledError:
                    raise
                except Exception:
                    # A missing result is resolved as a page failure below.
                    continue
        return results

    def _prepare_ocr_page(
        self, page: PageInput, force: bool, high_quality: bool, tier: str,
    ) -> TranslatedPageArtifact | _PreparedOcrPage:
        page_hash = page.resolved_hash()
        if page.source_language.strip().lower() == "vi":
            translation = PageTranslationResult(
                page_hash=page_hash, model_used="passthrough-vi", pipeline_version=PIPELINE_VERSION,
                model_tier=tier, source_language=page.source_language,
                reading_direction=page.reading_direction, status="complete",
                backend=TranslationBackend.OCR_GEMINI_API.value,
            )
            return TranslatedPageArtifact(
                page_hash, page.image_bytes, DetectionOutput(boxes=()), translation,
            )
        cached = None if force else self._single._cached(page, high_quality)
        prepared_ocr = None
        if cached is not None:
            if _current_cached_geometry(
                self._single._detection_cache, cached, self._single._detector,
            ) is None:
                prepared_ocr = self._single._prepare_ocr_items(page)
            geometry = self._single._cached_geometry(page, cached, prepared_ocr=prepared_ocr)
            if geometry is not None:
                rendered = self._single._render(page, geometry, cached)
                return TranslatedPageArtifact(
                    page_hash, rendered, geometry, cached, from_cache=True,
                )
        detection, items = (
            prepared_ocr if prepared_ocr is not None else self._single._prepare_ocr_items(page)
        )
        if not detection.boxes:
            return self._single._no_text(page, detection, tier)
        return _PreparedOcrPage(page, detection, items)

    def _execute_ocr_gemini_batch(
        self,
        pages: tuple[PageInput, ...],
        *,
        force_retranslate: bool,
        high_quality: bool,
        tier: str,
        on_page_done: Callable[[int, TranslatedPageArtifact], None] | None,
    ) -> tuple[TranslatedPageArtifact, ...]:
        if not pages:
            return ()
        chunk_size = self._ocr_batch_size()
        artifacts: dict[int, TranslatedPageArtifact] = {}
        recent_lines: list[str] = []

        def emit(page: PageInput, artifact: TranslatedPageArtifact) -> None:
            _check_cancelled(page)
            artifacts[page.page_index] = artifact
            if artifact.translation.boxes:
                for tb in artifact.translation.boxes[-4:]:
                    if tb.vi.strip():
                        recent_lines.append(tb.vi.strip())
            if on_page_done is not None:
                on_page_done(page.page_index, artifact)

        for chunk_start in range(0, len(pages), chunk_size):
            chunk = pages[chunk_start : chunk_start + chunk_size]
            if len(chunk) == 1:
                page = chunk[0]
                with _page_diagnostics(page):
                    _check_cancelled(page)
                    enriched = (
                        replace(page, recent_lines=tuple(recent_lines[-8:]))
                        if recent_lines and not page.recent_lines
                        else page
                    )
                    try:
                        art = self._single.execute(
                            enriched,
                            force_retranslate=force_retranslate,
                            high_quality=high_quality,
                        )
                    except CancelledError:
                        raise
                    except Exception:
                        log_event(
                            _LOG,
                            "pipeline.page.failed",
                            level=logging.WARNING,
                            operation="ocr_gemini",
                            exc_info=True,
                        )
                        art = self._failed_page(page, "translation")
                    emit(page, art)
                continue

            # Phase 1: Prepare chunk pages concurrently (ONNX lock-serialized + Lens HTTP parallel)
            def _prep_one(p: PageInput) -> TranslatedPageArtifact | _PreparedOcrPage:
                with _page_diagnostics(p):
                    _check_cancelled(p)
                    try:
                        return self._prepare_ocr_page(p, force_retranslate, high_quality, tier)
                    except CancelledError:
                        raise
                    except Exception:
                        log_event(
                            _LOG,
                            "pipeline.page.failed",
                            level=logging.WARNING,
                            operation="ocr_preparation",
                            exc_info=True,
                        )
                        return self._failed_page(p, "preparation")

            prep_workers = min(len(chunk), 3)
            with ThreadPoolExecutor(
                max_workers=prep_workers, thread_name_prefix="ocr_prep"
            ) as pool:
                futs = [(p, pool.submit(_prep_one, p)) for p in chunk]
                prepared_list = [(p, fut.result()) for p, fut in futs]

            pending: list[_PreparedOcrPage] = []
            for p, prepared in prepared_list:
                if isinstance(prepared, _PreparedOcrPage):
                    pending.append(prepared)
                else:
                    emit(p, prepared)

            if not pending:
                continue

            # Phase 2: One coherent multi-page Text-Batch Gemini call
            text_translator = self._single._text_translator
            if text_translator is None:
                for item in pending:
                    emit(item.page, self._failed_page(item.page, "translation", item.detection))
                continue

            lead_page = pending[0].page
            enriched_lead = (
                replace(lead_page, recent_lines=tuple(recent_lines[-8:]))
                if recent_lines and not lead_page.recent_lines
                else lead_page
            )
            batch_context = self._single._context(enriched_lead)
            translate_batch_fn = getattr(text_translator, "translate_batch_regions", None)
            raw_results: dict[int, PageTranslationResult] = {}

            if callable(translate_batch_fn) and len(pending) > 1:
                batch_inputs = tuple(
                    BatchOcrPageInput(
                        page_index=item.page.page_index,
                        page_hash=item.page.resolved_hash(),
                        items=item.items,
                    )
                    for item in pending
                )
                try:
                    with _stage("translate_gemini_batch"):
                        raw_results = translate_batch_fn(
                            batch_inputs, batch_context, high_quality=high_quality
                        )
                except CancelledError:
                    raise
                except Exception:
                    log_event(
                        _LOG,
                        "pipeline.gemini_batch.failed",
                        level=logging.WARNING,
                        page_count=len(pending),
                        exc_info=True,
                    )
                    raw_results = {}

            # Phase 3: Per-page validation, smart partial fallback, render, cache, emit
            for item in pending:
                page = item.page
                with _page_diagnostics(page):
                    _check_cancelled(page)
                    raw = raw_results.get(page.page_index)
                    non_empty_count = sum(1 for it in item.items if it.src.strip())
                    needs_fallback = raw is None or (
                        non_empty_count > 0
                        and (not raw.boxes or len(raw.boxes) < non_empty_count)
                    )
                    if needs_fallback:
                        enriched_page = (
                            replace(page, recent_lines=tuple(recent_lines[-8:]))
                            if recent_lines and not page.recent_lines
                            else page
                        )
                        try:
                            page_ctx = self._single._context(enriched_page)
                            with _stage("translate_gemini"):
                                fallback_raw = text_translator.translate_regions(
                                    item.items,
                                    page_ctx,
                                    page.resolved_hash(),
                                    high_quality=high_quality,
                                )
                        except CancelledError:
                            raise
                        except Exception:
                            log_event(
                                _LOG,
                                "pipeline.page.failed",
                                level=logging.WARNING,
                                operation="ocr_gemini_fallback",
                                exc_info=True,
                            )
                        else:
                            if raw is None or len(fallback_raw.boxes) > len(raw.boxes):
                                raw = fallback_raw

                    if raw is None:
                        artifact = self._failed_page(page, "translation", item.detection)
                    else:
                        try:
                            artifact = self._single._finish(page, item.detection, raw, tier)
                        except CancelledError:
                            raise
                        except Exception:
                            log_event(
                                _LOG,
                                "pipeline.page.failed",
                                level=logging.WARNING,
                                operation="finalization",
                                exc_info=True,
                            )
                            artifact = self._failed_page(page, "finalization", item.detection)
                    emit(page, artifact)

        return tuple(artifacts[page.page_index] for page in pages)

    def execute(
        self,
        pages: tuple[PageInput, ...],
        *,
        force_retranslate: bool = False,
        high_quality: bool = False,
        on_page_done: Callable[[int, TranslatedPageArtifact], None] | None = None,
    ) -> tuple[TranslatedPageArtifact, ...]:
        tier = "hq" if high_quality else "live"
        if self._single._active_backend() == TranslationBackend.OCR_GEMINI_API.value:
            return self._execute_ocr_gemini_batch(
                pages,
                force_retranslate=force_retranslate,
                high_quality=high_quality,
                tier=tier,
                on_page_done=on_page_done,
            )

        artifacts: dict[int, TranslatedPageArtifact] = {}
        pending: list[_PreparedPage] = []

        def emit(page: PageInput, artifact: TranslatedPageArtifact) -> None:
            _check_cancelled(page)
            artifacts[page.page_index] = artifact
            if on_page_done is not None:
                on_page_done(page.page_index, artifact)

        try:
            for page in pages:
                with _page_diagnostics(page):
                    _check_cancelled(page)
                    try:
                        prepared = self._prepare_page(page, force_retranslate, high_quality, tier)
                    except CancelledError:
                        raise
                    except Exception:
                        prepared = self._failed_page(page, "preparation")
                    if isinstance(prepared, _PreparedPage):
                        pending.append(prepared)
                    else:
                        emit(page, prepared)

            if pending:
                try:
                    raw_results = self._translate_pages(pending, high_quality)
                except CancelledError:
                    raise
                except Exception:
                    raw_results = {}

                for item in pending:
                    page = item.page
                    with _page_diagnostics(page):
                        _check_cancelled(page)
                        raw = raw_results.get(page.page_index)
                        if raw is None:
                            artifact = self._failed_page(page, "translation", item.detection)
                        else:
                            try:
                                artifact = self._single._finish(page, item.detection, raw, tier)
                            except CancelledError:
                                raise
                            except Exception:
                                artifact = self._failed_page(page, "finalization", item.detection)
                        emit(page, artifact)
        finally:
            for item in pending:
                with _page_diagnostics(item.page):
                    _cleanup_som(Path(item.path))

        return tuple(artifacts[page.page_index] for page in pages)


class _SequentialBatchFallback:
    """Compatibility wrapper when a minimal fake single-page use case is passed to Scheduler."""

    def __init__(self, single_use_case: TranslatePageUseCase) -> None:
        self._single = single_use_case

    def execute(
        self,
        pages: tuple[PageInput, ...],
        *,
        force_retranslate: bool = False,
        high_quality: bool = False,
        on_page_done: Callable[[int, TranslatedPageArtifact], None] | None = None,
    ) -> tuple[TranslatedPageArtifact, ...]:
        out: list[TranslatedPageArtifact] = []
        for page in pages:
            _check_cancelled(page)
            art = self._single.execute(
                page, force_retranslate=force_retranslate, high_quality=high_quality
            )
            out.append(art)
            if on_page_done is not None:
                on_page_done(page.page_index, art)
        return tuple(out)


class RetranslatePageUseCase:
    """Force re-translation of a page using the high-quality Pro/Sonnet model tier."""

    def __init__(self, translate_use_case: TranslatePageUseCase) -> None:
        self._translate_use_case = translate_use_case

    def execute(self, page: PageInput) -> TranslatedPageArtifact:
        return self._translate_use_case.execute(
            page,
            force_retranslate=True,
            high_quality=True,
        )


class EditBoxTranslationUseCase:
    """Update a single translated box manually and re-render immediately without calling agy."""

    def __init__(
        self,
        *,
        detector: TextDetectorPort,
        renderer: PageRendererPort,
        translation_cache: TranslationCachePort,
        detection_cache: DetectionCachePort | None = None,
        backend_provider: Callable[[], str] | None = None,
        translate_use_case: TranslatePageUseCase | None = None,
    ) -> None:
        self._detector = detector
        self._renderer = renderer
        self._translation_cache = translation_cache
        self._detection_cache = detection_cache
        self._backend_provider = backend_provider
        self._translate_use_case = translate_use_case

    def execute(
        self,
        *,
        page_hash: str,
        original_image_bytes: bytes,
        box_id: int,
        new_vi_text: str,
        reading_direction: str | None = None,
    ) -> TranslatedPageArtifact:
        backend = (
            self._backend_provider()
            if self._backend_provider is not None
            else TranslationBackend.AGY_CLI.value
        )
        existing = _lookup_cached_translation(self._translation_cache, page_hash, backend)
        if existing is None:
            raise KeyError(f"Cannot edit box {box_id}: no cached translation for {page_hash}")

        direction = existing.reading_direction or reading_direction or "rtl"
        det = _current_cached_geometry(self._detection_cache, existing, self._detector)
        if det is None and self._translate_use_case is not None:
            page = PageInput(
                series_id="", series_title="", chapter_id="", chapter_label="", page_index=0,
                image_bytes=original_image_bytes, page_hash=page_hash,
                source_language=existing.source_language, reading_direction=direction,
            )
            det = self._translate_use_case._cached_geometry(page, existing)
        elif det is None and backend == TranslationBackend.AGY_CLI.value:
            raw_det = _lookup_cached_detection(
                self._detection_cache, _raw_detection_key(page_hash), self._detector,
            )
            if raw_det is None:
                raw_det = self._detector.detect(original_image_bytes)
                if self._detection_cache is not None:
                    self._detection_cache.save_detection(_raw_detection_key(page_hash), raw_det)
            det = replace(raw_det, boxes=resolve_reading_order(raw_det.boxes, direction))
            if not _agy_positions_match(self._detection_cache, existing, det):
                det = None

        if det is None or not _translation_matches_geometry(existing, det):
            raise ValueError(
                f"Cannot edit box {box_id}: cached translation geometry is unavailable"
            )
        if not any(box.id == box_id for box in existing.boxes):
            raise KeyError(f"Cannot edit box {box_id}: no cached translation for this box")

        updated_boxes = tuple(
            replace(b, vi=new_vi_text.strip()) if b.id == box_id else b
            for b in existing.boxes
        )
        updated_tr = replace(existing, boxes=updated_boxes)
        rendered = self._renderer.render_page(
            original_image_bytes,
            det.boxes,
            updated_tr.boxes,
            det.mask_png_bytes,
        )
        with _stage("edit_translation"):
            self._translation_cache.save_translation(updated_tr)
        return TranslatedPageArtifact(
            page_hash=page_hash,
            rendered_image_bytes=rendered,
            detection=det,
            translation=updated_tr,
            from_cache=True,
        )


class UpdateGlossaryUseCase:
    """Read or update per-series glossary terms without destructive overwrites."""

    def __init__(self, glossary_repo: GlossaryRepositoryPort) -> None:
        self._glossary_repo = glossary_repo

    def get_glossary(self, series_id: str) -> tuple[GlossaryEntry, ...]:
        return self._glossary_repo.get_glossary(series_id)

    def upsert_entries(
        self, series_id: str, entries: tuple[GlossaryEntry, ...]
    ) -> tuple[GlossaryEntry, ...]:
        return self._glossary_repo.merge_glossary(series_id, entries)
