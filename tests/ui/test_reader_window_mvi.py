"""Headless pytest-qt UI tests verifying MVI ReaderWindow rendering and intent dispatch."""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO
from pathlib import Path
from queue import Queue
from threading import get_ident

from PIL import Image
from PySide6.QtCore import Qt

from nelmantrans.application.dtos import TranslatedPageArtifact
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
from nelmantrans.presentation.reader.state import PageStatus, PageViewModel, ReaderMode, ReaderState
from nelmantrans.presentation.reader.store import ReaderStore
from nelmantrans.presentation.views.reader_window import FadePageCanvas, QtUiInvoker, ReaderWindow


def _make_png(color: tuple[int, int, int]) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (200, 300), color=color).save(buf, format="PNG")
    return buf.getvalue()


def test_peek_reuses_canvas_pixmap_until_new_page_result(qtbot) -> None:
    reads = []
    png = _make_png((200, 200, 200))

    def resolve(page_hash: str, translated: bool) -> bytes:
        reads.append((page_hash, translated))
        return png

    canvas = FadePageCanvas(image_resolver=resolve)
    qtbot.addWidget(canvas)
    page = PageViewModel(0, "page", has_translated=True, status=PageStatus.READY)
    canvas.set_page(page, peek_original=False)
    canvas.set_page(page, peek_original=True)
    canvas.set_page(page, peek_original=False)
    assert reads == [("page", False), ("page", True)]

    canvas.set_page(replace(page, generation=1), peek_original=False)
    assert reads == [("page", False), ("page", True), ("page", True)]


class _UiDetector:
    def detect(self, image_bytes: bytes) -> DetectionOutput:
        return DetectionOutput(boxes=(DetectedBox(id=1, bbox=BoundingBox(10, 10, 80, 80)),))


class _UiSom:
    def __init__(self, tmp_dir: Path) -> None:
        self._dir = tmp_dir

    def annotate_to_file(
        self, image_bytes: bytes, boxes: tuple[DetectedBox, ...], page_hash: str
    ) -> str:
        p = self._dir / f"{page_hash}.jpg"
        p.write_bytes(image_bytes)
        return str(p)


class _UiTranslator:
    def translate_page(
        self,
        annotated_image_path: str,
        boxes: tuple[DetectedBox, ...],
        context: TranslationContext,
        page_hash: str,
        *,
        high_quality: bool = False,
    ) -> PageTranslationResult:
        vi = "Pro dịch" if high_quality else "Flash dịch"
        return PageTranslationResult(
            page_hash=page_hash,
            boxes=tuple(
                TranslatedBox(id=b.id, box_type=TextBoxType.DIALOGUE, src="jp", vi=vi)
                for b in boxes
            ),
            summary="ok",
            model_used="pro" if high_quality else "flash",
        )


class _UiRenderer:
    def render_page(
        self,
        original_image_bytes: bytes,
        detected_boxes: tuple[DetectedBox, ...],
        translated_boxes: tuple[TranslatedBox, ...],
        mask_png_bytes: bytes | None = None,
    ) -> bytes:
        return _make_png((10, 200, 50))


class _UiRepo:
    def __init__(self) -> None:
        self.tr: dict[str, PageTranslationResult] = {}
        self.gloss: dict[str, tuple[GlossaryEntry, ...]] = {}

    def get_translation(self, page_hash: str) -> PageTranslationResult | None:
        return self.tr.get(page_hash)

    def save_translation(self, result: PageTranslationResult) -> None:
        self.tr[result.page_hash] = result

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


def test_reader_window_mvi_renders_peek_sidebar_and_modes(qtbot, tmp_path: Path) -> None:
    repo = _UiRepo()
    det = _UiDetector()
    rnd = _UiRenderer()
    translate_uc = TranslatePageUseCase(
        detector=det,
        som_annotator=_UiSom(tmp_path),
        translator=_UiTranslator(),
        renderer=rnd,
        translation_cache=repo,
        glossary_repo=repo,
    )
    scheduler = PrefetchScheduler(translate_uc)
    invoker = QtUiInvoker()
    store = ReaderStore(
        scheduler=scheduler,
        edit_box_use_case=EditBoxTranslationUseCase(
            detector=det, renderer=rnd, translation_cache=repo
        ),
        glossary_use_case=UpdateGlossaryUseCase(repo),
        ui_invoker=invoker.invoke,
    )
    window = ReaderWindow(store)
    qtbot.addWidget(window)
    window.show()

    try:
        store.dispatch(
            LoadChapterIntent(
                series_id="s1",
                series_title="Test Series",
                chapter_id="c1",
                chapter_label="Ch. 1",
                page_images=(_make_png((240, 240, 240)), _make_png((220, 220, 220))),
            )
        )

        qtbot.waitUntil(
            lambda: store.state.pages[0].status == PageStatus.READY,
            timeout=3000,
        )
        assert "Trang 1/2 (ready)" in window.status_label.text()

        # Hold Space -> peek original (overlay opacity drops to 0.0)
        qtbot.keyPress(window, Qt.Key.Key_Space)
        assert store.state.peek_original is True
        assert window._canvases[0]._opacity.opacity() == 0.0

        qtbot.keyRelease(window, Qt.Key.Key_Space)
        assert store.state.peek_original is False

        # Toggle sidebar with Tab and switch to LONG_STRIP mode
        assert not window.sidebar_panel.isVisible()
        qtbot.keyPress(window, Qt.Key.Key_Tab)
        assert store.state.sidebar_open is True
        assert window.sidebar_panel.isVisible()

        idx_long = window.mode_combo.findData(ReaderMode.LONG_STRIP.value)
        assert idx_long >= 0
        window.mode_combo.setCurrentIndex(idx_long)
        assert store.state.mode == ReaderMode.LONG_STRIP
        assert len(window._canvases) == 2

        # Add glossary entry through sidebar form (runs off UI thread)
        window.gloss_src_input.setText("麻美")
        window.gloss_vi_input.setText("Asami")
        window.gloss_add_btn.click()
        qtbot.waitUntil(lambda: len(store.state.glossary) == 1, timeout=2000)
        assert window.glossary_table.rowCount() == 1
    finally:
        window.close()
        store.shutdown(wait=True)
        scheduler.shutdown(wait=True)


def test_font_rerender_ignores_queued_result_from_previous_font() -> None:
    repo = _UiRepo()
    jobs = Queue()
    raw = _make_png((240, 240, 240))
    page = PageViewModel.from_raw(0, raw)
    store = ReaderStore(
        scheduler=object(),
        edit_box_use_case=object(),
        glossary_use_case=UpdateGlossaryUseCase(repo),
        ui_invoker=jobs.put,
        initial_state=ReaderState(pages=(page,)),
    )
    bounds = BoundingBox(10, 10, 25, 25)
    artifact = TranslatedPageArtifact(
        page.page_hash,
        b"original font",
        DetectionOutput(boxes=(DetectedBox(id=1, bbox=bounds),)),
        PageTranslationResult(
            page_hash=page.page_hash,
            boxes=(TranslatedBox(id=1, box_type=TextBoxType.DIALOGUE, src="Test", vi="Test"),),
        ),
    )
    store.image_store.put_original(page.page_hash, raw)
    store._store_render(artifact)
    updated = []
    main_thread = get_ident()

    def render_old(*args) -> bytes:
        assert get_ident() != main_thread
        return b"old font"

    try:
        store.rerender_loaded_pages(render_old, on_updated=lambda: updated.append("old"))
        publish_old = jobs.get(timeout=3)
        store.rerender_loaded_pages(
            lambda *args: b"new font", on_updated=lambda: updated.append("new"),
        )
        jobs.get(timeout=3)()
        publish_old()
        assert store.get_page_bytes(page.page_hash, translated=True) == b"new font"
        assert updated == ["new"]
    finally:
        store.shutdown()
