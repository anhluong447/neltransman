"""M24 tests: Render cache, Detect||Lens overlap, Gemini Text-Batch (1/3/5), & Settings."""

from __future__ import annotations

import json
import time
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from PIL import Image, ImageDraw

from nelmantrans.application.dtos import PageInput
from nelmantrans.application.use_cases import TranslateBatchUseCase, TranslatePageUseCase
from nelmantrans.composition.container import AppConfig, AppContainer
from nelmantrans.domain.models import (
    BatchOcrPageInput,
    BoundingBox,
    DetectedBox,
    OcrSegment,
    OcrTranslationInput,
    PageOcrResult,
    PageTranslationResult,
    TextBoxType,
    TranslatedBox,
    TranslationBackend,
    TranslationContext,
)
from nelmantrans.domain.ocr_mapping import map_segments_to_regions
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.infrastructure.renderers import OpenCvPillowRenderer
from nelmantrans.infrastructure.renderers.adaptive_renderer import (
    _cached_glyph_height,
    _cached_sanitize_render_text,
    _cached_textbbox,
)
from nelmantrans.infrastructure.storage import SqliteMangaRepository
from nelmantrans.infrastructure.translators import GeminiApiConfig, GeminiApiTranslator
from nelmantrans.presentation.app.intents import UpdateSettingsIntent
from nelmantrans.presentation.app.state import AppSettings
from nelmantrans.presentation.reader.effects import TranslateBatchEffect
from nelmantrans.presentation.reader.intents import LoadChapterIntent
from nelmantrans.presentation.reader.reducer import reduce_reader
from nelmantrans.presentation.reader.state import ReaderState


def _make_bubble_page(seed: int = 0) -> bytes:
    im = Image.new("RGB", (600, 800), (235, 235, 235))
    draw = ImageDraw.Draw(im)
    draw.ellipse((40, 40, 260, 220), fill=(255, 255, 255), outline=(0, 0, 0), width=4)
    draw.ellipse((300, 260, 560, 480), fill=(255, 255, 255), outline=(0, 0, 0), width=4)
    draw.rectangle((60, 520, 540, 720), fill=(255, 255, 255), outline=(0, 0, 0), width=3)
    draw.point((seed % 10, seed % 10), fill=(200, 200, 200))
    buf = BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


class _FakeSom:
    def annotate_to_file(self, image_bytes: bytes, boxes, page_hash: str) -> str:
        return f"som_{page_hash}.png"


class _FakeAgy:
    def translate_page(self, path, boxes, context, page_hash, *, high_quality=False):
        raise AssertionError("AGY CLI must not be called when ocr_gemini_api is active")


class _FakeRenderer:
    def render_page(
        self, original_image_bytes, detected_boxes, translated_boxes, mask_png_bytes=None
    ):
        return original_image_bytes


class _TimedDetector:
    detector_fingerprint = "fake_det_m24"

    def __init__(self, delay_s: float = 0.0, boxes: tuple[DetectedBox, ...] | None = None) -> None:
        self.delay_s = delay_s
        self.calls = 0
        self._boxes = boxes or (
            DetectedBox(
                id=1,
                bbox=BoundingBox(x=70, y=70, width=150, height=110),
                box_type=TextBoxType.DIALOGUE,
            ),
            DetectedBox(
                id=2,
                bbox=BoundingBox(x=330, y=300, width=190, height=130),
                box_type=TextBoxType.DIALOGUE,
            ),
        )

    def detect(self, image_bytes: bytes) -> DetectionOutput:
        self.calls += 1
        if self.delay_s > 0:
            time.sleep(self.delay_s)
        return DetectionOutput(
            boxes=self._boxes,
            image_width=600,
            image_height=800,
            detector_fingerprint=self.detector_fingerprint,
        )


class _TimedScanOcr:
    ocr_fingerprint = "fake_ocr_m24"

    def __init__(self, delay_s: float = 0.0) -> None:
        self.delay_s = delay_s
        self.scan_calls = 0
        self.recognize_calls = 0

    def scan_raw_segments(
        self, image_bytes: bytes, *, source_language: str = "auto", is_cancelled=None
    ):
        self.scan_calls += 1
        if self.delay_s > 0:
            time.sleep(self.delay_s)
        return "en", (
            OcrSegment(text="Hello there!", bbox=BoundingBox(x=80, y=90, width=120, height=40)),
            OcrSegment(text="Are you okay?", bbox=BoundingBox(x=350, y=330, width=140, height=40)),
        )

    def assemble_page_ocr(
        self, regions, raw_segments, *, page_hash: str, detected_language: str = ""
    ):
        mapped = map_segments_to_regions(raw_segments, regions, detected_language=detected_language)
        return PageOcrResult(
            page_hash=page_hash,
            ocr_fingerprint=self.ocr_fingerprint,
            detected_language=detected_language,
            regions=mapped,
            raw_segments=raw_segments,
        )

    def recognize_page(
        self,
        image_bytes: bytes,
        regions,
        *,
        page_hash: str = "",
        source_language: str = "auto",
        reading_direction: str = "rtl",
        is_cancelled=None,
    ) -> PageOcrResult:
        self.recognize_calls += 1
        lang, segs = self.scan_raw_segments(
            image_bytes, source_language=source_language, is_cancelled=is_cancelled
        )
        return self.assemble_page_ocr(regions, segs, page_hash=page_hash, detected_language=lang)


class _RecordingTextTranslator:
    def __init__(
        self,
        *,
        omit_pages: set[int] | None = None,
        drop_box_pages: set[int] | None = None,
    ):
        self.single_calls: list[int] = []
        self.batch_calls: list[tuple[int, ...]] = []
        self.omit_pages = omit_pages or set()
        self.drop_box_pages = drop_box_pages or set()

    def translate_regions(self, items, context, page_hash, *, high_quality=False):
        self.single_calls.append(context.page_index)
        boxes = tuple(
            TranslatedBox(
                id=it.box_id,
                box_type=it.box_type,
                src=it.src,
                vi=f"VI_SINGLE_p{context.page_index}_b{it.box_id}",
            )
            for it in items
            if it.src.strip()
        )
        return PageTranslationResult(
            page_hash=page_hash,
            boxes=boxes,
            summary=f"sum_{context.page_index}",
            model_used="fake-gemini-single",
            backend=TranslationBackend.OCR_GEMINI_API.value,
        )

    def translate_batch_regions(
        self, pages: tuple[BatchOcrPageInput, ...], context, *, high_quality=False
    ):
        self.batch_calls.append(tuple(p.page_index for p in pages))
        out: dict[int, PageTranslationResult] = {}
        for p in pages:
            if p.page_index in self.omit_pages:
                continue
            non_empty = [it for it in p.items if it.src.strip()]
            if p.page_index in self.drop_box_pages:
                non_empty = non_empty[:1]
            boxes = tuple(
                TranslatedBox(
                    id=it.box_id,
                    box_type=it.box_type,
                    src=it.src,
                    vi=f"VI_BATCH_p{p.page_index}_b{it.box_id}",
                )
                for it in non_empty
            )
            out[p.page_index] = PageTranslationResult(
                page_hash=p.page_hash,
                boxes=boxes,
                summary=f"batch_sum_{p.page_index}",
                model_used="fake-gemini-batch",
                status="partial" if p.page_index in self.drop_box_pages else "complete",
                backend=TranslationBackend.OCR_GEMINI_API.value,
            )
        return out


def test_render_measurement_cache_is_bit_exact() -> None:
    _cached_textbbox.cache_clear()
    _cached_glyph_height.cache_clear()
    _cached_sanitize_render_text.cache_clear()

    raw = _make_bubble_page(1)
    det_boxes = (
        DetectedBox(
            id=1,
            bbox=BoundingBox(x=75, y=80, width=140, height=100),
            box_type=TextBoxType.DIALOGUE,
        ),
        DetectedBox(
            id=2,
            bbox=BoundingBox(x=340, y=300, width=180, height=120),
            box_type=TextBoxType.DIALOGUE,
        ),
        DetectedBox(
            id=3,
            bbox=BoundingBox(x=90, y=560, width=420, height=120),
            box_type=TextBoxType.NARRATION,
        ),
    )
    tr_boxes = (
        TranslatedBox(
            id=1, box_type=TextBoxType.DIALOGUE, src="A", vi="Cậu có sao không vậy hả?"
        ),
        TranslatedBox(
            id=2,
            box_type=TextBoxType.DIALOGUE,
            src="B",
            vi="Tớ không sao đâu, đừng lo lắng quá nhé!",
        ),
        TranslatedBox(
            id=3,
            box_type=TextBoxType.NARRATION,
            src="C",
            vi="Và thế là buổi chiều hôm ấy trôi qua thật êm đềm.",
        ),
    )
    renderer = OpenCvPillowRenderer()
    out1 = renderer.render_page(raw, det_boxes, tr_boxes)
    hits_after_1 = _cached_textbbox.cache_info().hits
    out2 = renderer.render_page(raw, det_boxes, tr_boxes)
    hits_after_2 = _cached_textbbox.cache_info().hits

    assert out1 == out2
    assert hits_after_1 > 0
    assert hits_after_2 > hits_after_1


def test_single_page_detect_and_lens_overlap_concurrently(tmp_path: Path) -> None:
    db = SqliteMangaRepository(tmp_path / "overlap.db")
    try:
        detector = _TimedDetector(delay_s=0.14)
        ocr = _TimedScanOcr(delay_s=0.16)
        translator = _RecordingTextTranslator()
        uc = TranslatePageUseCase(
            detector=detector,
            som_annotator=_FakeSom(),
            translator=_FakeAgy(),
            renderer=_FakeRenderer(),
            translation_cache=db,
            glossary_repo=db,
            detection_cache=db,
            ocr_port=ocr,
            ocr_cache=db,
            text_translator=translator,
            backend_provider=lambda: TranslationBackend.OCR_GEMINI_API.value,
        )
        page = PageInput(
            series_id="s1",
            series_title="Test",
            chapter_id="c1",
            chapter_label="Ch. 1",
            page_index=0,
            image_bytes=_make_bubble_page(7),
            source_language="en",
            reading_direction="rtl",
        )
        t0 = time.perf_counter()
        art = uc.execute(page)
        elapsed = time.perf_counter() - t0

        # Sequential would take >= 0.30s; overlapping takes ~0.16-0.22s.
        assert elapsed < 0.27, f"Expected concurrent Detect||OCR overlap, took {elapsed:.3f}s"
        assert detector.calls == 1
        assert ocr.scan_calls == 1
        assert ocr.recognize_calls == 0
        assert len(art.translation.boxes) == 2

        # Second call hits translation cache without touching detector or OCR again.
        art2 = uc.execute(page)
        assert art2.from_cache is True
        assert detector.calls == 1
        assert ocr.scan_calls == 1
    finally:
        db.close()


@pytest.mark.parametrize("page_count", [3, 5])
def test_gemini_text_batch_3_and_5_pages_preserves_src(page_count: int) -> None:
    captured_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_msg = body["messages"][1]["content"]
        json_part = json.loads(user_msg.split("\n", 1)[1])
        captured_payloads.append(json_part)

        resp_pages = []
        for p in json_part["pages"]:
            p_idx = p["page_index"]
            resp_pages.append(
                {
                    "page_index": p_idx,
                    "boxes": [
                        {
                            "id": reg["id"],
                            "type": reg["type"],
                            # Intentionally mutate src to verify OCR src preservation
                            "src": "LLM_MUTATED_SRC",
                            "vi": f"Bản dịch trang {p_idx} box {reg['id']}",
                        }
                        for reg in p["regions"]
                    ],
                }
            )
        content = json.dumps(
            {
                "pages": resp_pages,
                "summary": f"Tóm tắt {page_count} trang",
                "glossary_updates": [],
            },
            ensure_ascii=False,
        )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": content}}]},
        )

    translator = GeminiApiTranslator(
        GeminiApiConfig(api_keys=("AIzaSyTESTKEY000000001",)),
        transport=httpx.MockTransport(handler),
    )
    try:
        batch_inputs = tuple(
            BatchOcrPageInput(
                page_index=i,
                page_hash=f"hash_p{i}",
                items=(
                    OcrTranslationInput(box_id=1, region_id="r1", src=f"Line A page {i}"),
                    OcrTranslationInput(box_id=2, region_id="r2", src=f"Line B page {i}"),
                ),
            )
            for i in range(page_count)
        )
        ctx = TranslationContext(
            series_id="s1",
            series_title="Komi",
            chapter_id="c1",
            chapter_label="Ch. 288",
            page_index=0,
            source_language="en",
        )
        res = translator.translate_batch_regions(batch_inputs, ctx)
    finally:
        translator.close()

    assert len(captured_payloads) == 1
    assert len(captured_payloads[0]["pages"]) == page_count
    assert len(res) == page_count
    for i in range(page_count):
        page_res = res[i]
        assert page_res.page_hash == f"hash_p{i}"
        assert len(page_res.boxes) == 2
        # Original OCR src MUST be preserved untouched
        assert page_res.boxes[0].src == f"Line A page {i}"
        assert page_res.boxes[1].src == f"Line B page {i}"
        assert page_res.boxes[0].vi == f"Bản dịch trang {i} box 1"


def test_batch_use_case_partial_fallback_and_cache_isolation(tmp_path: Path) -> None:
    db = SqliteMangaRepository(tmp_path / "fallback.db")
    try:
        detector = _TimedDetector()
        ocr = _TimedScanOcr()
        # Page 1 omitted completely from batch response; Page 2 missing box 2!
        translator = _RecordingTextTranslator(omit_pages={1}, drop_box_pages={2})
        batch_uc = TranslateBatchUseCase(
            detector=detector,
            som_annotator=_FakeSom(),
            translator=_FakeAgy(),
            renderer=_FakeRenderer(),
            translation_cache=db,
            glossary_repo=db,
            detection_cache=db,
            ocr_port=ocr,
            ocr_cache=db,
            text_translator=translator,
            backend_provider=lambda: TranslationBackend.OCR_GEMINI_API.value,
            ocr_batch_size_provider=lambda: 3,
        )
        pages = tuple(
            PageInput(
                series_id="s1",
                series_title="Komi",
                chapter_id="c1",
                chapter_label="Ch. 1",
                page_index=i,
                image_bytes=_make_bubble_page(i + 10),
                source_language="en",
                reading_direction="rtl",
            )
            for i in range(3)
        )
        emitted: list[int] = []
        arts = batch_uc.execute(pages, on_page_done=lambda idx, _art: emitted.append(idx))

        assert len(arts) == 3
        assert emitted == [0, 1, 2]
        assert translator.batch_calls == [(0, 1, 2)]
        # Fallback MUST run ONLY for page 1 (omitted) and page 2 (missing box), NOT page 0!
        assert translator.single_calls == [1, 2]
        assert all(len(a.translation.boxes) == 2 for a in arts)
        assert arts[0].translation.boxes[0].vi.startswith("VI_BATCH_p0")
        assert arts[1].translation.boxes[0].vi.startswith("VI_SINGLE_p1")
        assert arts[2].translation.boxes[0].vi.startswith("VI_SINGLE_p2")

        # Opening page 1 individually later MUST hit SQLite cache directly (0 extra calls).
        single_art = batch_uc._single.execute(pages[1])
        assert single_art.from_cache is True
        assert translator.single_calls == [1, 2]
    finally:
        db.close()


@pytest.mark.parametrize(
    ("configured_size", "expected_batches", "expected_singles"),
    [
        (1, [], [0, 1, 2, 3, 4]),
        (3, [(0, 1, 2), (3, 4)], []),
        (5, [(0, 1, 2, 3, 4)], []),
    ],
)
def test_batch_use_case_chunks_by_configured_size_1_3_5(
    tmp_path: Path,
    configured_size: int,
    expected_batches: list[tuple[int, ...]],
    expected_singles: list[int],
) -> None:
    db = SqliteMangaRepository(tmp_path / f"chunk_{configured_size}.db")
    try:
        translator = _RecordingTextTranslator()
        batch_uc = TranslateBatchUseCase(
            detector=_TimedDetector(),
            som_annotator=_FakeSom(),
            translator=_FakeAgy(),
            renderer=_FakeRenderer(),
            translation_cache=db,
            glossary_repo=db,
            detection_cache=db,
            ocr_port=_TimedScanOcr(),
            ocr_cache=db,
            text_translator=translator,
            backend_provider=lambda: TranslationBackend.OCR_GEMINI_API.value,
            ocr_batch_size_provider=lambda: configured_size,
        )
        pages = tuple(
            PageInput(
                series_id="s1",
                series_title="Komi",
                chapter_id="c1",
                chapter_label="Ch. 1",
                page_index=i,
                image_bytes=_make_bubble_page(i + 50),
                source_language="en",
                reading_direction="rtl",
            )
            for i in range(5)
        )
        arts = batch_uc.execute(pages)
        assert len(arts) == 5
        assert translator.batch_calls == expected_batches
        assert translator.single_calls == expected_singles
    finally:
        db.close()


def test_default_backend_is_gemini_and_settings_persist_ocr_batch_size(tmp_path: Path) -> None:
    cfg = AppConfig(
        db_path=tmp_path / "app.db",
        work_dir=tmp_path / "work",
        cover_cache_dir=tmp_path / "covers",
    )
    container = AppContainer(cfg)
    try:
        assert container.get_active_backend() == "ocr_gemini_api"
        assert container.get_ocr_gemini_batch_size() == 3
        assert container.app_store.state.settings.translation_backend == "ocr_gemini_api"
        assert container.app_store.state.settings.ocr_gemini_batch_size == 3
        assert container.reader_store.state.batch_size == 3

        # Switch to 5-page batch
        container.app_store.dispatch(
            UpdateSettingsIntent(
                AppSettings(translation_backend="ocr_gemini_api", ocr_gemini_batch_size=5)
            )
        )
        assert container.get_ocr_gemini_batch_size() == 5
        assert container.reader_store.state.batch_size == 5

        # Switch backend to agy_cli -> reader batch stays 5 while ocr_gemini_batch_size preserved
        container.app_store.dispatch(
            UpdateSettingsIntent(
                AppSettings(translation_backend="agy_cli", ocr_gemini_batch_size=1)
            )
        )
        assert container.get_active_backend() == "agy_cli"
        assert container.get_ocr_gemini_batch_size() == 1
        assert container.reader_store.state.batch_size == 5
    finally:
        container.close()

    # Re-open container and verify SQLite persisted both settings
    container2 = AppContainer(cfg)
    try:
        assert container2.get_active_backend() == "agy_cli"
        assert container2.get_ocr_gemini_batch_size() == 1
    finally:
        container2.close()


@pytest.mark.parametrize("batch_size", [1, 3, 5])
def test_reader_reducer_schedules_batches_by_configured_size(batch_size: int) -> None:
    images = tuple(f"img-{i}".encode() for i in range(10))
    state, effects = reduce_reader(
        ReaderState(),
        LoadChapterIntent(
            series_id="s1",
            series_title="Test",
            chapter_id="c1",
            chapter_label="Ch. 1",
            page_images=images,
            initial_index=0,
            batch_size=batch_size,
        ),
    )
    assert state.batch_size == batch_size
    batch_effects = [fx for fx in effects if isinstance(fx, TranslateBatchEffect)]
    assert len(batch_effects) == 2
    assert len(batch_effects[0].pages) == batch_size
    assert len(batch_effects[1].pages) == batch_size


def test_settings_interface_has_1_3_5_ocr_batch_dropdown_and_gemini_default(
    qtbot, tmp_path: Path
) -> None:
    from nelmantrans.presentation.views.settings_interface import SettingsInterface

    cfg = AppConfig(
        db_path=tmp_path / "ui_settings.db",
        work_dir=tmp_path / "work",
        cover_cache_dir=tmp_path / "covers",
    )
    container = AppContainer(cfg)
    try:
        view = SettingsInterface(container.app_store)
        qtbot.addWidget(view)
        view.render_state(container.app_store.state)

        options = [
            view.ocr_batch_combo.itemData(i) for i in range(view.ocr_batch_combo.count())
        ]
        assert options == [1, 3, 5]
        assert view.ocr_batch_combo.currentData() == 3
        assert view.backend_combo.currentData() == "ocr_gemini_api"

        idx_5 = view.ocr_batch_combo.findData(5)
        assert idx_5 >= 0
        view.ocr_batch_combo.setCurrentIndex(idx_5)
        view.save_btn.click()

        assert container.app_store.state.settings.ocr_gemini_batch_size == 5
        assert container.get_ocr_gemini_batch_size() == 5
        assert container.reader_store.state.batch_size == 5
    finally:
        container.close()
