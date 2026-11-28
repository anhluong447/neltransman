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

        # Mouse move over inner canvas/label wakes HUD immediately (no repeated clicks needed)
        canvas = zen._canvases[0]
        deepest = canvas.childAt(canvas.rect().center()) or canvas
        qtbot.mouseMove(deepest, deepest.mapFrom(canvas, QPoint(40, 40)))
        assert zen.top_hud.isVisible()
        assert zen.bottom_hud.isVisible()

        # Clicking anywhere on the page (even over a bubble) toggles HUD cleanly without popup
        center_pt = QPoint(canvas.width() // 2, canvas.height() // 2)
        qtbot.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=center_pt)
        assert not zen.top_hud.isVisible()
        assert not hasattr(zen, "_active_flyout")

        # Arrow keys work immediately AFTER clicking the page (scroll_area does not steal focus!)
        from PySide6.QtWidgets import QApplication

        focus_w = QApplication.focusWidget()
        assert focus_w is not None
        qtbot.keyClick(focus_w, Qt.Key.Key_Right)
        assert store.state.current_index == 1
        qtbot.keyClick(QApplication.focusWidget(), Qt.Key.Key_Left)
        assert store.state.current_index == 0

        # Single left click wakes HUD back up cleanly
        qtbot.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=center_pt)
        assert zen.top_hud.isVisible()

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


def test_zen_reader_double_ltr_long_strip_sync_glossary_flyout_target_and_focus_out(
    qtbot, tmp_path: Path
) -> None:
    from nelmantrans.domain.models import GlossaryCategory
    from nelmantrans.presentation.reader.intents import (
        GlossaryLoadedIntent,
        NavigateToPageIntent,
        SwitchModeIntent,
    )
    from nelmantrans.presentation.reader.state import ReaderMode

    retranslated_pages: list[int] = []

    class _TrackingTr(_ZenTr):
        def translate_page(self, path, boxes, ctx: TranslationContext, page_hash: str, **kw):
            retranslated_pages.append(ctx.page_index)
            return super().translate_page(path, boxes, ctx, page_hash, **kw)

    repo = _ZenRepo()
    det = _ZenDet()
    rnd = _ZenRnd()
    scheduler = PrefetchScheduler(
        TranslatePageUseCase(
            detector=det,
            som_annotator=_ZenSom(tmp_path),
            translator=_TrackingTr(),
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
    zen = ZenReaderInterface(
        store,
        on_back=lambda: None,
        on_next_chapter=lambda: None,
        on_prev_chapter=lambda: None,
        hud_idle_ms=5000,
    )
    zen.resize(800, 600)
    qtbot.addWidget(zen)
    zen.show()

    try:
        pages = tuple(_make_png((200 + i * 10, 220, 230)) for i in range(4))
        store.dispatch(
            LoadChapterIntent(
                series_id="s1",
                series_title="Manhua LTR",
                chapter_id="c1",
                chapter_label="Ch. 1",
                page_images=pages,
                reading_direction="ltr",
            )
        )
        qtbot.waitUntil(
            lambda: store.state.pages[0].status == PageStatus.READY
            and store.state.pages[1].status == PageStatus.READY,
            timeout=4000,
        )

        # 1) Double Spread with LTR puts [page 0, page 1] (NOT [1, 0])
        store.dispatch(SwitchModeIntent(ReaderMode.DOUBLE))
        assert [c._page_vm.page_index for c in zen._canvases if c._page_vm is not None] == [0, 1]

        # 2) Corner loading pill shows while viewing an untranslated page and hides once READY
        from threading import Event as _Ev

        gate_tr = _Ev()

        class _SlowPageTr(_ZenTr):
            def translate_page(self, path, boxes, ctx: TranslationContext, page_hash: str, **kw):
                gate_tr.wait(2.0)
                return super().translate_page(path, boxes, ctx, page_hash, **kw)

        slow_sched = PrefetchScheduler(
            TranslatePageUseCase(
                detector=det,
                som_annotator=_ZenSom(tmp_path),
                translator=_SlowPageTr(),
                renderer=rnd,
                translation_cache=_ZenRepo(),
                glossary_repo=_ZenRepo(),
                detection_cache=_ZenRepo(),
            )
        )
        slow_store = ReaderStore(
            scheduler=slow_sched,
            edit_box_use_case=EditBoxTranslationUseCase(
                detector=det, renderer=rnd, translation_cache=_ZenRepo()
            ),
            glossary_use_case=UpdateGlossaryUseCase(_ZenRepo()),
            ui_invoker=invoker.invoke,
        )
        slow_zen = ZenReaderInterface(
            slow_store,
            on_back=lambda: None,
            on_next_chapter=lambda: None,
            on_prev_chapter=lambda: None,
        )
        slow_zen.resize(800, 600)
        qtbot.addWidget(slow_zen)
        slow_zen.show()
        try:
            slow_store.dispatch(
                LoadChapterIntent(
                    series_id="s1",
                    series_title="Slow Manga",
                    chapter_id="c-slow",
                    chapter_label="Ch. Slow",
                    page_images=(_make_png((205, 205, 205)), _make_png((215, 215, 215))),
                )
            )
            assert slow_zen.corner_loading_pill.isVisible() is True
            assert not slow_zen._canvases[0]._orig_pixmap.isNull()
            gate_tr.set()
            qtbot.waitUntil(
                lambda: slow_store.state.pages[0].status == PageStatus.READY, timeout=3000
            )
            assert slow_zen.corner_loading_pill.isVisible() is False
        finally:
            gate_tr.set()
            slow_zen.close()
            slow_store.shutdown(wait=True)
            slow_sched.shutdown(wait=True)

        # 3) Glossary table refreshes when same count has changed values
        store.dispatch(
            GlossaryLoadedIntent(
                (GlossaryEntry(src="K1", vi="Nghĩa 1", category=GlossaryCategory.TERM),)
            )
        )
        assert zen.glossary_table.item(0, 1).text() == "Nghĩa 1"
        store.dispatch(
            GlossaryLoadedIntent(
                (GlossaryEntry(src="K1", vi="Nghĩa Sửa", category=GlossaryCategory.TERM),)
            )
        )
        assert zen.glossary_table.item(0, 1).text() == "Nghĩa Sửa"

        # 4) Long Strip two-way scroll sync
        store.dispatch(
            LoadChapterIntent(
                series_id="s1",
                series_title="Webtoon",
                chapter_id="c3",
                chapter_label="Ch. 3",
                page_images=pages,
                reading_direction="ltr",
            )
        )
        store.dispatch(SwitchModeIntent(ReaderMode.LONG_STRIP))
        zen._canvases[0].setMinimumHeight(760)
        qtbot.wait(50)
        sb = zen.scroll_area.verticalScrollBar()
        assert sb.maximum() > 0
        sb.setValue(sb.maximum())
        qtbot.waitUntil(lambda: store.state.current_index >= 2, timeout=2000)

        store.dispatch(NavigateToPageIntent(0))
        qtbot.waitUntil(lambda: sb.value() < 200, timeout=2000)

        # 5) Space peek resets on focusOutEvent
        qtbot.keyPress(zen, Qt.Key.Key_Space)
        assert store.state.peek_original is True
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QFocusEvent

        zen.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
        assert store.state.peek_original is False
    finally:
        zen.close()
        store.shutdown(wait=True)
        scheduler.shutdown(wait=True)
