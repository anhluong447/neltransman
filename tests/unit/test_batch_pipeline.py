"""Unit and integration tests for M12 Batch-5 translation pipeline and Loading cancellation."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from threading import Event

from PIL import Image, ImageDraw

from nelmantrans.application.catalog_use_cases import (
    GetMangaDetailUseCase,
    LoadRemoteChapterUseCase,
    ManageLibraryUseCase,
    SearchMangaUseCase,
)
from nelmantrans.application.dtos import PageInput
from nelmantrans.application.scheduler import PrefetchScheduler
from nelmantrans.application.use_cases import (
    PIPELINE_VERSION,
    TranslateBatchUseCase,
    TranslatePageUseCase,
    UpdateGlossaryUseCase,
)
from nelmantrans.domain.catalog_models import CatalogQuery, ChapterInfo, MangaSeries
from nelmantrans.domain.models import (
    BatchTranslationItem,
    BoundingBox,
    DetectedBox,
    PageTranslationResult,
    TextBoxType,
    TranslationContext,
)
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.domain.validation import parse_batch_translation_payload
from nelmantrans.infrastructure.renderers.adaptive_renderer import OpenCvPillowRenderer
from nelmantrans.infrastructure.storage.sqlite_repositories import SqliteMangaRepository
from nelmantrans.presentation.app import (
    AppScreen,
    AppStore,
    CancelChapterLoadingIntent,
    OpenMangaDetailIntent,
    OpenRemoteChapterIntent,
)
from nelmantrans.presentation.reader import PageStatus, ReaderStore


def _png_with_bubble(label: str) -> bytes:
    img = Image.new("RGB", (320, 420), color=(240, 240, 245))
    draw = ImageDraw.Draw(img)
    draw.ellipse([60, 60, 260, 220], fill=(255, 255, 255), outline=(0, 0, 0), width=4)
    draw.rectangle([135, 95, 175, 185], fill=(0, 0, 0))
    draw.text((20, 380), label, fill=(40, 40, 40))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_parse_batch_translation_payload_maps_pages_and_handles_missing_index() -> None:
    raw = {
        "pages": [
            {
                "page_index": 2,
                "boxes": [{"id": 1, "type": "dialogue", "src": "A", "vi": "Xin chào"}],
                "summary": "Trang 3",
            }
        ],
        "chapter_summary": "Mở đầu chương",
        "glossary_updates": [
            {"src": "Frieren", "vi": "Frieren", "category": "character", "note": "Elven mage"}
        ],
    }
    res = parse_batch_translation_payload(
        raw,
        page_specs=((2, "h2", (1,)), (3, "h3", (1, 2))),
        model_used="gemini-3.8-flash-low",
    )
    assert res[2].status == "complete"
    assert res[2].boxes[0].vi == "Xin chào"
    assert res[3].status == "partial"
    assert res[3].boxes == ()
    assert any("Missing page_index=3" in w for w in res[3].warnings)
    assert res[3].glossary_updates[0].src == "Frieren"


def test_translate_batch_skips_cover_pages_and_passes_vi_chapters(tmp_path: Path) -> None:
    cover0 = _png_with_bubble("Cover0")
    cover1 = _png_with_bubble("Cover1")
    story2 = _png_with_bubble("Story2")
    story3 = _png_with_bubble("Story3")
    story4 = _png_with_bubble("Story4")

    class _CoverSkippingDetector:
        def detect(self, image_bytes: bytes) -> DetectionOutput:
            if image_bytes in (cover0, cover1):
                return DetectionOutput(boxes=(), image_width=320, image_height=420)
            return DetectionOutput(
                boxes=(DetectedBox(id=1, bbox=BoundingBox(130, 90, 50, 100)),),
                image_width=320,
                image_height=420,
            )

    class _Som:
        def annotate_to_file(self, image_bytes: bytes, boxes, page_hash: str) -> str:
            p = tmp_path / f"{page_hash}.jpg"
            p.write_bytes(image_bytes)
            return str(p)

    batch_calls: list[list[int]] = []

    class _BatchTranslator:
        def translate_page(self, path, boxes, ctx: TranslationContext, page_hash: str, **kw):
            raise AssertionError("Expected single batch call instead of per-page fallback")

        def translate_batch(
            self,
            items: tuple[BatchTranslationItem, ...],
            ctx: TranslationContext,
            *,
            high_quality: bool = False,
        ) -> dict[int, PageTranslationResult]:
            batch_calls.append([it.page_index for it in items])
            return {
                it.page_index: PageTranslationResult(
                    page_hash=it.page_hash,
                    boxes=tuple(
                        parse_batch_translation_payload(
                            {
                                "pages": [
                                    {
                                        "page_index": it.page_index,
                                        "boxes": [
                                            {
                                                "id": 1,
                                                "type": TextBoxType.DIALOGUE.value,
                                                "src": "jp",
                                                "vi": f"Thoại {it.page_index}",
                                            }
                                        ],
                                        "summary": "S",
                                    }
                                ],
                                "chapter_summary": "Chap",
                                "glossary_updates": [],
                            },
                            page_specs=((it.page_index, it.page_hash, (1,)),),
                            model_used="batch-mock",
                        )[it.page_index].boxes
                    ),
                    summary="Chap",
                    model_used="batch-mock",
                )
                for it in items
            }

    with SqliteMangaRepository(tmp_path / "batch.db") as repo:
        uc = TranslateBatchUseCase(
            detector=_CoverSkippingDetector(),
            som_annotator=_Som(),
            translator=_BatchTranslator(),
            renderer=OpenCvPillowRenderer(),
            translation_cache=repo,
            glossary_repo=repo,
            detection_cache=repo,
        )
        pages = tuple(
            PageInput("s1", "Manga", "c1", "Ch.1", idx, img, source_language="ja")
            for idx, img in enumerate((cover0, cover1, story2, story3, story4))
        )
        artifacts = uc.execute(pages)
        assert len(artifacts) == 5
        # Cover pages (0, 1) skipped translator and kept original bytes
        assert artifacts[0].rendered_image_bytes == cover0
        assert artifacts[1].rendered_image_bytes == cover1
        # Pages 2, 3, 4 were bundled into ONE batch call
        assert batch_calls == [[2, 3, 4]]
        assert all(a.translation.pipeline_version == PIPELINE_VERSION for a in artifacts)
        assert artifacts[2].rendered_image_bytes != story2

        # Cleanliness check: original black bar inside white bubble was erased!
        with Image.open(BytesIO(artifacts[2].rendered_image_bytes)) as rendered_im:
            # Top/bottom of old bar near y=96 should be white background, border x=60 remains dark
            assert rendered_im.getpixel((60, 140))[0] < 40
            assert rendered_im.getpixel((100, 140))[0] > 230

        # Vietnamese chapter skips both detector and translator
        vi_pages = (PageInput("s1", "Manga", "c2", "Ch.2", 0, story2, source_language="vi"),)
        vi_artifacts = uc.execute(vi_pages)
        assert vi_artifacts[0].rendered_image_bytes == story2
        assert batch_calls == [[2, 3, 4]]


def test_app_store_loading_gate_can_be_cancelled_cleanly(tmp_path: Path) -> None:
    gate_block = Event()
    series = MangaSeries("s1", "Manga Gate", original_language="ja")
    ch = ChapterInfo("c1", "s1", "1", language="ja", pages_count=3)
    imgs = tuple(_png_with_bubble(f"P{i}") for i in range(3))

    class _SlowCat:
        def search_manga(self, query: CatalogQuery):
            return (series,)

        def get_manga_detail(self, series_id: str):
            return series

        def get_chapter_feed(self, series_id: str, **_kw):
            return (ch,)

        def get_chapter_page_urls(self, chapter_id: str, **_kwargs):
            gate_block.wait(timeout=2.0)
            return tuple(f"https://cdn.local/{i}.png" for i in range(3))

        def fetch_image(self, url: str, **_kwargs) -> bytes:
            idx = int(url.rsplit("/", 1)[-1].split(".")[0])
            return imgs[idx]

    repo = SqliteMangaRepository(tmp_path / "cancel.db")

    class _NoopDet:
        def detect(self, b: bytes) -> DetectionOutput:
            return DetectionOutput(boxes=())

    class _NoopSom:
        def annotate_to_file(self, b, boxes, ph) -> str:
            return str(tmp_path / f"{ph}.jpg")

    class _NoopTr:
        def translate_page(self, *a, **k) -> PageTranslationResult:
            return PageTranslationResult(page_hash="x")

    sched = PrefetchScheduler(
        TranslatePageUseCase(
            detector=_NoopDet(),
            som_annotator=_NoopSom(),
            translator=_NoopTr(),
            renderer=OpenCvPillowRenderer(),
            translation_cache=repo,
            glossary_repo=repo,
        )
    )
    r_store = ReaderStore(
        scheduler=sched,
        edit_box_use_case=type("E", (), {"execute": lambda *a, **k: None})(),  # type: ignore[arg-type]
        glossary_use_case=UpdateGlossaryUseCase(repo),
    )
    app_store = AppStore(
        search_use_case=SearchMangaUseCase(_SlowCat()),
        detail_use_case=GetMangaDetailUseCase(_SlowCat(), repo),
        load_chapter_use_case=LoadRemoteChapterUseCase(_SlowCat(), max_workers=1),
        library_use_case=ManageLibraryUseCase(repo),
        glossary_use_case=UpdateGlossaryUseCase(repo),
        reader_store=r_store,
    )
    try:
        app_store.dispatch(OpenMangaDetailIntent("s1"))
        app_store.dispatch(OpenRemoteChapterIntent(ch, series=series))
        assert app_store.state.screen == AppScreen.LOADING
        app_store.dispatch(CancelChapterLoadingIntent())
        assert app_store.state.screen == AppScreen.DETAIL
        assert app_store.state.chapter_loading is False
        gate_block.set()
        assert app_store.state.screen == AppScreen.DETAIL
        assert r_store.state.pages == ()
        assert len(PageStatus) >= 4
    finally:
        gate_block.set()
        app_store.shutdown()
        r_store.shutdown()
        sched.shutdown(wait=True)
        repo.close()
