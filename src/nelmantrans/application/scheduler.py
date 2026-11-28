"""Priority-based prefetch scheduler with cancellation for live manga reading."""

from __future__ import annotations

import itertools
import queue
import threading
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field

from nelmantrans.application.dtos import JobPriority, PageInput, TranslatedPageArtifact
from nelmantrans.application.use_cases import TranslatePageUseCase


@dataclass(order=True)
class _QueuedTask:
    priority: int
    seq: int
    page: PageInput = field(compare=False)
    force_retranslate: bool = field(compare=False)
    high_quality: bool = field(compare=False)
    future: Future[TranslatedPageArtifact] = field(compare=False)
    cancelled: threading.Event = field(compare=False, default_factory=threading.Event)


class PrefetchScheduler:
    """Single-worker priority queue ensuring visible pages preempt prefetch jobs."""

    def __init__(
        self,
        translate_use_case: TranslatePageUseCase,
        *,
        on_success: Callable[[TranslatedPageArtifact], None] | None = None,
        on_error: Callable[[str, JobPriority, Exception], None] | None = None,
    ) -> None:
        self._use_case = translate_use_case
        self._on_success = on_success
        self._on_error = on_error
        self._queue: queue.PriorityQueue[_QueuedTask | None] = queue.PriorityQueue()
        self._seq_gen = itertools.count()
        self._lock = threading.Lock()
        self._pending_by_hash: dict[str, _QueuedTask] = {}
        self._active_chapter_id: str | None = None
        self._stopped = False
        self._worker = threading.Thread(target=self._run_loop, daemon=True)
        self._worker.start()

    def set_active_chapter(self, chapter_id: str) -> int:
        """Switch active chapter and cancel queued jobs belonging to other chapters."""
        cancelled_count = 0
        with self._lock:
            self._active_chapter_id = chapter_id
            for page_hash, task in list(self._pending_by_hash.items()):
                if task.page.chapter_id != chapter_id:
                    task.cancelled.set()
                    task.future.cancel()
                    del self._pending_by_hash[page_hash]
                    cancelled_count += 1
        return cancelled_count

    def submit(
        self,
        page: PageInput,
        *,
        priority: JobPriority = JobPriority.HIGH,
        force_retranslate: bool = False,
        high_quality: bool = False,
    ) -> Future[TranslatedPageArtifact]:
        """Schedule a page translation job; HIGH requests supersede queued PREFETCH tasks."""
        page_hash = page.resolved_hash()
        with self._lock:
            if self._stopped:
                fut: Future[TranslatedPageArtifact] = Future()
                fut.set_exception(RuntimeError("PrefetchScheduler is shut down"))
                return fut

            existing = self._pending_by_hash.get(page_hash)
            if existing is not None and not existing.cancelled.is_set():
                # If already queued at equal or higher priority and no upgrade needed, reuse future.
                if existing.priority <= int(priority) and not (
                    force_retranslate and not existing.force_retranslate
                ):
                    return existing.future
                # Upgrade by cancelling old queued entry and re-enqueuing at higher priority.
                existing.cancelled.set()

            fut = Future()
            task = _QueuedTask(
                priority=int(priority),
                seq=next(self._seq_gen),
                page=page,
                force_retranslate=force_retranslate,
                high_quality=high_quality,
                future=fut,
            )
            self._pending_by_hash[page_hash] = task
            self._queue.put(task)
            return fut

    def _run_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                break

            page_hash = item.page.resolved_hash()
            try:
                if item.cancelled.is_set():
                    if not item.future.done():
                        item.future.cancel()
                    continue

                with self._lock:
                    current_entry = self._pending_by_hash.get(page_hash)
                    if current_entry is item:
                        del self._pending_by_hash[page_hash]
                    if (
                        self._active_chapter_id is not None
                        and item.page.chapter_id != self._active_chapter_id
                    ):
                        item.cancelled.set()
                        if not item.future.done():
                            item.future.cancel()
                        continue

                if not item.future.set_running_or_notify_cancel():
                    continue

                artifact = self._use_case.execute(
                    item.page,
                    force_retranslate=item.force_retranslate,
                    high_quality=item.high_quality,
                )
                item.future.set_result(artifact)
                if self._on_success is not None:
                    self._on_success(artifact)
            except Exception as exc:
                if not item.future.done():
                    item.future.set_exception(exc)
                if self._on_error is not None:
                    self._on_error(page_hash, JobPriority(item.priority), exc)
            finally:
                self._queue.task_done()

    def shutdown(self, *, wait: bool = True) -> None:
        """Stop the background worker cleanly and cancel unstarted queued tasks."""
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            for task in self._pending_by_hash.values():
                task.cancelled.set()
                task.future.cancel()
            self._pending_by_hash.clear()
        self._queue.put(None)
        if wait:
            self._worker.join(timeout=5.0)
