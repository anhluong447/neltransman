"""Pure domain logic mapping raw OCR segments onto DetectedRegions and ordering lines."""

from __future__ import annotations

import math
import unicodedata

from nelmantrans.domain.models import (
    BoundingBox,
    DetectedRegion,
    OcrSegment,
    RegionOcrResult,
)


def _intersection_area(a: BoundingBox, b: BoundingBox) -> int:
    ix1 = max(a.x, b.x)
    iy1 = max(a.y, b.y)
    ix2 = min(a.x2, b.x2)
    iy2 = min(a.y2, b.y2)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0
    return (ix2 - ix1) * (iy2 - iy1)


def _point_to_box_dist_sq(px: float, py: float, box: BoundingBox) -> float:
    dx = max(box.x - px, 0.0, px - box.x2)
    dy = max(box.y - py, 0.0, py - box.y2)
    return dx * dx + dy * dy


def _center_dist_sq(a: BoundingBox, b: BoundingBox) -> float:
    dx = a.center_x - b.center_x
    dy = a.center_y - b.center_y
    return dx * dx + dy * dy


def _is_cjk_char(ch: str) -> bool:
    if not ch:
        return False
    code = ord(ch)
    return (
        0x3000 <= code <= 0x30FF  # CJK punctuation, Hiragana, Katakana
        or 0x3400 <= code <= 0x4DBF  # CJK Ext A
        or 0x4E00 <= code <= 0x9FFF  # CJK Unified Ideographs
        or 0xF900 <= code <= 0xFAFF  # CJK Compatibility Ideographs
        or 0xFF00 <= code <= 0xFFEF  # Fullwidth forms
    )


def _looks_cjk(text: str) -> bool:
    cjk_count = sum(1 for ch in text if _is_cjk_char(ch))
    letter_count = sum(
        1 for ch in text if unicodedata.category(ch).startswith(("L", "N"))
    )
    if letter_count == 0:
        return False
    return (cjk_count / letter_count) >= 0.35


def _join_horizontal_lines(lines: list[list[OcrSegment]]) -> str:
    """Join horizontally ordered lines, cleanly merging Latin soft line-break hyphens."""
    line_texts: list[str] = []
    for line in lines:
        if not line:
            continue
        joined = line[0].text.strip()
        for seg in line[1:]:
            nxt = seg.text.strip()
            if not nxt:
                continue
            if joined and _is_cjk_char(joined[-1]) and _is_cjk_char(nxt[0]):
                joined += nxt
            else:
                joined += " " + nxt
        if joined:
            line_texts.append(joined)

    if not line_texts:
        return ""

    out = line_texts[0]
    for nxt in line_texts[1:]:
        # De-hyphenate wrapped Latin words like "VALA-" + "MILYEN" -> "VALAMILYEN"
        if (
            len(out) >= 2
            and out.endswith("-")
            and not out.endswith("--")
            and out[-2].isalpha()
            and not _is_cjk_char(out[-2])
            and nxt
            and nxt[0].isalpha()
            and not _is_cjk_char(nxt[0])
        ):
            out = out[:-1] + nxt
        elif _is_cjk_char(out[-1]) and _is_cjk_char(nxt[0]):
            out += nxt
        else:
            out += " " + nxt
    return " ".join(out.split()).strip()


def _join_vertical_columns(columns: list[list[OcrSegment]]) -> str:
    """Join vertically ordered columns (right-to-left columns, top-to-bottom within column)."""
    col_texts: list[str] = []
    for col in columns:
        if not col:
            continue
        part = col[0].text.strip()
        for seg in col[1:]:
            nxt = seg.text.strip()
            if not nxt:
                continue
            if part and _is_cjk_char(part[-1]) and _is_cjk_char(nxt[0]):
                part += nxt
            else:
                part += " " + nxt
        if part:
            col_texts.append(part)

    if not col_texts:
        return ""

    combined = col_texts[0]
    for nxt in col_texts[1:]:
        if _looks_cjk(combined) or _looks_cjk(nxt):
            combined += nxt
        else:
            combined += " " + nxt
    return " ".join(combined.split()).strip()


def _should_order_vertically(
    segments: list[OcrSegment],
    region: DetectedRegion,
) -> bool:
    """Determine if a region's OCR segments represent vertical (TTB, RTL columns) text."""
    if not segments:
        return region.is_vertical
    ttb_votes = sum(1 for s in segments if s.writing_direction == 2)
    if ttb_votes * 2 > len(segments):
        return True
    ltr_votes = sum(1 for s in segments if s.writing_direction == 0)
    # If Lens explicitly reports horizontal Latin/EU text, respect that even if bubble is tall
    if ltr_votes == len(segments):
        tall_segs = sum(1 for s in segments if s.bbox.height > s.bbox.width * 1.6)
        combined = "".join(s.text for s in segments)
        if tall_segs * 2 > len(segments) and _looks_cjk(combined):
            return True
        return False
    return region.is_vertical


def order_region_segments(
    segments: list[OcrSegment],
    region: DetectedRegion,
) -> tuple[str, tuple[OcrSegment, ...]]:
    """Sort segments inside a single region and assemble its clean reading-order text."""
    if not segments:
        return "", ()
    if len(segments) == 1:
        return segments[0].text.strip(), (segments[0],)

    if _should_order_vertically(segments, region):
        # Vertical manga text (Japanese / Chinese): group by X column, sort columns RTL,
        # and sort segments within each column top-to-bottom.
        by_x = sorted(segments, key=lambda s: (-s.bbox.center_x, s.bbox.center_y))
        columns: list[list[OcrSegment]] = []
        for seg in by_x:
            placed = False
            for col in columns:
                avg_cx = sum(item.bbox.center_x for item in col) / len(col)
                avg_w = sum(max(8, item.bbox.width) for item in col) / len(col)
                if abs(seg.bbox.center_x - avg_cx) <= max(avg_w, seg.bbox.width) * 0.65:
                    col.append(seg)
                    placed = True
                    break
            if not placed:
                columns.append([seg])
        columns.sort(
            key=lambda col: sum(item.bbox.center_x for item in col) / len(col),
            reverse=True,
        )
        for col in columns:
            col.sort(key=lambda s: s.bbox.center_y)
        ordered = tuple(seg for col in columns for seg in col)
        return _join_vertical_columns(columns), ordered

    # Horizontal text with dominant rotation compensation (adapted from lens_ocr.js)
    bucket_size = math.pi / 8.0
    buckets: dict[int, int] = {}
    for seg in segments:
        b = round(seg.rotation_rad / bucket_size)
        buckets[b] = buckets.get(b, 0) + 1
    dominant_bucket = max(buckets.items(), key=lambda kv: kv[1])[0]
    theta = dominant_bucket * bucket_size
    cos_t = math.cos(-theta)
    sin_t = math.sin(-theta)

    rotated: list[tuple[float, float, OcrSegment]] = []
    for seg in segments:
        cx, cy = seg.bbox.center_x, seg.bbox.center_y
        rx = cx * cos_t - cy * sin_t
        ry = cx * sin_t + cy * cos_t
        rotated.append((rx, ry, seg))

    rotated.sort(key=lambda item: (item[1], item[0]))

    lines: list[list[tuple[float, float, OcrSegment]]] = [[rotated[0]]]
    for item in rotated[1:]:
        prev = lines[-1][-1]
        h_avg = (prev[2].bbox.height + item[2].bbox.height) * 0.5
        if abs(item[1] - prev[1]) < max(6.0, h_avg * 0.55):
            lines[-1].append(item)
        else:
            lines.append([item])

    for line in lines:
        line.sort(key=lambda item: item[0])

    seg_lines = [[item[2] for item in line] for line in lines]
    ordered = tuple(seg for line in seg_lines for seg in line)
    return _join_horizontal_lines(seg_lines), ordered


def _assign_segment_to_region(
    seg: OcrSegment,
    regions: tuple[DetectedRegion, ...],
    *,
    margin_px: float = 4.0,
) -> str | None:
    """Return the best owning region_id for a segment, or None if outside all regions."""
    seg_area = max(1, seg.bbox.width * seg.bbox.height)
    cx, cy = seg.bbox.center_x, seg.bbox.center_y

    best_tier = -1
    best_score = -1e18
    best_id: str | None = None

    for reg in regions:
        pbox = reg.primary_bbox
        # Tier 3: segment overlaps region's text_boxes (highest precision)
        inter_text = sum(_intersection_area(seg.bbox, tb) for tb in reg.text_boxes)
        ratio_text = min(1.0, inter_text / float(seg_area))
        center_in_text = any(
            tb.x <= cx <= tb.x2 and tb.y <= cy <= tb.y2 for tb in reg.text_boxes
        )
        if center_in_text or ratio_text >= 0.25:
            dist_penalty = _center_dist_sq(seg.bbox, pbox) * 1e-6
            score = ratio_text * 2.0 + (1.0 if center_in_text else 0.0) - dist_penalty
            tier = 3
        elif reg.bubble_bbox is not None and (
            reg.bubble_bbox.x <= cx <= reg.bubble_bbox.x2
            and reg.bubble_bbox.y <= cy <= reg.bubble_bbox.y2
        ):
            # Tier 2: center strictly inside bubble_bbox AND close to text_boxes
            dist_sq = _point_to_box_dist_sq(cx, cy, pbox)
            if dist_sq > (margin_px * 3.0) ** 2 and ratio_text < 0.15:
                continue
            inter_bub = _intersection_area(seg.bbox, reg.bubble_bbox)
            ratio = min(1.0, inter_bub / float(seg_area))
            score = ratio - dist_sq * 1e-4
            tier = 2
        else:
            # Tier 1: tight proximity margin around text_boxes (handles slightly clipped CTD boxes
            # without sucking in external SFX like Japanese sound effects next to bubble edges)
            dist_sq = _point_to_box_dist_sq(cx, cy, pbox)
            if dist_sq > margin_px * margin_px:
                continue
            score = -dist_sq
            tier = 1

        if tier > best_tier or (tier == best_tier and score > best_score):
            best_tier = tier
            best_score = score
            best_id = reg.region_id

    return best_id


def map_segments_to_regions(
    segments: tuple[OcrSegment, ...],
    regions: tuple[DetectedRegion, ...],
    *,
    detected_language: str = "",
    margin_px: float = 4.0,
) -> tuple[RegionOcrResult, ...]:
    """Assign each page OCR segment to at most one DetectedRegion and assemble text."""
    if not regions:
        return ()

    buckets: dict[str, list[OcrSegment]] = {r.region_id: [] for r in regions}
    for seg in segments:
        if not seg.text.strip():
            continue
        owner = _assign_segment_to_region(seg, regions, margin_px=margin_px)
        if owner is not None:
            buckets[owner].append(seg)

    results: list[RegionOcrResult] = []
    for reg in sorted(regions, key=lambda r: r.reading_order):
        assigned = buckets.get(reg.region_id, [])
        if not assigned:
            results.append(
                RegionOcrResult(
                    region_id=reg.region_id,
                    raw_text="",
                    detected_language=detected_language,
                    status="empty",
                    segments=(),
                )
            )
            continue
        raw_text, ordered_segs = order_region_segments(assigned, reg)
        results.append(
            RegionOcrResult(
                region_id=reg.region_id,
                raw_text=raw_text,
                detected_language=detected_language,
                status="ok" if raw_text else "empty",
                segments=ordered_segs,
            )
        )
    return tuple(results)


def _is_meaningful_rescue_text(text: str) -> bool:
    """Reject isolated page numbers or single stray punctuation when rescuing unmapped OCR."""
    clean = " ".join(text.strip().split())
    if not clean:
        return False
    # Ignore pure page numbers (e.g. "1", "12", "288")
    if clean.isdigit():
        return False
    letters = sum(1 for ch in clean if unicodedata.category(ch).startswith("L"))
    if letters >= 2:
        return True
    # Allow short expressive exclamations like "!" / "!!" / "!?" / "…" only if >= 2 chars
    return len(clean) >= 2 and any(ch in "!?！？" for ch in clean)


def find_unmapped_ocr_clusters(
    segments: tuple[OcrSegment, ...],
    regions: tuple[DetectedRegion, ...],
    *,
    page_size: tuple[int, int] | None = None,
    margin_px: float = 6.0,
) -> tuple[tuple[BoundingBox, str], ...]:
    """Group OCR segments unassigned to any DetectedRegion into candidate rescue boxes.

    Pure domain geometry (no OpenCV dependency); caller validates closed-bubble ownership
    before promoting candidates so open artwork/SFX/margin credits are never touched.
    """
    unmapped: list[OcrSegment] = []
    im_w, im_h = page_size if page_size is not None else (0, 0)
    for seg in segments:
        txt = seg.text.strip()
        if not txt:
            continue
        if regions and _assign_segment_to_region(seg, regions, margin_px=margin_px) is not None:
            continue
        bb = seg.bbox
        if bb.width < 8 and bb.height < 8:
            continue
        if im_h > 0 and (bb.y < int(im_h * 0.04) or bb.y2 > int(im_h * 0.95)):
            continue
        # Skip fragments hugging an already-detected text box closely so we never spawn
        # single-word micro-boxes inside the same narration block.
        if regions and any(
            _point_to_box_dist_sq(bb.center_x, bb.center_y, reg.primary_bbox) <= 14.0 * 14.0
            for reg in regions
        ):
            continue
        unmapped.append(seg)

    if not unmapped:
        return ()

    parent = list(range(len(unmapped)))

    def _find(a: int, _p: list[int] = parent) -> int:
        while _p[a] != a:
            _p[a] = _p[_p[a]]
            a = _p[a]
        return a

    for i in range(len(unmapped)):
        bi = unmapped[i].bbox
        for j in range(i + 1, len(unmapped)):
            bj = unmapped[j].bbox
            gx = max(0, max(bi.x - bj.x2, bj.x - bi.x2))
            gy = max(0, max(bi.y - bj.y2, bj.y - bi.y2))
            if gx <= 18 and gy <= 20:
                ra, rb = _find(i), _find(j)
                if ra != rb:
                    parent[ra] = rb

    groups: dict[int, list[OcrSegment]] = {}
    for idx, seg in enumerate(unmapped):
        groups.setdefault(_find(idx), []).append(seg)

    clusters: list[tuple[BoundingBox, str]] = []
    for segs in groups.values():
        x1 = min(s.bbox.x for s in segs)
        y1 = min(s.bbox.y for s in segs)
        x2 = max(s.bbox.x2 for s in segs)
        y2 = max(s.bbox.y2 for s in segs)
        if im_w > 0 and im_h > 0:
            x1 = max(0, x1 - 3)
            y1 = max(0, y1 - 3)
            x2 = min(im_w, x2 + 3)
            y2 = min(im_h, y2 + 3)
        bw, bh = x2 - x1, y2 - y1
        if bw < 14 or bh < 12:
            continue
        bb = BoundingBox(x=x1, y=y1, width=bw, height=bh)
        dummy_reg = DetectedRegion(
            region_id="rescue",
            reading_order=0,
            text_boxes=(bb,),
            is_vertical=bh >= bw * 1.1,
        )
        text, _ = order_region_segments(segs, dummy_reg)
        if not _is_meaningful_rescue_text(text):
            continue
        clusters.append((bb, text))

    clusters.sort(key=lambda item: (item[0].y, item[0].x))
    return tuple(clusters)
