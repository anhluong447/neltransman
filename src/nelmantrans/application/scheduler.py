"""Priority-based prefetch scheduler with cancellation for live manga reading."""

from __future__ import annotations

import itertools
import logging
import queue
import threading
from collections.abc import Callable
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from time import perf_counter
from typing import Any

from nelmantrans.application.diagnostic_context import bind_diagnostic_context, log_event
from nelmantrans.application.dtos import JobPriority, PageInput, TranslatedPageArtifact
from nelmantrans.application.use_cases import TranslateBatchUseCase, TranslatePageUseCase

_LOG = logging.getLogger(__name__)


type PageCallback = Callable[[int, TranslatedPageArtifact], None]


class _BatchProgress:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._results: dict[int, TranslatedPageArtifact] = {}
        self._subscribers: list[PageCallback] = []

    @staticmethod
    def _notify(callback: PageCallback, index: int, artifact: TranslatedPageArtifact) -> None:
        try:
            callback(index, artifact)
        except Exception:
            log_event(_LOG, "scheduler.progress.failed", level=logging.ERROR, exc_info=True)

    def subscribe(self, callback: PageCallback) -> None:
        delivered = 0
        while True:
            with self._lock:
                replay = tuple(self._results.items())[delivered:]
                if not replay:
                    self._subscribers.append(callback)
                    return
                delivered += len(replay)
            for index, artifact in replay:
                self._notify(callback, index, artifact)

    def publish(self, index: int, artifact: TranslatedPageArtifact) -> None:
        with self._lock:
            if index in self._results:
                return
            self._results[index] = artifact
            subscribers = tuple(self._subscribers)
        for callback in subscribers:
            self._notify(callback, index, artifact)


@dataclass(order=True)
class _QueuedTask:
    priority: int
    seq: int
    task_key: tuple[object, ...] = field(compare=False, default=())
    page: PageInput | None = field(compare=False, default=None)
    pages: tuple[PageInput, ...] = field(compare=False, default=())
    force_retranslate: bool = field(compare=False, default=False)
    high_quality: bool = field(compare=False, default=False)
    progress: _BatchProgress = field(compare=False, default_factory=_BatchProgress)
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

    @property
    def chapter_generation(self) -> int:
        lead = self.page if self.page is not None else self.pages[0]
        return lead.chapter_generation

    def diagnostics(self) -> dict[str, str | int]:
        lead = self.page if self.page is not None else self.pages[0]
        fields: dict[str, str | int] = {
            "job_id": f"batch-{self.seq}" if self.pages else f"page-{self.seq}",
            "trace_id": lead.trace_id or f"page-{self.seq}",
            "chapter_id": lead.chapter_id,
            "chapter_generation": lead.chapter_generation,
        }
        if self.pages:
            fields["page_count"] = len(self.pages)
        else:
            fields.update(page_index=lead.page_index, generation=lead.generation)
        return fields


def _page_key(page: PageInput) -> tuple[object, ...]:
    return (
        page.series_id, page.chapter_id, page.chapter_generation,
        page.page_index, page.generation, page.resolved_hash(),
        page.reading_direction, page.source_language, page.recent_lines,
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
        self._active_chapter_generation: int | None = None
        self._stopped = False
        self._prewarm_seen: set[str] = set()
        self._local_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="local_detect_prewarm"
        )
        self._worker = threading.Thread(
            target=self._run_loop, name="translation_scheduler", daemon=True
        )
        self._worker.start()

    def prewarm_detection(self, page: PageInput) -> None:
        """Warm local ONNX text detection cache on a separate local thread off the network lane."""
        page_hash = page.resolved_hash()
        with self._lock:
            if self._stopped or page_hash in self._prewarm_seen:
                return
            self._prewarm_seen.add(page_hash)
            if len(self._prewarm_seen) > 256:
                self._prewarm_seen.clear()
                self._prewarm_seen.add(page_hash)

        detect_fn = getattr(self._use_case, "_detect", None)
        if not callable(detect_fn):
            return

        def _warm() -> None:
            if self._stopped:
                return
            try:
                detect_fn(page)
            except Exception:
                log_event(_LOG, "scheduler.prewarm.failed", level=logging.DEBUG, exc_info=True)

        try:
            self._local_pool.submit(_warm)
        except RuntimeError:
            pass

    def cancel_all(self, *, reason: str = "cancel_all") -> int:
        """Cancel all queued work and signal inflight jobs without shutting down the worker."""
        with self._lock:
            pending = tuple(self._pending_by_key.values())
            running = tuple(
                task
                for task in self._inflight_by_key.values()
                if not task.future.done() and not task.cancelled.is_set()
            )
            self._pending_by_key.clear()
            for task in (*pending, *running):
                task.cancelled.set()
        for task in (*pending, *running):
            self._log_job("cancelled", task, reason=reason)
        for task in pending:
            task.future.cancel()
        return len(pending) + len(running)

    def set_active_chapter(self, chapter_id: str, *, chapter_generation: int | None = None) -> int:
        """Cancel queued and signal running work outside the selected chapter session."""
        with self._lock:
            self._active_chapter_id = chapter_id
            self._active_chapter_generation = chapter_generation
            pending = [
                task for task in self._pending_by_key.values() if not self._is_active(task)
            ]
            running = [
                task for task in self._inflight_by_key.values()
                if not self._is_active(task)
                and not task.future.done() and not task.cancelled.is_set()
            ]
            for task in pending:
                del self._pending_by_key[task.task_key]
            for task in (*pending, *running):
                task.cancelled.set()
        for task in (*pending, *running):
            self._log_job("cancelled", task, reason="chapter_switch")
        for task in pending:
            task.future.cancel()
        return len(pending) + len(running)

    def _is_active(self, task: _QueuedTask) -> bool:
        return (
            self._active_chapter_id is None
            or (
                task.chapter_id == self._active_chapter_id
                and (
                    self._active_chapter_generation is None
                    or task.chapter_generation == self._active_chapter_generation
                )
            )
        )

    def _promote(self, task: _QueuedTask) -> _QueuedTask:
        if task.priority == int(JobPriority.HIGH):
            return task
        promoted = replace(task, priority=int(JobPriority.HIGH))
        self._pending_by_key[task.task_key] = promoted
        self._queue.put(promoted)
        self._log_job("promoted", promoted)
        return promoted

    def promote_pages(
        self, chapter_id: str, chapter_generation: int, pages: tuple[tuple[int, int], ...],
    ) -> None:
        with self._lock:
            for task in tuple(self._pending_by_key.values()):
                if task.chapter_id != chapter_id or task.chapter_generation != chapter_generation:
                    continue
                members = (task.page,) if task.page is not None else task.pages
                if any((page.page_index, page.generation) in pages for page in members):
                    self._promote(task)

    def submit_batch(
        self,
        pages: tuple[PageInput, ...],
        *,
        priority: JobPriority = JobPriority.HIGH,
        force_retranslate: bool = False,
        high_quality: bool = False,
        on_page_done: PageCallback | None = None,
    ) -> Future[tuple[TranslatedPageArtifact, ...]]:
        if not pages:
            done: Future[tuple[TranslatedPageArtifact, ...]] = Future()
            done.set_result(())
            return done
        task = _QueuedTask(
            priority=int(priority), seq=next(self._seq_gen),
            task_key=("batch", tuple(_page_key(page) for page in pages)),
            pages=pages, force_retranslate=force_retranslate, high_quality=high_quality,
        )
        task = self._submit_task(task, pages[0].trace_id)
        if on_page_done is not None:
            task.progress.subscribe(on_page_done)
        return task.future

    def submit(
        self,
        page: PageInput,
        *,
        priority: JobPriority = JobPriority.HIGH,
        force_retranslate: bool = False,
        high_quality: bool = False,
    ) -> Future[TranslatedPageArtifact]:
        task = _QueuedTask(
            priority=int(priority), seq=next(self._seq_gen),
            task_key=("single", _page_key(page)), page=page,
            force_retranslate=force_retranslate, high_quality=high_quality,
        )
        return self._submit_task(task, page.trace_id).future

    def _submit_task(self, task: _QueuedTask, trace_id: str) -> _QueuedTask:
        superseded = None
        with self._lock:
            if self._stopped:
                log_event(_LOG, "scheduler.job.rejected", reason="shutdown")
                task.future.set_exception(RuntimeError("PrefetchScheduler is shut down"))
                return task
            if task.force_retranslate:
                task.task_key += (task.seq,)
            else:
                inflight = self._inflight_by_key.get(task.task_key)
                if (
                    inflight is not None and not inflight.cancelled.is_set()
                    and (not task.high_quality or inflight.high_quality)
                ):
                    self._log_job("deduplicated", inflight, related_trace_id=trace_id)
                    return inflight
                pending = self._pending_by_key.get(task.task_key)
                if pending is not None:
                    if not task.high_quality or pending.high_quality:
                        if task.priority < pending.priority:
                            pending = self._promote(pending)
                        self._log_job("deduplicated", pending, related_trace_id=trace_id)
                        return pending
                    pending.cancelled.set()
                    superseded = pending
                    self._log_job("superseded", pending, reason="quality")
            self._pending_by_key[task.task_key] = task
            self._queue.put(task)
            self._log_job("queued", task, pending_count=len(self._pending_by_key))
        if superseded is not None:
            superseded.future.cancel()
        return task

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
                with self._lock:
                    if self._pending_by_key.get(item.task_key) is not item:
                        continue
                    del self._pending_by_key[item.task_key]
                    cancelled = self._stopped or not self._is_active(item)
                    if not cancelled:
                        self._inflight_by_key[item.task_key] = item
                if cancelled:
                    item.cancelled.set()
                    item.future.cancel()
                    self._log_job("cancelled", item, reason="inactive_chapter")
                    continue

                try:
                    if item.future.set_running_or_notify_cancel():
                        self._execute(item)
                finally:
                    with self._lock:
                        if self._inflight_by_key.get(item.task_key) is item:
                            del self._inflight_by_key[item.task_key]
            finally:
                self._queue.task_done()

    def _execute(self, item: _QueuedTask) -> None:
        started = perf_counter()
        cancelled = item.cancelled.is_set

        def publish(index: int, artifact: TranslatedPageArtifact) -> None:
            if not cancelled():
                item.progress.publish(index, artifact)

        with bind_diagnostic_context(**item.diagnostics()):
            self._log_job(
                "started", item, queue_wait_ms=round((started - item.queued_at) * 1000, 2),
            )
            try:
                if cancelled():
                    raise CancelledError()
                if item.pages:
                    pages = tuple(replace(page, is_cancelled=cancelled) for page in item.pages)
                    result = self._batch_use_case.execute(
                        pages, force_retranslate=item.force_retranslate,
                        high_quality=item.high_quality, on_page_done=publish,
                    )
                    for page, artifact in zip(pages, result, strict=False):
                        publish(page.page_index, artifact)
                    artifacts = result
                else:
                    assert item.page is not None
                    result = self._use_case.execute(
                        replace(item.page, is_cancelled=cancelled),
                        force_retranslate=item.force_retranslate, high_quality=item.high_quality,
                    )
                    artifacts = (result,)
                if cancelled():
                    raise CancelledError()
            except CancelledError as exc:
                self._log_job("finished", item, outcome="cancelled")
                item.future.set_exception(exc)
            except Exception as exc:
                log_event(
                    _LOG, "scheduler.job.failed", level=logging.ERROR, exc_info=True,
                    duration_ms=round((perf_counter() - started) * 1000, 2),
                )
                item.future.set_exception(exc)
                if self._on_error is not None:
                    lead = item.page if item.page is not None else item.pages[0]
                    self._on_error(lead.resolved_hash(), JobPriority(item.priority), exc)
            else:
                self._log_job(
                    "finished", item, outcome="completed",
                    duration_ms=round((perf_counter() - started) * 1000, 2),
                )
                item.future.set_result(result)
                if self._on_success is not None:
                    for artifact in artifacts:
                        self._on_success(artifact)

    def shutdown(self, *, wait: bool = True) -> None:
        """Stop queued work and signal the running use case before joining the worker."""
        pending: tuple[_QueuedTask, ...] = ()
        with self._lock:
            if not self._stopped:
                self._stopped = True
                pending = tuple(self._pending_by_key.values())
                running = tuple(self._inflight_by_key.values())
                log_event(
                    _LOG, "scheduler.shutdown", level=logging.INFO,
                    pending_count=len(pending), running_count=len(running),
                )
                for task in (*pending, *running):
                    task.cancelled.set()
                    self._log_job("cancelled", task, reason="shutdown")
                self._pending_by_key.clear()
                self._queue.put(_QueuedTask(priority=-1, seq=-1, is_stop=True))
        for task in pending:
            task.future.cancel()
        self._local_pool.shutdown(wait=False, cancel_futures=True)
        if wait and self._worker.is_alive():
            self._worker.join(timeout=5.0)
            if self._worker.is_alive():
                log_event(_LOG, "scheduler.shutdown_timeout", level=logging.WARNING)
