"""Headless pytest-qt tests for PySide6-Fluent-Widgets MainWindow and MVI AppStore."""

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
from nelmantrans.presentation.app import AppScreen, AppStore, SearchMangaIntent
from nelmantrans.presentation.reader import ReaderStore
from nelmantrans.presentation.views.main_window import MainWindow
from nelmantrans.presentation.views.reader_window import QtUiInvoker
from nelmantrans.presentation.views.widgets.cover_loader import AsyncCoverLoader
from nelmantrans.presentation.views.widgets.manga_card import MangaCoverCard


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (180, 260), color=color).save(buf, format="PNG")
    return buf.getvalue()


class _FakeCatalog:
    def __init__(self) -> None:
        self.series = MangaSeries(
            series_id="s1",
            title="Frieren Beyond Journey",
            description="Elf mage journey",
            author="Kanehito Yamada",
            status="ongoing",
            original_language="ja",
            available_languages=("ja", "en"),
            cover_url="https://uploads.mangadex.org/covers/s1/cov.jpg.512.jpg",
            tags=("Adventure", "Fantasy"),
        )
        self.chapters = (
            ChapterInfo("c1", "s1", "1", title="Departure", language="ja", pages_count=2),
            ChapterInfo(
                "c2",
                "s1",
                "2",
                title="Licensed",
                language="en",
                pages_count=0,
                external_url="https://mangaplus.example/2",
            ),
        )

    def search_manga(self, query: CatalogQuery) -> tuple[MangaSeries, ...]:
        return (self.series,)

    def get_manga_detail(self, series_id: str) -> MangaSeries:
        return self.series

    def get_chapter_feed(
        self,
        series_id: str,
        *,
        languages: tuple[str, ...] = (),
        limit: int = 100,
        offset: int = 0,
        include_external: bool = False,
    ) -> tuple[ChapterInfo, ...]:
        if languages:
            return tuple(c for c in self.chapters if c.language in languages)
        return self.chapters

    def get_chapter_page_urls(self, chapter_id: str, **_kwargs) -> tuple[str, ...]:
        return ("https://cdn.example/1.png", "https://cdn.example/2.png")

    def fetch_image(self, url: str, **_kwargs) -> bytes:
        return _png_bytes((230, 230, 240))


class _FakeRepo:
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


class _Det:
    def detect(self, image_bytes: bytes) -> DetectionOutput:
        return DetectionOutput(boxes=(DetectedBox(id=1, bbox=BoundingBox(10, 10, 40, 40)),))


class _Som:
    def __init__(self, d: Path) -> None:
        self._dir = d

    def annotate_to_file(self, image_bytes: bytes, boxes, page_hash: str) -> str:
        p = self._dir / f"{page_hash}.jpg"
        p.write_bytes(image_bytes)
        return str(p)


class _Tr:
    def translate_page(self, path, boxes, ctx: TranslationContext, page_hash: str, **kw):
        return PageTranslationResult(
            page_hash=page_hash,
            boxes=tuple(
                TranslatedBox(id=b.id, box_type=TextBoxType.DIALOGUE, src="jp", vi="vi")
                for b in boxes
            ),
            summary="ok",
            model_used="flash",
        )


class _Rnd:
    def render_page(self, raw, det, tr, mask=None) -> bytes:
        return _png_bytes((20, 180, 90))


def test_fluent_main_window_explore_detail_bookmark_and_reader_nav(qtbot, tmp_path: Path) -> None:
    catalog = _FakeCatalog()
    repo = _FakeRepo()
    invoker = QtUiInvoker()

    det = _Det()
    rnd = _Rnd()
    scheduler = PrefetchScheduler(
        TranslatePageUseCase(
            detector=det,
            som_annotator=_Som(tmp_path),
            translator=_Tr(),
            renderer=rnd,
            translation_cache=repo,
            glossary_repo=repo,
        )
    )
    reader_store = ReaderStore(
        scheduler=scheduler,
        edit_box_use_case=EditBoxTranslationUseCase(
            detector=det, renderer=rnd, translation_cache=repo
        ),
        glossary_use_case=UpdateGlossaryUseCase(repo),
        ui_invoker=invoker.invoke,
    )
    app_store = AppStore(
        search_use_case=SearchMangaUseCase(catalog),
        detail_use_case=GetMangaDetailUseCase(catalog, repo),
        load_chapter_use_case=LoadRemoteChapterUseCase(catalog, max_workers=1),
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
    )
    qtbot.addWidget(win)
    win.show()

    try:
        # Trigger Explore search
        app_store.dispatch(SearchMangaIntent(CatalogQuery(search_text="Frieren")))
        qtbot.waitUntil(lambda: len(win.explore_interface._cards) == 1, timeout=3000)
        assert "Frieren Beyond Journey" in win.explore_interface._cards[0].title_label.text()

        # Click card -> opens Detail interface
        qtbot.mouseClick(win.explore_interface._cards[0], Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: (
                app_store.state.selected_detail is not None
                and not app_store.state.detail_loading
            ),
            timeout=3000,
        )
        assert app_store.state.screen == AppScreen.DETAIL
        assert len(win.detail_interface._chapter_buttons) == 2
        assert win.detail_interface._chapter_buttons[0].isEnabled() is True
        assert win.detail_interface._chapter_buttons[1].isEnabled() is False

        # Toggle bookmark -> persists in repo
        win.detail_interface.bookmark_btn.click()
        qtbot.waitUntil(lambda: repo.is_bookmarked("s1"), timeout=2000)

        # Open readable chapter -> switches to READER & hides navigation bar
        win.detail_interface._chapter_buttons[0].click()
        qtbot.waitUntil(lambda: app_store.state.screen == AppScreen.READER, timeout=3000)
        assert win.navigationInterface.isVisible() is False

        # Back button restores navigation bar & returns to DETAIL
        win.reader_back_btn.click()
        assert app_store.state.screen == AppScreen.DETAIL
        assert win.navigationInterface.isVisible() is True
    finally:
        win.close()
        app_store.shutdown()
        scheduler.shutdown(wait=True)


def test_native_shell_search_resume_retry_and_reader_focus(qtbot, tmp_path: Path) -> None:
    from PySide6.QtWidgets import QPushButton

    from nelmantrans.presentation.app import NavigateScreenIntent

    class RetryCatalog(_FakeCatalog):
        attempts = 0

        def get_chapter_page_urls(self, chapter_id: str, **_kwargs) -> tuple[str, ...]:
            self.attempts += 1
            if self.attempts == 1:
                raise OSError("Tải trang bị gián đoạn")
            return super().get_chapter_page_urls(chapter_id)

    catalog = RetryCatalog()
    repo = _FakeRepo()
    repo.save_reading_progress(
        ReadingProgress("s1", catalog.series.title, "c1", "Ch. 1", 1, 2),
    )
    invoker = QtUiInvoker()
    detector, renderer = _Det(), _Rnd()
    glossary = UpdateGlossaryUseCase(repo)
    scheduler = PrefetchScheduler(TranslatePageUseCase(
        detector=detector, som_annotator=_Som(tmp_path), translator=_Tr(), renderer=renderer,
        translation_cache=repo, glossary_repo=repo,
    ))
    reader = ReaderStore(
        scheduler=scheduler,
        edit_box_use_case=EditBoxTranslationUseCase(
            detector=detector, renderer=renderer, translation_cache=repo,
        ),
        glossary_use_case=glossary, ui_invoker=invoker.invoke,
    )
    store = AppStore(
        search_use_case=SearchMangaUseCase(catalog),
        detail_use_case=GetMangaDetailUseCase(catalog, repo),
        load_chapter_use_case=LoadRemoteChapterUseCase(catalog),
        library_use_case=ManageLibraryUseCase(repo),
        glossary_use_case=glossary, reader_store=reader, ui_invoker=invoker.invoke,
    )
    window = MainWindow(
        app_store=store, reader_store=reader, cover_fetcher=catalog.fetch_image,
        auto_load_initial=False,
    )
    qtbot.addWidget(window)
    window.show()
    try:
        window.global_search.setText("Frieren")
        qtbot.keyClick(window.global_search, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: bool(store.state.explore_items))
        assert store.state.query.search_text == "Frieren"

        store.dispatch(NavigateScreenIntent(AppScreen.HISTORY))
        qtbot.waitUntil(lambda: bool(store.state.history))
        resume = next(
            button for button in window.history_interface.findChildren(QPushButton)
            if button.text() == "Đọc tiếp"
        )
        qtbot.mouseClick(resume, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: store.state.loading_phase == "error")
        assert window.loading_interface.retry_btn.isVisible()
        qtbot.mouseClick(window.loading_interface.retry_btn, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: store.state.screen == AppScreen.READER)
        assert catalog.attempts == 2
        assert reader.state.chapter_id == "c1" and reader.state.current_index == 1

        window.reader_view.focus_btn.click()
        assert not window.top_bar.isVisible()
        assert not window.titleBar.isVisible()
        window.reader_view.focus_btn.click()
        assert window.top_bar.isVisible()
        assert reader.state.current_index == 1
        window.reader_view.prev_page_btn.click()
        assert reader.state.current_index == 0
        window.reader_back_btn.click()
        assert store.state.history[0].page_index == 0
        qtbot.waitUntil(lambda: repo.progress["s1"].page_index == 0)
    finally:
        window.close()
        store.shutdown()
        reader.shutdown()
        scheduler.shutdown()


def test_settings_persistence_wiring_debounce_and_resume_after_back(qtbot, tmp_path: Path) -> None:
    import time

    from nelmantrans.composition.container import AppConfig, AppContainer
    from nelmantrans.presentation.reader.intents import NavigateToPageIntent, SetPeekOriginalIntent
    from nelmantrans.presentation.reader.state import PageStatus, ReaderMode

    # 1) Persist settings across AppContainer restarts & check prefer_high_quality / lang wiring
    db_path = tmp_path / "persist.db"
    cfg = AppConfig(
        db_path=db_path,
        work_dir=tmp_path / "work",
        cover_cache_dir=tmp_path / "covers",
        detector_model_path=tmp_path / "missing.onnx",
    )
    c1 = AppContainer(cfg)
    try:
        from nelmantrans.presentation.app import UpdateSettingsIntent
        from nelmantrans.presentation.app.state import AppSettings

        c1.app_store.dispatch(
            UpdateSettingsIntent(
                AppSettings(
                    default_source_language="ko",
                    prefer_high_quality=True,
                    default_reader_mode="double",
                    default_reading_direction="ltr",
                    reduce_motion=True,
                )
            )
        )
        time.sleep(0.1)
    finally:
        c1.close()

    c2 = AppContainer(cfg)
    try:
        assert c2.app_store.state.settings.default_source_language == "ko"
        assert c2.app_store.state.settings.prefer_high_quality is True
        assert c2.app_store.state.settings.default_reader_mode == "double"
        assert c2.app_store.state.settings.default_reading_direction == "ltr"
        assert c2.app_store.state.settings.reduce_motion is True
        assert c2.reader_store.state.prefer_high_quality is True
    finally:
        c2.close()

    # 2) Space peek -> ZERO progress saves; page turn -> debounced save; Back -> Detail CTA updates
    save_calls: list[ReadingProgress] = []

    class _SpyRepo(_FakeRepo):
        def save_reading_progress(self, progress: ReadingProgress) -> None:
            save_calls.append(progress)
            super().save_reading_progress(progress)

    hq_flags: list[bool] = []

    class _SpyTr(_Tr):
        def translate_page(self, path, boxes, ctx: TranslationContext, page_hash: str, **kw):
            hq_flags.append(bool(kw.get("high_quality", False)))
            return super().translate_page(path, boxes, ctx, page_hash, **kw)

    catalog = _FakeCatalog()
    repo = _SpyRepo()
    invoker = QtUiInvoker()
    det = _Det()
    rnd = _Rnd()
    scheduler = PrefetchScheduler(
        TranslatePageUseCase(
            detector=det,
            som_annotator=_Som(tmp_path),
            translator=_SpyTr(),
            renderer=rnd,
            translation_cache=repo,
            glossary_repo=repo,
        )
    )
    reader_store = ReaderStore(
        scheduler=scheduler,
        edit_box_use_case=EditBoxTranslationUseCase(
            detector=det, renderer=rnd, translation_cache=repo
        ),
        glossary_use_case=UpdateGlossaryUseCase(repo),
        ui_invoker=invoker.invoke,
    )
    app_store = AppStore(
        search_use_case=SearchMangaUseCase(catalog),
        detail_use_case=GetMangaDetailUseCase(catalog, repo),
        load_chapter_use_case=LoadRemoteChapterUseCase(catalog, max_workers=1),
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
        progress_debounce_ms=80,
    )
    qtbot.addWidget(win)
    win.show()

    try:
        from nelmantrans.presentation.app import OpenMangaDetailIntent, UpdateSettingsIntent
        from nelmantrans.presentation.app.state import AppSettings

        app_store.dispatch(
            UpdateSettingsIntent(
                AppSettings(
                    default_source_language="ja",
                    prefer_high_quality=True,
                    default_reader_mode="double",
                )
            )
        )
        # SettingsInterface UI combos must reflect AppState
        assert win.settings_interface.lang_combo.currentData() == "ja"
        assert win.settings_interface.mode_combo.currentData() == "double"
        assert win.settings_interface.pro_switch.isChecked() is True

        app_store.dispatch(OpenMangaDetailIntent("s1"))
        qtbot.waitUntil(
            lambda: app_store.state.selected_detail is not None
            and not app_store.state.detail_loading,
            timeout=3000,
        )
        # default_source_language="ja" filtered detail chapters down to ja only
        assert all(c.language == "ja" for c in app_store.state.selected_detail.chapters)

        win.detail_interface._chapter_buttons[0].click()
        qtbot.waitUntil(lambda: app_store.state.screen == AppScreen.READER, timeout=3000)
        qtbot.waitUntil(
            lambda: all(p.status == PageStatus.READY for p in reader_store.state.pages),
            timeout=3000,
        )
        assert reader_store.state.mode == ReaderMode.DOUBLE
        assert all(hq_flags)  # prefer_high_quality reached translator

        # Wait initial load debounce flush then reset counter
        qtbot.wait(150)
        save_calls.clear()

        # Space press + release must trigger ZERO progress saves
        reader_store.dispatch(SetPeekOriginalIntent(True))
        reader_store.dispatch(SetPeekOriginalIntent(False))
        qtbot.wait(150)
        assert save_calls == []

        # Navigate to page 1 -> debounced save fires and updates Detail Resume CTA on Back
        reader_store.dispatch(NavigateToPageIntent(1))
        qtbot.waitUntil(lambda: len(save_calls) == 1, timeout=1500)
        assert save_calls[0].page_index == 1

        win.reader_back_btn.click()
        assert app_store.state.screen == AppScreen.DETAIL
        assert "Trang 2" in win.detail_interface.read_cta_btn.text()
    finally:
        win.close()
        app_store.shutdown()
        reader_store.shutdown()
        scheduler.shutdown(wait=True)


def test_manga_cover_card_mouse_click_emits_series_selected_without_error(
    qtbot, capsys
) -> None:
    loader = AsyncCoverLoader(fetcher=lambda _u: b"")
    card = MangaCoverCard(
        MangaSeries(
            series_id="s-click",
            title="Click Test",
            cover_url="",
            original_language="ja",
        ),
        loader,
    )
    qtbot.addWidget(card)
    card.show()
    try:
        received: list[str] = []
        card.series_selected.connect(received.append)

        qtbot.mouseClick(card, Qt.MouseButton.RightButton)
        assert received == []

        qtbot.mouseClick(card, Qt.MouseButton.LeftButton)
        assert received == ["s-click"]

        captured = capsys.readouterr()
        assert "TypeError" not in captured.err
        assert "Traceback" not in captured.err
    finally:
        card.close()
        loader.shutdown()
