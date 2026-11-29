"""Chrome Lens Overlay OCR adapter implementing OcrPort via pure-Python protobuf + httpx."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import CancelledError
from dataclasses import dataclass
from io import BytesIO

import httpx
from PIL import Image, ImageOps

from nelmantrans.domain.models import (
    BoundingBox,
    DetectedRegion,
    OcrSegment,
    PageOcrResult,
)
from nelmantrans.domain.ocr_mapping import map_segments_to_regions
from nelmantrans.domain.slicing import plan_slices
from nelmantrans.infrastructure.diagnostics.records import log_event
from nelmantrans.infrastructure.ocr.lens_protobuf import (
    LENS_PROTO_ENDPOINT,
    LENS_PUBLIC_API_KEY,
    LensProtoBox,
    LensProtoResponse,
    build_lens_objects_request,
    parse_lens_objects_response,
)

_LOG = logging.getLogger(__name__)
_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


class LensOcrError(RuntimeError):
    """Raised when Chrome Lens Overlay fails after bounded retries."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class ChromeLensOcrConfig:
    """Configuration for ChromeLensOcrAdapter."""

    endpoint: str = LENS_PROTO_ENDPOINT
    api_key: str = LENS_PUBLIC_API_KEY
    user_agent: str = _DEFAULT_USER_AGENT
    max_dimension: int = 1600
    max_aspect_ratio: float = 2.5
    slice_overlap_px: int = 160
    timeout_seconds: float = 25.0
    max_concurrency: int = 3
    max_retries: int = 2
    base_backoff_seconds: float = 0.8
    max_backoff_seconds: float = 6.0
    region_margin_px: float = 4.0


def _proto_box_to_pixel_bbox(
    pbox: LensProtoBox | None,
    width: int,
    height: int,
    *,
    y_offset: int = 0,
) -> BoundingBox:
    if pbox is None:
        return BoundingBox(x=0, y=y_offset, width=max(1, width), height=max(1, height))
    if pbox.is_normalized:
        bw = max(1, int(round(pbox.width * width)))
        bh = max(1, int(round(pbox.height * height)))
        bx = int(round(pbox.center_x * width - bw / 2.0))
        by = int(round(pbox.center_y * height - bh / 2.0))
    else:
        bw = max(1, int(round(pbox.width)))
        bh = max(1, int(round(pbox.height)))
        bx = int(round(pbox.center_x - bw / 2.0))
        by = int(round(pbox.center_y - bh / 2.0))
    bx = max(0, min(max(0, width - 1), bx))
    by = max(0, min(max(0, height - 1), by))
    bw = max(1, min(width - bx, bw))
    bh = max(1, min(height - by, bh))
    return BoundingBox(x=bx, y=by + y_offset, width=bw, height=bh)


def _dedup_slice_segments(segments: list[OcrSegment]) -> tuple[OcrSegment, ...]:
    """Remove duplicate segments coming from overlapping webtoon slice borders."""
    kept: list[OcrSegment] = []
    for seg in segments:
        norm_text = " ".join(seg.text.split()).lower()
        is_dup = False
        for existing in kept:
            if " ".join(existing.text.split()).lower() != norm_text:
                continue
            ix1 = max(seg.bbox.x, existing.bbox.x)
            iy1 = max(seg.bbox.y, existing.bbox.y)
            ix2 = min(seg.bbox.x2, existing.bbox.x2)
            iy2 = min(seg.bbox.y2, existing.bbox.y2)
            if ix2 > ix1 and iy2 > iy1:
                inter = (ix2 - ix1) * (iy2 - iy1)
                min_area = max(
                    1,
                    min(
                        seg.bbox.width * seg.bbox.height,
                        existing.bbox.width * existing.bbox.height,
                    ),
                )
                if inter / float(min_area) >= 0.55:
                    is_dup = True
                    break
        if not is_dup:
            kept.append(seg)
    return tuple(kept)


def _check_cancelled(is_cancelled: Callable[[], bool] | None) -> None:
    if is_cancelled is not None and is_cancelled():
        raise CancelledError("Chrome Lens OCR cancelled")


def _sleep_cancellable(seconds: float, is_cancelled: Callable[[], bool] | None) -> None:
    deadline = time.monotonic() + max(0.0, seconds)
    while True:
        _check_cancelled(is_cancelled)
        rem = deadline - time.monotonic()
        if rem <= 0:
            return
        time.sleep(min(0.05, rem))


def _parse_retry_after(header_val: str | None) -> float | None:
    if not header_val:
        return None
    try:
        secs = float(header_val.strip())
        return max(0.0, secs)
    except ValueError:
        return None


class ChromeLensOcrAdapter:
    """OcrPort adapter calling Chrome Lens Overlay protobuf API with webtoon slicing."""

    def __init__(
        self,
        config: ChromeLensOcrConfig | None = None,
        *,
        client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._config = config or ChromeLensOcrConfig()
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=self._config.timeout_seconds,
            follow_redirects=True,
            transport=transport,
        )
        self._sem = threading.Semaphore(max(1, self._config.max_concurrency))
        self._fingerprint = self._compute_fingerprint()

    def _compute_fingerprint(self) -> str:
        spec = (
            f"chrome_lens_proto_v1:dim={self._config.max_dimension}:"
            f"ar={self._config.max_aspect_ratio:.2f}:ov={self._config.slice_overlap_px}"
        )
        return f"lens_{hashlib.sha256(spec.encode('utf-8')).hexdigest()[:12]}"

    @property
    def ocr_fingerprint(self) -> str:
        return self._fingerprint

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> ChromeLensOcrAdapter:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _encode_crop_for_lens(self, crop: Image.Image) -> tuple[bytes, int, int]:
        im = crop.convert("RGB")
        max_dim = self._config.max_dimension
        if im.width > max_dim or im.height > max_dim:
            im = im.copy()
            im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        buf = BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue(), im.width, im.height

    def _send_crop(
        self,
        crop: Image.Image,
        *,
        source_language: str,
        is_cancelled: Callable[[], bool] | None,
    ) -> LensProtoResponse:
        _check_cancelled(is_cancelled)
        png_bytes, enc_w, enc_h = self._encode_crop_for_lens(crop)
        locale_lang = source_language if source_language and source_language != "auto" else "en"
        req_payload = build_lens_objects_request(
            png_bytes, enc_w, enc_h, locale_language=locale_lang
        )
        headers = {
            "Content-Type": "application/x-protobuf",
            "X-Goog-Api-Key": self._config.api_key,
            "User-Agent": self._config.user_agent,
            "Accept": "*/*",
            "Accept-Language": f"{locale_lang},en;q=0.9",
        }

        last_err: Exception | None = None
        for attempt in range(self._config.max_retries + 1):
            _check_cancelled(is_cancelled)
            started = time.perf_counter()
            try:
                with self._sem:
                    _check_cancelled(is_cancelled)
                    resp = self._client.post(
                        self._config.endpoint,
                        content=req_payload,
                        headers=headers,
                        timeout=self._config.timeout_seconds,
                    )
            except httpx.HTTPError as exc:
                last_err = exc
                elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
                log_event(
                    _LOG,
                    "ocr.lens.transport_error",
                    level=logging.WARNING,
                    attempt=attempt + 1,
                    duration_ms=elapsed_ms,
                    error_type=type(exc).__name__,
                )
                if attempt < self._config.max_retries:
                    delay = min(
                        self._config.max_backoff_seconds,
                        self._config.base_backoff_seconds * (2**attempt),
                    )
                    _sleep_cancellable(delay, is_cancelled)
                    continue
                raise LensOcrError(f"Chrome Lens transport error: {exc}") from exc

            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            if resp.status_code == 200:
                parsed = parse_lens_objects_response(resp.content)
                log_event(
                    _LOG,
                    "ocr.lens.success",
                    level=logging.INFO,
                    duration_ms=elapsed_ms,
                    segments=len(parsed.segments),
                    language=parsed.detected_language,
                    server_error_type=parsed.server_error_type,
                )
                return parsed

            retryable = resp.status_code == 429 or resp.status_code >= 500
            log_event(
                _LOG,
                "ocr.lens.http_error",
                level=logging.WARNING,
                attempt=attempt + 1,
                status_code=resp.status_code,
                duration_ms=elapsed_ms,
                retryable=retryable,
            )
            last_err = LensOcrError(
                f"Chrome Lens returned HTTP {resp.status_code}",
                status_code=resp.status_code,
            )
            if retryable and attempt < self._config.max_retries:
                ra = _parse_retry_after(resp.headers.get("retry-after"))
                delay = (
                    min(self._config.max_backoff_seconds, ra)
                    if ra is not None
                    else min(
                        self._config.max_backoff_seconds,
                        self._config.base_backoff_seconds * (2**attempt),
                    )
                )
                _sleep_cancellable(delay, is_cancelled)
                continue
            raise last_err

        raise LensOcrError(f"Chrome Lens OCR failed after retries: {last_err}")

    def scan_raw_segments(
        self,
        image_bytes: bytes,
        *,
        source_language: str = "auto",
        is_cancelled: Callable[[], bool] | None = None,
    ) -> tuple[str, tuple[OcrSegment, ...]]:
        """Scan an image (with automatic webtoon slicing) and return (lang, pixel segments)."""
        if not image_bytes:
            raise ValueError("Empty image bytes passed to ChromeLensOcrAdapter")
        _check_cancelled(is_cancelled)

        with Image.open(BytesIO(image_bytes)) as raw_im:
            oriented = ImageOps.exif_transpose(raw_im) or raw_im
            full_im = oriented.convert("RGB")

        im_w, im_h = full_im.size
        slices = plan_slices(
            im_w,
            im_h,
            max_aspect=self._config.max_aspect_ratio,
            overlap=self._config.slice_overlap_px,
        )

        detected_lang = ""
        all_segments: list[OcrSegment] = []

        if len(slices) <= 1:
            parsed = self._send_crop(
                full_im, source_language=source_language, is_cancelled=is_cancelled
            )
            detected_lang = parsed.detected_language
            for seg in parsed.segments:
                bbox = _proto_box_to_pixel_bbox(seg.box, im_w, im_h, y_offset=0)
                all_segments.append(
                    OcrSegment(
                        text=seg.text,
                        bbox=bbox,
                        rotation_rad=seg.box.rotation_z if seg.box is not None else 0.0,
                        writing_direction=seg.writing_direction,
                    )
                )
            return detected_lang, tuple(all_segments)

        for sl in slices:
            _check_cancelled(is_cancelled)
            crop = full_im.crop((0, sl.y_start, im_w, sl.y_end))
            crop_h = sl.y_end - sl.y_start
            parsed = self._send_crop(
                crop, source_language=source_language, is_cancelled=is_cancelled
            )
            if not detected_lang and parsed.detected_language:
                detected_lang = parsed.detected_language
            for seg in parsed.segments:
                bbox = _proto_box_to_pixel_bbox(seg.box, im_w, crop_h, y_offset=sl.y_start)
                all_segments.append(
                    OcrSegment(
                        text=seg.text,
                        bbox=bbox,
                        rotation_rad=seg.box.rotation_z if seg.box is not None else 0.0,
                        writing_direction=seg.writing_direction,
                    )
                )

        return detected_lang, _dedup_slice_segments(all_segments)

    def assemble_page_ocr(
        self,
        regions: tuple[DetectedRegion, ...],
        raw_segments: tuple[OcrSegment, ...],
        *,
        page_hash: str,
        detected_language: str = "",
    ) -> PageOcrResult:
        """Map pre-scanned raw OCR segments onto DetectedRegions without extra network I/O."""
        region_results = map_segments_to_regions(
            raw_segments,
            regions,
            detected_language=detected_language,
            margin_px=self._config.region_margin_px,
        )
        return PageOcrResult(
            page_hash=page_hash,
            ocr_fingerprint=self._fingerprint,
            detected_language=detected_language,
            regions=region_results,
            raw_segments=raw_segments,
        )

    def recognize_page(
        self,
        image_bytes: bytes,
        regions: tuple[DetectedRegion, ...],
        *,
        page_hash: str = "",
        source_language: str = "auto",
        reading_direction: str = "rtl",
        is_cancelled: Callable[[], bool] | None = None,
    ) -> PageOcrResult:
        """Run full-page Chrome Lens OCR and map segments cleanly onto DetectedRegions."""
        _ = reading_direction
        resolved_hash = page_hash or hashlib.sha256(image_bytes).hexdigest()
        if not regions:
            return PageOcrResult(
                page_hash=resolved_hash,
                ocr_fingerprint=self._fingerprint,
                detected_language="",
                regions=(),
                raw_segments=(),
            )

        detected_lang, raw_segments = self.scan_raw_segments(
            image_bytes,
            source_language=source_language,
            is_cancelled=is_cancelled,
        )
        return self.assemble_page_ocr(
            regions,
            raw_segments,
            page_hash=resolved_hash,
            detected_language=detected_lang,
        )
