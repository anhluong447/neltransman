"""Opt-in live MangaDex interaction test verifying real API + UI flows end-to-end."""

from __future__ import annotations

import os
import time
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import Qt

from nelmantrans.application.catalog_use_cases import (
    GetMangaDetailUseCase,
    LoadRemoteChapterUseCase,
    ManageLibraryUseCase,
    SearchMangaUseCase,
)
from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.application.use_cases import (
    EditBoxTranslationUseCase,
    TranslatePageUseCase,
    UpdateGlossaryUseCase,
)
from nelmantrans.domain.models import PageTranslationResult, TranslationContext
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.infrastructure.catalog import MangaDexApiClient, MangaDexClientConfig
from nelmantrans.infrastructure.storage import SqliteMangaRepository
from nelmantrans.presentation.app import AppScreen, AppStore
from nelmantrans.presentation.reader import ReaderStore
from nelmantrans.presentation.views.main_window import MainWindow
from nelmantrans.presentation.views.reader_window import QtUiInvoker


class _NoopDetector:
    def detect(self, image_bytes: bytes) -> DetectionOutput:
        with Image.open(BytesIO(image_bytes)) as img:
            return DetectionOutput(boxes=(), image_width=img.width, image_height=img.height)


class _NoopSom:
    def __init__(self, work_dir: Path) -> None:
        self._dir = work_dir

    def annotate_to_file(self, image_bytes: bytes, boxes, page_hash: str) -> str:
        p = self._dir / f"{page_hash}.jpg"
        p.write_bytes(image_bytes)
        return str(p)


class _NoopTranslator:
    def translate_page(self, path, boxes, ctx: TranslationContext, page_hash: str, **kw):
        return PageTranslationResult(
            page_hash=page_hash,
            boxes=(),
            summary="",
            model_used="stub",
        )


class _NoopRenderer:
    def render_page(self, raw, det, tr, mask=None) -> bytes:
        return raw


@pytest.mark.skipif(
    os.environ.get("NELMANTRANS_LIVE_TEST") != "1",
    reason="Set NELMANTRANS_LIVE_TEST=1 to run live MangaDex interaction test",
)
def test_live_mangadex_explore_detail_reader_and_library_flow(
    qtbot, tmp_path: Path, capsys
) -> None:
    repo = SqliteMangaRepository(tmp_path / "live.db")
    catalog = MangaDexApiClient(
        MangaDexClientConfig(cover_cache_dir=tmp_path / "covers", timeout_seconds=25.0)
    )
    invoker = QtUiInvoker()
    scheduler = PrefetchScheduler(
        TranslatePageUseCase(
            detector=_NoopDetector(),
            som_annotator=_NoopSom(tmp_path),
            translator=_NoopTranslator(),
            renderer=_NoopRenderer(),
            translation_cache=repo,
            glossary_repo=repo,
        )
    )
    reader_store = ReaderStore(
        scheduler=scheduler,
        edit_box_use_case=EditBoxTranslationUseCase(
            detector=_NoopDetector(), renderer=_NoopRenderer(), translation_cache=repo
        ),
        glossary_use_case=UpdateGlossaryUseCase(repo),
        ui_invoker=invoker.invoke,
    )
    app_store = AppStore(
        search_use_case=SearchMangaUseCase(catalog),
        detail_use_case=GetMangaDetailUseCase(catalog, repo),
        load_chapter_use_case=LoadRemoteChapterUseCase(catalog, max_workers=4),
        library_use_case=ManageLibraryUseCase(repo),
        glossary_use_case=UpdateGlossaryUseCase(repo),
        reader_store=reader_store,
        ui_invoker=invoker.invoke,
    )
    win = MainWindow(
        app_store=app_store,
        reader_store=reader_store,
        cover_fetcher=catalog.fetch_image,
        auto_load_initial=True,
        progress_debounce_ms=40,
    )
    qtbot.addWidget(win)
    win.show()

    try:
        # 1. Wait initial Explore load from live api.mangadex.org
        explore = win.explore_interface
        qtbot.waitUntil(
            lambda: len(explore._cards) > 0 and not app_store.state.explore_loading,
            timeout=20000,
        )
        print(f"Live default Explore loaded cards={len(explore._cards)}")

        # 2. Search for "Frieren" via real search box + button click
        explore.search_edit.clear()
        qtbot.keyClicks(explore.search_edit, "Frieren")
        qtbot.mouseClick(explore.search_btn, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: (
                not app_store.state.explore_loading
                and len(explore._cards) > 0
                and any("frieren" in c.title_label.text().lower() for c in explore._cards)
            ),
            timeout=20000,
        )
        frieren_card = next(
            c for c in explore._cards if "frieren" in c.title_label.text().lower()
        )
        qtbot.mouseClick(frieren_card, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: (
                app_store.state.selected_detail is not None
                and not app_store.state.detail_loading
            ),
            timeout=20000,
        )

        # 3. Verify readable chapters & dynamic languages in Detail
        detail = win.detail_interface
        det = app_store.state.selected_detail
        assert det is not None
        assert len(det.chapters) > 0
        enabled_btns = [b for b in detail._chapter_buttons if b.isEnabled()]
        assert len(enabled_btns) > 0
        assert enabled_btns[0].height() >= 20
        assert detail.lang_filter_combo.count() > 2
        print(
            f"Live Detail series={det.series.series_id} chapters={len(det.chapters)} "
            f"enabled_btns={len(enabled_btns)} langs={detail.lang_filter_combo.count()}"
        )

        # 4. Click an enabled Read button -> real MangaDex@Home image download -> ZenReader
        qtbot.mouseClick(enabled_btns[0], Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: (
                app_store.state.screen == AppScreen.READER
                and not app_store.state.chapter_loading
            ),
            timeout=30000,
        )
        assert reader_store.state.total_pages > 0
        qtbot.waitUntil(
            lambda: (
                len(win.reader_view._canvases) > 0
                and not win.reader_view._canvases[0]._orig_pixmap.isNull()
            ),
            timeout=5000,
        )
        print(f"Live Reader opened pages={reader_store.state.total_pages}")

        if reader_store.state.total_pages > 1:
            qtbot.mouseClick(win.reader_view.next_page_btn, Qt.MouseButton.LeftButton)
            assert reader_store.state.current_index == 1

        qtbot.waitUntil(
            lambda: repo.get_reading_progress(det.series.series_id) is not None,
            timeout=3000,
        )
        qtbot.mouseClick(win.reader_view.back_btn, Qt.MouseButton.LeftButton)
        assert app_store.state.screen == AppScreen.DETAIL

        # 5. Bookmark -> Library card click -> History populated
        qtbot.mouseClick(detail.bookmark_btn, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: repo.is_bookmarked(det.series.series_id), timeout=3000)

        win.switchTo(win.library_interface)
        qtbot.waitUntil(lambda: len(win.library_interface._cards) > 0, timeout=3000)
        qtbot.mouseClick(win.library_interface._cards[0], Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: (
                app_store.state.screen == AppScreen.DETAIL
                and not app_store.state.detail_loading
            ),
            timeout=20000,
        )

        win.switchTo(win.history_interface)
        qtbot.waitUntil(lambda: len(app_store.state.history) > 0, timeout=3000)

        # 6. Large feed responsiveness: Chainsaw Man (>60 chapters) renders incrementally
        win.switchTo(explore)
        explore.search_edit.clear()
        qtbot.keyClicks(explore.search_edit, "Chainsaw Man")
        qtbot.mouseClick(explore.search_btn, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: (
                not app_store.state.explore_loading
                and len(explore._cards) > 0
                and any("chainsaw" in c.title_label.text().lower() for c in explore._cards)
            ),
            timeout=20000,
        )
        csm_card = next(
            c for c in explore._cards if "chainsaw" in c.title_label.text().lower()
        )
        t0 = time.monotonic()
        qtbot.mouseClick(csm_card, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: (
                app_store.state.selected_detail is not None
                and "chainsaw" in app_store.state.selected_detail.series.title.lower()
                and not app_store.state.detail_loading
            ),
            timeout=30000,
        )
        elapsed = time.monotonic() - t0
        csm_det = app_store.state.selected_detail
        assert csm_det is not None
        assert len(csm_det.chapters) > 60
        assert len(detail._chapter_buttons) == 60
        qtbot.waitUntil(lambda: detail.load_more_btn.isVisible(), timeout=2000)
        print(
            f"Live large feed loaded total={len(csm_det.chapters)} "
            f"rendered={len(detail._chapter_buttons)} elapsed={elapsed:.2f}s"
        )

        captured = capsys.readouterr()
        assert "TypeError" not in captured.err
        assert "Traceback" not in captured.err
    finally:
        win.close()
        app_store.shutdown()
        reader_store.shutdown()
        scheduler.shutdown(wait=True)
        catalog.close()
        repo.close()
