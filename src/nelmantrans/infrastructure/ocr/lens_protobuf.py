"""Pure-Python protobuf wire codec for Chrome Lens Overlay OCR requests and responses."""

from __future__ import annotations

import random
import struct
import time
from collections.abc import Iterator
from dataclasses import dataclass

LENS_PROTO_ENDPOINT = "https://lensfrontend-pa.googleapis.com/v1/crupload"
LENS_PUBLIC_API_KEY = "AIzaSyDr2UxVnv_U85AbhhY8XSHSIavUW0DC-sY"

_PLATFORM_WEB = 3
_SURFACE_CHROMIUM = 4
_FILTER_AUTO = 7
_COORD_NORMALIZED = 1
_COORD_IMAGE = 2


@dataclass(frozen=True)
class LensProtoBox:
    """Bounding box decoded from CenterRotatedBox (normalized or image coords)."""

    center_x: float
    center_y: float
    width: float
    height: float
    rotation_z: float = 0.0
    is_normalized: bool = True


@dataclass(frozen=True)
class LensProtoSegment:
    """Single OCR line decoded from LensOverlayServerResponse."""

    text: str
    box: LensProtoBox | None
    writing_direction: int = 0


@dataclass(frozen=True)
class LensProtoResponse:
    """Parsed OCR text payload returned by Chrome Lens Overlay."""

    detected_language: str
    segments: tuple[LensProtoSegment, ...]
    server_error_type: int = 0


def _encode_varint(val: int) -> bytes:
    if val < 0:
        val += 1 << 64
    out = bytearray()
    while True:
        chunk = val & 0x7F
        val >>= 7
        if val:
            out.append(chunk | 0x80)
        else:
            out.append(chunk)
            break
    return bytes(out)


def _field_varint(field_num: int, val: int) -> bytes:
    if val == 0:
        return b""
    return _encode_varint((field_num << 3) | 0) + _encode_varint(val)


def _field_bytes(field_num: int, payload: bytes) -> bytes:
    if not payload:
        return b""
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(payload)) + payload


def _field_str(field_num: int, text: str) -> bytes:
    if not text:
        return b""
    return _field_bytes(field_num, text.encode("utf-8"))


def _iter_fields(buf: bytes) -> Iterator[tuple[int, int, int | bytes]]:
    i = 0
    n = len(buf)
    while i < n:
        tag = 0
        shift = 0
        while i < n:
            b = buf[i]
            i += 1
            tag |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
        field_num = tag >> 3
        wire_type = tag & 0x7
        if wire_type == 0:
            val = 0
            shift = 0
            while i < n:
                b = buf[i]
                i += 1
                val |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            yield field_num, wire_type, val
        elif wire_type == 1:
            yield field_num, wire_type, buf[i : i + 8]
            i += 8
        elif wire_type == 2:
            ln = 0
            shift = 0
            while i < n:
                b = buf[i]
                i += 1
                ln |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            yield field_num, wire_type, buf[i : i + ln]
            i += ln
        elif wire_type == 5:
            yield field_num, wire_type, buf[i : i + 4]
            i += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type: {wire_type}")


def build_lens_objects_request(
    image_bytes: bytes,
    width: int,
    height: int,
    *,
    locale_language: str = "en",
    region: str = "US",
    time_zone: str = "America/New_York",
    uuid: int | None = None,
) -> bytes:
    """Serialize a LensOverlayServerRequest containing image payload & metadata."""
    req_uuid = (
        uuid
        if uuid is not None
        else int(time.time() * 1000) * 1_000_000 + random.randint(0, 999_999)
    )
    request_id = _field_varint(1, req_uuid) + _field_varint(2, 1) + _field_varint(3, 1)
    locale_context = (
        _field_str(1, locale_language) + _field_str(2, region) + _field_str(3, time_zone)
    )
    applied_filter = _field_varint(1, _FILTER_AUTO)
    client_filters = _field_bytes(1, applied_filter)
    client_context = (
        _field_varint(1, _PLATFORM_WEB)
        + _field_varint(2, _SURFACE_CHROMIUM)
        + _field_bytes(4, locale_context)
        + _field_bytes(17, client_filters)
    )
    request_context = _field_bytes(3, request_id) + _field_bytes(4, client_context)

    image_payload = _field_bytes(1, image_bytes)
    image_meta = _field_varint(1, width) + _field_varint(2, height)
    image_data = _field_bytes(1, image_payload) + _field_bytes(3, image_meta)

    objects_request = _field_bytes(1, request_context) + _field_bytes(3, image_data)
    return _field_bytes(1, objects_request)


def _parse_center_rotated_box(buf: bytes) -> LensProtoBox | None:
    cx = cy = w = h = rot = 0.0
    coord_type = 0
    for fnum, wt, val in _iter_fields(buf):
        if wt == 5 and isinstance(val, bytes) and len(val) == 4:
            fval = float(struct.unpack("<f", val)[0])
            if fnum == 1:
                cx = fval
            elif fnum == 2:
                cy = fval
            elif fnum == 3:
                w = fval
            elif fnum == 4:
                h = fval
            elif fnum == 5:
                rot = fval
        elif wt == 0 and fnum == 6 and isinstance(val, int):
            coord_type = val
    if coord_type == _COORD_NORMALIZED:
        return LensProtoBox(cx, cy, w, h, rot, is_normalized=True)
    if coord_type == _COORD_IMAGE:
        return LensProtoBox(cx, cy, w, h, rot, is_normalized=False)
    return None


def _parse_geometry(buf: bytes) -> LensProtoBox | None:
    for fnum, wt, val in _iter_fields(buf):
        if fnum == 1 and wt == 2 and isinstance(val, bytes):
            return _parse_center_rotated_box(val)
    return None


def _parse_word(buf: bytes) -> tuple[str, str | None]:
    plain_text = ""
    separator: str | None = None
    for fnum, wt, val in _iter_fields(buf):
        if wt == 2 and isinstance(val, bytes):
            if fnum == 2:
                plain_text = val.decode("utf-8", errors="replace")
            elif fnum == 3:
                separator = val.decode("utf-8", errors="replace")
    return plain_text, separator


def _parse_line(
    buf: bytes,
    paragraph_box: LensProtoBox | None,
    writing_direction: int,
) -> LensProtoSegment | None:
    words: list[tuple[str, str | None]] = []
    line_box: LensProtoBox | None = None
    for fnum, wt, val in _iter_fields(buf):
        if fnum == 1 and wt == 2 and isinstance(val, bytes):
            words.append(_parse_word(val))
        elif fnum == 2 and wt == 2 and isinstance(val, bytes):
            line_box = _parse_geometry(val)

    parts: list[str] = []
    for idx, (plain, sep) in enumerate(words):
        parts.append(plain)
        if sep is not None:
            parts.append(sep)
        elif idx < len(words) - 1:
            parts.append(" ")
    text = " ".join("".join(parts).split()).strip()
    if not text:
        return None
    return LensProtoSegment(
        text=text,
        box=line_box or paragraph_box,
        writing_direction=writing_direction,
    )


def parse_lens_objects_response(buf: bytes) -> LensProtoResponse:
    """Decode a LensOverlayServerResponse binary protobuf into OCR segments."""
    server_error_type = 0
    detected_language = ""
    segments: list[LensProtoSegment] = []

    for fnum, wt, val in _iter_fields(buf):
        if fnum == 1 and wt == 2 and isinstance(val, bytes):
            for efnum, ewt, eval_ in _iter_fields(val):
                if efnum == 1 and ewt == 0 and isinstance(eval_, int):
                    server_error_type = eval_
        elif fnum == 2 and wt == 2 and isinstance(val, bytes):
            for ofnum, owt, oval in _iter_fields(val):
                if ofnum != 3 or owt != 2 or not isinstance(oval, bytes):
                    continue
                text_layout: bytes | None = None
                for tfnum, twt, tval in _iter_fields(oval):
                    if tfnum == 1 and twt == 2 and isinstance(tval, bytes):
                        text_layout = tval
                    elif tfnum == 2 and twt == 2 and isinstance(tval, bytes):
                        detected_language = tval.decode("utf-8", errors="replace")
                if text_layout is None:
                    continue
                for pfnum, pwt, pval in _iter_fields(text_layout):
                    if pfnum != 1 or pwt != 2 or not isinstance(pval, bytes):
                        continue
                    raw_lines: list[bytes] = []
                    p_box: LensProtoBox | None = None
                    p_dir = 0
                    p_lang = ""
                    for lfnum, lwt, lval in _iter_fields(pval):
                        if lfnum == 2 and lwt == 2 and isinstance(lval, bytes):
                            raw_lines.append(lval)
                        elif lfnum == 3 and lwt == 2 and isinstance(lval, bytes):
                            p_box = _parse_geometry(lval)
                        elif lfnum == 4 and lwt == 0 and isinstance(lval, int):
                            p_dir = lval
                        elif lfnum == 5 and lwt == 2 and isinstance(lval, bytes):
                            p_lang = lval.decode("utf-8", errors="replace")
                    if not detected_language and p_lang:
                        detected_language = p_lang
                    for raw_line in raw_lines:
                        seg = _parse_line(raw_line, p_box, p_dir)
                        if seg is not None:
                            segments.append(seg)

    return LensProtoResponse(
        detected_language=detected_language,
        segments=tuple(segments),
        server_error_type=server_error_type,
    )
