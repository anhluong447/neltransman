"""M19 end-to-end live benchmark: Chrome Lens OCR + Gemini API Rotation vs Cache Replay."""

from __future__ import annotations

import statistics
import sys
import tempfile
import time
from pathlib import Path

from nelmantrans.application.dtos import PageInput
from nelmantrans.application.use_cases import TranslatePageUseCase
from nelmantrans.composition.container import resolve_default_model_path
from nelmantrans.composition.env_loader import load_gemini_env
from nelmantrans.infrastructure.detectors import (
    ComicTextDetectorConfig,
    ComicTextDetectorOnnx,
    FileSomAnnotator,
)
from nelmantrans.infrastructure.ocr import ChromeLensOcrAdapter
from nelmantrans.infrastructure.renderers import OpenCvPillowRenderer
from nelmantrans.infrastructure.storage import SqliteMangaRepository
from nelmantrans.infrastructure.translators import (
    AgyCliTranslator,
    AgyTranslatorConfig,
    GeminiApiConfig,
    GeminiApiTranslator,
)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    root = Path(__file__).resolve().parents[1]
    env_cfg = load_gemini_env(repo_root=root)
    if not env_cfg.api_keys:
        raise RuntimeError("No GEMINI_API_KEYS configured in .env")

    samples = [
        (
            "hu_apothecary",
            root / "docs" / "trash bin" / "Screenshot 2026-11-28 170639.png",
            "hu",
            "ltr",
        ),
        (
            "jp_vertical",
            root / "benchmarks" / "data" / "sample_page_01.jpg",
            "ja",
            "rtl",
        ),
    ]

    out_img_dir = Path(
        r"C:\Users\Anh Luong\.gemini\antigravity-cli\brain"
        r"\ab8d191a-4449-4a28-91e5-4dc8c30d4372\scratch"
    )
    out_img_dir.mkdir(parents=True, exist_ok=True)

    rows: list[str] = [
        "# M19 End-to-End Live Benchmark — Chrome Lens OCR + Gemini API (Key Rotation)",
        "",
        f"- **Configured Gemini keys:** `{len(env_cfg.api_keys)}` "
        f"(loaded from `{env_cfg.source}`, masked only)",
        f"- **Models priority:** `{', '.join(env_cfg.models_priority)}`",
        (
            "- **Default backend policy:** `agy_cli` remains default; "
            "`ocr_gemini_api` is opt-in via Settings."
        ),
        "",
        "| Page | Lang | Regions | Cold E2E (ms) | Cache Hit (ms) | Model Used | Status |",
        "|---|---|---:|---:|---:|---|---|",
    ]
    details: list[str] = []
    cold_times: list[float] = []
    warm_times: list[float] = []

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        repo = SqliteMangaRepository(tmp_path / "bench.db")
        detector = ComicTextDetectorOnnx(
            ComicTextDetectorConfig(model_path=resolve_default_model_path(repo_root=root))
        )
        som = FileSomAnnotator(tmp_path / "work")
        agy = AgyCliTranslator(AgyTranslatorConfig(work_dir=tmp_path / "work"))
        ocr = ChromeLensOcrAdapter()
        gemini = GeminiApiTranslator(
            GeminiApiConfig(
                base_url=env_cfg.base_url,
                api_keys=env_cfg.api_keys,
                models_priority=env_cfg.models_priority,
                active_key_index=env_cfg.active_key_index,
            )
        )
        renderer = OpenCvPillowRenderer()
        uc = TranslatePageUseCase(
            detector=detector,
            som_annotator=som,
            translator=agy,
            renderer=renderer,
            translation_cache=repo,
            glossary_repo=repo,
            detection_cache=repo,
            ocr_port=ocr,
            ocr_cache=repo,
            text_translator=gemini,
            backend_provider=lambda: "ocr_gemini_api",
        )
        try:
            for idx, (label, path, lang, direction) in enumerate(samples):
                if not path.exists():
                    continue
                img_bytes = path.read_bytes()
                page = PageInput(
                    series_id="bench",
                    series_title="Benchmark Manga",
                    chapter_id="ch_bench",
                    chapter_label="Ch 1",
                    page_index=idx,
                    image_bytes=img_bytes,
                    source_language=lang,
                    reading_direction=direction,
                )
                t0 = time.perf_counter()
                cold = uc.execute(page)
                cold_ms = (time.perf_counter() - t0) * 1000.0
                cold_times.append(cold_ms)

                t1 = time.perf_counter()
                warm = uc.execute(page)
                warm_ms = (time.perf_counter() - t1) * 1000.0
                warm_times.append(warm_ms)
                if cold.translation.status == "complete":
                    assert warm.from_cache is True

                (out_img_dir / f"m19_live_e2e_{label}.png").write_bytes(
                    cold.rendered_image_bytes
                )
                cache_col = f"{warm_ms:.0f} ({'hit' if warm.from_cache else 'partial-rerun'})"
                rows.append(
                    f"| `{label}` | `{lang}` | {len(cold.translation.boxes)}/"
                    f"{len(cold.detection.boxes)} | {cold_ms:.0f} | {cache_col} | "
                    f"`{cold.translation.model_used}` | `{cold.translation.status}` |"
                )
                details.append("")
                details.append(f"### Live Vietnamese Sample — `{label}`")
                for b in cold.translation.boxes[:8]:
                    details.append(f"- `[{b.id}]` `{b.src}` -> **{b.vi}**")
        finally:
            ocr.close()
            gemini.close()
            agy.close()
            repo.close()

    lines = [
        *rows,
        "",
        f"**Cold E2E P50:** **{statistics.median(cold_times):.0f} ms** | "
        f"**Cache-hit P50:** **{statistics.median(warm_times):.0f} ms**",
        *details,
        "",
    ]
    out_md = root / "benchmarks" / "results" / "m19_backend_comparison.md"
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {out_md}")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
