"""Antigravity CLI (agy) persistent stream-json adapter implementing PageTranslatorPort."""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import CancelledError
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from nelmantrans.domain.glossary import select_relevant_glossary
from nelmantrans.domain.models import (
    BatchTranslationItem,
    DetectedBox,
    PageTranslationResult,
    TranslationContext,
)
from nelmantrans.domain.validation import parse_batch_translation_payload, parse_translation_payload
from nelmantrans.infrastructure.diagnostics.records import log_event
from nelmantrans.resources import get_batch_translation_schema_path, get_translation_schema_path

_DEFAULT_SCHEMA_PATH = get_translation_schema_path()
_DEFAULT_BATCH_SCHEMA_PATH = get_batch_translation_schema_path()
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class AgyTranslatorConfig:
    """Configuration for the persistent agy CLI translation adapter."""

    live_model: str = "gemini-3.8-flash-low"
    live_effort: str = "low"
    hq_model: str = "gemini-4-neon-medium"
    hq_effort: str = "medium"
    schema_path: Path = _DEFAULT_SCHEMA_PATH
    batch_schema_path: Path = _DEFAULT_BATCH_SCHEMA_PATH
    work_dir: Path | None = None
    max_turns_per_session: int = 12
    turn_timeout_seconds: float = 90.0
    command: tuple[str, ...] = ("agy",)


@dataclass(frozen=True)
class TurnMetrics:
    """Per-turn telemetry captured from the stream-json worker."""

    model: str
    effort: str
    wall_seconds: float
    cli_delta_seconds: float
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    thinking_tokens: int
    turn_in_session: int
    session_reset_triggered: bool


def _subtract_usage(curr: dict[str, Any], prev: dict[str, Any]) -> dict[str, int]:
    keys = ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens")
    return {k: int(curr.get(k, 0) or 0) - int(prev.get(k, 0) or 0) for k in keys}


class _StreamWorker:
    """Manages a single long-lived agy stream-json subprocess."""

    def __init__(
        self,
        *,
        command: tuple[str, ...],
        model: str,
        effort: str,
        schema_path: Path,
        allowed_dir: Path,
    ) -> None:
        self.model = model
        self.effort = effort
        self.turns_completed = 0
        self._prev_usage: dict[str, Any] = {}
        self._prev_cli_duration = 0.0
        self._line_queue: queue.Queue[str | None] = queue.Queue()
        self._stderr_count = 0
        self._stdout_count = 0

        cmd = [
            *command,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--model",
            model,
            "--effort",
            effort,
            "--disable-slash-commands",
            "--json-schema",
            str(schema_path),
            "--add-dir",
            str(allowed_dir),
        ]
        child_env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        self._proc = subprocess.Popen(
            cmd,
            cwd=str(allowed_dir),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
            # Windowed (frozen) builds would otherwise flash a console window per worker.
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        self._stdout_thread = threading.Thread(target=self._pump_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._pump_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _pump_stdout(self) -> None:
        assert self._proc.stdout is not None
        try:
            for line in self._proc.stdout:
                self._stdout_count += 1
                self._line_queue.put(line)
        finally:
            self._line_queue.put(None)

    def _pump_stderr(self) -> None:
        assert self._proc.stderr is not None
        for _line in self._proc.stderr:
            self._stderr_count += 1

    def diagnostics(self) -> dict[str, int | None]:
        return {
            "stdout_lines": self._stdout_count,
            "stderr_lines": self._stderr_count,
            "exit_code": self._proc.poll(),
        }

    @property
    def is_alive(self) -> bool:
        return self._proc.poll() is None

    def send_turn(
        self, prompt: str, *, timeout_seconds: float,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> tuple[dict[str, Any], dict[str, int], float, float]:
        if is_cancelled is not None and is_cancelled():
            raise CancelledError()
        stdin = self._proc.stdin
        if not self.is_alive or stdin is None:
            raise RuntimeError("agy stream worker is not running")

        t0 = time.perf_counter()
        deadline = time.monotonic() + timeout_seconds

        def receive[T](events: queue.Queue[T]) -> T:
            while True:
                if is_cancelled is not None and is_cancelled():
                    raise CancelledError()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"agy turn timed out after {timeout_seconds:.1f}s")
                try:
                    return events.get(
                        timeout=min(remaining, 0.1) if is_cancelled is not None else remaining
                    )
                except queue.Empty:
                    continue

        write_done: queue.Queue[Exception | None] = queue.Queue(maxsize=1)

        def write_prompt() -> None:
            try:
                payload = {"event": "user", "message": {"content": prompt}}
                stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                stdin.flush()
            except Exception as exc:
                write_done.put(exc)
            else:
                write_done.put(None)

        threading.Thread(target=write_prompt, name="agy_prompt_writer", daemon=True).start()
        write_error = receive(write_done)
        if write_error is not None:
            raise RuntimeError("Failed writing prompt to agy stdin") from write_error

        while True:
            raw_line = receive(self._line_queue)

            if raw_line is None:
                raise RuntimeError(
                    f"agy stream ended before emitting result (rc={self._proc.poll()}, "
                    f"stderr_lines={self._stderr_count})"
                )

            stripped = raw_line.strip()
            if not stripped:
                continue

            try:
                event = json.loads(stripped)
            except json.JSONDecodeError:
                continue

            if event.get("event") == "result":
                result_obj = event.get("result") or {}
                break

        wall_seconds = round(time.perf_counter() - t0, 3)
        status = result_obj.get("status")
        if status != "SUCCESS":
            err_msg = result_obj.get("error") or f"status={status}"
            raise RuntimeError(f"agy turn failed: {err_msg}")

        cum_usage = result_obj.get("usage") or {}
        delta_usage = _subtract_usage(cum_usage, self._prev_usage)
        self._prev_usage = cum_usage

        cum_dur = float(result_obj.get("duration_seconds") or 0.0)
        delta_cli = round(max(0.0, cum_dur - self._prev_cli_duration), 3)
        self._prev_cli_duration = cum_dur

        self.turns_completed += 1
        return result_obj, delta_usage, wall_seconds, delta_cli

    def close(self, *, abort: bool = False) -> None:
        if abort and self._proc.poll() is None:
            try:
                self._proc.kill()
            except OSError:
                pass
        try:
            if self._proc.stdin and not self._proc.stdin.closed:
                self._proc.stdin.close()
        except OSError:
            pass

        if self._proc.poll() is None:
            try:
                self._proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=2.0)


_SOURCE_LANG_LABELS: dict[str, str] = {
    "ja": "tiếng Nhật (chú ý kính ngữ -san/-kun/-chan, từ tượng thanh SFX)",
    "zh": "tiếng Trung (chuyển âm Hán-Việt chuẩn tên riêng, xử lý thành ngữ/tiếng lóng)",
    "ko": "tiếng Hàn (chú ý kính ngữ, xưng hô oppa/hyung/sunbae tự nhiên)",
    "en": "tiếng Anh (dịch tự nhiên, đúng văn phong truyện tranh Việt)",
}


def build_manga_translation_prompt(
    *,
    image_path: Path,
    boxes: tuple[DetectedBox, ...],
    context: TranslationContext,
) -> str:
    """Build a concise, context-rich prompt for Set-of-Mark manga translation."""
    box_ids = [b.id for b in boxes]
    selected_glossary = select_relevant_glossary(
        context.glossary,
        hints=(context.chapter_summary, *context.recent_lines),
        limit=40,
    )
    glossary_items = [
        {"src": g.src, "vi": g.vi, "category": g.category.value, "note": g.note}
        for g in selected_glossary
    ]
    glossary_json = json.dumps(glossary_items, ensure_ascii=False)
    summary_text = context.chapter_summary.strip() or "(Chưa có tóm tắt chương)"
    recent_text = (
        "\n".join(f"- {line}" for line in context.recent_lines[-6:])
        if context.recent_lines
        else "(Chưa có câu thoại gần đây)"
    )
    lang_hint = _SOURCE_LANG_LABELS.get(
        context.source_language.lower(),
        "ngôn ngữ gốc trên ảnh (tự động nhận diện Nhật/Anh/Trung/Hàn)",
    )
    order_hint = (
        "trái sang phải, trên xuống dưới"
        if context.reading_direction.lower() == "ltr"
        else "phải sang trái, trên xuống dưới"
    )

    return (
        "Bạn là biên dịch viên truyện tranh chuyên nghiệp sang tiếng Việt tự nhiên, "
        "xưng hô đúng vai vế và cảm xúc nhân vật.\n"
        f"Bộ truyện: {context.series_title} | Chương: {context.chapter_label} | "
        f"Trang: {context.page_index + 1}\n"
        f"Ngôn ngữ nguồn: {lang_hint}\n"
        f"Hãy đọc file ảnh Set-of-Mark tại đường dẫn tuyệt đối: {image_path}\n"
        f"Các khung chữ được đánh số theo thứ tự đọc ({order_hint}): {box_ids}\n"
        f"Tóm tắt chương hiện tại: {summary_text}\n"
        f"Các câu gần nhất:\n{recent_text}\n"
        f"Glossary bộ truyện: {glossary_json}\n"
        "Yêu cầu:\n"
        f"- Chỉ dịch đúng các box có ID {box_ids}, giữ nguyên ID.\n"
        "- Phân loại `type`: `dialogue`, `sfx`, hoặc `narration`.\n"
        "- Chép ngắn gọn chữ gốc vào `src` và dịch mượt mà sang tiếng Việt vào `vi`.\n"
        "- KHÔNG bọc SFX hay thoại bằng ký tự markdown như `*...*` hay `**...**`.\n"
        "- Cập nhật `summary` (1-2 câu) và `glossary_updates` nếu xuất hiện tên riêng/"
        "thuật ngữ mới.\n"
        "- Chỉ trả về JSON khớp schema, không thêm lời giải thích."
    )


def build_manga_batch_translation_prompt(
    *,
    items: tuple[tuple[int, Path, tuple[DetectedBox, ...]], ...],
    context: TranslationContext,
) -> str:
    """Build one cohesive multi-page Set-of-Mark translation prompt for up to 5 pages."""
    selected_glossary = select_relevant_glossary(
        context.glossary,
        hints=(context.chapter_summary, *context.recent_lines),
        limit=40,
    )
    glossary_items = [
        {"src": g.src, "vi": g.vi, "category": g.category.value, "note": g.note}
        for g in selected_glossary
    ]
    glossary_json = json.dumps(glossary_items, ensure_ascii=False)
    summary_text = context.chapter_summary.strip() or "(Chưa có tóm tắt chương)"
    recent_text = (
        "\n".join(f"- {line}" for line in context.recent_lines[-6:])
        if context.recent_lines
        else "(Chưa có câu thoại gần đây)"
    )
    lang_hint = _SOURCE_LANG_LABELS.get(
        context.source_language.lower(),
        "ngôn ngữ gốc trên ảnh (tự động nhận diện Nhật/Anh/Trung/Hàn)",
    )
    order_hint = (
        "trái sang phải, trên xuống dưới"
        if context.reading_direction.lower() == "ltr"
        else "phải sang trái, trên xuống dưới"
    )
    pages_desc = "\n".join(
        f"- page_index={pidx}: file ảnh `{img_p}` | "
        f"các box ID ({order_hint}): {[b.id for b in bxs]}"
        for pidx, img_p, bxs in items
    )
    return (
        "Bạn là biên dịch viên truyện tranh chuyên nghiệp sang tiếng Việt tự nhiên, "
        "xưng hô thống nhất xuyên suốt các trang, đúng vai vế và cảm xúc nhân vật.\n"
        f"Bộ truyện: {context.series_title} | Chương: {context.chapter_label}\n"
        f"Ngôn ngữ nguồn: {lang_hint}\n"
        f"Tóm tắt chương hiện tại: {summary_text}\n"
        f"Các câu gần nhất trước lô này:\n{recent_text}\n"
        f"Glossary bộ truyện: {glossary_json}\n"
        f"Danh sách {len(items)} trang cần dịch trong lô này:\n{pages_desc}\n"
        "Yêu cầu:\n"
        "- Trả về mảng `pages` chứa ĐỦ tất cả `page_index` được liệt kê ở trên.\n"
        "- Với mỗi trang, chỉ dịch đúng các box ID đã liệt kê và giữ nguyên ID.\n"
        "- Phân loại `type`: `dialogue`, `sfx`, hoặc `narration`.\n"
        "- Chép ngắn gọn chữ gốc vào `src` và dịch tự nhiên sang tiếng Việt vào `vi`.\n"
        "- KHÔNG bọc SFX hay thoại bằng ký tự markdown như `*...*` hay `**...**`.\n"
        "- Cập nhật `chapter_summary` và `glossary_updates` nếu xuất hiện tên riêng/"
        "thuật ngữ mới.\n"
        "- Chỉ trả về JSON khớp schema, không thêm lời giải thích."
    )


class AgyCliTranslator:
    """PageTranslatorPort adapter backed by persistent agy CLI stream-json workers."""

    def __init__(self, config: AgyTranslatorConfig | None = None) -> None:
        self._config = config or AgyTranslatorConfig()
        self._owns_work_dir = self._config.work_dir is None
        self._work_dir = (
            Path(tempfile.mkdtemp(prefix="nelmantrans_agy_"))
            if self._config.work_dir is None
            else Path(self._config.work_dir)
        )
        self._work_dir.mkdir(parents=True, exist_ok=True)
        for stale in self._work_dir.glob("som_*"):
            try:
                if stale.is_file():
                    stale.unlink(missing_ok=True)
            except OSError:
                pass
        self._workers: dict[tuple[str, str, str], _StreamWorker] = {}
        self._lock = threading.Lock()
        self.last_metrics: TurnMetrics | None = None

    @property
    def work_dir(self) -> Path:
        return self._work_dir

    def _stage_image_if_needed(self, image_path: Path) -> tuple[Path, Path | None]:
        resolved = image_path.resolve()
        work_resolved = self._work_dir.resolve()
        if resolved.is_relative_to(work_resolved):
            return resolved, None
        import os

        suffix = resolved.suffix or ".jpg"
        fd, temp_name = tempfile.mkstemp(prefix="som_", suffix=suffix, dir=work_resolved)
        os.close(fd)
        staged = Path(temp_name)
        shutil.copy2(resolved, staged)
        return staged, staged

    def _get_or_reset_worker(
        self, model: str, effort: str, *, schema_mode: str = "single"
    ) -> tuple[_StreamWorker, bool]:
        key = (model, effort, schema_mode)
        worker = self._workers.get(key)
        reset_triggered = False

        if worker is not None and (
            not worker.is_alive or worker.turns_completed >= self._config.max_turns_per_session
        ):
            worker.close()
            del self._workers[key]
            worker = None
            reset_triggered = True

        if worker is None:
            schema_p = (
                self._config.batch_schema_path
                if schema_mode == "batch"
                else self._config.schema_path
            )
            worker = _StreamWorker(
                command=self._config.command,
                model=model,
                effort=effort,
                schema_path=schema_p,
                allowed_dir=self._work_dir,
            )
            self._workers[key] = worker

        return worker, reset_triggered

    def _drop_worker(
        self, model: str, effort: str, *, schema_mode: str = "single", abort: bool = False,
    ) -> None:
        key = (model, effort, schema_mode)
        worker = self._workers.pop(key, None)
        if worker is not None:
            worker.close(abort=abort)

    def translate_page(
        self,
        annotated_image_path: str,
        boxes: tuple[DetectedBox, ...],
        context: TranslationContext,
        page_hash: str,
        *,
        high_quality: bool = False,
    ) -> PageTranslationResult:
        model = self._config.hq_model if high_quality else self._config.live_model
        effort = self._config.hq_effort if high_quality else self._config.live_effort
        is_cancelled = context.is_cancelled
        page_ref = {"page_index": context.page_index, "generation": context.generation}

        if not boxes:
            return PageTranslationResult(
                page_hash=page_hash,
                boxes=(),
                summary=context.chapter_summary,
                glossary_updates=(),
                model_used=model,
            )

        expected_ids = tuple(b.id for b in boxes)
        staged_path, temp_copy = self._stage_image_if_needed(Path(annotated_image_path))
        prompt = build_manga_translation_prompt(
            image_path=staged_path,
            boxes=boxes,
            context=context,
        )

        try:
            with self._lock:
                last_exc: Exception | None = None
                for attempt in range(2):
                    if is_cancelled is not None and is_cancelled():
                        raise CancelledError()
                    started = time.perf_counter()
                    try:
                        worker, reset_triggered = self._get_or_reset_worker(
                            model, effort, schema_mode="single"
                        )
                    except Exception:
                        log_event(
                            _LOG, "agy.worker.start_failed", level=logging.ERROR,
                            model=model, effort=effort, attempt=attempt + 1, exc_info=True,
                            **page_ref,
                        )
                        raise
                    log_event(
                        _LOG, "agy.turn.started", attempt=attempt + 1, model=model,
                        effort=effort, session_reused=not reset_triggered, **page_ref,
                    )
                    try:
                        result_obj, delta_usage, wall_s, cli_s = worker.send_turn(
                            prompt, timeout_seconds=self._config.turn_timeout_seconds,
                            is_cancelled=is_cancelled,
                        )
                        self.last_metrics = TurnMetrics(
                            model=model,
                            effort=effort,
                            wall_seconds=wall_s,
                            cli_delta_seconds=cli_s,
                            input_tokens=delta_usage["input_tokens"],
                            cached_tokens=delta_usage["cache_read_tokens"],
                            output_tokens=delta_usage["output_tokens"],
                            thinking_tokens=delta_usage["thinking_tokens"],
                            turn_in_session=worker.turns_completed,
                            session_reset_triggered=reset_triggered,
                        )
                        raw_payload = result_obj.get("structured_output")
                        if raw_payload is None:
                            raw_payload = result_obj.get("response", "")
                        result = parse_translation_payload(
                            raw_payload,
                            expected_box_ids=expected_ids,
                            page_hash=page_hash,
                            model_used=model,
                        )
                        usage = self.last_metrics
                        status = (
                            ("partial" if result.warnings else "completed")
                            if result.boxes else "invalid_output"
                        )
                        warning = bool(result.warnings or not result.boxes)
                        structured = result_obj.get("structured_output") is not None
                        log_event(
                            _LOG, "agy.turn.finished",
                            level=logging.WARNING if warning else logging.DEBUG,
                            attempt=attempt + 1, model=model, effort=effort,
                            duration_ms=round(wall_s * 1000, 2),
                            cli_duration_ms=round(cli_s * 1000, 2), outcome=status,
                            box_count=len(result.boxes),
                            missing_count=max(0, len(boxes) - len(result.boxes)),
                            input_tokens=usage.input_tokens, cached_tokens=usage.cached_tokens,
                            output_tokens=usage.output_tokens,
                            thinking_tokens=usage.thinking_tokens,
                            selection="structured" if structured else "text",
                            **worker.diagnostics(), **page_ref,
                        )
                        return result
                    except CancelledError:
                        self._drop_worker(model, effort, schema_mode="single", abort=True)
                        log_event(
                            _LOG, "agy.turn.cancelled", model=model, effort=effort, **page_ref,
                        )
                        raise
                    except (RuntimeError, TimeoutError) as exc:
                        log_event(
                            _LOG, "agy.turn.failed", level=logging.WARNING, exc_info=True,
                            model=model, attempt=attempt + 1,
                            outcome="retry" if not attempt else "fallback",
                            reason="timeout" if isinstance(exc, TimeoutError) else "stream_error",
                            duration_ms=round((time.perf_counter() - started) * 1000, 2),
                            **worker.diagnostics(), **page_ref,
                        )
                        last_exc = exc
                        self._drop_worker(model, effort, schema_mode="single", abort=True)
                        if attempt == 1:
                            break

                return PageTranslationResult(
                    page_hash=page_hash,
                    boxes=(),
                    summary=context.chapter_summary,
                    glossary_updates=(),
                    model_used=model,
                    warnings=(f"agy translation failed after retry: {last_exc}",),
                )
        finally:
            if temp_copy is not None:
                temp_copy.unlink(missing_ok=True)

    def translate_batch(
        self,
        items: tuple[BatchTranslationItem, ...],
        context: TranslationContext,
        *,
        high_quality: bool = False,
    ) -> dict[int, PageTranslationResult]:
        """Translate a batch of 1..5 non-empty pages in a single agy turn."""
        if not items:
            return {}
        if len(items) == 1:
            it = items[0]
            return {
                it.page_index: self.translate_page(
                    it.annotated_image_path,
                    it.boxes,
                    replace(context, page_index=it.page_index, generation=it.generation),
                    it.page_hash,
                    high_quality=high_quality,
                )
            }

        model = self._config.hq_model if high_quality else self._config.live_model
        effort = self._config.hq_effort if high_quality else self._config.live_effort
        is_cancelled = context.is_cancelled
        staged_entries: list[tuple[int, Path, tuple[DetectedBox, ...]]] = []
        temp_copies: list[Path] = []
        for it in items:
            staged_p, tmp_p = self._stage_image_if_needed(Path(it.annotated_image_path))
            if tmp_p is not None:
                temp_copies.append(tmp_p)
            staged_entries.append((it.page_index, staged_p, it.boxes))

        page_specs = tuple(
            (it.page_index, it.page_hash, tuple(b.id for b in it.boxes)) for it in items
        )
        prompt = build_manga_batch_translation_prompt(
            items=tuple(staged_entries),
            context=context,
        )
        results: dict[int, PageTranslationResult] | None = None
        last_exc: Exception | None = None
        batch_timeout = max(self._config.turn_timeout_seconds, 120.0)
        try:
            with self._lock:
                for attempt in range(2):
                    if is_cancelled is not None and is_cancelled():
                        raise CancelledError()
                    started = time.perf_counter()
                    try:
                        worker, reset_triggered = self._get_or_reset_worker(
                            model, effort, schema_mode="batch"
                        )
                    except Exception:
                        log_event(
                            _LOG, "agy.worker.start_failed", level=logging.ERROR,
                            model=model, effort=effort, attempt=attempt + 1, exc_info=True,
                        )
                        raise
                    log_event(
                        _LOG, "agy.batch.started", attempt=attempt + 1, model=model,
                        effort=effort, page_count=len(items), session_reused=not reset_triggered,
                    )
                    try:
                        result_obj, delta_usage, wall_s, cli_s = worker.send_turn(
                            prompt, timeout_seconds=batch_timeout, is_cancelled=is_cancelled,
                        )
                        self.last_metrics = TurnMetrics(
                            model=model,
                            effort=effort,
                            wall_seconds=wall_s,
                            cli_delta_seconds=cli_s,
                            input_tokens=delta_usage["input_tokens"],
                            cached_tokens=delta_usage["cache_read_tokens"],
                            output_tokens=delta_usage["output_tokens"],
                            thinking_tokens=delta_usage["thinking_tokens"],
                            turn_in_session=worker.turns_completed,
                            session_reset_triggered=reset_triggered,
                        )
                        raw_payload = result_obj.get("structured_output")
                        if raw_payload is None:
                            raw_payload = result_obj.get("response", "")
                        results = parse_batch_translation_payload(
                            raw_payload, page_specs=page_specs, model_used=model
                        )
                        log_event(
                            _LOG, "agy.batch.finished",
                            duration_ms=round(wall_s * 1000, 2),
                            cli_duration_ms=round(cli_s * 1000, 2),
                            page_count=len(items),
                            completed_pages=sum(1 for r in results.values() if r.boxes),
                        )
                        break
                    except CancelledError:
                        self._drop_worker(model, effort, schema_mode="batch", abort=True)
                        log_event(
                            _LOG, "agy.batch.cancelled", model=model, effort=effort,
                            page_count=len(items),
                        )
                        raise
                    except (RuntimeError, TimeoutError) as exc:
                        log_event(
                            _LOG, "agy.batch.failed", level=logging.WARNING, exc_info=True,
                            model=model, attempt=attempt + 1, page_count=len(items),
                            duration_ms=round((time.perf_counter() - started) * 1000, 2),
                        )
                        last_exc = exc
                        self._drop_worker(model, effort, schema_mode="batch", abort=True)
                        if attempt == 1:
                            break
        finally:
            for tmp_p in temp_copies:
                tmp_p.unlink(missing_ok=True)

        if results is None:
            results = {
                it.page_index: PageTranslationResult(
                    page_hash=it.page_hash,
                    boxes=(),
                    summary=context.chapter_summary,
                    glossary_updates=(),
                    model_used=model,
                    warnings=(f"agy batch failed: {last_exc}",),
                    status="partial",
                )
                for it in items
            }

        # Retry only pages with no valid translated boxes.
        for it in items:
            cur = results.get(it.page_index)
            if cur is not None and cur.boxes:
                continue
            try:
                results[it.page_index] = self.translate_page(
                    it.annotated_image_path,
                    it.boxes,
                    replace(context, page_index=it.page_index, generation=it.generation),
                    it.page_hash,
                    high_quality=high_quality,
                )
            except CancelledError:
                raise
            except Exception:
                log_event(
                    _LOG, "agy.batch.page_fallback_failed", level=logging.WARNING, exc_info=True,
                    page_index=it.page_index, generation=it.generation, model=model, effort=effort,
                )
                if cur is None or not cur.warnings:
                    results[it.page_index] = PageTranslationResult(
                        it.page_hash, model_used=model,
                        warnings=("Single-page translation fallback failed.",), status="partial",
                    )
        return results

    def close(self) -> None:
        """Close all persistent agy workers and clean up staged temp workspace if owned."""
        with self._lock:
            for worker in list(self._workers.values()):
                worker.close()
            self._workers.clear()
        if self._owns_work_dir:
            shutil.rmtree(self._work_dir, ignore_errors=True)

    def __enter__(self) -> AgyCliTranslator:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
