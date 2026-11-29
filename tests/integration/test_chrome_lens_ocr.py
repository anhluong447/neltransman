"""Integration tests for ChromeLensOcrAdapter protobuf codec, retries, slicing, and v5 cache."""

from __future__ import annotations

import sqlite3
import struct
from concurrent.futures import CancelledError
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from PIL import Image

from nelmantrans.domain.models import (
    BoundingBox,
    DetectedRegion,
    OcrSegment,
    PageOcrResult,
    RegionOcrResult,
    TextBoxType,
)
from nelmantrans.infrastructure.ocr.chrome_lens_ocr import (
    ChromeLensOcrAdapter,
    ChromeLensOcrConfig,
    LensOcrError,
)
from nelmantrans.infrastructure.ocr.lens_protobuf import (
    _encode_varint,
    _field_bytes,
    _field_str,
    _field_varint,
    build_lens_objects_request,
    parse_lens_objects_response,
)
from nelmantrans.infrastructure.storage.sqlite_repositories import (
    CURRENT_SCHEMA_VERSION,
    SqliteMangaRepository,
)


def _field_float(num: int, val: float) -> bytes:
    if val == 0.0:
        return b""
    return _encode_varint((num << 3) | 5) + struct.pack("<f", val)


def _build_fake_lens_response(
    language: str,
    lines: list[tuple[str, float, float, float, float, float, int]],
) -> bytes:
    """Build a valid LensOverlayServerResponse binary protobuf for MockTransport tests."""
    paragraphs_bytes = bytearray()
    for text, cx, cy, w, h, rot, wdir in lines:
        words_bytes = bytearray()
        tokens = text.split(" ")
        for idx, tok in enumerate(tokens):
            sep = " " if idx < len(tokens) - 1 else ""
            w_msg = _field_str(2, tok) + _field_str(3, sep)
            words_bytes += _field_bytes(1, w_msg)
        box_msg = (
            _field_float(1, cx)
            + _field_float(2, cy)
            + _field_float(3, w)
            + _field_float(4, h)
            + _field_float(5, rot)
            + _field_varint(6, 1)  # NORMALIZED
        )
        geom_msg = _field_bytes(1, box_msg)
        line_msg = bytes(words_bytes) + _field_bytes(2, geom_msg)
        para_msg = (
            _field_bytes(2, line_msg) + _field_varint(4, wdir) + _field_str(5, language)
        )
        paragraphs_bytes += _field_bytes(1, para_msg)

    text_layout = bytes(paragraphs_bytes)
    text_msg = _field_bytes(1, text_layout) + _field_str(2, language)
    obj_resp = _field_bytes(3, text_msg)
    return _field_bytes(2, obj_resp)


def _make_png(width: int, height: int) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (width, height), color=(255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


def test_lens_protobuf_request_and_response_round_trip() -> None:
    req = build_lens_objects_request(b"fake-png", 800, 1200, locale_language="ja", uuid=123456)
    assert b"fake-png" in req
    assert b"ja" in req

    resp_bytes = _build_fake_lens_response(
        "ja",
        [("おはよう", 0.5, 0.25, 0.2, 0.1, -0.15, 2)],
    )
    parsed = parse_lens_objects_response(resp_bytes)
    assert parsed.detected_language == "ja"
    assert len(parsed.segments) == 1
    seg = parsed.segments[0]
    assert seg.text == "おはよう"
    assert seg.writing_direction == 2
    assert seg.box is not None
    assert seg.box.center_x == pytest.approx(0.5, abs=1e-4)
    assert seg.box.rotation_z == pytest.approx(-0.15, abs=1e-4)


def test_chrome_lens_adapter_single_page_retry_429_and_region_mapping() -> None:
    calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.headers["content-type"] == "application/x-protobuf"
        assert "x-goog-api-key" in request.headers
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0.01"})
        body = _build_fake_lens_response(
            "en",
            [
                ("HELLO", 0.25, 0.20, 0.20, 0.08, 0.0, 0),
                ("WORLD", 0.25, 0.30, 0.20, 0.08, 0.0, 0),
            ],
        )
        return httpx.Response(200, content=body)

    cfg = ChromeLensOcrConfig(base_backoff_seconds=0.01, max_backoff_seconds=0.05)
    regions = (
        DetectedRegion(
            region_id="r1",
            reading_order=1,
            text_boxes=(BoundingBox(40, 60, 120, 100),),
            box_type=TextBoxType.DIALOGUE,
            is_vertical=False,
        ),
    )

    with ChromeLensOcrAdapter(cfg, transport=httpx.MockTransport(_handler)) as adapter:
        res = adapter.recognize_page(_make_png(400, 400), regions, page_hash="p1")

    assert calls == 2
    assert res.detected_language == "en"
    assert len(res.regions) == 1
    assert res.regions[0].raw_text == "HELLO WORLD"
    assert res.regions[0].status == "ok"


def test_chrome_lens_adapter_slices_long_webtoon_and_deduplicates_overlap() -> None:
    from nelmantrans.domain.slicing import plan_slices

    slices = plan_slices(400, 1300, max_aspect=2.5, overlap=160)
    assert len(slices) == 2
    s0, s1 = slices[0], slices[1]
    overlap_y = (s1.y_start + s0.y_end) * 0.5
    slice_calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal slice_calls
        sl = slices[slice_calls]
        slice_calls += 1
        sl_h = float(sl.y_end - sl.y_start)
        if slice_calls == 1:
            body = _build_fake_lens_response(
                "ko",
                [
                    ("TOP_TEXT", 0.5, 200.0 / sl_h, 0.4, 0.05, 0.0, 0),
                    ("OVERLAP_TEXT", 0.5, (overlap_y - sl.y_start) / sl_h, 0.4, 0.05, 0.0, 0),
                ],
            )
        else:
            body = _build_fake_lens_response(
                "ko",
                [
                    ("OVERLAP_TEXT", 0.5, (overlap_y - sl.y_start) / sl_h, 0.4, 0.05, 0.0, 0),
                    ("BOTTOM_TEXT", 0.5, (1150.0 - sl.y_start) / sl_h, 0.4, 0.05, 0.0, 0),
                ],
            )
        return httpx.Response(200, content=body)

    img_bytes = _make_png(400, 1300)
    regions = (
        DetectedRegion(
            region_id="r_top",
            reading_order=1,
            text_boxes=(BoundingBox(100, 150, 200, 100),),
            is_vertical=False,
        ),
        DetectedRegion(
            region_id="r_mid",
            reading_order=2,
            text_boxes=(BoundingBox(100, int(overlap_y) - 45, 200, 90),),
            is_vertical=False,
        ),
        DetectedRegion(
            region_id="r_bot",
            reading_order=3,
            text_boxes=(BoundingBox(100, 1100, 200, 100),),
            is_vertical=False,
        ),
    )

    with ChromeLensOcrAdapter(transport=httpx.MockTransport(_handler)) as adapter:
        res = adapter.recognize_page(img_bytes, regions, page_hash="wt1")

    assert slice_calls == 2
    overlap_count = sum(1 for s in res.raw_segments if s.text == "OVERLAP_TEXT")
    assert overlap_count == 1
    by_id = {r.region_id: r.raw_text for r in res.regions}
    assert by_id["r_top"] == "TOP_TEXT"
    assert by_id["r_mid"] == "OVERLAP_TEXT"
    assert by_id["r_bot"] == "BOTTOM_TEXT"


def test_chrome_lens_adapter_cancellation_and_http_error() -> None:
    def _fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    cfg = ChromeLensOcrConfig(max_retries=1, base_backoff_seconds=0.01)
    region = (
        DetectedRegion(region_id="r1", reading_order=1, text_boxes=(BoundingBox(10, 10, 50, 50),)),
    )
    img = _make_png(200, 200)

    with ChromeLensOcrAdapter(cfg, transport=httpx.MockTransport(_fail_handler)) as adapter:
        with pytest.raises(CancelledError):
            adapter.recognize_page(img, region, is_cancelled=lambda: True)

        with pytest.raises(LensOcrError) as exc_info:
            adapter.recognize_page(img, region)
        assert exc_info.value.status_code == 503


def test_sqlite_v4_to_v5_migration_and_ocr_cache_isolation(tmp_path: Path) -> None:
    db_path = tmp_path / "v4_to_v5.db"
    with sqlite3.connect(db_path) as raw:
        raw.executescript(
            """
            PRAGMA user_version = 4;
            CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO app_settings VALUES ('theme', 'dark');
            """
        )

    with SqliteMangaRepository(db_path) as repo:
        ver = repo._conn.execute("PRAGMA user_version").fetchone()[0]
        assert ver == CURRENT_SCHEMA_VERSION
        assert repo.get_app_settings()["theme"] == "dark"

        ocr_res = PageOcrResult(
            page_hash="h_page_1",
            ocr_fingerprint="lens_abc123",
            detected_language="ja",
            regions=(
                RegionOcrResult(
                    region_id="r1",
                    raw_text="おはよう",
                    detected_language="ja",
                    status="ok",
                    segments=(
                        OcrSegment(
                            text="おはよう",
                            bbox=BoundingBox(10, 20, 30, 80),
                            rotation_rad=0.0,
                            writing_direction=2,
                        ),
                    ),
                ),
            ),
            raw_segments=(
                OcrSegment(text="おはよう", bbox=BoundingBox(10, 20, 30, 80), writing_direction=2),
            ),
        )
        repo.save_ocr(ocr_res, detector_fingerprint="det_fp_1", source_language="ja")

        loaded = repo.get_ocr(
            "h_page_1",
            detector_fingerprint="det_fp_1",
            ocr_fingerprint="lens_abc123",
            source_language="ja",
        )
        assert loaded == ocr_res

        # Different detector_fingerprint or ocr_fingerprint or language misses cache
        assert (
            repo.get_ocr(
                "h_page_1",
                detector_fingerprint="det_fp_2",
                ocr_fingerprint="lens_abc123",
                source_language="ja",
            )
            is None
        )
        assert (
            repo.get_ocr(
                "h_page_1",
                detector_fingerprint="det_fp_1",
                ocr_fingerprint="lens_other",
                source_language="ja",
            )
            is None
        )
        assert repo.prune_ocr_cache(max_rows=0) == 1
        assert (
            repo.get_ocr(
                "h_page_1",
                detector_fingerprint="det_fp_1",
                ocr_fingerprint="lens_abc123",
                source_language="ja",
            )
            is None
        )
