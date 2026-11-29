"""Local comic-text-detector ONNX adapter implementing TextDetectorPort."""

from __future__ import annotations

import hashlib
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
_DETECTOR_LOGIC_VERSION = "ctd-m20v2"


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
    det_line_thresh: float = 0.35
    min_box_size: int = 6
    max_aspect_ratio: float = 3.0
    slice_overlap_px: int = 128
    enable_box_refinement: bool = True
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


def _build_structural_wall(base_rgb: np.ndarray, seg_u8: np.ndarray) -> np.ndarray:
    """Identify structural dark bubble borders/artwork while ignoring bold/italic glyphs."""
    gray = cv2.cvtColor(base_rgb, cv2.COLOR_RGB2GRAY)
    t_dil = cv2.dilate(
        (seg_u8 > 0).astype(np.uint8), np.ones((11, 11), dtype=np.uint8), iterations=1
    )
    raw_dark = ((gray < 165) & (t_dil == 0)).astype(np.uint8)
    num_c, labels, stats, _ = cv2.connectedComponentsWithStats(raw_dark, connectivity=8)
    wall = np.zeros_like(raw_dark)
    for lbl in range(1, num_c):
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
        bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        # Require a genuinely continuous structural stroke/border so bold italic letters
        # partially missed by seg_u8 are never mistaken for a bubble divider wall.
        if area >= 90 or max(bw, bh) >= 28:
            wall[labels == lbl] = 1
    return wall


def _dark_wall_between(
    wall: np.ndarray,
    b1: tuple[int, int, int, int],
    b2: tuple[int, int, int, int],
) -> bool:
    """Return True if a structural dark border crosses the gap strictly outside b1 and b2."""
    c1x, c1y = (b1[0] + b1[2]) * 0.5, (b1[1] + b1[3]) * 0.5
    c2x, c2y = (b2[0] + b2[2]) * 0.5, (b2[1] + b2[3]) * 0.5
    dist = float(np.hypot(c2x - c1x, c2y - c1y))
    steps = max(14, int(dist))
    xs = np.linspace(c1x, c2x, steps)
    ys = np.linspace(c1y, c2y, steps)
    ln = max(1.0, dist)
    px, py = -(c2y - c1y) / ln, (c2x - c1x) / ln
    hits = 0
    for off in (-4.0, 0.0, 4.0):
        ox = np.clip(np.round(xs + px * off).astype(int), 0, wall.shape[1] - 1)
        oy = np.clip(np.round(ys + py * off).astype(int), 0, wall.shape[0] - 1)
        out_b1 = (ox < b1[0]) | (ox >= b1[2]) | (oy < b1[1]) | (oy >= b1[3])
        out_b2 = (ox < b2[0]) | (ox >= b2[2]) | (oy < b2[1]) | (oy >= b2[3])
        valid = out_b1 & out_b2
        if np.any(valid) and np.any(wall[oy[valid], ox[valid]] > 0):
            hits += 1
    return hits >= 2


def _rect_gap(
    b1: tuple[int, int, int, int], b2: tuple[int, int, int, int]
) -> tuple[int, int]:
    gx = max(0, max(b1[0] - b2[2], b2[0] - b1[2]))
    gy = max(0, max(b1[1] - b2[3], b2[1] - b1[3]))
    return gx, gy


def _rects_intersect(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def _refine_text_boxes(
    img_bgr: np.ndarray,
    raw_boxes: tuple[DetectedBox, ...],
    seg_u8: np.ndarray,
    det_u8: np.ndarray | None,
    *,
    min_box_size: int = 6,
) -> tuple[DetectedBox, ...]:
    """Resolve nested duplicate blocks and split merged multi-bubble blocks."""
    if not raw_boxes:
        return ()

    im_h, im_w = img_bgr.shape[:2]
    base_rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    wall = _build_structural_wall(base_rgb, seg_u8)

    # Pass 1: resolve nested duplicate boxes.
    # - True nested separate bubbles (e.g. a small top lobe separated by a border/gap) are kept
    #   and subtracted from the oversized outer wrapper.
    # - Partial sub-fragments of the SAME paragraph (high vertical/horizontal span overlap inside
    #   an outer box with no structural wall between them) are dropped so they never split a bubble.
    by_area = sorted(raw_boxes, key=lambda b: b.bbox.width * b.bbox.height)
    deduped: list[tuple[BoundingBox, float, bool, TextBoxType]] = []
    for box in by_area:
        bx1, by1, bx2, by2 = box.bbox.x, box.bbox.y, box.bbox.x2, box.bbox.y2
        sub_mask = (seg_u8[by1:by2, bx1:bx2] > 0).copy()
        total_t = int(sub_mask.sum())
        subtracted = False
        drop_indices: list[int] = []
        for idx_k, (kb, _, _, _) in enumerate(deduped):
            ix1, iy1 = max(bx1, kb.x), max(by1, kb.y)
            ix2, iy2 = min(bx2, kb.x2), min(by2, kb.y2)
            if ix2 > ix1 and iy2 > iy1:
                inter = (ix2 - ix1) * (iy2 - iy1)
                if inter >= 0.70 * (kb.width * kb.height):
                    # Check if kb is a vertical/horizontal column duplicate of the SAME paragraph
                    h_cov = (iy2 - iy1) / float(max(1, box.bbox.height))
                    w_cov = (ix2 - ix1) / float(max(1, box.bbox.width))
                    rem_probe = sub_mask.copy()
                    sx1 = max(0, kb.x - 6 - bx1)
                    sy1 = max(0, kb.y - 6 - by1)
                    sx2 = min(bx2 - bx1, kb.x2 + 6 - bx1)
                    sy2 = min(by2 - by1, kb.y2 + 6 - by1)
                    rem_probe[sy1:sy2, sx1:sx2] = False
                    has_wall = False
                    if int(rem_probe.sum()) >= 16:
                        rys_p, rxs_p = np.where(rem_probe)
                        rem_rect = (
                            bx1 + int(rxs_p.min()),
                            by1 + int(rys_p.min()),
                            bx1 + int(rxs_p.max()) + 1,
                            by1 + int(rys_p.max()) + 1,
                        )
                        has_wall = _dark_wall_between(
                            wall, (kb.x, kb.y, kb.x2, kb.y2), rem_rect
                        )
                        gx_rem, gy_rem = _rect_gap((kb.x, kb.y, kb.x2, kb.y2), rem_rect)
                    else:
                        gx_rem, gy_rem = 0, 0
                    # Drop kb ONLY if it slices right into the same text lines (tiny gap, no wall)
                    if (
                        not has_wall
                        and max(gx_rem, gy_rem) <= 8
                        and (h_cov >= 0.72 or w_cov >= 0.78)
                    ):
                        drop_indices.append(idx_k)
                    else:
                        sub_mask[sy1:sy2, sx1:sx2] = False
                        subtracted = True
        for idx_k in reversed(drop_indices):
            deduped.pop(idx_k)
        if subtracted:
            if int(sub_mask.sum()) < max(24, int(0.18 * total_t)):
                continue
            rys, rxs = np.where(sub_mask)
            nx1 = max(0, bx1 + int(rxs.min()) - 4)
            ny1 = max(0, by1 + int(rys.min()) - 4)
            nx2 = min(im_w, bx1 + int(rxs.max()) + 5)
            ny2 = min(im_h, by1 + int(rys.max()) + 5)
            if nx2 - nx1 < min_box_size or ny2 - ny1 < min_box_size:
                continue
            deduped.append(
                (
                    BoundingBox(x=nx1, y=ny1, width=nx2 - nx1, height=ny2 - ny1),
                    box.confidence,
                    (ny2 - ny1) >= (nx2 - nx1) * 0.9,
                    box.box_type,
                )
            )
        else:
            deduped.append((box.bbox, box.confidence, box.is_vertical, box.box_type))

    if det_u8 is None:
        deduped.sort(key=lambda item: (item[0].y, item[0].x))
        return tuple(
            DetectedBox(
                id=idx + 1,
                bbox=bb,
                box_type=btype,
                is_vertical=iv,
                confidence=conf,
            )
            for idx, (bb, conf, iv, btype) in enumerate(deduped)
        )

    # Pass 2: split merged multi-bubble blocks using DBNet line components + structural walls
    refined: list[tuple[BoundingBox, float, bool, TextBoxType]] = []
    for bbox, conf, is_vert, btype in deduped:
        bx1, by1, bx2, by2 = bbox.x, bbox.y, bbox.x2, bbox.y2
        sub_det = (det_u8[by1:by2, bx1:bx2] > 0).astype(np.uint8)
        sub_seg = (seg_u8[by1:by2, bx1:bx2] > 0).astype(np.uint8)
        src = sub_det if int(sub_det.sum()) >= 30 else sub_seg
        nl, labels = cv2.connectedComponents(src, connectivity=8)
        lines: list[tuple[int, int, int, int]] = []
        for lbl in range(1, nl):
            ys, xs = np.where(labels == lbl)
            if len(xs) < 12:
                continue
            lines.append(
                (
                    bx1 + int(xs.min()),
                    by1 + int(ys.min()),
                    bx1 + int(xs.max()) + 1,
                    by1 + int(ys.max()) + 1,
                )
            )

        if len(lines) <= 1:
            refined.append((bbox, conf, is_vert, btype))
            continue

        horiz_count = sum(1 for (x1, y1, x2, y2) in lines if (x2 - x1) >= (y2 - y1))
        is_horiz = horiz_count >= len(lines) / 2
        if is_horiz:
            med_thick = float(np.median([y2 - y1 for (_, y1, _, y2) in lines]))
        else:
            med_thick = float(np.median([x2 - x1 for (x1, _, x2, _) in lines]))
        med_thick = max(10.0, med_thick)

        parent = list(range(len(lines)))

        def _find(a: int, _p: list[int] = parent) -> int:
            while _p[a] != a:
                _p[a] = _p[_p[a]]
                a = _p[a]
            return a

        for i in range(len(lines)):
            for j in range(i + 1, len(lines)):
                li, lj = lines[i], lines[j]
                gx, gy = _rect_gap(li, lj)
                if is_horiz:
                    # Allow slightly larger line spacing for hand-lettered / italic comic fonts,
                    # and keep aligned multi-line columns inside the same bubble unified.
                    ov_x = max(0, min(li[2], lj[2]) - max(li[0], lj[0]))
                    min_w = max(1, min(li[2] - li[0], lj[2] - lj[0]))
                    same_col = gx == 0 and (ov_x / float(min_w)) >= 0.55
                    max_gy = max(28.0, med_thick * 2.8) if same_col else med_thick * 2.1
                    close = (gy <= max_gy) and (gx <= med_thick * 1.4)
                else:
                    ov_y = max(0, min(li[3], lj[3]) - max(li[1], lj[1]))
                    min_h = max(1, min(li[3] - li[1], lj[3] - lj[1]))
                    same_row = gy == 0 and (ov_y / float(min_h)) >= 0.55
                    max_gx = max(28.0, med_thick * 2.8) if same_row else med_thick * 2.1
                    close = (gx <= max_gx) and (gy <= med_thick * 1.4)
                if not close:
                    continue
                if _dark_wall_between(wall, li, lj):
                    continue
                ra, rb = _find(i), _find(j)
                if ra != rb:
                    parent[ra] = rb

        clusters: dict[int, list[tuple[int, int, int, int]]] = {}
        for i, rect in enumerate(lines):
            clusters.setdefault(_find(i), []).append(rect)

        if len(clusters) <= 1:
            refined.append((bbox, conf, is_vert, btype))
            continue

        orig_rects: list[tuple[int, int, int, int]] = []
        cl_rects: list[list[int]] = []
        for cl in clusters.values():
            cx1 = max(bx1, min(r[0] for r in cl) - 4)
            cy1 = max(by1, min(r[1] for r in cl) - 4)
            cx2 = min(bx2, max(r[2] for r in cl) + 4)
            cy2 = min(by2, max(r[3] for r in cl) + 4)
            orig_rects.append((cx1, cy1, cx2, cy2))
            cl_rects.append([cx1, cy1, cx2, cy2])

        # First merge any thin 1-line fragment stacked directly onto a larger neighbor
        # (same paragraph, no structural dark wall, small vertical/horizontal gap <= 26px).
        substantial = [
            k
            for k, r in enumerate(cl_rects)
            if (r[2] - r[0]) * (r[3] - r[1]) >= 1400
            or (min(r[2] - r[0], r[3] - r[1]) >= 24 and (r[2] - r[0]) * (r[3] - r[1]) >= 500)
        ]
        if not substantial:
            refined.append((bbox, conf, is_vert, btype))
            continue

        merged_map: dict[int, list[int]] = {k: list(cl_rects[k]) for k in substantial}
        for k, r in enumerate(cl_rects):
            if k in merged_map:
                continue
            best_target = -1
            best_d = 1e9
            r_tup = (r[0], r[1], r[2], r[3])
            for sk in substantial:
                sr = orig_rects[sk]
                gx, gy = _rect_gap(r_tup, sr)
                same_stack = (gx <= 6 and gy <= 26) if is_horiz else (gy <= 6 and gx <= 26)
                d = float(np.hypot(gx, gy))
                if same_stack and d < best_d and not _dark_wall_between(wall, r_tup, sr):
                    best_d = d
                    best_target = sk
            if best_target >= 0:
                t = merged_map[best_target]
                t[0] = min(t[0], r[0])
                t[1] = min(t[1], r[1])
                t[2] = max(t[2], r[2])
                t[3] = max(t[3], r[3])
            elif (r[2] - r[0]) * (r[3] - r[1]) >= 450 and max(r[2] - r[0], r[3] - r[1]) >= 32:
                # Distinct small bubble lobe separated by a real gap or dark wall
                merged_map[k] = list(r)

        if len(merged_map) < 2:
            refined.append((bbox, conf, is_vert, btype))
            continue

        orig_rects = [(v[0], v[1], v[2], v[3]) for v in merged_map.values()]
        cl_rects = list(merged_map.values())

        # Absorb unowned nearby seg_u8 glyph fragments using frozen orig_rects (no chain merge)
        n_sc, sc_lbls = cv2.connectedComponents(sub_seg, connectivity=8)
        for sl in range(1, n_sc):
            sys_, sxs = np.where(sc_lbls == sl)
            if len(sxs) < 6:
                continue
            sr = (
                bx1 + int(sxs.min()),
                by1 + int(sys_.min()),
                bx1 + int(sxs.max()) + 1,
                by1 + int(sys_.max()) + 1,
            )
            hit_clusters = [k for k, orect in enumerate(orig_rects) if _rects_intersect(sr, orect)]
            if len(hit_clusters) > 1:
                continue
            if len(hit_clusters) == 1:
                best_k = hit_clusters[0]
            else:
                best_k, best_d = -1, 1e9
                for k, orect in enumerate(orig_rects):
                    gx, gy = _rect_gap(sr, orect)
                    d = float(np.hypot(gx, gy))
                    if d <= 18.0 and d < best_d and not _dark_wall_between(wall, sr, orect):
                        best_d = d
                        best_k = k
            if best_k >= 0:
                cr = cl_rects[best_k]
                cand = (
                    max(bx1, min(cr[0], sr[0] - 3)),
                    max(by1, min(cr[1], sr[1] - 3)),
                    min(bx2, max(cr[2], sr[2] + 3)),
                    min(by2, max(cr[3], sr[3] + 3)),
                )
                # Never expand into another cluster's frozen rectangle
                if not any(
                    k2 != best_k and _rects_intersect(cand, orect)
                    for k2, orect in enumerate(orig_rects)
                ):
                    cr[:] = list(cand)

        for cx1, cy1, cx2, cy2 in cl_rects:
            bw, bh = cx2 - cx1, cy2 - cy1
            if bw >= min_box_size and bh >= min_box_size:
                refined.append(
                    (
                        BoundingBox(x=cx1, y=cy1, width=bw, height=bh),
                        conf,
                        bh >= bw * 0.9,
                        btype,
                    )
                )

    # Pass 3: suppress residual same-bubble overlapping slivers created after Pass 1/2 splits
    refined.sort(key=lambda item: item[0].width * item[0].height, reverse=True)
    final_boxes: list[tuple[BoundingBox, float, bool, TextBoxType]] = []
    for bb, conf, iv, btype in refined:
        bb_area = max(1, bb.width * bb.height)
        is_dup_sliver = False
        for k_bb, _, _, _ in final_boxes:
            ix1, iy1 = max(bb.x, k_bb.x), max(bb.y, k_bb.y)
            ix2, iy2 = min(bb.x2, k_bb.x2), min(bb.y2, k_bb.y2)
            if ix2 > ix1 and iy2 > iy1:
                inter = (ix2 - ix1) * (iy2 - iy1)
                if inter >= 0.65 * bb_area:
                    h_cov = (iy2 - iy1) / float(max(1, k_bb.height))
                    w_cov = (ix2 - ix1) / float(max(1, k_bb.width))
                    if h_cov >= 0.65 or w_cov >= 0.75:
                        is_dup_sliver = True
                        break
        if not is_dup_sliver:
            final_boxes.append((bb, conf, iv, btype))

    final_boxes.sort(key=lambda item: (item[0].y, item[0].x))
    return tuple(
        DetectedBox(
            id=idx + 1,
            bbox=bb,
            box_type=btype,
            is_vertical=iv,
            confidence=conf,
        )
        for idx, (bb, conf, iv, btype) in enumerate(final_boxes)
    )


class ComicTextDetectorOnnx:
    """TextDetectorPort adapter powered by comictextdetector.pt.onnx via ONNX Runtime."""

    def __init__(self, config: ComicTextDetectorConfig | None = None) -> None:
        self._config = config or ComicTextDetectorConfig()
        self._session: ort.InferenceSession | None = None
        self._input_name: str = "images"
        self._lock = threading.Lock()
        self._fingerprint = self._compute_fingerprint()

    def _compute_fingerprint(self) -> str:
        p = Path(self._config.model_path)
        size_token = str(p.stat().st_size) if p.exists() else "missing"
        spec = (
            f"{_DETECTOR_LOGIC_VERSION}:{p.name}:{size_token}:"
            f"sz={self._config.input_size}:cf={self._config.conf_thresh:.2f}:"
            f"nms={self._config.nms_thresh:.2f}:mk={self._config.mask_thresh:.2f}:"
            f"dl={self._config.det_line_thresh:.2f}:ref={int(self._config.enable_box_refinement)}"
        )
        return hashlib.sha256(spec.encode("utf-8")).hexdigest()[:16]

    @property
    def detector_fingerprint(self) -> str:
        return self._fingerprint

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

    def _detect_crop(
        self, img_bgr: np.ndarray
    ) -> tuple[tuple[DetectedBox, ...], np.ndarray, np.ndarray | None]:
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
            blk_raw, seg_raw, det_raw = sess.run(None, {self._input_name: inp})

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

        seg = np.squeeze(seg_raw)
        seg = seg[: size - dh, : size - dw]
        seg_u8 = np.where(seg >= self._config.mask_thresh, 255, 0).astype(np.uint8)
        seg_resized = cv2.resize(seg_u8, (im_w, im_h), interpolation=cv2.INTER_NEAREST)

        det_resized: np.ndarray | None = None
        if det_raw is not None:
            det_arr = np.asarray(det_raw)
            det_map = det_arr[0, 0] if det_arr.ndim == 4 else np.squeeze(det_arr)
            if det_map.ndim == 2:
                det_crop = det_map[: size - dh, : size - dw]
                det_u8 = np.where(det_crop >= self._config.det_line_thresh, 255, 0).astype(np.uint8)
                det_resized = cv2.resize(det_u8, (im_w, im_h), interpolation=cv2.INTER_NEAREST)

        return raw_boxes, seg_resized, det_resized

    def detect_debug(
        self, image_bytes: bytes
    ) -> tuple[DetectionOutput, tuple[DetectedBox, ...], np.ndarray | None]:
        """Run detection and return (final_output, pre_refinement_boxes, det_line_mask)."""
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
            raw_boxes, seg_resized, det_resized = self._detect_crop(img_bgr)
        else:
            slice_results: list[tuple[ImageSlice, tuple[DetectedBox, ...]]] = []
            full_mask = np.zeros((im_h, im_w), dtype=np.uint8)
            full_det: np.ndarray | None = None
            for sl in slices:
                crop = img_bgr[sl.y_start : sl.y_end, :]
                crop_boxes, crop_mask, crop_det = self._detect_crop(crop)
                slice_results.append((sl, crop_boxes))
                full_mask[sl.y_start : sl.y_end, :] = np.maximum(
                    full_mask[sl.y_start : sl.y_end, :], crop_mask
                )
                if crop_det is not None:
                    if full_det is None:
                        full_det = np.zeros((im_h, im_w), dtype=np.uint8)
                    full_det[sl.y_start : sl.y_end, :] = np.maximum(
                        full_det[sl.y_start : sl.y_end, :], crop_det
                    )
            raw_boxes = merge_slice_boxes(slice_results)
            seg_resized = full_mask
            det_resized = full_det

        final_boxes = (
            _refine_text_boxes(
                img_bgr,
                raw_boxes,
                seg_resized,
                det_resized,
                min_box_size=self._config.min_box_size,
            )
            if self._config.enable_box_refinement and raw_boxes
            else raw_boxes
        )

        ok, mask_buf = cv2.imencode(".png", seg_resized)
        mask_png_bytes = mask_buf.tobytes() if ok else None
        log_event(
            _LOG,
            "detector.completed",
            width=im_w,
            height=im_h,
            slice_count=max(1, len(slices)),
            raw_box_count=len(raw_boxes),
            box_count=len(final_boxes),
            fingerprint=self._fingerprint,
        )

        output = DetectionOutput(
            boxes=final_boxes,
            mask_png_bytes=mask_png_bytes,
            image_width=im_w,
            image_height=im_h,
            detector_fingerprint=self._fingerprint,
        )
        return output, raw_boxes, det_resized

    def detect(self, image_bytes: bytes) -> DetectionOutput:
        output, _, _ = self.detect_debug(image_bytes)
        return output
