"""Unit tests for PrefetchScheduler priority ordering and chapter cancellation."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from nelmantrans.application.dtos import JobPriority, PageInput
from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.application.use_cases import TranslatePageUseCase
from nelmantrans.domain.models import (
    BoundingBox,
    DetectedBox,
    GlossaryEntry,
    PageTranslationResult,
    TextBoxType,
    TranslatedBox,
    TranslationContext,
)
from nelmantrans.domain.ports import DetectionOutput


class _SimpleDetector:
    def detect(self, image_bytes: bytes) -> DetectionOutput:
        return DetectionOutput(boxes=(DetectedBox(id=1, bbox=BoundingBox(0, 0, 20, 20)),))


class _SimpleSom:
    def __init__(self, tmp_dir: Path) -> None:
        self._dir = tmp_dir

    def annotate_to_file(
        self, image_bytes: bytes, boxes: tuple[DetectedBox, ...], page_hash: str
    ) -> str:
        p = self._dir / f"{page_hash}.jpg"
        p.write_bytes(b"som")
        return str(p)


class _SimpleTranslator:
    def translate_page(
        self,
        annotated_image_path: str,
        boxes: tuple[DetectedBox, ...],
        context: TranslationContext,
        page_hash: str,
        *,
        high_quality: bool = False,
    ) -> PageTranslationResult:
        return PageTranslationResult(
            page_hash=page_hash,
            boxes=tuple(
                TranslatedBox(id=b.id, box_type=TextBoxType.DIALOGUE, src="jp", vi="vi")
                for b in boxes
            ),
            summary="ok",
            model_used="flash",
        )


class _SimpleRenderer:
    def render_page(
        self,
        original_image_bytes: bytes,
        detected_boxes: tuple[DetectedBox, ...],
        translated_boxes: tuple[TranslatedBox, ...],
        mask_png_bytes: bytes | None = None,
    ) -> bytes:
        return b"rendered"


class _SimpleRepo:
    def __init__(self) -> None:
        self.tr: dict[str, PageTranslationResult] = {}

    def get_translation(self, page_hash: str) -> PageTranslationResult | None:
        return self.tr.get(page_hash)

    def save_translation(self, result: PageTranslationResult) -> None:
        self.tr[result.page_hash] = result

    def get_glossary(self, series_id: str) -> tuple[GlossaryEntry, ...]:
        return ()

    def merge_glossary(
        self, series_id: str, updates: tuple[GlossaryEntry, ...]
    ) -> tuple[GlossaryEntry, ...]:
        return updates

    def get_chapter_summary(self, chapter_id: str) -> str:
        return ""

    def save_chapter_summary(self, chapter_id: str, summary: str) -> None:
        return None


def test_high_priority_preempts_queued_prefetch_and_chapter_switch_cancels(tmp_path: Path) -> None:
    gate = threading.Event()
    executed: list[str] = []

    class _BlockingUseCase(TranslatePageUseCase):
        def execute(self, page: PageInput, **kwargs):
            if page.page_index == 0:
                gate.wait(timeout=2.0)
            executed.append(f"{page.chapter_id}:{page.page_index}")
            return super().execute(page, **kwargs)

    repo = _SimpleRepo()
    uc = _BlockingUseCase(
        detector=_SimpleDetector(),
        som_annotator=_SimpleSom(tmp_path),
        translator=_SimpleTranslator(),
        renderer=_SimpleRenderer(),
        translation_cache=repo,
        glossary_repo=repo,
    )

    scheduler = PrefetchScheduler(uc)
    try:
        # Page 0 blocks worker so subsequent tasks wait in PriorityQueue
        f0 = scheduler.submit(PageInput("s1", "M", "c1", "1", 0, b"p0"), priority=JobPriority.HIGH)
        time.sleep(0.05)

        f_pref = scheduler.submit(
            PageInput("s1", "M", "c1", "1", 2, b"p2"), priority=JobPriority.PREFETCH
        )
        f_high = scheduler.submit(
            PageInput("s1", "M", "c1", "1", 1, b"p1"), priority=JobPriority.HIGH
        )
        f_old_chap = scheduler.submit(
            PageInput("s1", "M", "c_old", "0", 5, b"old"), priority=JobPriority.PREFETCH
        )

        cancelled = scheduler.set_active_chapter("c1")
        assert cancelled == 1
        assert f_old_chap.cancelled()

        gate.set()
        assert f0.result(timeout=3.0).page_hash
        assert f_high.result(timeout=3.0).page_hash
        assert f_pref.result(timeout=3.0).page_hash

        # HIGH page 1 must run before PREFETCH page 2
        assert executed == ["c1:0", "c1:1", "c1:2"]
    finally:
        gate.set()
        scheduler.shutdown(wait=True)


def test_scheduler_inflight_dedup_and_safe_shutdown_states(tmp_path: Path) -> None:
    gate = threading.Event()
    calls = 0

    class _CountingUseCase(TranslatePageUseCase):
        def execute(self, page: PageInput, **kwargs):
            nonlocal calls
            calls += 1
            gate.wait(timeout=1.5)
            return super().execute(page, **kwargs)

    repo = _SimpleRepo()
    uc = _CountingUseCase(
        detector=_SimpleDetector(),
        som_annotator=_SimpleSom(tmp_path),
        translator=_SimpleTranslator(),
        renderer=_SimpleRenderer(),
        translation_cache=repo,
        glossary_repo=repo,
    )
    sched = PrefetchScheduler(uc)
    try:
        p0 = PageInput("s1", "M", "c1", "1", 0, b"dup-page")
        f1 = sched.submit(p0, priority=JobPriority.HIGH)
        time.sleep(0.05)  # Now p0 is actively in-flight
        f2 = sched.submit(p0, priority=JobPriority.HIGH)
        assert f2 is f1

        # Enqueue another job so shutdown sees BOTH running + queued task in PriorityQueue
        f3 = sched.submit(
            PageInput("s1", "M", "c1", "1", 1, b"queued-page"),
            priority=JobPriority.PREFETCH,
        )
        gate.set()
        sched.shutdown(wait=True)
        sched.shutdown(wait=True)  # Idempotent second shutdown must not crash

        assert f1.done()
        assert f3.done() or f3.cancelled()
        assert calls == 1
    finally:
        gate.set()
        sched.shutdown(wait=True)

    # Empty scheduler clean shutdown
    empty_sched = PrefetchScheduler(uc)
    empty_sched.shutdown(wait=True)
    empty_sched.shutdown(wait=True)
