"""Live benchmark for M17 ChromeLensOcrAdapter + M16 CTD/RegionFusion pipeline."""

from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

from nelmantrans.composition.container import resolve_default_model_path
from nelmantrans.domain.region_fusion import fuse_regions
from nelmantrans.infrastructure.detectors import ComicTextDetectorConfig, ComicTextDetectorOnnx
from nelmantrans.infrastructure.detectors.bubble_detector import LocalBubbleDetector
from nelmantrans.infrastructure.ocr.chrome_lens_ocr import ChromeLensOcrAdapter


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    samples = [
        (
            "hu_double_bubble",
            root / "docs" / "trash bin" / "Screenshot 2026-11-28 170639.png",
            "ltr",
        ),
        ("jp_vertical_sample", root / "benchmarks" / "data" / "sample_page_01.jpg", "rtl"),
    ]
    detector = ComicTextDetectorOnnx(
        ComicTextDetectorConfig(model_path=resolve_default_model_path(repo_root=root))
    )
    bubble_det = LocalBubbleDetector()

    table_rows: list[str] = [
        "# M17 Live Chrome Lens OCR Benchmark",
        "",
        (
            "| Page | Size | Regions | Lens Segments | Mapped Non-Empty | Lang |"
            " Detect (ms) | OCR (ms) |"
        ),
        "|---|---|---:|---:|---:|---|---:|---:|",
    ]
    detail_lines: list[str] = []
    ocr_times: list[float] = []

    with ChromeLensOcrAdapter() as ocr:
        for label, path, direction in samples:
            if not path.exists():
                continue
            data = path.read_bytes()
            t0 = time.perf_counter()
            det = detector.detect(data)
            bubbles = bubble_det.detect_bubbles(data, det.boxes, det.mask_png_bytes)
            regions = fuse_regions(det.boxes, bubbles, reading_direction=direction)
            det_ms = (time.perf_counter() - t0) * 1000.0

            t1 = time.perf_counter()
            ocr_res = ocr.recognize_page(data, regions, reading_direction=direction)
            ocr_ms = (time.perf_counter() - t1) * 1000.0
            ocr_times.append(ocr_ms)

            non_empty = sum(1 for r in ocr_res.regions if r.status == "ok" and r.raw_text.strip())
            table_rows.append(
                f"| `{label}` | {det.image_width}x{det.image_height} | {len(regions)} | "
                f"{len(ocr_res.raw_segments)} | {non_empty}/{len(regions)} | "
                f"`{ocr_res.detected_language}` | {det_ms:.0f} | {ocr_ms:.0f} |"
            )
            detail_lines.append("")
            detail_lines.append(f"### Sample OCR Regions — `{label}`")
            for r in ocr_res.regions:
                detail_lines.append(f"- `{r.region_id}` (`{r.status}`): `{r.raw_text}`")

    lines = [*table_rows, "", *detail_lines, ""]

    if ocr_times:
        lines.append(
            f"**Summary:** P50 OCR latency = **{statistics.median(ocr_times):.0f} ms**, "
            f"max = **{max(ocr_times):.0f} ms**, pure Python `httpx` + protobuf (0 Node runtime)."
        )

    out_path = root / "benchmarks" / "results" / "m17_lens_ocr_benchmark.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(f"Wrote {out_path}")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
