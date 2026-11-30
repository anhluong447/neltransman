"""Contract tests for AgyCliTranslator using a fake NDJSON stream-json subprocess."""

from __future__ import annotations

import sys
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

from nelmantrans.domain.models import (
    BatchTranslationItem,
    BoundingBox,
    DetectedBox,
    PageTranslationResult,
    TextBoxType,
    TranslatedBox,
    TranslationContext,
)
from nelmantrans.infrastructure.translators import agy_cli_translator
from nelmantrans.infrastructure.translators.agy_cli_translator import (
    AgyCliTranslator,
    AgyTranslatorConfig,
)

FAKE_AGY_SCRIPT = """
import json
import os
import sys
import time

if hasattr(sys.stdin, "reconfigure"):
    sys.stdin.reconfigure(encoding="utf-8")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# Consume CLI args; fail/behave according to FAKE_AGY_MODE
mode = os.environ.get("FAKE_AGY_MODE", "normal")
pid = os.getpid()

if mode == "no_stdin":
    with open(os.environ["FAKE_AGY_MARKER"], "w", encoding="utf-8") as f:
        f.write("started")
    time.sleep(4.0)
    sys.exit(0)

print(json.dumps({"event": "init", "init": {"pid": pid}}), flush=True)

turn = 0
cum_in = 0
cum_out = 0
cum_cache = 0
cum_dur = 0.0

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    turn += 1
    msg = json.loads(line)
    prompt = msg["message"]["content"]

    if mode == "slow_turn":
        with open(os.environ["FAKE_AGY_MARKER"], "a", encoding="utf-8") as f:
            f.write("turn" + chr(10))
        time.sleep(2.5)
        print(json.dumps({"event": "result", "result": {"status": "SUCCESS"}}), flush=True)
        continue

    if mode == "hang_first" and turn == 1:
        mode = "normal"
        # Wait until killed or beyond test timeout
        time.sleep(5.0)
        continue

    if mode == "crash_once_file":
        marker = os.environ["FAKE_AGY_MARKER"]
        if not os.path.exists(marker):
            with open(marker, "w", encoding="utf-8") as f:
                f.write("crashed")
            sys.exit(1)

    cum_in += 1000 if turn == 1 else 250
    cum_cache += 500 if turn == 1 else 1500
    cum_out += 120
    cum_dur += 1.25

    if mode == "text_fence_fallback":
        inner_json = json.dumps(
            {
                "boxes": [{"id": 1, "type": "sfx", "src": "ドン", "vi": "*RẦM!*"}],
                "summary": "Tóm tắt fallback",
                "glossary_updates": [],
            },
            ensure_ascii=False,
        )
        result = {
            "status": "SUCCESS",
            "duration_seconds": cum_dur,
            "num_turns": turn,
            "response": f"```json\\n{inner_json}\\n```",
            "usage": {
                "input_tokens": cum_in,
                "output_tokens": cum_out,
                "thinking_tokens": 0,
                "cache_read_tokens": cum_cache,
                "total_tokens": cum_in + cum_out,
            },
        }
    else:
        result = {
            "status": "SUCCESS",
            "duration_seconds": cum_dur,
            "num_turns": turn,
            "response": "",
            "structured_output": {
                "boxes": [
                    {
                        "id": 1,
                        "type": "dialogue",
                        "src": f"原文-{pid}-{turn}",
                        "vi": f"Bản dịch {pid}-{turn}",
                    }
                ],
                "summary": f"Trang {turn}",
                "glossary_updates": [
                    {"src": "麻美", "vi": "Asami", "category": "character", "note": "Chị"}
                ],
            },
            "usage": {
                "input_tokens": cum_in,
                "output_tokens": cum_out,
                "thinking_tokens": 0,
                "cache_read_tokens": cum_cache,
                "total_tokens": cum_in + cum_out,
            },
        }
    print(json.dumps({"event": "result", "result": result}, ensure_ascii=False), flush=True)
"""


def _make_sample_inputs(
    tmp_path: Path,
) -> tuple[Path, Path, tuple[DetectedBox, ...], TranslationContext]:
    fake_cli = tmp_path / "fake_agy.py"
    fake_cli.write_text(FAKE_AGY_SCRIPT, encoding="utf-8")
    img = tmp_path / "page.jpg"
    img.write_bytes(b"fake-jpeg")
    boxes = (DetectedBox(id=1, bbox=BoundingBox(10, 10, 100, 100), box_type=TextBoxType.DIALOGUE),)
    ctx = TranslationContext(
        series_id="s1",
        series_title="Test Manga",
        chapter_id="c1",
        chapter_label="Ch. 1",
        page_index=0,
    )
    return fake_cli, img, boxes, ctx


def test_persistent_stream_deltas_and_session_reset(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "normal")
    fake_cli, img, boxes, ctx = _make_sample_inputs(tmp_path)

    cfg = AgyTranslatorConfig(
        work_dir=tmp_path,
        max_turns_per_session=2,
        turn_timeout_seconds=5.0,
        command=(sys.executable, str(fake_cli)),
    )

    with AgyCliTranslator(cfg) as translator:
        res1 = translator.translate_page(str(img), boxes, ctx, "hash1")
        m1 = translator.last_metrics
        assert m1 is not None
        assert m1.turn_in_session == 1
        assert m1.input_tokens == 1000
        assert m1.cached_tokens == 500
        assert m1.session_reset_triggered is False

        res2 = translator.translate_page(str(img), boxes, ctx, "hash2")
        m2 = translator.last_metrics
        assert m2 is not None
        assert m2.turn_in_session == 2
        assert m2.input_tokens == 250
        assert m2.cached_tokens == 1500
        assert m2.cli_delta_seconds == 1.25
        assert m2.session_reset_triggered is False

        # Turn 3 triggers automatic session reset (new process pid, turn_in_session resets to 1)
        res3 = translator.translate_page(str(img), boxes, ctx, "hash3")
        m3 = translator.last_metrics
        assert m3 is not None
        assert m3.turn_in_session == 1
        assert m3.session_reset_triggered is True
        pid1 = res1.boxes[0].vi.rsplit("-", 1)[0]
        pid2 = res2.boxes[0].vi.rsplit("-", 1)[0]
        pid3 = res3.boxes[0].vi.rsplit("-", 1)[0]
        assert pid2 == pid1  # Same persistent worker PID
        assert pid3 != pid1  # Fresh worker PID after session reset


def test_auto_restart_after_crash_and_model_routing(tmp_path: Path, monkeypatch) -> None:
    marker = tmp_path / "crashed_once.flag"
    monkeypatch.setenv("FAKE_AGY_MODE", "crash_once_file")
    monkeypatch.setenv("FAKE_AGY_MARKER", str(marker))
    fake_cli, img, boxes, ctx = _make_sample_inputs(tmp_path)

    # Also test staging an image located OUTSIDE work_dir
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_img = outside_dir / "external_page.jpg"
    outside_img.write_bytes(b"fake-external")

    work_dir = tmp_path / "work"
    work_dir.mkdir()

    cfg = AgyTranslatorConfig(
        work_dir=work_dir,
        turn_timeout_seconds=5.0,
        command=(sys.executable, str(fake_cli)),
    )

    with AgyCliTranslator(cfg) as translator:
        res_live = translator.translate_page(str(outside_img), boxes, ctx, "h_live")
        assert marker.exists()
        assert res_live.warnings == ()
        assert res_live.model_used == cfg.live_model
        # Staged copy cleaned up automatically
        assert list(work_dir.glob("som_*")) == []

        res_hq = translator.translate_page(str(img), boxes, ctx, "h_hq", high_quality=True)
        assert res_hq.model_used == cfg.hq_model


def test_text_fence_fallback_and_timeout_recovery(tmp_path: Path, monkeypatch) -> None:
    from nelmantrans.infrastructure.diagnostics import start_diagnostics

    monkeypatch.setenv("FAKE_AGY_MODE", "text_fence_fallback")
    fake_cli, img, boxes, ctx = _make_sample_inputs(tmp_path)

    cfg = AgyTranslatorConfig(
        work_dir=tmp_path,
        turn_timeout_seconds=0.5,
        command=(sys.executable, str(fake_cli)),
    )

    with (
        start_diagnostics(tmp_path / "logs", "DEBUG") as runtime,
        AgyCliTranslator(cfg) as translator,
    ):
        res = translator.translate_page(str(img), boxes, ctx, "h_fence")
        assert res.boxes[0].box_type == TextBoxType.SFX
        assert res.boxes[0].vi == "RẦM!"

        # Simulate timeout -> fails cleanly without crashing caller
        monkeypatch.setenv("FAKE_AGY_MODE", "hang_first")
        translator.close()
        res_timeout = translator.translate_page(str(img), boxes, ctx, "h_timeout")
        assert res_timeout.boxes == ()
        assert res_timeout.warnings
        assert runtime.flush()
        rows = runtime.read_since(0).records
        assert {
            row.context["outcome"] for row in rows
            if row.event == "agy.turn.failed" and row.context["reason"] == "timeout"
        } == {"retry", "fallback"}
        assert any(
            row.context.get("selection") == "text"
            for row in rows if row.event == "agy.turn.finished"
        )
        assert "RẦM" not in (runtime.session_dir / "nelmantrans.jsonl").read_text(encoding="utf-8")


@pytest.mark.parametrize("batch", [False, True])
def test_cancelling_turn_discards_worker_without_retry(tmp_path: Path, monkeypatch, batch) -> None:
    marker = tmp_path / "turns"
    monkeypatch.setenv("FAKE_AGY_MODE", "slow_turn")
    monkeypatch.setenv("FAKE_AGY_MARKER", str(marker))
    fake_cli, img, boxes, ctx = _make_sample_inputs(tmp_path)
    cfg = AgyTranslatorConfig(
        work_dir=tmp_path, turn_timeout_seconds=30, command=(sys.executable, str(fake_cli)),
    )
    cancelled = Event()
    cancel_ctx = replace(ctx, is_cancelled=cancelled.is_set)
    with AgyCliTranslator(cfg) as translator, ThreadPoolExecutor(max_workers=1) as executor:
        if batch:
            items = tuple(BatchTranslationItem(i, f"hash{i}", str(img), boxes) for i in range(2))
            future = executor.submit(translator.translate_batch, items, cancel_ctx)
        else:
            future = executor.submit(translator.translate_page, str(img), boxes, cancel_ctx, "hash")
        deadline = monotonic() + 3
        while not marker.exists() and monotonic() < deadline:
            sleep(0.01)
        assert marker.exists()
        cancelled.set()
        with pytest.raises(CancelledError):
            future.result(timeout=2)
        assert marker.read_text(encoding="utf-8").splitlines() == ["turn"]

        monkeypatch.setenv("FAKE_AGY_MODE", "normal")
        assert translator.translate_page(str(img), boxes, ctx, "next").boxes


def test_batch_keeps_successes_when_one_single_page_fallback_raises(tmp_path, monkeypatch) -> None:
    fake_cli, img, boxes, ctx = _make_sample_inputs(tmp_path)
    cfg = AgyTranslatorConfig(work_dir=tmp_path, command=(sys.executable, str(fake_cli)))
    items = tuple(BatchTranslationItem(i, f"hash{i}", str(img), boxes) for i in range(1, 4))
    usage = dict.fromkeys(
        ("input_tokens", "cache_read_tokens", "output_tokens", "thinking_tokens"), 0,
    )
    response = {
        "structured_output": {
            "pages": [{"page_index": 1, "boxes": [
                {"id": 1, "type": "dialogue", "src": "a", "vi": "b"},
            ]}],
            "chapter_summary": "",
            "glossary_updates": [],
        },
    }
    worker = SimpleNamespace(
        turns_completed=1, send_turn=lambda *args, **kwargs: (response, usage, 1.0, 1.0),
    )
    retried = []

    def fallback(path, boxes, context, page_hash, **kwargs):
        retried.append(context.page_index)
        if context.page_index == 2:
            raise RuntimeError("worker startup failed")
        return PageTranslationResult(page_hash, (TranslatedBox(1, TextBoxType.DIALOGUE, "c", "d"),))

    with AgyCliTranslator(cfg) as translator:
        monkeypatch.setattr(
            translator, "_get_or_reset_worker", lambda *args, **kwargs: (worker, True),
        )
        monkeypatch.setattr(translator, "translate_page", fallback)
        results = translator.translate_batch(items, ctx)

    assert retried == [2, 3]
    assert results[1].boxes[0].vi == "b"
    assert results[2].warnings and not results[2].boxes
    assert results[3].boxes[0].vi == "d"


@pytest.mark.parametrize("cancel", [False, True])
def test_prompt_write_respects_turn_deadline_and_cancellation(
    tmp_path, monkeypatch, cancel,
) -> None:
    marker = tmp_path / "worker_started"
    monkeypatch.setenv("FAKE_AGY_MODE", "no_stdin")
    monkeypatch.setenv("FAKE_AGY_MARKER", str(marker))
    monkeypatch.setattr(
        agy_cli_translator, "build_manga_translation_prompt", lambda **kw: "a" * 1_000_000,
    )
    fake_cli, img, boxes, ctx = _make_sample_inputs(tmp_path)
    cfg = AgyTranslatorConfig(
        work_dir=tmp_path, turn_timeout_seconds=20 if cancel else 0.4,
        command=(sys.executable, str(fake_cli)),
    )
    cancelled = Event()
    if cancel:
        ctx = replace(ctx, is_cancelled=cancelled.is_set)
    with AgyCliTranslator(cfg) as translator, ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(translator.translate_page, str(img), boxes, ctx, "hash")
        if cancel:
            deadline = monotonic() + 3
            while not marker.exists() and monotonic() < deadline:
                sleep(0.01)
            assert marker.exists()
            cancelled.set()
            with pytest.raises(CancelledError):
                future.result(timeout=2)
        else:
            result = future.result(timeout=3)
            assert result.warnings and "timed out" in result.warnings[0]
