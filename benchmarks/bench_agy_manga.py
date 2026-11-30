"""Phase 0 benchmark: measure agy CLI latency, schema output, and quality on manga SoM pages."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

import jsonschema

ROOT_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT_DIR / "benchmarks" / "data"
RESULTS_DIR = ROOT_DIR / "benchmarks" / "results"
SCHEMA_PATH = ROOT_DIR / "schemas" / "manga_page_translation.schema.json"

MODEL = "gemini-3.8-flash-low"
EFFORT = "low"


def _build_prompt(
    image_path: Path,
    box_ids: list[int],
    *,
    summary: str = "",
    glossary: list[dict[str, str]] | None = None,
) -> str:
    glossary_text = json.dumps(glossary or [], ensure_ascii=False)
    summary_text = summary or "(Chưa có tóm tắt chương)"
    return (
        f"Bạn là biên dịch viên manga Nhật->Việt tự nhiên, giữ đúng xưng hô và cảm xúc nhân vật.\n"
        f"Hãy đọc file ảnh tại đường dẫn tuyệt đối: {image_path}\n"
        f"Ảnh có các khung được đánh số từ {box_ids[0]} đến {box_ids[-1]} theo thứ tự đọc manga.\n"
        f"Tóm tắt chương hiện tại: {summary_text}\n"
        f"Glossary bộ truyện: {glossary_text}\n"
        f"Yêu cầu:\n"
        f"- Chỉ dịch các box có ID {box_ids}, giữ đúng ID.\n"
        "- Ghi lại text tiếng Nhật gốc ngắn gọn vào `src` và bản dịch tiếng Việt mượt mà vào "
        "`vi`.\n"
        "- Cập nhật `summary` (1-2 câu tiếng Việt) và `glossary_updates` nếu có tên nhân vật/"
        "thuật ngữ mới.\n"
        "- Chỉ trả về JSON khớp schema, không thêm giải thích thừa."
    )


def _validate_payload(payload: Any, schema: dict[str, Any]) -> tuple[bool, str | None]:
    if not isinstance(payload, dict):
        return False, f"Expected dict, got {type(payload).__name__}"
    try:
        jsonschema.validate(instance=payload, schema=schema)
        return True, None
    except jsonschema.ValidationError as exc:
        return False, exc.message


def _extract_structured(result_obj: dict[str, Any]) -> tuple[Any, str]:
    if isinstance(result_obj.get("structured_output"), dict):
        return result_obj["structured_output"], "structured_output"
    raw_resp = (result_obj.get("response") or "").strip()
    if raw_resp.startswith("```"):
        lines = raw_resp.splitlines()
        if len(lines) >= 3:
            raw_resp = "\n".join(lines[1:-1]).strip()
    try:
        return json.loads(raw_resp), "parsed_response"
    except Exception:
        return None, "unparsed"


def run_single_shot(
    run_label: str,
    image_path: Path,
    box_ids: list[int],
    schema: dict[str, Any],
    *,
    summary: str = "",
    glossary: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    prompt = _build_prompt(image_path, box_ids, summary=summary, glossary=glossary)
    cmd = [
        "agy",
        "-p",
        prompt,
        "--model",
        MODEL,
        "--effort",
        EFFORT,
        "--disable-slash-commands",
        "--output-format",
        "json",
        "--json-schema",
        str(SCHEMA_PATH),
        "--add-dir",
        str(DATA_DIR),
        "--print-timeout",
        "120s",
    ]
    t0 = time.perf_counter()
    proc = subprocess.run(
        cmd,
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    wall_seconds = round(time.perf_counter() - t0, 3)

    parsed_stdout: dict[str, Any] = {}
    try:
        parsed_stdout = json.loads(proc.stdout)
    except Exception:
        parsed_stdout = {"raw_stdout": proc.stdout[:1000]}

    payload, payload_source = _extract_structured(parsed_stdout)
    schema_ok, schema_err = _validate_payload(payload, schema)

    return {
        "mode": "single_shot",
        "run_label": run_label,
        "exit_code": proc.returncode,
        "wall_seconds": wall_seconds,
        "cli_duration_seconds": parsed_stdout.get("duration_seconds"),
        "status": parsed_stdout.get("status"),
        "error": parsed_stdout.get("error"),
        "stderr_head": proc.stderr[:400].strip(),
        "usage": parsed_stdout.get("usage", {}),
        "payload_source": payload_source,
        "schema_valid": schema_ok,
        "schema_error": schema_err,
        "payload": payload,
    }


def _subtract_usage(curr: dict[str, Any], prev: dict[str, Any]) -> dict[str, int]:
    keys = ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens")
    return {k: int(curr.get(k, 0)) - int(prev.get(k, 0)) for k in keys}


def run_persistent_stream(
    turns: list[dict[str, Any]],
    schema: dict[str, Any],
) -> list[dict[str, Any]]:
    cmd = [
        "agy",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--model",
        MODEL,
        "--effort",
        EFFORT,
        "--disable-slash-commands",
        "--json-schema",
        str(SCHEMA_PATH),
        "--add-dir",
        str(DATA_DIR),
    ]
    proc = subprocess.Popen(
        cmd,
        cwd=str(ROOT_DIR),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None

    results: list[dict[str, Any]] = []
    prev_usage: dict[str, Any] = {}
    prev_cli_dur = 0.0
    rolling_summary = ""
    rolling_glossary: list[dict[str, str]] = []

    try:
        for idx, turn in enumerate(turns, start=1):
            prompt = _build_prompt(
                turn["image_path"],
                turn["box_ids"],
                summary=rolling_summary,
                glossary=rolling_glossary,
            )
            msg = {"event": "user", "message": {"content": prompt}}
            t0 = time.perf_counter()
            proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
            proc.stdin.flush()

            turn_events: list[str] = []
            turn_tools: list[str] = []
            result_obj: dict[str, Any] | None = None

            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                ev = json.loads(line)
                ev_type = ev.get("event")
                if ev_type:
                    turn_events.append(str(ev_type))
                if ev_type == "step_update":
                    su = ev.get("step_update", {})
                    if su.get("step_type") == "tool" and su.get("state") == "DONE":
                        turn_tools.append(str(su.get("tool_name")))
                elif ev_type == "result":
                    result_obj = ev.get("result", {})
                    break

            wall_seconds = round(time.perf_counter() - t0, 3)
            if result_obj is None:
                results.append(
                    {
                        "mode": "stream_json",
                        "run_label": f"turn_{idx}",
                        "wall_seconds": wall_seconds,
                        "status": "NO_RESULT",
                        "schema_valid": False,
                    }
                )
                break

            cum_usage = result_obj.get("usage", {})
            delta_usage = _subtract_usage(cum_usage, prev_usage)
            prev_usage = cum_usage

            cum_dur = float(result_obj.get("duration_seconds") or 0.0)
            delta_cli_dur = round(cum_dur - prev_cli_dur, 3)
            prev_cli_dur = cum_dur

            payload, payload_source = _extract_structured(result_obj)
            schema_ok, schema_err = _validate_payload(payload, schema)

            if isinstance(payload, dict):
                if payload.get("summary"):
                    rolling_summary = str(payload["summary"])
                for entry in payload.get("glossary_updates", []):
                    if isinstance(entry, dict) and entry.get("src"):
                        rolling_glossary.append(entry)

            results.append(
                {
                    "mode": "stream_json",
                    "run_label": f"turn_{idx}",
                    "wall_seconds": wall_seconds,
                    "cli_delta_seconds": delta_cli_dur,
                    "cli_cumulative_seconds": cum_dur,
                    "status": result_obj.get("status"),
                    "error": result_obj.get("error"),
                    "tools_called": turn_tools,
                    "delta_usage": delta_usage,
                    "cumulative_usage": cum_usage,
                    "payload_source": payload_source,
                    "schema_valid": schema_ok,
                    "schema_error": schema_err,
                    "payload": payload,
                }
            )
    finally:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()
        stderr_out = proc.stderr.read() if proc.stderr else ""
        exit_code = proc.wait(timeout=30)
        for item in results:
            item["process_exit_code"] = exit_code
            if stderr_out.strip():
                item["stderr_head"] = stderr_out.strip()[:400]

    return results


def _format_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Phase 0 Benchmark Report — `agy` CLI (`gemini-3.8-flash-low`, `--effort low`)",
        "",
        f"- **Model:** `{report['model']}` (`--effort {report['effort']}`)",
        "- **Schema:** `schemas/manga_page_translation.schema.json`",
        "",
        "## 1. Timing & Token Comparison",
        "",
        "| Mode / Run | Status | Wall (s) | CLI Delta (s) | Input Tok | Cached Tok "
        "| Output Tok | Thinking Tok | Schema OK | Source |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :--- |",
    ]

    for run in report["runs"]:
        usage = run.get("delta_usage") or run.get("usage") or {}
        cli_s = run.get("cli_delta_seconds", run.get("cli_duration_seconds"))
        lines.append(
            f"| {run['mode']} / {run['run_label']} | {run.get('status')} "
            f"| {run.get('wall_seconds')} | {cli_s} | {usage.get('input_tokens', '-')} "
            f"| {usage.get('cache_read_tokens', '-')} | {usage.get('output_tokens', '-')} "
            f"| {usage.get('thinking_tokens', '-')} "
            f"| {'YES' if run.get('schema_valid') else 'NO'} | {run.get('payload_source')} |"
        )

    lines.extend(["", "## 2. Sample Vietnamese Translations Observed", ""])
    for run in report["runs"]:
        lines.append(f"### {run['mode']} — {run['run_label']}")
        if run.get("error"):
            lines.append(f"- **Error:** `{run['error']}`")
        if run.get("stderr_head"):
            lines.append(f"- **Stderr:** `{run['stderr_head']}`")
        payload = run.get("payload")
        if isinstance(payload, dict):
            lines.append(f"- **Summary:** {payload.get('summary', '')}")
            for b in payload.get("boxes", []):
                bid, btype = b.get("id"), b.get("type")
                bsrc, bvi = b.get("src"), b.get("vi")
                lines.append(f"  - `[{bid}] ({btype})` `{bsrc}` -> **{bvi}**")
            if payload.get("glossary_updates"):
                gloss_json = json.dumps(payload["glossary_updates"], ensure_ascii=False)
                lines.append(f"- **Glossary updates:** `{gloss_json}`")
        lines.append("")

    return "\n".join(lines)


def main() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    p1 = DATA_DIR / "sample_page_01_som.jpg"
    p2 = DATA_DIR / "sample_page_02_som.jpg"

    runs: list[dict[str, Any]] = []
    print("Running Single-Shot Run 1 (cold)...", flush=True)
    r1 = run_single_shot("cold_page1", p1, [1, 2, 3, 4, 5, 6], schema)
    runs.append(r1)
    print(
        f"  -> status={r1['status']} wall={r1['wall_seconds']}s schema_ok={r1['schema_valid']}",
        flush=True,
    )

    print("Running Single-Shot Run 2 (page 2 with summary)...", flush=True)
    r1_payload = r1.get("payload") if isinstance(r1.get("payload"), dict) else {}
    prev_sum = r1_payload.get("summary", "")
    prev_gloss = r1_payload.get("glossary_updates", [])
    r2 = run_single_shot("page2", p2, [1, 2, 3, 4], schema, summary=prev_sum, glossary=prev_gloss)
    runs.append(r2)
    print(
        f"  -> status={r2['status']} wall={r2['wall_seconds']}s schema_ok={r2['schema_valid']}",
        flush=True,
    )

    print("Running Persistent stream-json (2 turns)...", flush=True)
    stream_runs = run_persistent_stream(
        [
            {"image_path": p1, "box_ids": [1, 2, 3, 4, 5, 6]},
            {"image_path": p2, "box_ids": [1, 2, 3, 4]},
        ],
        schema,
    )
    runs.extend(stream_runs)
    for sr in stream_runs:
        print(
            f"  -> {sr['run_label']}: status={sr.get('status')} wall={sr['wall_seconds']}s "
            f"schema_ok={sr['schema_valid']} source={sr.get('payload_source')}",
            flush=True,
        )

    report = {
        "model": MODEL,
        "effort": EFFORT,
        "runs": runs,
    }
    json_out = RESULTS_DIR / "phase0_benchmark.json"
    md_out = RESULTS_DIR / "phase0_benchmark.md"
    json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_out.write_text(_format_markdown(report), encoding="utf-8")
    print(f"Wrote {json_out} and {md_out}")


if __name__ == "__main__":
    main()
