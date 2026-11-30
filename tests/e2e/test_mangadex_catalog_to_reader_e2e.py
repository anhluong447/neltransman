"""Full E2E test: Mocked MangaDex REST API -> AppStore -> ZenReader -> SQLite cache hit."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import httpx
import pytest
from PIL import Image, ImageDraw
from PySide6.QtCore import Qt

from nelmantrans.application.catalog_use_cases import (
    GetMangaDetailUseCase,
    LoadRemoteChapterUseCase,
    ManageLibraryUseCase,
    SearchMangaUseCase,
)
from nelmantrans.application.diagnostic_context import get_diagnostic_context
from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.application.use_cases import (
    EditBoxTranslationUseCase,
    TranslatePageUseCase,
    UpdateGlossaryUseCase,
)
from nelmantrans.domain.catalog_models import CatalogQuery
from nelmantrans.domain.models import (
    BoundingBox,
    DetectedBox,
    PageTranslationResult,
    TextBoxType,
    TranslatedBox,
    TranslationContext,
)
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.infrastructure.catalog import MangaDexApiClient, MangaDexClientConfig
from nelmantrans.infrastructure.detectors import (
    ComicTextDetectorConfig,
    ComicTextDetectorOnnx,
    FileSomAnnotator,
)
from nelmantrans.infrastructure.diagnostics import start_diagnostics
from nelmantrans.infrastructure.renderers import OpenCvPillowRenderer
from nelmantrans.infrastructure.storage import SqliteMangaRepository
from nelmantrans.presentation.app import (
    AppScreen,
    AppStore,
    OpenMangaDetailIntent,
    OpenRemoteChapterIntent,
    SearchMangaIntent,
)
from nelmantrans.presentation.reader.state import PageStatus
from nelmantrans.presentation.reader.store import ReaderStore
from nelmantrans.presentation.views.diagnostics_dialog import DiagnosticsDialog
from nelmantrans.presentation.views.main_window import MainWindow
from nelmantrans.presentation.views.reader_window import QtUiInvoker

MODEL_PATH = Path(__file__).resolve().parents[2] / "models" / "comictextdetector.pt.onnx"


def _manga_panel_png(label: str) -> bytes:
    img = Image.new("RGB", (360, 520), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([16, 16, 344, 504], outline=(0, 0, 0), width=3)
    draw.ellipse([180, 40, 320, 180], fill=(255, 255, 255), outline=(0, 0, 0), width=3)
    draw.rectangle([238, 70, 260, 150], fill=(0, 0, 0))
    draw.text((30, 30), label, fill=(0, 0, 0))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _CountingTranslator:
    def __init__(self) -> None:
        self.calls = 0

    def translate_page(
        self,
        annotated_image_path: str,
        boxes: tuple[DetectedBox, ...],
        context: TranslationContext,
        page_hash: str,
        *,
        high_quality: bool = False,
    ) -> PageTranslationResult:
        self.calls += 1
        return PageTranslationResult(
            page_hash=page_hash,
            boxes=tuple(
                TranslatedBox(
                    id=b.id,
                    box_type=TextBoxType.DIALOGUE,
                    src="おはよう",
                    vi=f"Chào ({context.source_language}) trang {context.page_index + 1}",
                )
                for b in boxes
            ),
            summary="Tóm tắt E2E",
            model_used="mock-flash",
        )


@pytest.fixture
def diagnostics(tmp_path):
    with start_diagnostics(
        tmp_path / "logs", "DEBUG", context_provider=get_diagnostic_context
    ) as rt:
        yield rt


def test_mangadex_catalog_to_zen_reader_full_e2e(qtbot, tmp_path: Path, diagnostics) -> None:
    p1_bytes = _manga_panel_png("Page 1")
    p2_bytes = _manga_panel_png("Page 2")
    cov_bytes = _manga_panel_png("Cover")

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/manga":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "m-e2e",
                            "attributes": {
                                "title": {"en": "E2E Manga"},
                                "description": {"en": "E2E desc"},
                                "status": "ongoing",
                                "originalLanguage": "ja",
                                "availableTranslatedLanguages": ["ja"],
                                "tags": [],
                            },
                            "relationships": [
                                {"type": "cover_art", "attributes": {"fileName": "c.jpg"}}
                            ],
                        }
                    ]
                },
            )
        if path == "/manga/m-e2e":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "m-e2e",
                        "attributes": {
                            "title": {"en": "E2E Manga"},
                            "description": {"en": "E2E desc"},
                            "status": "ongoing",
                            "originalLanguage": "ja",
                            "availableTranslatedLanguages": ["ja"],
                            "tags": [],
                        },
                        "relationships": [],
                    }
                },
            )
        if path == "/manga/m-e2e/feed":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "ch-e2e",
                            "attributes": {
                                "chapter": "1",
                                "title": "Init",
                                "translatedLanguage": "ja",
                                "pages": 2,
                            },
                            "relationships": [],
                        }
                    ]
                },
            )
        if path == "/at-home/server/ch-e2e":
            return httpx.Response(
                200,
                json={
                    "baseUrl": "https://cdn.mangadex.local",
                    "chapter": {"hash": "h1", "data": ["1.png", "2.png"]},
                },
            )
        if path.endswith("/1.png"):
            return httpx.Response(200, content=p1_bytes)
        if path.endswith("/2.png"):
            return httpx.Response(200, content=p2_bytes)
        if path.endswith(".512.jpg"):
            return httpx.Response(200, content=cov_bytes)
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    catalog = MangaDexApiClient(
        MangaDexClientConfig(cache_dir=tmp_path / "covers", max_requests_per_second=100.0),
        http_client=http_client,
    )
    repo = SqliteMangaRepository(tmp_path / "e2e.db")
    if MODEL_PATH.exists():
        detector = ComicTextDetectorOnnx(ComicTextDetectorConfig(model_path=MODEL_PATH))
    else:
        class _FallbackDet:
            def detect(self, image_bytes: bytes) -> DetectionOutput:
                return DetectionOutput(
                    boxes=(DetectedBox(id=1, bbox=BoundingBox(230, 65, 35, 90)),),
                    image_width=360,
                    image_height=520,
                )

        detector = _FallbackDet()

    translator = _CountingTranslator()
    renderer = OpenCvPillowRenderer()
    som = FileSomAnnotator(tmp_path / "work")
    invoker = QtUiInvoker()

    scheduler = PrefetchScheduler(
        TranslatePageUseCase(
            detector=detector,
            som_annotator=som,
            translator=translator,
            renderer=renderer,
            translation_cache=repo,
            glossary_repo=repo,
            detection_cache=repo,
        )
    )
    reader_store = ReaderStore(
        scheduler=scheduler,
        edit_box_use_case=EditBoxTranslationUseCase(
            detector=detector, renderer=renderer, translation_cache=repo, detection_cache=repo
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
    )
    dialog = DiagnosticsDialog(
        diagnostics.read_since, diagnostics.set_level, lambda: None, lambda path: path,
        lambda: (diagnostics.level, diagnostics.file_available),
    )
    win.attach_diagnostics(dialog)
    qtbot.addWidget(win)
    win.show()

    try:
        app_store.dispatch(SearchMangaIntent(CatalogQuery(search_text="E2E")))
        qtbot.waitUntil(lambda: len(app_store.state.explore_items) == 1, timeout=3000)

        app_store.dispatch(OpenMangaDetailIntent("m-e2e"))
        qtbot.waitUntil(lambda: app_store.state.selected_detail is not None, timeout=3000)

        ch = app_store.state.selected_detail.chapters[0]
        app_store.dispatch(OpenRemoteChapterIntent(ch))
        qtbot.waitUntil(lambda: app_store.state.screen == AppScreen.READER, timeout=20000)
        qtbot.waitUntil(
            lambda: all(p.status == PageStatus.READY for p in reader_store.state.pages),
            timeout=20000,
        )
        first_calls = translator.calls
        assert first_calls == 2
        assert diagnostics.flush()
        records = diagnostics.read_since(0, limit=2000).records
        handoff = next(row for row in records if row.event == "app.chapter.handoff")
        trace = handoff.context["trace_id"]
        scope = [row for row in records if row.context.get("trace_id") == trace]
        assert {"reader.chapter.opened", "scheduler.job.started", "scheduler.job.finished"} <= {
            row.event for row in scope
        }
        assert {0, 1} <= {
            row.context["page_index"] for row in scope if row.event == "catalog.image.fetched"
        }
        assert any(
            row.event == "pipeline.stage.success" and row.context["stage"] == "translate"
            for row in scope
        )
        win.activateWindow()
        win.reader_view.setFocus()
        qtbot.keyClick(
            win.reader_view, Qt.Key.Key_L,
            modifier=Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
        )
        qtbot.waitUntil(dialog.isVisible, timeout=2000)
        dialog.search.setText(str(trace))
        assert dialog.table.rowCount() >= 6
        dialog.close()

        # Re-open chapter -> SQLite cache hit, 0 extra translator calls
        app_store.dispatch(OpenRemoteChapterIntent(ch))
        qtbot.waitUntil(
            lambda: app_store.state.screen == AppScreen.READER
            and reader_store.state.total_pages == 2
            and all(
                p.status == PageStatus.READY and p.from_cache for p in reader_store.state.pages
            ),
            timeout=4000,
        )
        assert translator.calls == first_calls
        assert diagnostics.flush()
        assert any(
            row.event == "cache.translation" and row.context["cache_status"] == "hit"
            for row in diagnostics.read_since(0, limit=2000).records
        )
    finally:
        win.close()
        app_store.shutdown()
        scheduler.shutdown(wait=True)
        catalog.close()
        repo.close()
