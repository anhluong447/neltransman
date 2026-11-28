"""Headless pytest-qt tests for ZenReaderInterface (auto-hide HUD, bubble Flyout, cross-chapter)."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QPoint, Qt

from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.application.use_cases import (
    EditBoxTranslationUseCase,
    TranslatePageUseCase,
    UpdateGlossaryUseCase,
)
from nelmantrans.domain.glossary import merge_glossary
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
from nelmantrans.presentation.reader.intents import LoadChapterIntent
from nelmantrans.presentation.reader.state import PageStatus
from nelmantrans.presentation.reader.store import ReaderStore
from nelmantrans.presentation.views.reader_window import QtUiInvoker
from nelmantrans.presentation.views.zen_reader_interface import ZenReaderInterface


def _make_png(color: tuple[int, int, int]) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (400, 600), color=color).save(buf, format="PNG")
    return buf.getvalue()


class _ZenDet:
    def detect(self, image_bytes: bytes) -> DetectionOutput:
        return DetectionOutput(
            boxes=(DetectedBox(id=1, bbox=BoundingBox(100, 150, 200, 300)),),
            image_width=400,
            image_height=600,
        )


class _ZenSom:
    def __init__(self, d: Path) -> None:
        self._dir = d

    def annotate_to_file(self, image_bytes: bytes, boxes, page_hash: str) -> str:
        p = self._dir / f"{page_hash}.jpg"
        p.write_bytes(image_bytes)
        return str(p)


class _ZenTr:
    def translate_page(self, path, boxes, ctx: TranslationContext, page_hash: str, **kw):
        return PageTranslationResult(
            page_hash=page_hash,
            boxes=tuple(
                TranslatedBox(id=b.id, box_type=TextBoxType.DIALOGUE, src="おはよう", vi="Chào nhé")
                for b in boxes
            ),
            summary="ok",
            model_used="flash",
        )


class _ZenRnd:
    def render_page(self, raw, det, tr, mask=None) -> bytes:
        return _make_png((30, 170, 90))


class _ZenRepo:
    def __init__(self) -> None:
        self.tr: dict[str, PageTranslationResult] = {}
        self.det: dict[str, DetectionOutput] = {}
        self.gloss: dict[str, tuple[GlossaryEntry, ...]] = {}

    def get_translation(self, page_hash: str) -> PageTranslationResult | None:
        return self.tr.get(page_hash)

    def save_translation(self, result: PageTranslationResult) -> None:
        self.tr[result.page_hash] = result

    def get_detection(self, page_hash: str) -> DetectionOutput | None:
        return self.det.get(page_hash)

    def save_detection(self, page_hash: str, detection: DetectionOutput) -> None:
        self.det[page_hash] = detection

    def get_glossary(self, series_id: str) -> tuple[GlossaryEntry, ...]:
        return self.gloss.get(series_id, ())

    def merge_glossary(
        self, series_id: str, updates: tuple[GlossaryEntry, ...]
    ) -> tuple[GlossaryEntry, ...]:
        merged = merge_glossary(self.get_glossary(series_id), updates)
        self.gloss[series_id] = merged
        return merged

    def get_chapter_summary(self, chapter_id: str) -> str:
        return ""

    def save_chapter_summary(self, chapter_id: str, summary: str) -> None:
        return None


def test_zen_reader_hud_autohide_peek_and_bubble_click_edit(qtbot, tmp_path: Path) -> None:
    repo = _ZenRepo()
    det = _ZenDet()
    rnd = _ZenRnd()
    scheduler = PrefetchScheduler(
        TranslatePageUseCase(
            detector=det,
            som_annotator=_ZenSom(tmp_path),
            translator=_ZenTr(),
            renderer=rnd,
            translation_cache=repo,
            glossary_repo=repo,
            detection_cache=repo,
        )
    )
    invoker = QtUiInvoker()
    store = ReaderStore(
        scheduler=scheduler,
        edit_box_use_case=EditBoxTranslationUseCase(
            detector=det, renderer=rnd, translation_cache=repo, detection_cache=repo
        ),
        glossary_use_case=UpdateGlossaryUseCase(repo),
        ui_invoker=invoker.invoke,
    )

    back_calls = 0
    next_ch_calls = 0

    def _on_back() -> None:
        nonlocal back_calls
        back_calls += 1

    def _on_next_ch() -> None:
        nonlocal next_ch_calls
        next_ch_calls += 1

    zen = ZenReaderInterface(
        store,
        on_back=_on_back,
        on_next_chapter=_on_next_ch,
        on_prev_chapter=lambda: None,
        hud_idle_ms=60,
    )
    zen.resize(800, 600)
    qtbot.addWidget(zen)
    zen.show()

    try:
        store.dispatch(
            LoadChapterIntent(
                series_id="s1",
                series_title="Zen Test",
                chapter_id="c1",
                chapter_label="Ch. 1",
                page_images=(_make_png((245, 245, 245)), _make_png((220, 220, 220))),
            )
        )
        qtbot.waitUntil(lambda: store.state.pages[0].status == PageStatus.READY, timeout=3000)

        # HUD auto-hides after idle timeout
        qtbot.waitUntil(lambda: not zen.top_hud.isVisible(), timeout=1500)

        # Moving mouse wakes HUD back up
        zen.show_hud()
        assert zen.top_hud.isVisible()
        assert zen.bottom_hud.isVisible()

        # Click directly on center of bubble (box 1: 100..300, 150..450 in 400x600 image)
        canvas = zen._canvases[0]
        center_pt = QPoint(canvas.width() // 2, canvas.height() // 2)
        qtbot.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=center_pt)

        assert zen._active_flyout is not None
        zen._active_edit_input.setText("Chào buổi sáng nhé!")
        zen._active_save_btn.click()

        qtbot.waitUntil(
            lambda: store.state.pages[0].boxes[0].vi == "Chào buổi sáng nhé!",
            timeout=2000,
        )

        # Spacebar peek original
        qtbot.keyPress(zen, Qt.Key.Key_Space)
        assert store.state.peek_original is True
        qtbot.keyRelease(zen, Qt.Key.Key_Space)
        assert store.state.peek_original is False

        # Back & Next Chapter callbacks
        zen.next_chapter_btn.click()
        assert next_ch_calls == 1
        zen.back_btn.click()
        assert back_calls == 1
    finally:
        zen.close()
        store.shutdown(wait=True)
        scheduler.shutdown(wait=True)
