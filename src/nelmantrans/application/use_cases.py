"""Application use cases orchestrating detection, translation, rendering, and glossary."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from time import perf_counter

from nelmantrans.application.diagnostic_context import log_event
from nelmantrans.application.dtos import PageInput, TranslatedPageArtifact
from nelmantrans.domain.models import (
    BatchTranslationItem,
    GlossaryEntry,
    PageTranslationResult,
    TranslationContext,
)
from nelmantrans.domain.ports import (
    DetectionCachePort,
    GlossaryRepositoryPort,
    PageRendererPort,
    PageTranslatorPort,
    SomAnnotatorPort,
    TextDetectorPort,
    TranslationCachePort,
)
from nelmantrans.domain.reading_order import resolve_reading_order

PIPELINE_VERSION = 3
_LOG = logging.getLogger(__name__)


@contextmanager
def _stage(name: str) -> Iterator[None]:
    started = perf_counter()
    log_event(_LOG, "pipeline.stage.started", stage=name)
    try:
        yield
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


class TranslatePageUseCase:
    """Detect text, translate via PageTranslatorPort with cache/context, and render Vietnamese."""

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
    ) -> None:
        self._detector = detector
        self._som_annotator = som_annotator
        self._translator = translator
        self._renderer = renderer
        self._translation_cache = translation_cache
        self._glossary_repo = glossary_repo
        self._detection_cache = detection_cache

    def _get_or_detect(self, page_hash: str, image_bytes: bytes):
        if self._detection_cache is not None:
            cached_det = self._detection_cache.get_detection(page_hash)
            if cached_det is not None:
                log_event(_LOG, "cache.detection", cache_status="hit")
                return cached_det
        log_event(_LOG, "cache.detection", cache_status="miss")
        with _stage("detector"):
            det = self._detector.detect(image_bytes)
        if self._detection_cache is not None:
            with _stage("save_detection"):
                self._detection_cache.save_detection(page_hash, det)
        return det

    def execute(
        self,
        page: PageInput,
        *,
        force_retranslate: bool = False,
        high_quality: bool = False,
    ) -> TranslatedPageArtifact:
        page_hash = page.resolved_hash()
        desired_tier = "hq" if high_quality else "live"
        log_event(
            _LOG, "pipeline.page.started", source_language=page.source_language,
            reading_direction=page.reading_direction, model_tier=desired_tier,
        )

        if not force_retranslate:
            with _stage("lookup_translation"):
                cached_tr = self._translation_cache.get_translation(page_hash)
            cache_valid = (
                cached_tr is not None
                and cached_tr.status == "complete"
                and cached_tr.pipeline_version == PIPELINE_VERSION
                and cached_tr.reading_direction == page.reading_direction
                and cached_tr.source_language == page.source_language
                and (not high_quality or cached_tr.model_tier == "hq")
            )
            if cache_valid and cached_tr is not None:
                log_event(_LOG, "cache.translation", cache_status="hit", from_cache=True)
                raw_det = self._get_or_detect(page_hash, page.image_bytes)
                det = replace(
                    raw_det,
                    boxes=resolve_reading_order(raw_det.boxes, page.reading_direction),
                )
                if not det.boxes or not cached_tr.boxes:
                    rendered = page.image_bytes
                else:
                    with _stage("render"):
                        rendered = self._renderer.render_page(
                            page.image_bytes, det.boxes, cached_tr.boxes, det.mask_png_bytes,
                        )
                return TranslatedPageArtifact(
                    page_hash=page_hash,
                    rendered_image_bytes=rendered,
                    detection=det,
                    translation=cached_tr,
                    from_cache=True,
                )
            log_event(
                _LOG, "cache.translation",
                cache_status=cached_tr.status if cached_tr and cached_tr.status != "complete" else
                ("incompatible" if cached_tr else "miss"),
            )
        else:
            log_event(_LOG, "cache.translation", cache_status="bypassed", force=True)

        raw_det = self._get_or_detect(page_hash, page.image_bytes)
        det = replace(
            raw_det,
            boxes=resolve_reading_order(raw_det.boxes, page.reading_direction),
        )
        if not det.boxes:
            log_event(_LOG, "pipeline.page.no_text", level=logging.INFO, box_count=0)
            empty_tr = PageTranslationResult(
                page_hash=page_hash,
                boxes=(),
                summary=self._glossary_repo.get_chapter_summary(page.chapter_id),
                glossary_updates=(),
                model_used="none",
                pipeline_version=PIPELINE_VERSION,
                model_tier=desired_tier,
                source_language=page.source_language,
                reading_direction=page.reading_direction,
                status="complete",
            )
            with _stage("save_translation"):
                self._translation_cache.save_translation(empty_tr)
            return TranslatedPageArtifact(
                page_hash=page_hash,
                rendered_image_bytes=page.image_bytes,
                detection=det,
                translation=empty_tr,
                from_cache=False,
            )

        with _stage("load_context"):
            glossary = self._glossary_repo.get_glossary(page.series_id)
            chapter_summary = self._glossary_repo.get_chapter_summary(page.chapter_id)
        context = TranslationContext(
            series_id=page.series_id,
            series_title=page.series_title,
            chapter_id=page.chapter_id,
            chapter_label=page.chapter_label,
            page_index=page.page_index,
            source_language=page.source_language,
            reading_direction=page.reading_direction,
            glossary=glossary,
            chapter_summary=chapter_summary,
            recent_lines=page.recent_lines,
        )

        with _stage("som"):
            som_path = self._som_annotator.annotate_to_file(page.image_bytes, det.boxes, page_hash)
        try:
            with _stage("translate"):
                raw_translation = self._translator.translate_page(
                    som_path, det.boxes, context, page_hash, high_quality=high_quality,
                )
        finally:
            try:
                Path(som_path).unlink(missing_ok=True)
            except OSError:
                log_event(_LOG, "pipeline.som_cleanup_failed", level=logging.WARNING, exc_info=True)

        # Total failure fallback: do NOT poison cache, return original image with warnings.
        if not raw_translation.boxes and raw_translation.warnings:
            log_event(
                _LOG, "pipeline.original_fallback", level=logging.WARNING,
                reason="no_valid_translation", box_count=len(det.boxes), cacheable=False,
            )
            return TranslatedPageArtifact(
                page_hash=page_hash,
                rendered_image_bytes=page.image_bytes,
                detection=det,
                translation=raw_translation,
                from_cache=False,
            )

        is_partial = (
            raw_translation.status == "partial"
            or len(raw_translation.boxes) < len(det.boxes)
            or any("Missing translations" in w for w in raw_translation.warnings)
        )
        llm_glossary = tuple(
            replace(entry, origin="llm") for entry in raw_translation.glossary_updates[:12]
        )
        translation = replace(
            raw_translation,
            glossary_updates=llm_glossary,
            pipeline_version=PIPELINE_VERSION,
            model_tier=desired_tier,
            source_language=page.source_language,
            reading_direction=page.reading_direction,
            status="partial" if is_partial else "complete",
        )

        log_event(
            _LOG, "pipeline.translation.validated", partial=is_partial,
            box_count=len(translation.boxes),
            missing_count=max(0, len(det.boxes) - len(translation.boxes)),
        )
        with _stage("save_translation"):
            self._translation_cache.save_translation(translation)
        if translation.glossary_updates:
            with _stage("merge_glossary"):
                self._glossary_repo.merge_glossary(page.series_id, translation.glossary_updates)
        if translation.summary:
            self._glossary_repo.save_chapter_summary(page.chapter_id, translation.summary)

        with _stage("render"):
            rendered = self._renderer.render_page(
                page.image_bytes, det.boxes, translation.boxes, det.mask_png_bytes,
            )
        return TranslatedPageArtifact(
            page_hash=page_hash,
            rendered_image_bytes=rendered,
            detection=det,
            translation=translation,
            from_cache=False,
        )


class TranslateBatchUseCase:
    """Process a batch of 1..5 pages: skip cover/0-box pages, run one batch agy call, render all."""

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
    ) -> None:
        self._detector = detector
        self._som_annotator = som_annotator
        self._translator = translator
        self._renderer = renderer
        self._translation_cache = translation_cache
        self._glossary_repo = glossary_repo
        self._detection_cache = detection_cache
        self._single = TranslatePageUseCase(
            detector=detector,
            som_annotator=som_annotator,
            translator=translator,
            renderer=renderer,
            translation_cache=translation_cache,
            glossary_repo=glossary_repo,
            detection_cache=detection_cache,
        )

    @classmethod
    def from_single_use_case(cls, single: TranslatePageUseCase) -> TranslateBatchUseCase:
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
        )

    def execute(
        self,
        pages: tuple[PageInput, ...],
        *,
        force_retranslate: bool = False,
        high_quality: bool = False,
        on_page_done: Callable[[int, TranslatedPageArtifact], None] | None = None,
    ) -> tuple[TranslatedPageArtifact, ...]:
        if not pages:
            return ()

        desired_tier = "hq" if high_quality else "live"
        artifacts_by_idx: dict[int, TranslatedPageArtifact] = {}
        pending_translate: list[tuple[PageInput, str, object, str]] = []
        som_paths: list[Path] = []

        def _emit(pidx: int, art: TranslatedPageArtifact) -> None:
            artifacts_by_idx[pidx] = art
            if on_page_done is not None:
                on_page_done(pidx, art)

        try:
            for page in pages:
                page_hash = page.resolved_hash()
                if page.source_language.strip().lower() == "vi":
                    from nelmantrans.domain.ports import DetectionOutput

                    empty_det = DetectionOutput(boxes=())
                    vi_tr = PageTranslationResult(
                        page_hash=page_hash,
                        boxes=(),
                        model_used="passthrough-vi",
                        pipeline_version=PIPELINE_VERSION,
                        model_tier=desired_tier,
                        source_language=page.source_language,
                        reading_direction=page.reading_direction,
                        status="complete",
                    )
                    _emit(
                        page.page_index,
                        TranslatedPageArtifact(
                            page_hash=page_hash,
                            rendered_image_bytes=page.image_bytes,
                            detection=empty_det,
                            translation=vi_tr,
                            from_cache=False,
                        ),
                    )
                    continue

                if not force_retranslate:
                    with _stage("lookup_translation"):
                        cached_tr = self._translation_cache.get_translation(page_hash)
                    cache_valid = (
                        cached_tr is not None
                        and cached_tr.status == "complete"
                        and cached_tr.pipeline_version == PIPELINE_VERSION
                        and cached_tr.reading_direction == page.reading_direction
                        and cached_tr.source_language == page.source_language
                        and (not high_quality or cached_tr.model_tier == "hq")
                    )
                    if cache_valid and cached_tr is not None:
                        art = self._single.execute(
                            page, force_retranslate=False, high_quality=high_quality
                        )
                        _emit(page.page_index, art)
                        continue

                raw_det = self._single._get_or_detect(page_hash, page.image_bytes)
                det = replace(
                    raw_det,
                    boxes=resolve_reading_order(raw_det.boxes, page.reading_direction),
                )
                if not det.boxes:
                    log_event(
                        _LOG, "pipeline.page.no_text", level=logging.INFO,
                        page_index=page.page_index, box_count=0,
                    )
                    empty_tr = PageTranslationResult(
                        page_hash=page_hash,
                        boxes=(),
                        summary=self._glossary_repo.get_chapter_summary(page.chapter_id),
                        glossary_updates=(),
                        model_used="none",
                        pipeline_version=PIPELINE_VERSION,
                        model_tier=desired_tier,
                        source_language=page.source_language,
                        reading_direction=page.reading_direction,
                        status="complete",
                    )
                    with _stage("save_translation"):
                        self._translation_cache.save_translation(empty_tr)
                    _emit(
                        page.page_index,
                        TranslatedPageArtifact(
                            page_hash=page_hash,
                            rendered_image_bytes=page.image_bytes,
                            detection=det,
                            translation=empty_tr,
                            from_cache=False,
                        ),
                    )
                    continue

                with _stage("som"):
                    som_path = self._som_annotator.annotate_to_file(
                        page.image_bytes, det.boxes, page_hash
                    )
                som_paths.append(Path(som_path))
                pending_translate.append((page, page_hash, det, som_path))

            if pending_translate:
                first_page = pending_translate[0][0]
                with _stage("load_context"):
                    glossary = self._glossary_repo.get_glossary(first_page.series_id)
                    chapter_summary = self._glossary_repo.get_chapter_summary(first_page.chapter_id)
                context = TranslationContext(
                    series_id=first_page.series_id,
                    series_title=first_page.series_title,
                    chapter_id=first_page.chapter_id,
                    chapter_label=first_page.chapter_label,
                    page_index=first_page.page_index,
                    source_language=first_page.source_language,
                    reading_direction=first_page.reading_direction,
                    glossary=glossary,
                    chapter_summary=chapter_summary,
                    recent_lines=first_page.recent_lines,
                )

                raw_results: dict[int, PageTranslationResult] = {}
                batch_fn = getattr(self._translator, "translate_batch", None)
                if callable(batch_fn) and len(pending_translate) > 1:
                    batch_items = tuple(
                        BatchTranslationItem(
                            page_index=pg.page_index,
                            page_hash=ph,
                            annotated_image_path=sp,
                            boxes=dt.boxes,  # type: ignore[attr-defined]
                        )
                        for pg, ph, dt, sp in pending_translate
                    )
                    with _stage("translate_batch"):
                        raw_results = batch_fn(
                            batch_items, context, high_quality=high_quality
                        )
                else:
                    for pg, ph, dt, sp in pending_translate:
                        page_ctx = replace(context, page_index=pg.page_index)
                        with _stage("translate"):
                            raw_results[pg.page_index] = self._translator.translate_page(
                                sp, dt.boxes, page_ctx, ph, high_quality=high_quality  # type: ignore[attr-defined]
                            )

                for pg, ph, dt, _sp in pending_translate:
                    raw_tr = raw_results[pg.page_index]
                    if not raw_tr.boxes and raw_tr.warnings:
                        _emit(
                            pg.page_index,
                            TranslatedPageArtifact(
                                page_hash=ph,
                                rendered_image_bytes=pg.image_bytes,
                                detection=dt,  # type: ignore[arg-type]
                                translation=raw_tr,
                                from_cache=False,
                            ),
                        )
                        continue

                    det_typed = dt  # type: ignore[assignment]
                    is_partial = (
                        raw_tr.status == "partial"
                        or len(raw_tr.boxes) < len(det_typed.boxes)
                        or any("Missing translations" in w for w in raw_tr.warnings)
                    )
                    llm_glossary = tuple(
                        replace(entry, origin="llm") for entry in raw_tr.glossary_updates[:12]
                    )
                    translation = replace(
                        raw_tr,
                        glossary_updates=llm_glossary,
                        pipeline_version=PIPELINE_VERSION,
                        model_tier=desired_tier,
                        source_language=pg.source_language,
                        reading_direction=pg.reading_direction,
                        status="partial" if is_partial else "complete",
                    )
                    with _stage("save_translation"):
                        self._translation_cache.save_translation(translation)
                    if translation.glossary_updates:
                        with _stage("merge_glossary"):
                            self._glossary_repo.merge_glossary(
                                pg.series_id, translation.glossary_updates
                            )
                    if translation.summary:
                        self._glossary_repo.save_chapter_summary(
                            pg.chapter_id, translation.summary
                        )
                    with _stage("render"):
                        rendered = self._renderer.render_page(
                            pg.image_bytes,
                            det_typed.boxes,
                            translation.boxes,
                            det_typed.mask_png_bytes,
                        )
                    _emit(
                        pg.page_index,
                        TranslatedPageArtifact(
                            page_hash=ph,
                            rendered_image_bytes=rendered,
                            detection=det_typed,
                            translation=translation,
                            from_cache=False,
                        ),
                    )
        finally:
            for sp in som_paths:
                try:
                    sp.unlink(missing_ok=True)
                except OSError:
                    pass

        return tuple(artifacts_by_idx[p.page_index] for p in pages)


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
    ) -> None:
        self._detector = detector
        self._renderer = renderer
        self._translation_cache = translation_cache
        self._detection_cache = detection_cache

    def execute(
        self,
        *,
        page_hash: str,
        original_image_bytes: bytes,
        box_id: int,
        new_vi_text: str,
        reading_direction: str | None = None,
    ) -> TranslatedPageArtifact:
        existing = self._translation_cache.get_translation(page_hash)
        if existing is None:
            raise KeyError(f"Cannot edit box {box_id}: no cached translation for {page_hash}")

        updated_boxes = tuple(
            replace(b, vi=new_vi_text.strip()) if b.id == box_id else b
            for b in existing.boxes
        )
        updated_tr = replace(existing, boxes=updated_boxes)
        with _stage("edit_translation"):
            self._translation_cache.save_translation(updated_tr)

        raw_det = self._detection_cache.get_detection(page_hash) if self._detection_cache else None
        if raw_det is None:
            raw_det = self._detector.detect(original_image_bytes)
            if self._detection_cache is not None:
                self._detection_cache.save_detection(page_hash, raw_det)

        direction = reading_direction or existing.reading_direction or "rtl"
        det = replace(raw_det, boxes=resolve_reading_order(raw_det.boxes, direction))

        rendered = self._renderer.render_page(
            original_image_bytes,
            det.boxes,
            updated_tr.boxes,
            det.mask_png_bytes,
        )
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
