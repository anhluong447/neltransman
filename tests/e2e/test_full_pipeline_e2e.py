"""End-to-end integration test: Mock MangaDex HTTP -> Bridge -> Detector/Renderer/SQLite."""

from __future__ import annotations

import functools
import http.server
import socket
import threading
import time
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from PIL import Image, ImageDraw

from nelmantrans.application.diagnostic_context import (
    bind_diagnostic_context,
    get_diagnostic_context,
)
from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.application.use_cases import (
    EditBoxTranslationUseCase,
    TranslatePageUseCase,
    UpdateGlossaryUseCase,
)
from nelmantrans.domain.models import (
    DetectedBox,
    GlossaryCategory,
    GlossaryEntry,
    PageTranslationResult,
    TextBoxType,
    TranslatedBox,
    TranslationContext,
)
from nelmantrans.infrastructure.bridge.http_server import BridgeConfig, LocalBridgeServer
from nelmantrans.infrastructure.detectors import (
    ComicTextDetectorConfig,
    ComicTextDetectorOnnx,
    FileSomAnnotator,
)
from nelmantrans.infrastructure.diagnostics import start_diagnostics
from nelmantrans.infrastructure.renderers import OpenCvPillowRenderer
from nelmantrans.infrastructure.storage import SqliteMangaRepository
from nelmantrans.presentation.reader.intents import LoadChapterIntent
from nelmantrans.presentation.reader.state import PageStatus
from nelmantrans.presentation.reader.store import ReaderStore

ROOT_DIR = Path(__file__).resolve().parents[2]
MODEL_PATH = ROOT_DIR / "models" / "comictextdetector.pt.onnx"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_manga_like_page(label: str) -> bytes:
    img = Image.new("RGB", (400, 560), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 380, 540], outline=(0, 0, 0), width=4)
    draw.ellipse([210, 45, 355, 195], fill=(255, 255, 255), outline=(0, 0, 0), width=3)
    draw.rectangle([272, 75, 294, 165], fill=(0, 0, 0))
    draw.text((40, 40), label, fill=(0, 0, 0))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _DeterministicTranslator:
    def __init__(self) -> None:
        self.call_count = 0

    def translate_page(
        self,
        annotated_image_path: str,
        boxes: tuple[DetectedBox, ...],
        context: TranslationContext,
        page_hash: str,
        *,
        high_quality: bool = False,
    ) -> PageTranslationResult:
        self.call_count += 1
        assert Path(annotated_image_path).exists()
        return PageTranslationResult(
            page_hash=page_hash,
            boxes=tuple(
                TranslatedBox(
                    id=b.id,
                    box_type=TextBoxType.DIALOGUE,
                    src="おはよう",
                    vi=f"Chào buổi sáng #{context.page_index + 1}",
                )
                for b in boxes
            ),
            summary=f"Đã dịch trang {context.page_index + 1}",
            glossary_updates=(
                GlossaryEntry(src="麻美", vi="Asami", category=GlossaryCategory.CHARACTER),
            ),
            model_used="mock-agy-flash",
        )


@pytest.fixture
def diagnostics(tmp_path):
    with start_diagnostics(
        tmp_path / "logs", "DEBUG", context_provider=get_diagnostic_context
    ) as rt:
        yield rt


def test_full_pipeline_e2e_from_mangadex_sync_to_sqlite_cache_hit(
    tmp_path: Path, diagnostics,
) -> None:
    # 1. Start a local mock MangaDex static image server serving 3 pages
    web_dir = tmp_path / "mangadex_cdn"
    web_dir.mkdir()
    for i in range(3):
        (web_dir / f"p{i}.png").write_bytes(_make_manga_like_page(f"Page {i + 1}"))

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(web_dir))
    cdn_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    cdn_port = cdn_server.server_address[1]
    cdn_thread = threading.Thread(target=cdn_server.serve_forever, daemon=True)
    cdn_thread.start()

    # 2. Wire real Storage, Renderer, SoM, Scheduler, MVI Store (and real ONNX if present)
    db_path = tmp_path / "e2e.db"
    work_dir = tmp_path / "work"
    repo = SqliteMangaRepository(db_path)

    if MODEL_PATH.exists():
        detector = ComicTextDetectorOnnx(ComicTextDetectorConfig(model_path=MODEL_PATH))
    else:
        from nelmantrans.domain.models import BoundingBox
        from nelmantrans.domain.ports import DetectionOutput

        class _FallbackDet:
            def detect(self, image_bytes: bytes) -> DetectionOutput:
                return DetectionOutput(
                    boxes=(DetectedBox(id=1, bbox=BoundingBox(265, 70, 35, 100)),)
                )

        detector = _FallbackDet()

    translator = _DeterministicTranslator()
    renderer = OpenCvPillowRenderer()
    som = FileSomAnnotator(work_dir)

    translate_uc = TranslatePageUseCase(
        detector=detector,
        som_annotator=som,
        translator=translator,
        renderer=renderer,
        translation_cache=repo,
        glossary_repo=repo,
        detection_cache=repo,
    )
    scheduler = PrefetchScheduler(translate_uc)
    store = ReaderStore(
        scheduler=scheduler,
        edit_box_use_case=EditBoxTranslationUseCase(
            detector=detector,
            renderer=renderer,
            translation_cache=repo,
            detection_cache=repo,
        ),
        glossary_use_case=UpdateGlossaryUseCase(repo),
    )

    def handoff(sid, st, cid, cl, imgs, idx, source, original, request_id):
        with bind_diagnostic_context(trace_id=request_id, request_id=request_id):
            store.dispatch(
                LoadChapterIntent(
                    series_id=sid, series_title=st, chapter_id=cid, chapter_label=cl,
                    page_images=imgs, initial_index=idx,
                )
            )

    bridge_port = _free_port()
    bridge = LocalBridgeServer(
        on_chapter_sync=lambda *_: None,
        on_chapter_sync_traced=handoff,
        on_page_focus=lambda _cid, _idx: None,
        port=bridge_port,
        config=BridgeConfig(
            allowed_hosts=("127.0.0.1",),
            allow_private_ips=True,
            report_at_home=False,
        ),
        auth_token="e2e-token",
    )
    bridge.start()

    try:
        # Wait for bridge health
        for _ in range(30):
            try:
                if httpx.get(f"{bridge.url}/health", timeout=1.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.05)

        urls = [f"http://127.0.0.1:{cdn_port}/p{i}.png" for i in range(3)]
        sync_resp = httpx.post(
            f"{bridge.url}/v1/chapter/sync",
            headers={"X-NelManTrans-Token": "e2e-token"},
            json={
                "series_id": "series-e2e",
                "series_title": "E2E Manga",
                "chapter_id": "chap-e2e",
                "chapter_label": "Ch. 1",
                "current_page": 0,
                "page_urls": urls,
            },
            timeout=10.0,
        )
        assert sync_resp.status_code == 200

        # Wait for page 0 + prefetched pages 1 & 2 to finish
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if all(p.status == PageStatus.READY for p in store.state.pages):
                break
            time.sleep(0.05)

        assert len(store.state.pages) == 3
        assert all(p.status == PageStatus.READY for p in store.state.pages)
        calls_after_first_load = translator.call_count

        # Reload same chapter -> 100% SQLite cache hit, ZERO additional translator calls
        sync_again = httpx.post(
            f"{bridge.url}/v1/chapter/sync",
            headers={"X-NelManTrans-Token": "e2e-token"},
            json={
                "series_id": "series-e2e",
                "series_title": "E2E Manga",
                "chapter_id": "chap-e2e",
                "chapter_label": "Ch. 1",
                "current_page": 0,
                "page_urls": urls,
            },
            timeout=10.0,
        )
        assert sync_again.status_code == 200
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if all(p.status == PageStatus.READY and p.from_cache for p in store.state.pages):
                break
            time.sleep(0.05)

        assert all(p.from_cache for p in store.state.pages)
        assert translator.call_count == calls_after_first_load
        assert diagnostics.flush()
        records = diagnostics.read_since(0, limit=2000).records
        trace_id = sync_resp.json()["request_id"]
        assert {
            "bridge.sync.completed", "reader.chapter.opened", "scheduler.job.started",
            "pipeline.stage.success", "storage.transaction.committed",
        } <= {row.event for row in records if row.context.get("trace_id") == trace_id}
        assert "e2e-token" not in str(records)
    finally:
        bridge.stop()
        scheduler.shutdown(wait=True)
        repo.close()
        cdn_server.shutdown()
        cdn_server.server_close()
