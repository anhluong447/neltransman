"""Full real-interaction UI tests exercising every screen via qtbot events."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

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
from nelmantrans.domain.catalog_models import (
    CatalogQuery,
    ChapterInfo,
    MangaSeries,
    ReadingProgress,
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
from nelmantrans.presentation.app import AppScreen, AppStore
from nelmantrans.presentation.reader import ReaderMode, ReaderStore
from nelmantrans.presentation.views.main_window import MainWindow
from nelmantrans.presentation.views.reader_window import QtUiInvoker


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (180, 260), color=color).save(buf, format="PNG")
    return buf.getvalue()


class _InteractiveFakeCatalog:
    def __init__(self) -> None:
        self.series_big = MangaSeries(
            series_id="s-big",
            title="Grand Adventure Chronicle",
            description="Epic test manga with many chapters.",
            author="Tester",
            status="ongoing",
            original_language="ja",
            available_languages=("vi", "en", "ja", "fr"),
            cover_url="https://uploads.mangadex.org/covers/s-big/cov.jpg.512.jpg",
            tags=("Adventure", "Fantasy"),
        )
        self.series_empty = MangaSeries(
            series_id="s-empty",
            title="Empty Mirror Series",
            description="Has zero readable chapters.",
            author="Nobody",
            status="completed",
            original_language="ko",
            available_languages=("en",),
            cover_url="",
            tags=("Drama",),
        )
        langs = ("vi", "en", "ja", "fr")
        base_chapters = [
            ChapterInfo(
                chapter_id=f"c-{i + 1}",
                series_id="s-big",
                chapter_number=str(i + 1),
                title=f"Episode {i + 1}",
                language=langs[i % len(langs)],
                scanlation_group="TestGroup",
                pages_count=12,
            )
            for i in range(130)
        ]
        # Extra translation variant on Ch. 1 to verify per-chapter dropdown selection
        base_chapters.append(
            ChapterInfo(
                chapter_id="c-1-en-alt",
                series_id="s-big",
                chapter_number="1",
                title="Episode 1",
                language="en",
                scanlation_group="Nhóm B",
                pages_count=14,
            )
        )
        self.big_chapters = tuple(base_chapters)
        self.search_queries: list[CatalogQuery] = []

    def search_manga(self, query: CatalogQuery) -> tuple[MangaSeries, ...]:
        self.search_queries.append(query)
        all_items = (self.series_big, self.series_empty)
        txt = query.search_text.strip().lower()
        filtered = [s for s in all_items if not txt or txt in s.title.lower()]
        if query.original_languages:
            filtered = [s for s in filtered if s.original_language in query.original_languages]
        return tuple(filtered)

    def get_manga_detail(self, series_id: str) -> MangaSeries:
        return self.series_empty if series_id == "s-empty" else self.series_big

    def get_chapter_feed(
        self,
        series_id: str,
        *,
        languages: tuple[str, ...] = (),
        limit: int = 100,
        offset: int = 0,
        include_external: bool = False,
    ) -> tuple[ChapterInfo, ...]:
        if series_id == "s-empty":
            return ()
        if languages:
            return tuple(c for c in self.big_chapters if c.language in languages)
        return self.big_chapters

    def get_chapter_page_urls(self, chapter_id: str, **_kwargs) -> tuple[str, ...]:
        return (
            f"https://cdn.example/{chapter_id}/1.png",
            f"https://cdn.example/{chapter_id}/2.png",
        )

    def fetch_image(self, url: str, **_kwargs) -> bytes:
        return _png_bytes((225, 225, 235))


class _InteractiveFakeRepo:
    def __init__(self) -> None:
        self.tr: dict[str, PageTranslationResult] = {}
        self.gloss: dict[str, tuple[GlossaryEntry, ...]] = {}
        self.bookmarks: dict[str, MangaSeries] = {}
        self.progress: dict[str, ReadingProgress] = {}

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

    def save_bookmark(self, series: MangaSeries) -> None:
        self.bookmarks[series.series_id] = series

    def remove_bookmark(self, series_id: str) -> None:
        self.bookmarks.pop(series_id, None)

    def list_bookmarks(self) -> tuple[MangaSeries, ...]:
        return tuple(self.bookmarks.values())

    def is_bookmarked(self, series_id: str) -> bool:
        return series_id in self.bookmarks

    def save_reading_progress(self, progress: ReadingProgress) -> None:
        self.progress[progress.series_id] = progress

    def get_reading_progress(self, series_id: str) -> ReadingProgress | None:
        return self.progress.get(series_id)

    def list_reading_history(self, limit: int = 50) -> tuple[ReadingProgress, ...]:
        return tuple(self.progress.values())[:limit]

    def count_cached_pages(self, page_hashes: tuple[str, ...]) -> int:
        return 0


class _StubDetector:
    def detect(self, image_bytes: bytes) -> DetectionOutput:
        return DetectionOutput(
            boxes=(DetectedBox(id=1, bbox=BoundingBox(10, 10, 50, 50)),),
            image_width=180,
            image_height=260,
        )


class _StubSom:
    def __init__(self, d: Path) -> None:
        self._dir = d

    def annotate_to_file(self, image_bytes: bytes, boxes, page_hash: str) -> str:
        p = self._dir / f"{page_hash}.jpg"
        p.write_bytes(image_bytes)
        return str(p)


class _StubTranslator:
    def translate_page(self, path, boxes, ctx: TranslationContext, page_hash: str, **kw):
        return PageTranslationResult(
            page_hash=page_hash,
            boxes=tuple(
                TranslatedBox(id=b.id, box_type=TextBoxType.DIALOGUE, src="jp", vi="xin chao")
                for b in boxes
            ),
            summary="ok",
            model_used="flash",
        )


class _StubRenderer:
    def render_page(self, raw, det, tr, mask=None) -> bytes:
        return _png_bytes((30, 170, 90))


def test_full_ui_interactions_across_all_screens(qtbot, tmp_path: Path, capsys) -> None:
    catalog = _InteractiveFakeCatalog()
    repo = _InteractiveFakeRepo()
    invoker = QtUiInvoker()

    scheduler = PrefetchScheduler(
        TranslatePageUseCase(
            detector=_StubDetector(),
            som_annotator=_StubSom(tmp_path),
            translator=_StubTranslator(),
            renderer=_StubRenderer(),
            translation_cache=repo,
            glossary_repo=repo,
        )
    )
    reader_store = ReaderStore(
        scheduler=scheduler,
        edit_box_use_case=EditBoxTranslationUseCase(
            detector=_StubDetector(), renderer=_StubRenderer(), translation_cache=repo
        ),
        glossary_use_case=UpdateGlossaryUseCase(repo),
        ui_invoker=invoker.invoke,
    )
    app_store = AppStore(
        search_use_case=SearchMangaUseCase(catalog),
        detail_use_case=GetMangaDetailUseCase(catalog, repo),
        load_chapter_use_case=LoadRemoteChapterUseCase(catalog, max_workers=2),
        library_use_case=ManageLibraryUseCase(repo),
        glossary_use_case=UpdateGlossaryUseCase(repo),
        reader_store=reader_store,
        ui_invoker=invoker.invoke,
    )
    win = MainWindow(
        app_store=app_store,
        reader_store=reader_store,
        cover_fetcher=catalog.fetch_image,
        auto_load_initial=False,
        progress_debounce_ms=40,
    )
    qtbot.addWidget(win)
    win.show()

    try:
        # 1. EXPLORE: type search text, click Search, filter lang/sort, real mouseClick card
        explore = win.explore_interface
        explore.search_edit.setFocus()
        qtbot.keyClicks(explore.search_edit, "Grand")
        qtbot.mouseClick(explore.search_btn, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: len(explore._cards) == 1 and not app_store.state.explore_loading,
            timeout=3000,
        )

        # Change Explore language filter and sort combo
        explore.lang_combo.setCurrentIndex(explore.lang_combo.findData("ja"))
        qtbot.waitUntil(lambda: not app_store.state.explore_loading, timeout=3000)
        explore.sort_combo.setCurrentIndex(explore.sort_combo.findData("latestUploadedChapter"))
        qtbot.waitUntil(lambda: not app_store.state.explore_loading, timeout=3000)
        assert len(explore._cards) == 1

        qtbot.mouseClick(explore._cards[0], Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: (
                app_store.state.selected_detail is not None
                and not app_store.state.detail_loading
            ),
            timeout=3000,
        )

        # 2. DETAIL: dynamic languages, pagination 60 -> 120 -> 130, filtering, glossary, bookmark
        detail = win.detail_interface
        assert app_store.state.screen == AppScreen.DETAIL
        lang_codes = [
            detail.lang_filter_combo.itemData(i)
            for i in range(detail.lang_filter_combo.count())
        ]
        for expected in ("", "vi", "en", "ja", "fr"):
            assert expected in lang_codes

        assert len(detail._chapter_buttons) == 60
        assert all(b.isEnabled() and b.text() == "Đọc" for b in detail._chapter_buttons)
        assert detail._chapter_buttons[0].height() >= 20
        qtbot.waitUntil(lambda: detail.load_more_btn.isVisible(), timeout=2000)

        qtbot.mouseClick(detail.load_more_btn, Qt.MouseButton.LeftButton)
        assert len(detail._chapter_buttons) == 120
        assert detail.load_more_btn.isVisible() is True

        qtbot.mouseClick(detail.load_more_btn, Qt.MouseButton.LeftButton)
        assert len(detail._chapter_buttons) == 130
        qtbot.waitUntil(lambda: not detail.load_more_btn.isVisible(), timeout=2000)

        # Filter detail chapters to Vietnamese ("vi") and verify filtered count
        detail.lang_filter_combo.setCurrentIndex(detail.lang_filter_combo.findData("vi"))
        qtbot.waitUntil(
            lambda: (
                not app_store.state.detail_loading
                and app_store.state.selected_detail is not None
                and all(c.language == "vi" for c in app_store.state.selected_detail.chapters)
            ),
            timeout=3000,
        )
        assert len(detail._chapter_buttons) == 33  # ceil(130 / 4) == 33

        # Switch back to all languages ("")
        detail.lang_filter_combo.setCurrentIndex(detail.lang_filter_combo.findData(""))
        qtbot.waitUntil(
            lambda: (
                not app_store.state.detail_loading
                and app_store.state.selected_detail is not None
                and len(app_store.state.selected_detail.chapters) == 131
            ),
            timeout=3000,
        )

        # Change reading direction override & toggle bookmark
        detail.dir_combo.setCurrentIndex(detail.dir_combo.findData("ltr"))
        assert app_store.state.series_direction_override == "ltr"

        qtbot.mouseClick(detail.bookmark_btn, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: repo.is_bookmarked("s-big"), timeout=2000)

        # Switch Pivot tab -> Glossary -> add entry via UI controls
        qtbot.mouseClick(detail.pivot.items["glossary"], Qt.MouseButton.LeftButton)
        qtbot.keyClicks(detail.gl_src, "Maou")
        qtbot.keyClicks(detail.gl_vi, "Ma Vuong")
        qtbot.mouseClick(detail.gl_add_btn, Qt.MouseButton.LeftButton)
        assert detail.glossary_table.rowCount() == 1
        assert detail.glossary_table.item(0, 0).text() == "Maou"

        # Switch back to chapters tab, pick alternate variant in Ch. 1 dropdown, and click Read
        qtbot.mouseClick(detail.pivot.items["chapters"], Qt.MouseButton.LeftButton)
        assert detail._chapter_combos[0].count() == 2
        assert "EN - Nhóm B" in detail._chapter_combos[0].itemText(1)
        detail._chapter_combos[0].setCurrentIndex(1)
        qtbot.mouseClick(detail._chapter_buttons[0], Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: app_store.state.screen == AppScreen.READER, timeout=3000)
        assert app_store.state.active_chapter is not None
        assert app_store.state.active_chapter.chapter_id == "c-1-en-alt"

        # 3. ZEN READER: 1-click HUD toggle, hover wake, arrow nav via real focusWidget, modes
        from PySide6.QtCore import QEvent, QPoint, QPointF
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QApplication

        reader = win.reader_view
        assert win.navigationInterface.isVisible() is False
        qtbot.waitUntil(lambda: not reader._canvases[0]._orig_pixmap.isNull(), timeout=3000)

        # Single left click on canvas toggles HUD off without any bubble popup, keeping focus
        c0 = reader._canvases[0]
        qtbot.mouseClick(
            c0,
            Qt.MouseButton.LeftButton,
            pos=QPoint(c0.width() // 2, c0.height() // 2),
        )
        assert reader.top_hud.isVisible() is False

        # Arrow keys work immediately via real focusWidget AFTER clicking page
        focus_w = QApplication.focusWidget()
        assert focus_w is not None
        qtbot.keyClick(focus_w, Qt.Key.Key_Right)
        assert reader_store.state.current_index == 1
        qtbot.keyClick(QApplication.focusWidget(), Qt.Key.Key_Left)
        assert reader_store.state.current_index == 0

        # Hover over deepest child label inside canvas wakes HUD immediately
        deepest = c0.childAt(c0.rect().center()) or c0
        local = deepest.mapFrom(c0, QPoint(30, 30))
        QApplication.sendEvent(
            deepest,
            QMouseEvent(
                QEvent.Type.MouseMove, QPointF(local), QPointF(deepest.mapToGlobal(local)),
                Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            ),
        )
        assert reader.top_hud.isVisible() is True

        qtbot.mouseClick(reader.next_page_btn, Qt.MouseButton.LeftButton)
        assert reader_store.state.current_index == 1
        qtbot.mouseClick(reader.prev_page_btn, Qt.MouseButton.LeftButton)
        assert reader_store.state.current_index == 0

        reader.mode_combo.setCurrentIndex(reader.mode_combo.findData(ReaderMode.DOUBLE.value))
        assert reader_store.state.mode == ReaderMode.DOUBLE
        reader.mode_combo.setCurrentIndex(reader.mode_combo.findData(ReaderMode.LONG_STRIP.value))
        assert reader_store.state.mode == ReaderMode.LONG_STRIP
        reader.mode_combo.setCurrentIndex(reader.mode_combo.findData(ReaderMode.SINGLE.value))
        assert reader_store.state.mode == ReaderMode.SINGLE

        qtbot.mouseClick(reader.drawer_btn, Qt.MouseButton.LeftButton)
        assert reader.drawer_panel.isVisible() is True
        qtbot.keyClicks(reader.gloss_src_input, "Hero")
        qtbot.keyClicks(reader.gloss_vi_input, "Anh Hung")
        qtbot.mouseClick(reader.gloss_add_btn, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: len(reader_store.state.glossary) == 2, timeout=2000)

        reader.setFocus()
        qtbot.keyPress(reader, Qt.Key.Key_Space)
        assert reader_store.state.peek_original is True
        qtbot.keyRelease(reader, Qt.Key.Key_Space)
        assert reader_store.state.peek_original is False

        qtbot.keyClick(reader, Qt.Key.Key_Right)
        assert reader_store.state.current_index == 1
        qtbot.keyClick(reader, Qt.Key.Key_Left)
        assert reader_store.state.current_index == 0

        # Wait debounced progress save before going Back
        qtbot.waitUntil(lambda: repo.get_reading_progress("s-big") is not None, timeout=2000)
        qtbot.mouseClick(reader.back_btn, Qt.MouseButton.LeftButton)
        assert app_store.state.screen == AppScreen.DETAIL

        # 4. LIBRARY & HISTORY: click bookmarked card & open from history
        win.switchTo(win.library_interface)
        qtbot.waitUntil(lambda: len(win.library_interface._cards) == 1, timeout=2000)
        qtbot.mouseClick(win.library_interface._cards[0], Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: app_store.state.screen == AppScreen.DETAIL, timeout=3000)

        win.switchTo(win.history_interface)
        qtbot.waitUntil(lambda: not app_store.state.detail_loading, timeout=2000)
        qtbot.waitUntil(
            lambda: win.history_interface._list_layout.count() == 1,
            timeout=2000,
        )
        history_card = win.history_interface._list_layout.itemAt(0).widget()
        assert history_card is not None
        open_btn = history_card.findChildren(type(detail.bookmark_btn))[0]
        qtbot.mouseClick(open_btn, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: app_store.state.screen == AppScreen.DETAIL, timeout=3000)

        # 5. EMPTY CHAPTERS SERIES: verify empty state message & disabled CTA
        win.switchTo(explore)
        explore.search_edit.clear()
        qtbot.keyClicks(explore.search_edit, "Empty")
        explore.lang_combo.setCurrentIndex(explore.lang_combo.findData(""))
        qtbot.mouseClick(explore.search_btn, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: len(explore._cards) == 1 and explore._cards[0].series_id == "s-empty",
            timeout=3000,
        )
        qtbot.mouseClick(explore._cards[0], Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: (
                app_store.state.selected_detail is not None
                and app_store.state.selected_detail.series.series_id == "s-empty"
                and not app_store.state.detail_loading
            ),
            timeout=3000,
        )
        assert detail.lang_filter_combo.currentData() == ""
        assert detail._chapter_buttons == []
        assert detail.read_cta_btn.isEnabled() is False
        assert "Không có chương" in detail.chapters_status_label.text()

        # 6. SETTINGS: change combos + switch indicator + save button
        win.switchTo(win.settings_interface)
        settings = win.settings_interface
        settings.lang_combo.setCurrentIndex(settings.lang_combo.findData("ja"))
        settings.mode_combo.setCurrentIndex(settings.mode_combo.findData("double"))
        qtbot.mouseClick(settings.pro_switch.indicator, Qt.MouseButton.LeftButton)
        qtbot.mouseClick(settings.save_btn, Qt.MouseButton.LeftButton)
        assert app_store.state.settings.default_source_language == "ja"
        assert app_store.state.settings.default_reader_mode == "double"
        assert app_store.state.settings.prefer_high_quality is True

        captured = capsys.readouterr()
        assert "TypeError" not in captured.err
        assert "Traceback" not in captured.err
    finally:
        win.close()
        app_store.shutdown()
        reader_store.shutdown()
        scheduler.shutdown(wait=True)
