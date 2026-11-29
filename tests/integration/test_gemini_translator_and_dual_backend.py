"""Integration tests for GeminiApiTranslator, v6 backend cache isolation, and dual-backend flow."""

from __future__ import annotations

import json
import os
import sqlite3
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from PIL import Image

from nelmantrans.application.dtos import PageInput
from nelmantrans.application.use_cases import TranslatePageUseCase
from nelmantrans.composition.env_loader import load_gemini_env
from nelmantrans.domain.models import (
    BoundingBox,
    DetectedBox,
    OcrTranslationInput,
    PageOcrResult,
    PageTranslationResult,
    RegionOcrResult,
    TextBoxType,
    TranslatedBox,
    TranslationBackend,
    TranslationContext,
)
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.infrastructure.storage.sqlite_repositories import (
    CURRENT_SCHEMA_VERSION,
    SqliteMangaRepository,
)
from nelmantrans.infrastructure.translators.gemini_api_translator import (
    GeminiApiConfig,
    GeminiApiTranslator,
)
from nelmantrans.infrastructure.translators.key_rotation import KeyRotationExhaustedError


def _make_png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (200, 200), color=(255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


def test_gemini_api_translator_rotates_on_429_and_bad_json_and_preserves_ocr_src() -> None:
    calls: list[tuple[str, str]] = []
    secret_1 = "AQ.SECRET_ONE_000001"
    secret_2 = "AQ.SECRET_TWO_000002"

    def _handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("authorization", "")
        key = auth.replace("Bearer ", "")
        body = json.loads(request.content.decode("utf-8"))
        model = body["model"]
        calls.append((key, model))

        # Key 1 + m1 returns 429 -> falls back to m2 on Key 1
        if key == secret_1 and model == "m1":
            return httpx.Response(429, headers={"Retry-After": "30"})
        # Key 1 + m2 returns malformed JSON -> rotates to Key 2
        if key == secret_1 and model == "m2":
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "NOT_JSON_AT_ALL"}}]},
            )
        # Key 2 + m1 returns valid translation JSON (attempts to mutate `src`, must be ignored!)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "boxes": [
                                        {
                                            "id": 1,
                                            "type": "dialogue",
                                            "src": "MUTATED_BY_LLM",
                                            "vi": "Chào buổi sáng!",
                                        }
                                    ],
                                    "summary": "Nhân vật chào nhau.",
                                    "glossary_updates": [
                                        {
                                            "src": "Lihua",
                                            "vi": "Lê Hoa",
                                            "category": "character",
                                            "note": "Phi tần",
                                        }
                                    ],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
        )

    cfg = GeminiApiConfig(
        api_keys=(secret_1, secret_2),
        models_priority=("m1", "m2"),
        active_key_index=0,
    )
    ctx = TranslationContext(
        series_id="s1",
        series_title="Test Manga",
        chapter_id="c1",
        chapter_label="Ch 1",
        page_index=0,
        source_language="ja",
    )
    items = (
        OcrTranslationInput(
            box_id=1, region_id="r1", src="おはよう", box_type=TextBoxType.DIALOGUE
        ),
    )

    with GeminiApiTranslator(cfg, transport=httpx.MockTransport(_handler)) as translator:
        res = translator.translate_regions(items, ctx, "hash_page_1")
        probes = translator.test_connection()

    assert calls[:3] == [(secret_1, "m1"), (secret_1, "m2"), (secret_2, "m1")]
    assert res.model_used == "m1"
    assert res.backend == TranslationBackend.OCR_GEMINI_API.value
    assert len(res.boxes) == 1
    assert res.boxes[0].vi == "Chào buổi sáng!"
    # Exact OCR source preserved, never overwritten by LLM
    assert res.boxes[0].src == "おはよう"
    assert res.summary == "Nhân vật chào nhau."
    assert len(res.glossary_updates) == 1
    # Connection probe masks secrets and reports working key
    assert len(probes) == 2
    assert any(p.ok for p in probes)
    for p in probes:
        assert secret_1 not in p.masked_key
        assert secret_2 not in p.masked_key


def test_dual_backend_use_case_isolates_caches_and_never_falls_back_silently(
    tmp_path: Path,
) -> None:
    # Seed a v5 DB to verify migration v5 -> v6 preserves existing AGY rows under backend='agy_cli'
    db_path = tmp_path / "dual_backend.db"
    with sqlite3.connect(db_path) as raw:
        raw.executescript(
            """
            PRAGMA user_version = 5;
            CREATE TABLE page_translations (
                page_hash TEXT PRIMARY KEY,
                boxes_json TEXT NOT NULL,
                summary TEXT NOT NULL,
                glossary_updates_json TEXT NOT NULL,
                model_used TEXT NOT NULL,
                warnings_json TEXT NOT NULL,
                pipeline_version INTEGER NOT NULL DEFAULT 4,
                model_tier TEXT NOT NULL DEFAULT 'live',
                source_language TEXT NOT NULL DEFAULT 'auto',
                reading_direction TEXT NOT NULL DEFAULT 'rtl',
                status TEXT NOT NULL DEFAULT 'complete',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO page_translations VALUES (
                'legacy_hash',
                '[{"id":1,"type":"dialogue","src":"hi","vi":"xin chào"}]',
                'old',
                '[]',
                'agy-flash',
                '[]',
                4, 'live', 'auto', 'rtl', 'complete',
                CURRENT_TIMESTAMP
            );
            """
        )

    secret_key = "AQ.NEVER_STORE_IN_SQLITE_99999"
    active_backend = ["agy_cli"]
    agy_calls = 0
    ocr_calls = 0

    class _FakeDetector:
        detector_fingerprint = "fp_det_1"

        def detect(self, image_bytes: bytes) -> DetectionOutput:
            return DetectionOutput(
                boxes=(DetectedBox(id=1, bbox=BoundingBox(20, 20, 80, 60)),),
                image_width=200,
                image_height=200,
                detector_fingerprint=self.detector_fingerprint,
            )

    class _FakeSom:
        def annotate_to_file(self, image_bytes, boxes, page_hash):
            p = tmp_path / f"som_{page_hash[:8]}.png"
            p.write_bytes(image_bytes)
            return str(p)

    class _FakeAgy:
        def translate_page(self, som_path, boxes, context, page_hash, *, high_quality=False):
            nonlocal agy_calls
            agy_calls += 1
            return PageTranslationResult(
                page_hash=page_hash,
                boxes=(
                    TranslatedBox(
                        id=1, box_type=TextBoxType.DIALOGUE, src="hi", vi="AGY bản dịch"
                    ),
                ),
                model_used="agy-live",
            )

    class _FakeOcr:
        ocr_fingerprint = "lens_fp_1"

        def recognize_page(
            self,
            image_bytes,
            regions,
            *,
            page_hash="",
            source_language="auto",
            reading_direction="rtl",
            is_cancelled=None,
        ):
            nonlocal ocr_calls
            ocr_calls += 1
            return PageOcrResult(
                page_hash=page_hash,
                ocr_fingerprint=self.ocr_fingerprint,
                detected_language="en",
                regions=tuple(
                    RegionOcrResult(region_id=r.region_id, raw_text="Hello there", status="ok")
                    for r in regions
                ),
            )

    class _FakeRenderer:
        def render_page(self, original_image_bytes, detected_boxes, translated_boxes, mask=None):
            return original_image_bytes

    def _gemini_ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "boxes": [
                                        {
                                            "id": 1,
                                            "type": "dialogue",
                                            "src": "Hello there",
                                            "vi": "Gemini bản dịch",
                                        }
                                    ],
                                    "summary": "Chào hỏi",
                                    "glossary_updates": [],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
        )

    with (
        SqliteMangaRepository(db_path) as repo,
        GeminiApiTranslator(
            GeminiApiConfig(api_keys=(secret_key,), models_priority=("gemini-test",)),
            transport=httpx.MockTransport(_gemini_ok),
        ) as gemini,
    ):
        assert repo._conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
        # Legacy row preserved under agy_cli
        assert repo.get_translation("legacy_hash", backend="agy_cli") is not None
        assert repo.get_translation("legacy_hash", backend="ocr_gemini_api") is None

        uc = TranslatePageUseCase(
            detector=_FakeDetector(),
            som_annotator=_FakeSom(),
            translator=_FakeAgy(),
            renderer=_FakeRenderer(),
            translation_cache=repo,
            glossary_repo=repo,
            detection_cache=repo,
            ocr_port=_FakeOcr(),
            ocr_cache=repo,
            text_translator=gemini,
            backend_provider=lambda: active_backend[0],
        )

        img = _make_png()
        page = PageInput(
            image_bytes=img,
            series_id="s1",
            series_title="Series",
            chapter_id="c1",
            chapter_label="Ch 1",
            page_index=0,
        )

        # 1) Translate under default AGY_CLI
        art_agy = uc.execute(page)
        assert art_agy.translation.boxes[0].vi == "AGY bản dịch"
        assert art_agy.translation.backend == "agy_cli"
        assert agy_calls == 1
        assert ocr_calls == 0

        # 2) Switch backend to OCR_GEMINI_API -> cache misses AGY, runs Lens OCR + Gemini
        active_backend[0] = "ocr_gemini_api"
        art_gem = uc.execute(page)
        assert art_gem.translation.boxes[0].vi == "Gemini bản dịch"
        assert art_gem.translation.backend == "ocr_gemini_api"
        assert agy_calls == 1
        assert ocr_calls == 1

        # 3) Second call under OCR_GEMINI_API hits its own cache (0 new OCR / AGY calls)
        art_gem_cached = uc.execute(page)
        assert art_gem_cached.from_cache is True
        assert art_gem_cached.translation.boxes[0].vi == "Gemini bản dịch"
        assert ocr_calls == 1

        # 4) Switching back to AGY_CLI still hits AGY's untouched cache!
        active_backend[0] = "agy_cli"
        art_agy_cached = uc.execute(page)
        assert art_agy_cached.from_cache is True
        assert art_agy_cached.translation.boxes[0].vi == "AGY bản dịch"
        assert agy_calls == 1

        # 5) Failing Gemini backend MUST NOT silently fall back to AGY!
        active_backend[0] = "ocr_gemini_api"
        failing_gemini = GeminiApiTranslator(
            GeminiApiConfig(api_keys=(), models_priority=("gemini-test",))
        )
        uc_fail = TranslatePageUseCase(
            detector=_FakeDetector(),
            som_annotator=_FakeSom(),
            translator=_FakeAgy(),
            renderer=_FakeRenderer(),
            translation_cache=repo,
            glossary_repo=repo,
            detection_cache=repo,
            ocr_port=_FakeOcr(),
            ocr_cache=repo,
            text_translator=failing_gemini,
            backend_provider=lambda: "ocr_gemini_api",
        )
        with pytest.raises(KeyRotationExhaustedError):
            uc_fail.execute(page, force_retranslate=True)
        assert agy_calls == 1  # AGY was NEVER silently invoked!

    # 6) Security invariant: raw API key must NEVER exist anywhere in SQLite file bytes
    raw_db_bytes = db_path.read_bytes()
    assert secret_key.encode("utf-8") not in raw_db_bytes


@pytest.mark.skipif(
    os.environ.get("NELMANTRANS_LIVE_TEST") != "1",
    reason="Set NELMANTRANS_LIVE_TEST=1 to run live Gemini API smoke test",
)
def test_live_gemini_api_with_dotenv_keys() -> None:
    root = Path(__file__).resolve().parents[2]
    env_cfg = load_gemini_env(repo_root=root)
    assert env_cfg.api_keys, "No GEMINI_API_KEYS found in .env"

    cfg = GeminiApiConfig(
        base_url=env_cfg.base_url,
        api_keys=env_cfg.api_keys,
        models_priority=env_cfg.models_priority,
        active_key_index=env_cfg.active_key_index,
    )
    ctx = TranslationContext(
        series_id="live",
        series_title="Kusuriya no Hitorigoto",
        chapter_id="ch1",
        chapter_label="Ch 1",
        page_index=0,
        source_language="hu",
    )
    items = (
        OcrTranslationInput(
            box_id=1,
            region_id="r1",
            src="EZ TÉNYLEG EGY ÁTOK LEHET!",
            box_type=TextBoxType.DIALOGUE,
        ),
        OcrTranslationInput(
            box_id=2, region_id="r2", src="TUDOD", box_type=TextBoxType.DIALOGUE
        ),
    )
    with GeminiApiTranslator(cfg) as translator:
        res = translator.translate_regions(items, ctx, "live_hash")
    assert len(res.boxes) == 2
    assert all(b.vi.strip() for b in res.boxes)
