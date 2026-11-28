"""Local comic-text-detector ONNX adapter implementing TextDetectorPort."""

from __future__ import annotations

import logging
import os
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

from nelmantrans.domain.models import BoundingBox, DetectedBox, TextBoxType
from nelmantrans.domain.ports import DetectionOutput
from nelmantrans.domain.slicing import ImageSlice, merge_slice_boxes, plan_slices
from nelmantrans.infrastructure.diagnostics.records import log_event

_LOG = logging.getLogger(__name__)


def _resolve_model_path() -> Path:
    env_model = os.environ.get("NELMANTRANS_MODEL_PATH", "").strip()
    if env_model:
        return Path(env_model)
    try:
        checkout_root = Path(__file__).resolve().parents[4]
        if (checkout_root / "pyproject.toml").exists():
            return checkout_root / "models" / "comictextdetector.pt.onnx"
    except IndexError:
        pass
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "NelManTrans" / "models" / "comictextdetector.pt.onnx"
    base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / "nelmantrans" / "models" / "comictextdetector.pt.onnx"


@dataclass(frozen=True)
class ComicTextDetectorConfig:
    """Configuration for comic-text-detector ONNX inference."""

    model_path: Path = field(default_factory=_resolve_model_path)
    input_size: int = 1024
    conf_thresh: float = 0.40
    nms_thresh: float = 0.35
    mask_thresh: float = 0.30
    min_box_size: int = 6
    max_aspect_ratio: float = 3.0
    slice_overlap_px: int = 128
    providers: tuple[str, ...] = (
        "DmlExecutionProvider",
        "CUDAExecutionProvider",
        "CPUExecutionProvider",
    )


def _xywh_to_xyxy(xywh: np.ndarray) -> np.ndarray:
    out = np.empty_like(xywh)
    out[:, 0] = xywh[:, 0] - xywh[:, 2] / 2.0
    out[:, 1] = xywh[:, 1] - xywh[:, 3] / 2.0
    out[:, 2] = xywh[:, 0] + xywh[:, 2] / 2.0
    out[:, 3] = xywh[:, 1] + xywh[:, 3] / 2.0
    return out


def _nms_xyxy(boxes: np.ndarray, scores: np.ndarray, iou_thresh: float) -> list[int]:
    if len(boxes) == 0:
        return []
    x1 = boxes[:, 0]
    y1 = boxes[:, 1]
    x2 = boxes[:, 2]
    y2 = boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = scores.argsort()[::-1]

    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(x1[i], x1[rest])
        yy1 = np.maximum(y1[i], y1[rest])
        xx2 = np.minimum(x2[i], x2[rest])
        yy2 = np.minimum(y2[i], y2[rest])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        union = areas[i] + areas[rest] - inter
        iou = np.where(union > 0.0, inter / union, 0.0)
        order = rest[iou <= iou_thresh]
    return keep


class ComicTextDetectorOnnx:
    """TextDetectorPort adapter powered by comictextdetector.pt.onnx via ONNX Runtime."""

    def __init__(self, config: ComicTextDetectorConfig | None = None) -> None:
        self._config = config or ComicTextDetectorConfig()
        self._session: ort.InferenceSession | None = None
        self._input_name: str = "images"
        self._lock = threading.Lock()

    def _ensure_session(self) -> ort.InferenceSession:
        if self._session is None:
            model_path = Path(self._config.model_path)
            if not model_path.exists():
                raise FileNotFoundError(
                    f"comic-text-detector ONNX model not found at {model_path}"
                )
            available = set(ort.get_available_providers())
            selected = [p for p in self._config.providers if p in available]
            if not selected:
                selected = ["CPUExecutionProvider"]
            self._session = ort.InferenceSession(str(model_path), providers=selected)
            for provider in self._session.get_providers():
                log_event(_LOG, "detector.provider.active", level=logging.INFO, provider=provider)
            self._input_name = self._session.get_inputs()[0].name
        return self._session

    @property
    def active_providers(self) -> list[str]:
        return self._ensure_session().get_providers()

    def _detect_crop(self, img_bgr: np.ndarray) -> tuple[tuple[DetectedBox, ...], np.ndarray]:
        im_h, im_w = img_bgr.shape[:2]
        size = self._config.input_size
        ratio = min(size / im_h, size / im_w)
        new_w = max(1, int(round(im_w * ratio)))
        new_h = max(1, int(round(im_h * ratio)))

        resized = cv2.resize(img_bgr, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
        dw = size - new_w
        dh = size - new_h
        padded = cv2.copyMakeBorder(
            resized, 0, dh, 0, dw, cv2.BORDER_CONSTANT, value=(0, 0, 0)
        )
        inp = np.expand_dims(padded.transpose(2, 0, 1), axis=0).astype(np.float32) / 255.0

        with self._lock:
            sess = self._ensure_session()
            blk_raw, seg_raw, _det_raw = sess.run(None, {self._input_name: inp})

        # Postprocess YOLO text block predictions: [1, N, 5 + num_classes]
        preds = blk_raw[0]
        obj_conf = preds[:, 4]
        valid = obj_conf > self._config.conf_thresh
        detected_boxes: list[DetectedBox] = []

        if np.any(valid):
            cand = preds[valid]
            cls_scores = cand[:, 5:]
            best_cls = np.argmax(cls_scores, axis=1)
            scores = cand[:, 4] * cls_scores[np.arange(len(cand)), best_cls]
            keep_mask = scores > self._config.conf_thresh
            cand = cand[keep_mask]
            scores = scores[keep_mask]

            if len(cand) > 0:
                xyxy = _xywh_to_xyxy(cand[:, :4])
                keep_idx = _nms_xyxy(xyxy, scores, self._config.nms_thresh)
                inv_ratio = 1.0 / ratio
                for idx in keep_idx:
                    x1, y1, x2, y2 = xyxy[idx] * inv_ratio
                    ix1 = max(0, min(im_w - 1, int(round(x1))))
                    iy1 = max(0, min(im_h - 1, int(round(y1))))
                    ix2 = max(ix1 + 1, min(im_w, int(round(x2))))
                    iy2 = max(iy1 + 1, min(im_h, int(round(y2))))
                    bw = ix2 - ix1
                    bh = iy2 - iy1
                    if bw < self._config.min_box_size or bh < self._config.min_box_size:
                        continue
                    detected_boxes.append(
                        DetectedBox(
                            id=len(detected_boxes) + 1,
                            bbox=BoundingBox(x=ix1, y=iy1, width=bw, height=bh),
                            box_type=TextBoxType.UNKNOWN,
                            is_vertical=bh >= bw * 0.9,
                            confidence=float(np.clip(scores[idx], 0.0, 1.0)),
                        )
                    )

        detected_boxes.sort(key=lambda b: (b.bbox.y, b.bbox.x))
        raw_boxes = tuple(
            DetectedBox(
                id=i + 1,
                bbox=b.bbox,
                box_type=b.box_type,
                is_vertical=b.is_vertical,
                confidence=b.confidence,
            )
            for i, b in enumerate(detected_boxes)
        )

        # Postprocess segmentation mask: crop padding and resize back to crop resolution.
        seg = np.squeeze(seg_raw)
        seg = seg[: size - dh, : size - dw]
        seg_u8 = np.where(seg >= self._config.mask_thresh, 255, 0).astype(np.uint8)
        seg_resized = cv2.resize(seg_u8, (im_w, im_h), interpolation=cv2.INTER_NEAREST)
        return raw_boxes, seg_resized

    def detect(self, image_bytes: bytes) -> DetectionOutput:
        if not image_bytes:
            raise ValueError("Empty image bytes passed to ComicTextDetectorOnnx.detect")

        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        img_bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img_bgr is None:
            raise ValueError("Failed to decode image bytes in ComicTextDetectorOnnx.detect")

        im_h, im_w = img_bgr.shape[:2]
        slices = plan_slices(
            im_w,
            im_h,
            max_aspect=self._config.max_aspect_ratio,
            overlap=self._config.slice_overlap_px,
        )

        if len(slices) <= 1:
            raw_boxes, seg_resized = self._detect_crop(img_bgr)
        else:
            slice_results: list[tuple[ImageSlice, tuple[DetectedBox, ...]]] = []
            full_mask = np.zeros((im_h, im_w), dtype=np.uint8)
            for sl in slices:
                crop = img_bgr[sl.y_start : sl.y_end, :]
                crop_boxes, crop_mask = self._detect_crop(crop)
                slice_results.append((sl, crop_boxes))
                full_mask[sl.y_start : sl.y_end, :] = np.maximum(
                    full_mask[sl.y_start : sl.y_end, :], crop_mask
                )
            raw_boxes = merge_slice_boxes(slice_results)
            seg_resized = full_mask

        ok, mask_buf = cv2.imencode(".png", seg_resized)
        mask_png_bytes = mask_buf.tobytes() if ok else None
        log_event(
            _LOG, "detector.completed", width=im_w, height=im_h,
            slice_count=max(1, len(slices)), box_count=len(raw_boxes),
        )

        return DetectionOutput(
            boxes=raw_boxes,
            mask_png_bytes=mask_png_bytes,
            image_width=im_w,
            image_height=im_h,
        )
