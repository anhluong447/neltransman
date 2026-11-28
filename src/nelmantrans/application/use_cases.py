"""Application use cases orchestrating detection, translation, rendering, and glossary."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from nelmantrans.application.dtos import PageInput, TranslatedPageArtifact
from nelmantrans.domain.models import (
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

PIPELINE_VERSION = 2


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
                return cached_det
        det = self._detector.detect(image_bytes)
        if self._detection_cache is not None:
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

        if not force_retranslate:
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
                raw_det = self._get_or_detect(page_hash, page.image_bytes)
                det = replace(
                    raw_det,
                    boxes=resolve_reading_order(raw_det.boxes, page.reading_direction),
                )
                if not det.boxes or not cached_tr.boxes:
                    rendered = page.image_bytes
                else:
                    rendered = self._renderer.render_page(
                        page.image_bytes,
                        det.boxes,
                        cached_tr.boxes,
                        det.mask_png_bytes,
                    )
                return TranslatedPageArtifact(
                    page_hash=page_hash,
                    rendered_image_bytes=rendered,
                    detection=det,
                    translation=cached_tr,
                    from_cache=True,
                )

        raw_det = self._get_or_detect(page_hash, page.image_bytes)
        det = replace(
            raw_det,
            boxes=resolve_reading_order(raw_det.boxes, page.reading_direction),
        )
        if not det.boxes:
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
            self._translation_cache.save_translation(empty_tr)
            return TranslatedPageArtifact(
                page_hash=page_hash,
                rendered_image_bytes=page.image_bytes,
                detection=det,
                translation=empty_tr,
                from_cache=False,
            )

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

        som_path = self._som_annotator.annotate_to_file(page.image_bytes, det.boxes, page_hash)
        try:
            raw_translation = self._translator.translate_page(
                som_path,
                det.boxes,
                context,
                page_hash,
                high_quality=high_quality,
            )
        finally:
            try:
                Path(som_path).unlink(missing_ok=True)
            except OSError:
                pass

        # Total failure fallback: do NOT poison cache, return original image with warnings.
        if not raw_translation.boxes and raw_translation.warnings:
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

        self._translation_cache.save_translation(translation)
        if translation.glossary_updates:
            self._glossary_repo.merge_glossary(page.series_id, translation.glossary_updates)
        if translation.summary:
            self._glossary_repo.save_chapter_summary(page.chapter_id, translation.summary)

        rendered = self._renderer.render_page(
            page.image_bytes,
            det.boxes,
            translation.boxes,
            det.mask_png_bytes,
        )
        return TranslatedPageArtifact(
            page_hash=page_hash,
            rendered_image_bytes=rendered,
            detection=det,
            translation=translation,
            from_cache=False,
        )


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
