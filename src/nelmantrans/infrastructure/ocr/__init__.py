"""OCR infrastructure adapters."""

from nelmantrans.infrastructure.ocr.chrome_lens_ocr import (
    ChromeLensOcrAdapter,
    ChromeLensOcrConfig,
    LensOcrError,
)
from nelmantrans.infrastructure.ocr.lens_protobuf import (
    LENS_PROTO_ENDPOINT,
    LENS_PUBLIC_API_KEY,
    LensProtoBox,
    LensProtoResponse,
    LensProtoSegment,
    build_lens_objects_request,
    parse_lens_objects_response,
)

__all__ = [
    "ChromeLensOcrAdapter",
    "ChromeLensOcrConfig",
    "LENS_PROTO_ENDPOINT",
    "LENS_PUBLIC_API_KEY",
    "LensOcrError",
    "LensProtoBox",
    "LensProtoResponse",
    "LensProtoSegment",
    "build_lens_objects_request",
    "parse_lens_objects_response",
]
