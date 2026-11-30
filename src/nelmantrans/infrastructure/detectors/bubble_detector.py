"""Local speech-bubble ownership segmentation implementing BubbleDetectorPort."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO

import cv2
import numpy as np
from PIL import Image, ImageOps

from nelmantrans.domain.models import BoundingBox, BubbleInstance, DetectedBox, MaskArtifact


@dataclass(frozen=True)
class BubbleOwnership:
    """Computed local ownership mask and estimated fill color for one speech bubble."""

    box_id: int
    bg_color: tuple[int, int, int]
    is_dark: bool
    bbox: BoundingBox
    mask: np.ndarray  # uint8 binary mask (0/1) cropped to `bbox`
    is_closed: bool = True
    interior_art_ratio: float = 0.0


def estimate_bubble_background(
    img_rgb: np.ndarray,
    bbox: BoundingBox,
    mask_arr: np.ndarray | None,
    *,
    tolerance: float = 28.0,
) -> tuple[bool, tuple[int, int, int]]:
    """Determine if a text box sits inside a flat speech bubble and return its RGB fill."""
    h, w = img_rgb.shape[:2]
    x1 = max(0, bbox.x - 4)
    y1 = max(0, bbox.y - 4)
    x2 = min(w, bbox.x2 + 4)
    y2 = min(h, bbox.y2 + 4)
    patch = img_rgb[y1:y2, x1:x2]
    if patch.size == 0:
        return False, (255, 255, 255)

    ph, pw = patch.shape[:2]
    ring_mask = np.zeros((ph, pw), dtype=bool)
    ring_mask[:2, :] = True
    ring_mask[-2:, :] = True
    ring_mask[:, :2] = True
    ring_mask[:, -2:] = True

    if mask_arr is not None:
        local_m = mask_arr[y1:y2, x1:x2] > 0
        dil = cv2.dilate(local_m.astype(np.uint8), np.ones((7, 7), dtype=np.uint8)) > 0
        non_text = ~dil
        bg_mask = non_text & ring_mask
        if int(np.sum(bg_mask)) < 16:
            bg_mask = non_text
    else:
        bg_mask = ring_mask

    sample = patch[bg_mask]
    if len(sample) < 8:
        sample = patch.reshape(-1, 3)

    sample_f = sample.astype(np.float32)
    lum = 0.299 * sample_f[:, 0] + 0.587 * sample_f[:, 1] + 0.114 * sample_f[:, 2]
    chroma = np.max(sample_f, axis=1) - np.min(sample_f, axis=1)

    white_flat = sample_f[(lum >= 225.0) & (chroma <= 22.0)]
    if len(white_flat) >= max(12, int(0.35 * len(sample_f))):
        med = np.median(white_flat, axis=0)
        return True, (int(med[0]), int(med[1]), int(med[2]))

    dark_flat = sample_f[(lum <= 45.0) & (chroma <= 22.0)]
    if len(dark_flat) >= max(12, int(0.35 * len(sample_f))):
        med = np.median(dark_flat, axis=0)
        return True, (int(med[0]), int(med[1]), int(med[2]))

    ring_pixels = patch[ring_mask] if np.any(ring_mask) else sample
    med = np.median(ring_pixels, axis=0)
    bg = (int(med[0]), int(med[1]), int(med[2]))
    dist = np.linalg.norm(ring_pixels.astype(np.float32) - np.array(bg, dtype=np.float32), axis=1)
    flat_ratio = float(np.mean(dist <= tolerance))
    std_mean = float(np.mean(np.std(ring_pixels.astype(np.float32), axis=0)))
    return (flat_ratio >= 0.72 and std_mean < 28.0), bg


def _luminance(rgb: tuple[int, int, int]) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def _distance_to_bbox_map(
    h: int, w: int, bbox: BoundingBox, roi_x1: int, roi_y1: int
) -> np.ndarray:
    """Compute Euclidean pixel distance inside an ROI to the edges of ``bbox``."""
    xs = np.arange(roi_x1, roi_x1 + w, dtype=np.float32)[None, :]
    ys = np.arange(roi_y1, roi_y1 + h, dtype=np.float32)[:, None]
    dx = np.maximum(0.0, np.maximum(bbox.x - xs, xs - (bbox.x2 - 1)))
    dy = np.maximum(0.0, np.maximum(bbox.y - ys, ys - (bbox.y2 - 1)))
    return np.hypot(dx, dy)


def _expand_open_bubble_fallback(
    bg_bin: np.ndarray,
    bx1: int,
    by1: int,
    bx2: int,
    by2: int,
) -> np.ndarray:
    """Bounded local expansion for borderless bubbles sitting on open white backgrounds."""
    rh, rw = bg_bin.shape[:2]
    y_start = min(by2 - 1, by1 + max(1, (by2 - by1) // 4))
    y_end = max(y_start + 1, by2 - max(1, (by2 - by1) // 4))

    new_x1 = bx1
    for x in range(bx1 - 1, -1, -1):
        if float(np.mean(bg_bin[y_start:y_end, x] > 0)) < 0.85:
            new_x1 = min(bx1, x + 3)
            break
    else:
        new_x1 = 0

    new_x2 = bx2
    for x in range(bx2, rw):
        if float(np.mean(bg_bin[y_start:y_end, x] > 0)) < 0.85:
            new_x2 = max(bx2, x - 3)
            break
    else:
        new_x2 = rw

    # Keep vertical span tight to text bbox (+ small flat margin) for open bubbles
    new_y1 = by1
    for y in range(by1 - 1, max(-1, by1 - 16), -1):
        if float(np.mean(bg_bin[y, new_x1:new_x2] > 0)) < 0.85:
            new_y1 = min(by1, y + 2)
            break
        new_y1 = y

    new_y2 = by2
    for y in range(by2, min(rh, by2 + 16)):
        if float(np.mean(bg_bin[y, new_x1:new_x2] > 0)) < 0.85:
            new_y2 = max(by2, y - 2)
            break
        new_y2 = y + 1

    out = np.zeros_like(bg_bin)
    out[new_y1:new_y2, new_x1:new_x2] = 1
    # Mask out any dark structural pixels intruding into the corners of the fallback rect
    non_bg = bg_bin == 0
    outside_text = np.ones_like(bg_bin, dtype=bool)
    outside_text[by1:by2, bx1:bx2] = False
    out[non_bg & outside_text] = 0
    # Keep only the connected interior touching the text box so it never jumps over curved borders
    nc, clabels = cv2.connectedComponents(out, connectivity=8)
    seed = clabels[by1:by2, bx1:bx2]
    touching = [int(lbl) for lbl in np.unique(seed) if lbl > 0]
    if touching:
        best_lbl = max(touching, key=lambda lbl: int(np.sum(seed == lbl)))
        out = (clabels == best_lbl).astype(np.uint8)
    return out


def compute_disjoint_bubble_ownership(
    base_rgb: np.ndarray,
    text_boxes: tuple[DetectedBox, ...],
    mask_arr: np.ndarray | None = None,
    *,
    color_tolerance: float = 28.0,
    max_expand_px: int = 72,
    seam_gap_px: float = 4.0,
) -> dict[int, BubbleOwnership]:
    """Compute strictly non-overlapping speech-bubble ownership masks for every bubble box.

    Guarantees:
    - For any two bubble boxes ``i != j``, their returned page-level ownership masks are
      strictly disjoint (``mask_i & mask_j == 0``), separated by at least ``seam_gap_px``
      along shared open necks between connected bubbles.
    - Closed bubbles retain their exact curved contour without leaking out tails or
      swallowing intruding artwork (fingers, hair, panel borders).
    - Open/borderless bubbles stay bounded near their own text box instead of leaking
      to the page margin.
    """
    if not text_boxes:
        return {}

    im_h, im_w = base_rgb.shape[:2]
    text_bin = (mask_arr > 0).astype(np.uint8) if mask_arr is not None else None
    text_dil = (
        cv2.dilate(text_bin, np.ones((5, 5), dtype=np.uint8), iterations=1)
        if text_bin is not None
        else None
    )

    # Pass 1: build each bubble's local candidate interior mask independently
    candidates: list[
        tuple[
            DetectedBox,
            tuple[int, int, int],
            bool,
            tuple[int, int, int, int],
            np.ndarray,
            bool,
            float,
        ]
    ] = []
    for det in text_boxes:
        is_bubble, bg_color = estimate_bubble_background(
            base_rgb, det.bbox, mask_arr, tolerance=color_tolerance
        )
        if not is_bubble:
            continue

        pad_x = min(max_expand_px, max(24, int(round(det.bbox.width * 0.65))))
        pad_y = min(max_expand_px, max(18, int(round(det.bbox.height * 0.45))))
        rx1 = max(0, det.bbox.x - pad_x)
        ry1 = max(0, det.bbox.y - pad_y)
        rx2 = min(im_w, det.bbox.x2 + pad_x)
        ry2 = min(im_h, det.bbox.y2 + pad_y)

        roi = base_rgb[ry1:ry2, rx1:rx2].astype(np.float32)
        target = np.array(bg_color, dtype=np.float32)
        bg_bin = (np.linalg.norm(roi - target, axis=2) <= color_tolerance).astype(np.uint8)

        bx1 = max(0, det.bbox.x - rx1 - 4)
        by1 = max(0, det.bbox.y - ry1 - 2)
        bx2 = min(rx2 - rx1, det.bbox.x2 - rx1 + 4)
        by2 = min(ry2 - ry1, det.bbox.y2 - ry1 + 2)

        # Measure how much non-text dark artwork (e.g. clothing stripes) intrudes STRICTLY
        # inside det.bbox (without the ±4px seed padding so thin bubble borders are never counted).
        ix1 = max(0, det.bbox.x - rx1)
        iy1 = max(0, det.bbox.y - ry1)
        ix2 = min(rx2 - rx1, det.bbox.x2 - rx1)
        iy2 = min(ry2 - ry1, det.bbox.y2 - ry1)
        in_det_bg = bg_bin[iy1:iy2, ix1:ix2]
        if text_dil is not None and in_det_bg.size > 0:
            in_det_txt = text_dil[ry1:ry2, rx1:rx2][iy1:iy2, ix1:ix2]
            non_txt = in_det_txt == 0
            interior_art_ratio = (
                float(np.mean(in_det_bg[non_txt] == 0)) if np.any(non_txt) else 0.0
            )
        else:
            interior_art_ratio = 0.0

        # Allow flood-fill to traverse text strokes inside det.bbox (never outside!)
        traversable = bg_bin.copy()
        if text_dil is not None:
            local_td = text_dil[ry1:ry2, rx1:rx2]
            in_box = np.zeros_like(traversable)
            in_box[by1:by2, bx1:bx2] = 1
            traversable = np.maximum(traversable, local_td & in_box)
        else:
            # Without CTD mask, bridge small interior dark glyphs inside det.bbox using closing
            sub_bg = traversable[by1:by2, bx1:bx2]
            if sub_bg.size > 0:
                traversable[by1:by2, bx1:bx2] = cv2.morphologyEx(
                    sub_bg, cv2.MORPH_CLOSE, np.ones((7, 7), dtype=np.uint8)
                )

        # Keep component(s) touching inside det.bbox
        num_labels, labels = cv2.connectedComponents(traversable, connectivity=8)
        seed_region = labels[by1:by2, bx1:bx2]
        touching = [int(lbl) for lbl in np.unique(seed_region) if lbl > 0]

        comp_mask = np.zeros_like(traversable)
        if touching:
            best_lbl = max(touching, key=lambda lbl: int(np.sum(seed_region == lbl)))
            comp_mask = (labels == best_lbl).astype(np.uint8)

        # Fill ONLY small internal holes (unmasked glyphs/punctuation), never large artwork.
        # When significant artwork/stripes already intrude inside det.bbox, skip blind hole-fill
        # so thin jacket stripes are never erased into solid white blobs.
        comp_area = int(comp_mask.sum())
        filled_interior = comp_mask.copy()
        if comp_area > 0 and interior_art_ratio < 0.12:
            contours, _ = cv2.findContours(
                comp_mask * 255, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )
            solid = np.zeros_like(comp_mask)
            if contours:
                cv2.drawContours(solid, contours, -1, 1, thickness=-1)
            holes = (solid > 0) & (comp_mask == 0)
            nh, hlabels, hstats, _ = cv2.connectedComponentsWithStats(
                holes.astype(np.uint8), connectivity=8
            )
            max_hole = max(350, int(0.14 * comp_area))
            for hl in range(1, nh):
                if int(hstats[hl, cv2.CC_STAT_AREA]) <= max_hole:
                    filled_interior[hlabels == hl] = 1

        top_hit = int(np.sum(filled_interior[0, :] > 0))
        bot_hit = int(np.sum(filled_interior[-1, :] > 0))
        left_hit = int(np.sum(filled_interior[:, 0] > 0))
        right_hit = int(np.sum(filled_interior[:, -1] > 0))
        border_hits = top_hit + bot_hit + left_hit + right_hit
        perim = 2 * (filled_interior.shape[0] + filled_interior.shape[1])
        leaked = perim > 0 and border_hits > int(0.50 * perim)

        used_fallback = False
        if leaked or int(filled_interior.sum()) < max(16, (bx2 - bx1) * (by2 - by1) // 3):
            filled_interior = _expand_open_bubble_fallback(traversable, bx1, by1, bx2, by2)
            used_fallback = True
        else:
            # Guard against flooding through a narrow neck into a second undetected lobe
            det_area = max(1, (bx2 - bx1) * (by2 - by1))
            if int(filled_interior.sum()) > det_area * 3.5:
                k_sz = max(9, min(21, min(bx2 - bx1, by2 - by1) // 3))
                if k_sz % 2 == 0:
                    k_sz += 1
                kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_sz, k_sz))
                opened = cv2.morphologyEx(filled_interior, cv2.MORPH_OPEN, kernel)
                n_op, op_lbls = cv2.connectedComponents(opened, connectivity=8)
                if n_op > 2:
                    hit = set(np.unique(op_lbls[by1:by2, bx1:bx2]).tolist()) - {0}
                    if hit:
                        kept = np.isin(op_lbls, list(hit)).astype(np.uint8)
                        restored = cv2.dilate(kept, kernel, iterations=1) & filled_interior
                        if int(restored.sum()) >= det_area:
                            filled_interior = restored

        # Verify closure: if flood-fill hit the local ROI boundary (e.g. a large speech bubble),
        # cast 4 cardinal rays on base_rgb from det.bbox edges up to 160px to confirm a real
        # enclosing bubble wall exists in at least 3 directions (not an open white background).
        is_closed_cand = interior_art_ratio < 0.08
        if is_closed_cand and (leaked or used_fallback):
            cx = (det.bbox.x + det.bbox.x2) // 2
            cy = (det.bbox.y + det.bbox.y2) // 2
            ray_lim = 160
            rays = (
                base_rgb[cy, max(0, det.bbox.x - ray_lim) : det.bbox.x],
                base_rgb[cy, det.bbox.x2 : min(im_w, det.bbox.x2 + ray_lim)],
                base_rgb[max(0, det.bbox.y - ray_lim) : det.bbox.y, cx],
                base_rgb[det.bbox.y2 : min(im_h, det.bbox.y2 + ray_lim), cx],
            )
            enclosed_dirs = 0
            for ray in rays:
                if len(ray) == 0:
                    continue
                ray_d = np.linalg.norm(ray.astype(np.float32) - target, axis=1)
                if np.any(ray_d > color_tolerance + 10.0):
                    enclosed_dirs += 1
            is_closed_cand = enclosed_dirs >= 3
        candidates.append(
            (
                det,
                bg_color,
                _luminance(bg_color) < 128.0,
                (rx1, ry1, rx2, ry2),
                filled_interior,
                is_closed_cand,
                interior_art_ratio,
            )
        )

    if not candidates:
        return {}

    # Pass 2: enforce strict mutual exclusion across all candidate bubbles via nearest-box Voronoi
    owner_id = np.zeros((im_h, im_w), dtype=np.int32)
    best_dist = np.full((im_h, im_w), np.inf, dtype=np.float32)
    second_dist = np.full((im_h, im_w), np.inf, dtype=np.float32)

    for idx, (det, _bg, _dark, (rx1, ry1, rx2, ry2), mask_local, _cl, _art) in enumerate(
        candidates, start=1
    ):
        claimed = mask_local > 0
        if not np.any(claimed):
            continue
        dist_local = _distance_to_bbox_map(ry2 - ry1, rx2 - rx1, det.bbox, rx1, ry1)
        cur_best = best_dist[ry1:ry2, rx1:rx2]
        cur_second = second_dist[ry1:ry2, rx1:rx2]
        cur_owner = owner_id[ry1:ry2, rx1:rx2]

        better = claimed & (dist_local < cur_best)
        between = claimed & (~better) & (dist_local < cur_second)

        # Demote old best to second_best where new candidate wins
        cur_second[better] = cur_best[better]
        cur_best[better] = dist_local[better]
        cur_owner[better] = idx
        cur_second[between] = dist_local[between]

    # Carve a neutral seam buffer between two competing bubbles claiming the same neck
    if seam_gap_px > 0.0:
        finite_both = np.isfinite(second_dist) & np.isfinite(best_dist)
        competed = np.zeros_like(finite_both)
        competed[finite_both] = (
            second_dist[finite_both] - best_dist[finite_both]
        ) < seam_gap_px
        owner_id[competed] = 0

    # Pass 3: extract each bubble's connected owned component around its own text box
    ownerships: dict[int, BubbleOwnership] = {}
    for idx, (
        det,
        bg_color,
        is_dark,
        (rx1, ry1, rx2, ry2),
        _mask_local,
        is_closed_cand,
        interior_art_ratio,
    ) in enumerate(candidates, start=1):
        owned_roi = (owner_id[ry1:ry2, rx1:rx2] == idx).astype(np.uint8)
        if not np.any(owned_roi):
            continue

        bx1 = max(0, det.bbox.x - rx1 - 4)
        by1 = max(0, det.bbox.y - ry1 - 2)
        bx2 = min(rx2 - rx1, det.bbox.x2 - rx1 + 4)
        by2 = min(ry2 - ry1, det.bbox.y2 - ry1 + 2)

        # Keep only the component overlapping det.bbox so stray disconnected fragments drop
        nc, clabels = cv2.connectedComponents(owned_roi, connectivity=8)
        seed = clabels[by1:by2, bx1:bx2]
        touching = [int(lbl) for lbl in np.unique(seed) if lbl > 0]
        if touching:
            main_lbl = max(touching, key=lambda lbl: int(np.sum(seed == lbl)))
            owned_roi = (clabels == main_lbl).astype(np.uint8)

        ys, xs = np.where(owned_roi > 0)
        if len(xs) < 16:
            continue

        ox1 = rx1 + int(xs.min())
        oy1 = ry1 + int(ys.min())
        ox2 = rx1 + int(xs.max()) + 1
        oy2 = ry1 + int(ys.max()) + 1
        cropped = owned_roi[oy1 - ry1 : oy2 - ry1, ox1 - rx1 : ox2 - rx1].copy()
        touches_img_edge = ox1 <= 2 or oy1 <= 2 or ox2 >= im_w - 2 or oy2 >= im_h - 2
        ownerships[det.id] = BubbleOwnership(
            box_id=det.id,
            bg_color=bg_color,
            is_dark=is_dark,
            bbox=BoundingBox(x=ox1, y=oy1, width=ox2 - ox1, height=oy2 - oy1),
            mask=cropped,
            is_closed=is_closed_cand and (not touches_img_edge),
            interior_art_ratio=interior_art_ratio,
        )

    return ownerships


class LocalBubbleDetector:
    """BubbleDetectorPort adapter using bounded flood-fill + Voronoi mutual exclusion."""

    def __init__(
        self,
        *,
        color_tolerance: float = 28.0,
        max_expand_px: int = 72,
        seam_gap_px: float = 4.0,
    ) -> None:
        self._color_tolerance = color_tolerance
        self._max_expand_px = max_expand_px
        self._seam_gap_px = seam_gap_px

    def detect_bubbles(
        self,
        image_bytes: bytes,
        text_boxes: tuple[DetectedBox, ...],
        text_mask_png_bytes: bytes | None = None,
    ) -> tuple[BubbleInstance, ...]:
        if not image_bytes or not text_boxes:
            return ()

        with Image.open(BytesIO(image_bytes)) as raw_im:
            oriented = ImageOps.exif_transpose(raw_im) or raw_im
            base_rgb = np.array(oriented.convert("RGB"), dtype=np.uint8)

        im_h, im_w = base_rgb.shape[:2]
        mask_arr: np.ndarray | None = None
        if text_mask_png_bytes:
            with Image.open(BytesIO(text_mask_png_bytes)) as mask_im:
                m = np.array(mask_im.convert("L"), dtype=np.uint8)
                if m.shape[:2] != (im_h, im_w):
                    m = cv2.resize(m, (im_w, im_h), interpolation=cv2.INTER_NEAREST)
                mask_arr = m

        ownerships = compute_disjoint_bubble_ownership(
            base_rgb,
            text_boxes,
            mask_arr,
            color_tolerance=self._color_tolerance,
            max_expand_px=self._max_expand_px,
            seam_gap_px=self._seam_gap_px,
        )

        instances: list[BubbleInstance] = []
        for det in text_boxes:
            own = ownerships.get(det.id)
            if own is None:
                continue
            ok, encoded = cv2.imencode(".png", (own.mask > 0).astype(np.uint8) * 255)
            artifact = (
                MaskArtifact(bbox=own.bbox, mask_png_bytes=encoded.tobytes())
                if ok
                else None
            )
            instances.append(
                BubbleInstance(
                    bubble_id=f"b{det.id}",
                    bbox=own.bbox,
                    mask=artifact,
                    is_dark=own.is_dark,
                    confidence=det.confidence,
                    is_closed=own.is_closed,
                    interior_art_ratio=own.interior_art_ratio,
                )
            )
        return tuple(instances)
