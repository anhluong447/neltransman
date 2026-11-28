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
    task_key: tuple[str, str, str, str] = field(compare=False, default=("", "", "", ""))
    page: PageInput | None = field(compare=False, default=None)
    force_retranslate: bool = field(compare=False, default=False)
    high_quality: bool = field(compare=False, default=False)
    future: Future[TranslatedPageArtifact] = field(compare=False, default_factory=Future)
    cancelled: threading.Event = field(compare=False, default_factory=threading.Event)
    is_stop: bool = field(compare=False, default=False)


def _make_task_key(page: PageInput) -> tuple[str, str, str, str]:
    return (
        page.chapter_id,
        page.resolved_hash(),
        page.reading_direction,
        page.source_language,
    )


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
        self._queue: queue.PriorityQueue[_QueuedTask] = queue.PriorityQueue()
        self._seq_gen = itertools.count()
        self._lock = threading.Lock()
        self._pending_by_key: dict[tuple[str, str, str, str], _QueuedTask] = {}
        self._inflight_by_key: dict[tuple[str, str, str, str], _QueuedTask] = {}
        self._active_chapter_id: str | None = None
        self._stopped = False
        self._worker = threading.Thread(target=self._run_loop, daemon=True)
        self._worker.start()

    def set_active_chapter(self, chapter_id: str) -> int:
        """Switch active chapter and cancel queued jobs belonging to other chapters."""
        cancelled_count = 0
        with self._lock:
            self._active_chapter_id = chapter_id
            for key, task in list(self._pending_by_key.items()):
                if task.page is not None and task.page.chapter_id != chapter_id:
                    task.cancelled.set()
                    if not task.future.done():
                        task.future.cancel()
                    del self._pending_by_key[key]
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
        key = _make_task_key(page)
        with self._lock:
            if self._stopped:
                fut: Future[TranslatedPageArtifact] = Future()
                fut.set_exception(RuntimeError("PrefetchScheduler is shut down"))
                return fut

            if not force_retranslate:
                inflight = self._inflight_by_key.get(key)
                if inflight is not None and not inflight.cancelled.is_set() and (
                    not high_quality or inflight.high_quality
                ):
                    return inflight.future

                existing = self._pending_by_key.get(key)
                if existing is not None and not existing.cancelled.is_set():
                    if existing.priority <= int(priority) and (
                        not high_quality or existing.high_quality
                    ):
                        return existing.future
                    existing.cancelled.set()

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
            return fut

    def _run_loop(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item.is_stop:
                    break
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
                        and item.page.chapter_id != self._active_chapter_id
                    ):
                        item.cancelled.set()
                        if not item.future.done():
                            item.future.cancel()
                        continue

                    self._inflight_by_key[item.task_key] = item

                if not item.future.set_running_or_notify_cancel():
                    continue

                try:
                    artifact = self._use_case.execute(
                        item.page,
                        force_retranslate=item.force_retranslate,
                        high_quality=item.high_quality,
                    )
                    if not item.future.done():
                        item.future.set_result(artifact)
                    if self._on_success is not None:
                        self._on_success(artifact)
                except Exception as exc:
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
                for task in self._pending_by_key.values():
                    task.cancelled.set()
                    if not task.future.done():
                        task.future.cancel()
                self._pending_by_key.clear()
                self._queue.put(
                    _QueuedTask(priority=-1, seq=-1, is_stop=True)
                )
        if wait and self._worker.is_alive():
            self._worker.join(timeout=5.0)
