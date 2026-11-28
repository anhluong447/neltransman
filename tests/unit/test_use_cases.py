"""Unit tests for application use cases using in-memory fake ports."""

from __future__ import annotations

from pathlib import Path

from nelmantrans.application.dtos import PageInput
from nelmantrans.application.use_cases import (
    EditBoxTranslationUseCase,
    RetranslatePageUseCase,
    TranslatePageUseCase,
    UpdateGlossaryUseCase,
)
from nelmantrans.domain.glossary import merge_glossary
from nelmantrans.domain.models import (
    BoundingBox,
    DetectedBox,
    GlossaryCategory,
    GlossaryEntry,
    PageTranslationResult,
    TextBoxType,
    TranslatedBox,
    TranslationContext,
)
from nelmantrans.domain.ports import DetectionOutput


class _FakeDetector:
    def __init__(self, boxes: tuple[DetectedBox, ...]) -> None:
        self.calls = 0
        self._boxes = boxes

    def detect(self, image_bytes: bytes) -> DetectionOutput:
        self.calls += 1
        return DetectionOutput(
            boxes=self._boxes,
            mask_png_bytes=b"mask",
            image_width=100,
            image_height=100,
        )


class _FakeSomAnnotator:
    def __init__(self, tmp_dir: Path) -> None:
        self._tmp_dir = tmp_dir
        self.calls = 0

    def annotate_to_file(
        self, image_bytes: bytes, boxes: tuple[DetectedBox, ...], page_hash: str
    ) -> str:
        self.calls += 1
        p = self._tmp_dir / f"{page_hash}.jpg"
        p.write_bytes(b"som")
        return str(p)


class _FakeTranslator:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[bool] = []
        self.fail = fail

    def translate_page(
        self,
        annotated_image_path: str,
        boxes: tuple[DetectedBox, ...],
        context: TranslationContext,
        page_hash: str,
        *,
        high_quality: bool = False,
    ) -> PageTranslationResult:
        self.calls.append(high_quality)
        if self.fail:
            return PageTranslationResult(
                page_hash=page_hash,
                boxes=(),
                summary=context.chapter_summary,
                model_used="flash",
                warnings=("timeout",),
            )
        model = "pro" if high_quality else "flash"
        return PageTranslationResult(
            page_hash=page_hash,
            boxes=tuple(
                TranslatedBox(id=b.id, box_type=TextBoxType.DIALOGUE, src="jp", vi=f"vi-{model}")
                for b in boxes
            ),
            summary="Tóm tắt mới",
            glossary_updates=(
                GlossaryEntry(src="麻美", vi="Asami", category=GlossaryCategory.CHARACTER),
            ),
            model_used=model,
        )


class _FakeRenderer:
    def __init__(self) -> None:
        self.calls = 0

    def render_page(
        self,
        original_image_bytes: bytes,
        detected_boxes: tuple[DetectedBox, ...],
        translated_boxes: tuple[TranslatedBox, ...],
        mask_png_bytes: bytes | None = None,
    ) -> bytes:
        self.calls += 1
        return ("RENDERED:" + "|".join(b.vi for b in translated_boxes)).encode("utf-8")


class _InMemoryRepo:
    def __init__(self) -> None:
        self.translations: dict[str, PageTranslationResult] = {}
        self.detections: dict[str, DetectionOutput] = {}
        self.glossaries: dict[str, tuple[GlossaryEntry, ...]] = {}
        self.summaries: dict[str, str] = {}

    def get_translation(self, page_hash: str) -> PageTranslationResult | None:
        return self.translations.get(page_hash)

    def save_translation(self, result: PageTranslationResult) -> None:
        self.translations[result.page_hash] = result

    def get_detection(self, page_hash: str) -> DetectionOutput | None:
        return self.detections.get(page_hash)

    def save_detection(self, page_hash: str, detection: DetectionOutput) -> None:
        self.detections[page_hash] = detection

    def get_glossary(self, series_id: str) -> tuple[GlossaryEntry, ...]:
        return self.glossaries.get(series_id, ())

    def merge_glossary(
        self, series_id: str, updates: tuple[GlossaryEntry, ...]
    ) -> tuple[GlossaryEntry, ...]:
        merged = merge_glossary(self.get_glossary(series_id), updates)
        self.glossaries[series_id] = merged
        return merged

    def get_chapter_summary(self, chapter_id: str) -> str:
        return self.summaries.get(chapter_id, "")

    def save_chapter_summary(self, chapter_id: str, summary: str) -> None:
        self.summaries[chapter_id] = summary


def test_translate_cache_hit_retranslate_and_manual_edit(tmp_path: Path) -> None:
    det = _FakeDetector((DetectedBox(id=1, bbox=BoundingBox(0, 0, 50, 50)),))
    som = _FakeSomAnnotator(tmp_path)
    tr = _FakeTranslator()
    rnd = _FakeRenderer()
    repo = _InMemoryRepo()

    uc = TranslatePageUseCase(
        detector=det,
        som_annotator=som,
        translator=tr,
        renderer=rnd,
        translation_cache=repo,
        glossary_repo=repo,
        detection_cache=repo,
    )
    page = PageInput(
        series_id="s1",
        series_title="Manga",
        chapter_id="c1",
        chapter_label="Ch.1",
        page_index=0,
        image_bytes=b"raw-img",
    )

    first = uc.execute(page)
    assert first.from_cache is False
    assert first.rendered_image_bytes == b"RENDERED:vi-flash"
    assert tr.calls == [False]
    assert repo.get_chapter_summary("c1") == "Tóm tắt mới"
    assert [g.src for g in repo.get_glossary("s1")] == ["麻美"]

    # Cache hit skips translator and detector
    second = uc.execute(page)
    assert second.from_cache is True
    assert det.calls == 1
    assert tr.calls == [False]

    # Retranslate with high_quality=True calls Pro model
    hq_uc = RetranslatePageUseCase(uc)
    hq = hq_uc.execute(page)
    assert hq.from_cache is False
    assert hq.rendered_image_bytes == b"RENDERED:vi-pro"
    assert tr.calls == [False, True]

    # Manual box edit updates cache & re-renders without calling translator or detector
    edit_uc = EditBoxTranslationUseCase(
        detector=det,
        renderer=rnd,
        translation_cache=repo,
        detection_cache=repo,
    )
    edited = edit_uc.execute(
        page_hash=first.page_hash,
        original_image_bytes=page.image_bytes,
        box_id=1,
        new_vi_text="Sửa tay!",
    )
    assert edited.rendered_image_bytes == "RENDERED:Sửa tay!".encode()
    assert tr.calls == [False, True]
    assert det.calls == 1

    # Glossary update use case
    g_uc = UpdateGlossaryUseCase(repo)
    updated_g = g_uc.upsert_entries(
        "s1",
        (GlossaryEntry(src="実家", vi="Quê nhà", category=GlossaryCategory.PLACE),),
    )
    assert [g.src for g in updated_g] == ["麻美", "実家"]


def test_translator_failure_does_not_poison_cache_and_empty_boxes_skip_agy(tmp_path: Path) -> None:
    repo = _InMemoryRepo()
    tr = _FakeTranslator(fail=True)
    uc_fail = TranslatePageUseCase(
        detector=_FakeDetector((DetectedBox(id=1, bbox=BoundingBox(0, 0, 20, 20)),)),
        som_annotator=_FakeSomAnnotator(tmp_path),
        translator=tr,
        renderer=_FakeRenderer(),
        translation_cache=repo,
        glossary_repo=repo,
    )
    page = PageInput("s1", "M", "c1", "1", 0, b"img-fail")
    res = uc_fail.execute(page)
    assert res.rendered_image_bytes == b"img-fail"
    assert res.translation.warnings == ("timeout",)
    assert repo.get_translation(page.resolved_hash()) is None

    # Empty detection skips translator completely
    tr_ok = _FakeTranslator()
    uc_empty = TranslatePageUseCase(
        detector=_FakeDetector(()),
        som_annotator=_FakeSomAnnotator(tmp_path),
        translator=tr_ok,
        renderer=_FakeRenderer(),
        translation_cache=repo,
        glossary_repo=repo,
    )
    empty_res = uc_empty.execute(PageInput("s1", "M", "c1", "1", 1, b"img-blank"))
    assert empty_res.rendered_image_bytes == b"img-blank"
    assert tr_ok.calls == []
