"""Priority-based prefetch scheduler with cancellation for live manga reading."""

from __future__ import annotations

import itertools
import logging
import queue
import threading
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any

from nelmantrans.application.diagnostic_context import bind_diagnostic_context, log_event
from nelmantrans.application.dtos import JobPriority, PageInput, TranslatedPageArtifact
from nelmantrans.application.use_cases import TranslateBatchUseCase, TranslatePageUseCase

_LOG = logging.getLogger(__name__)


@dataclass(order=True)
class _QueuedTask:
    priority: int
    seq: int
    task_key: tuple[object, ...] = field(compare=False, default=())
    page: PageInput | None = field(compare=False, default=None)
    pages: tuple[PageInput, ...] = field(compare=False, default=())
    force_retranslate: bool = field(compare=False, default=False)
    high_quality: bool = field(compare=False, default=False)
    on_page_done: Callable[[int, TranslatedPageArtifact], None] | None = field(
        compare=False, default=None
    )
    future: Future[Any] = field(compare=False, default_factory=Future)
    cancelled: threading.Event = field(compare=False, default_factory=threading.Event)
    is_stop: bool = field(compare=False, default=False)
    queued_at: float = field(compare=False, default_factory=perf_counter)

    @property
    def chapter_id(self) -> str:
        if self.page is not None:
            return self.page.chapter_id
        if self.pages:
            return self.pages[0].chapter_id
        return ""

    def diagnostics(self) -> dict[str, str | int]:
        lead = self.page if self.page is not None else self.pages[0]
        return {
            "job_id": f"batch-{self.seq}" if self.pages else f"page-{self.seq}",
            "trace_id": lead.trace_id or f"page-{self.seq}",
            "chapter_id": lead.chapter_id,
            "page_index": lead.page_index,
            "generation": lead.generation,
        }


def _make_task_key(page: PageInput) -> tuple[object, ...]:
    return (
        "single",
        page.chapter_id,
        page.resolved_hash(),
        page.reading_direction,
        page.source_language,
    )


def _make_batch_key(pages: tuple[PageInput, ...]) -> tuple[object, ...]:
    lead = pages[0]
    return (
        "batch",
        lead.chapter_id,
        tuple(p.resolved_hash() for p in pages),
        lead.reading_direction,
        lead.source_language,
    )


class PrefetchScheduler:
    """Single-worker priority queue ensuring visible pages/batches preempt prefetch jobs."""

    def __init__(
        self,
        translate_use_case: TranslatePageUseCase,
        *,
        batch_use_case: TranslateBatchUseCase | None = None,
        on_success: Callable[[TranslatedPageArtifact], None] | None = None,
        on_error: Callable[[str, JobPriority, Exception], None] | None = None,
    ) -> None:
        self._use_case = translate_use_case
        self._batch_use_case = batch_use_case or TranslateBatchUseCase.from_single_use_case(
            translate_use_case
        )
        self._on_success = on_success
        self._on_error = on_error
        self._queue: queue.PriorityQueue[_QueuedTask] = queue.PriorityQueue()
        self._seq_gen = itertools.count()
        self._lock = threading.Lock()
        self._pending_by_key: dict[tuple[object, ...], _QueuedTask] = {}
        self._inflight_by_key: dict[tuple[object, ...], _QueuedTask] = {}
        self._active_chapter_id: str | None = None
        self._stopped = False
        self._worker = threading.Thread(
            target=self._run_loop, name="translation_scheduler", daemon=True
        )
        self._worker.start()

    def set_active_chapter(self, chapter_id: str) -> int:
        """Switch active chapter and cancel queued jobs belonging to other chapters."""
        cancelled_count = 0
        with self._lock:
            self._active_chapter_id = chapter_id
            for key, task in list(self._pending_by_key.items()):
                if task.chapter_id and task.chapter_id != chapter_id:
                    task.cancelled.set()
                    if not task.future.done():
                        task.future.cancel()
                    del self._pending_by_key[key]
                    cancelled_count += 1
                    self._log_job("cancelled", task, reason="chapter_switch")
        return cancelled_count

    def submit_batch(
        self,
        pages: tuple[PageInput, ...],
        *,
        priority: JobPriority = JobPriority.HIGH,
        force_retranslate: bool = False,
        high_quality: bool = False,
        on_page_done: Callable[[int, TranslatedPageArtifact], None] | None = None,
    ) -> Future[tuple[TranslatedPageArtifact, ...]]:
        """Schedule a 1..5 page batch translation job with priority preemption and dedup."""
        if not pages:
            done: Future[tuple[TranslatedPageArtifact, ...]] = Future()
            done.set_result(())
            return done

        key = _make_batch_key(pages)
        lead = pages[0]
        with self._lock:
            if self._stopped:
                log_event(_LOG, "scheduler.job.rejected", reason="shutdown")
                fut: Future[tuple[TranslatedPageArtifact, ...]] = Future()
                fut.set_exception(RuntimeError("PrefetchScheduler is shut down"))
                return fut

            if not force_retranslate:
                inflight = self._inflight_by_key.get(key)
                if inflight is not None and not inflight.cancelled.is_set() and (
                    not high_quality or inflight.high_quality
                ):
                    self._log_job("deduplicated", inflight, related_trace_id=lead.trace_id)
                    return inflight.future

                existing = self._pending_by_key.get(key)
                if existing is not None and not existing.cancelled.is_set():
                    if existing.priority <= int(priority) and (
                        not high_quality or existing.high_quality
                    ):
                        self._log_job("deduplicated", existing, related_trace_id=lead.trace_id)
                        return existing.future
                    existing.cancelled.set()
                    self._log_job("superseded", existing, reason="priority_or_quality")

            fut = Future()
            task = _QueuedTask(
                priority=int(priority),
                seq=next(self._seq_gen),
                task_key=key,
                pages=pages,
                force_retranslate=force_retranslate,
                high_quality=high_quality,
                on_page_done=on_page_done,
                future=fut,
            )
            self._pending_by_key[key] = task
            self._queue.put(task)
            self._log_job("queued", task, pending_count=len(self._pending_by_key))
            return fut

    def submit(
        self,
        page: PageInput,
        *,
        priority: JobPriority = JobPriority.HIGH,
        force_retranslate: bool = False,
        high_quality: bool = False,
    ) -> Future[TranslatedPageArtifact]:
        """Schedule a page translation job; HIGH requests supersede queued PREFETCH tasks."""
        key = _make_task_key(page)
        with self._lock:
            if self._stopped:
                log_event(_LOG, "scheduler.job.rejected", reason="shutdown")
                fut: Future[TranslatedPageArtifact] = Future()
                fut.set_exception(RuntimeError("PrefetchScheduler is shut down"))
                return fut

            if not force_retranslate:
                inflight = self._inflight_by_key.get(key)
                if inflight is not None and not inflight.cancelled.is_set() and (
                    not high_quality or inflight.high_quality
                ):
                    self._log_job("deduplicated", inflight, related_trace_id=page.trace_id)
                    return inflight.future

                existing = self._pending_by_key.get(key)
                if existing is not None and not existing.cancelled.is_set():
                    if existing.priority <= int(priority) and (
                        not high_quality or existing.high_quality
                    ):
                        self._log_job("deduplicated", existing, related_trace_id=page.trace_id)
                        return existing.future
                    existing.cancelled.set()
                    self._log_job("superseded", existing, reason="priority_or_quality")

            fut = Future()
            task = _QueuedTask(
                priority=int(priority),
                seq=next(self._seq_gen),
                task_key=key,
                page=page,
                force_retranslate=force_retranslate,
                high_quality=high_quality,
                future=fut,
            )
            self._pending_by_key[key] = task
            self._queue.put(task)
            self._log_job("queued", task, pending_count=len(self._pending_by_key))
            return fut

    @staticmethod
    def _log_job(event: str, task: _QueuedTask, **fields: object) -> None:
        log_event(
            _LOG, f"scheduler.job.{event}", **task.diagnostics(), **fields,
            priority=JobPriority(task.priority).name, high_quality=task.high_quality,
            force=task.force_retranslate,
        )

    def _run_loop(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item.is_stop:
                    break
                is_batch = bool(item.pages)
                if is_batch:
                    page_hash = item.pages[0].resolved_hash()
                else:
                    assert item.page is not None
                    page_hash = item.page.resolved_hash()

                with self._lock:
                    current_entry = self._pending_by_key.get(item.task_key)
                    if current_entry is item:
                        del self._pending_by_key[item.task_key]

                    if self._stopped or item.cancelled.is_set():
                        if not item.future.done():
                            item.future.cancel()
                        continue

                    if (
                        self._active_chapter_id is not None
                        and item.chapter_id != self._active_chapter_id
                    ):
                        item.cancelled.set()
                        if not item.future.done():
                            item.future.cancel()
                        continue

                    self._inflight_by_key[item.task_key] = item

                if not item.future.set_running_or_notify_cancel():
                    continue

                started = perf_counter()
                with bind_diagnostic_context(**item.diagnostics()):
                    self._log_job(
                        "started", item, queue_wait_ms=round((started - item.queued_at) * 1000, 2)
                    )
                    try:
                        if is_batch:
                            artifacts = self._batch_use_case.execute(
                                item.pages,
                                force_retranslate=item.force_retranslate,
                                high_quality=item.high_quality,
                                on_page_done=item.on_page_done,
                            )
                            self._log_job(
                                "finished", item, outcome="completed",
                                duration_ms=round((perf_counter() - started) * 1000, 2),
                            )
                            if not item.future.done():
                                item.future.set_result(artifacts)
                            if self._on_success is not None:
                                for art in artifacts:
                                    self._on_success(art)
                        else:
                            assert item.page is not None
                            artifact = self._use_case.execute(
                                item.page,
                                force_retranslate=item.force_retranslate,
                                high_quality=item.high_quality,
                            )
                            self._log_job(
                                "finished", item, outcome="completed",
                                duration_ms=round((perf_counter() - started) * 1000, 2),
                            )
                            if not item.future.done():
                                item.future.set_result(artifact)
                            if self._on_success is not None:
                                self._on_success(artifact)
                    except Exception as exc:
                        log_event(
                            _LOG, "scheduler.job.failed", level=logging.ERROR, exc_info=True,
                            duration_ms=round((perf_counter() - started) * 1000, 2),
                        )
                        if not item.future.done():
                            item.future.set_exception(exc)
                        if self._on_error is not None:
                            self._on_error(page_hash, JobPriority(item.priority), exc)
                    finally:
                        with self._lock:
                            if self._inflight_by_key.get(item.task_key) is item:
                                del self._inflight_by_key[item.task_key]
            finally:
                self._queue.task_done()

    def shutdown(self, *, wait: bool = True) -> None:
        """Stop the background worker cleanly and cancel unstarted queued tasks."""
        with self._lock:
            if not self._stopped:
                self._stopped = True
                log_event(
                    _LOG, "scheduler.shutdown", level=logging.INFO,
                    pending_count=len(self._pending_by_key),
                    running_count=len(self._inflight_by_key),
                )
                for task in self._pending_by_key.values():
                    task.cancelled.set()
                    if not task.future.done():
                        task.future.cancel()
                    self._log_job("cancelled", task, reason="shutdown")
                self._pending_by_key.clear()
                self._queue.put(
                    _QueuedTask(priority=-1, seq=-1, is_stop=True)
                )
        if wait and self._worker.is_alive():
            self._worker.join(timeout=5.0)
            if self._worker.is_alive():
                log_event(_LOG, "scheduler.shutdown_timeout", level=logging.WARNING)
