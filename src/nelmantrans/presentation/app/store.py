"""MVI AppStore wiring catalog/library effects to Application use cases and ReaderStore."""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from contextvars import copy_context
from time import perf_counter

from nelmantrans.application.catalog_use_cases import (
    GetMangaDetailUseCase,
    LoadedRemoteChapter,
    LoadRemoteChapterUseCase,
    ManageLibraryUseCase,
    SearchMangaUseCase,
)
from nelmantrans.application.diagnostic_context import (
    bind_diagnostic_context,
    get_diagnostic_context,
    log_event,
)
from nelmantrans.application.dtos import PageInput, TranslatedPageArtifact
from nelmantrans.application.use_cases import UpdateGlossaryUseCase
from nelmantrans.domain.models import GlossaryEntry
from nelmantrans.presentation.app.effects import (
    AppEffect,
    CancelChapterPipelineEffect,
    DispatchLoadChapterToReaderEffect,
    DownloadChapterEffect,
    FetchDetailEffect,
    LoadLibraryAndHistoryEffect,
    ResolveReadingProgressEffect,
    RunSearchEffect,
    SaveReadingProgressEffect,
    SaveSeriesDirectionEffect,
    SaveSettingsEffect,
    ShowInfoBannerEffect,
    ToggleBookmarkEffect,
    UnloadReaderChapterEffect,
)
from nelmantrans.presentation.app.intents import (
    AppIntent,
    BookmarkUpdatedIntent,
    DetailFailedIntent,
    DetailLoadedIntent,
    ExploreFailedIntent,
    ExploreLoadedIntent,
    LibraryLoadedIntent,
    ReadingProgressResolvedIntent,
    RemoteChapterFailedIntent,
    RemoteChapterLoadedIntent,
    UpdateChapterLoadingIntent,
)
from nelmantrans.presentation.app.reducer import reduce_app, resolve_reading_direction
from nelmantrans.presentation.app.state import AppScreen, AppSettings, AppState
from nelmantrans.presentation.mvi import Store
from nelmantrans.presentation.reader.intents import (
    LoadChapterIntent,
    SetBatchSizeIntent,
    SetPreferHighQualityIntent,
    SwitchModeIntent,
    UnloadChapterIntent,
)
from nelmantrans.presentation.reader.state import ReaderMode
from nelmantrans.presentation.reader.store import ReaderStore

_LOG = logging.getLogger(__name__)


class AppStore(Store[AppState, AppIntent, AppEffect]):
    """Top-level MVI Store orchestrating MangaDex catalog, library, and ReaderStore handoff."""

    def __init__(
        self,
        *,
        search_use_case: SearchMangaUseCase,
        detail_use_case: GetMangaDetailUseCase,
        load_chapter_use_case: LoadRemoteChapterUseCase,
        library_use_case: ManageLibraryUseCase,
        glossary_use_case: UpdateGlossaryUseCase,
        reader_store: ReaderStore,
        ui_invoker: Callable[[Callable[[], None]], None] | None = None,
        initial_state: AppState | None = None,
        settings_saver: Callable[[AppSettings], None] | None = None,
        direction_getter: Callable[[str], str | None] | None = None,
        direction_saver: Callable[[str, str], None] | None = None,
        on_backend_changed: Callable[[str], None] | None = None,
        on_ocr_batch_size_changed: Callable[[int], None] | None = None,
    ) -> None:
        super().__init__(
            initial_state=initial_state or AppState(),
            reducer=reduce_app,
        )
        self._search_uc = search_use_case
        self._detail_uc = detail_use_case
        self._load_chapter_uc = load_chapter_use_case
        self._library_uc = library_use_case
        self._glossary_uc = glossary_use_case
        self._reader_store = reader_store
        self._ui_invoker = ui_invoker or (lambda fn: fn())
        self._settings_saver = settings_saver
        self._direction_getter = direction_getter
        self._direction_saver = direction_saver
        self._on_backend_changed = on_backend_changed
        self._on_ocr_batch_size_changed = on_ocr_batch_size_changed
        self._last_backend = self.state.settings.translation_backend
        self._last_ocr_batch_size = self.state.settings.ocr_gemini_batch_size
        self._executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="app_io")
        self._persistence_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="local_persistence"
        )
        self._closed = False
        self.register_effect_handler(self._handle_effect)

    def get_glossary(self, series_id: str) -> tuple[GlossaryEntry, ...]:
        """Public accessor for series glossary entries."""
        return self._glossary_uc.get_glossary(series_id)

    def upsert_glossary(
        self, series_id: str, entry: GlossaryEntry
    ) -> tuple[GlossaryEntry, ...]:
        """Insert or update a series glossary entry without exposing internal use cases."""
        return self._glossary_uc.upsert_entries(series_id, (entry,))

    def _run_on_ui(self, fn: Callable[[], None]) -> None:
        if self._closed:
            return
        context = copy_context()
        self._ui_invoker(lambda: context.run(fn))

    def dispatch(self, intent: AppIntent) -> AppState:
        if self._closed:
            return self.state
        previous = self.state
        result = super().dispatch(intent)
        if previous.screen != result.screen:
            log_event(_LOG, "app.navigation.changed", screen=result.screen.value)
        if isinstance(intent, (ExploreLoadedIntent, ExploreFailedIntent)):
            current = previous.search_request_id
            operation = "search"
        elif isinstance(intent, (DetailLoadedIntent, DetailFailedIntent)):
            current = previous.detail_request_id
            operation = "detail"
        elif isinstance(
            intent, (RemoteChapterLoadedIntent, RemoteChapterFailedIntent,
                     ReadingProgressResolvedIntent),
        ):
            current = previous.chapter_request_id
            operation = "chapter"
        else:
            return result
        fields = {
            "intent": type(intent).__name__, "request_id": f"{operation}-{intent.request_id}",
        }
        if current != intent.request_id:
            log_event(_LOG, "app.request.ignored", reason="stale", **fields)
        else:
            log_event(_LOG, "app.request.applied", **fields)
        return result

    def _submit(
        self, fn: Callable[[], None], operation: str, request_id: int | None = None,
        *, executor: ThreadPoolExecutor | None = None,
    ) -> None:
        context = copy_context()

        def work() -> None:
            fields = {"request_id": f"{operation}-{request_id}"} if request_id is not None else {}
            if fields:
                fields["trace_id"] = fields["request_id"]
            with bind_diagnostic_context(**fields):
                started = perf_counter()
                log_event(_LOG, "app.request.started", operation=operation)
                try:
                    fn()
                except Exception:
                    log_event(
                        _LOG, "app.request.failed", level=logging.ERROR, exc_info=True,
                        operation=operation,
                    )
                    raise
                finally:
                    log_event(
                        _LOG, "app.request.finished", operation=operation,
                        duration_ms=round((perf_counter() - started) * 1000, 2),
                    )

        (executor or self._executor).submit(context.run, work)

    def _handle_effect(self, effect: AppEffect) -> None:
        if self._closed:
            return

        if isinstance(effect, RunSearchEffect):
            def _work_search() -> None:
                if self._closed or effect.request_id != self.state.search_request_id:
                    log_event(_LOG, "app.request.ignored", reason="stale_search")
                    return
                try:
                    items = self._search_uc.execute(effect.query)
                except Exception as exc:
                    log_event(_LOG, "app.request.failed", level=logging.ERROR, exc_info=True)
                    msg = str(exc)
                    self._run_on_ui(
                        lambda m=msg: self.dispatch(
                            ExploreFailedIntent(m, request_id=effect.request_id)
                        )
                    )
                    return
                self._run_on_ui(
                    lambda res=items: self.dispatch(
                        ExploreLoadedIntent(res, request_id=effect.request_id)
                    )
                )

            self._submit(_work_search, "search", effect.request_id)
            return

        if isinstance(effect, FetchDetailEffect):
            def _work_detail() -> None:
                if self._closed or effect.request_id != self.state.detail_request_id:
                    log_event(_LOG, "app.request.ignored", reason="stale_detail")
                    return
                try:
                    detail = self._detail_uc.execute(
                        effect.series_id,
                        languages=effect.languages,
                    )
                    dir_override = (
                        self._direction_getter(effect.series_id) or ""
                        if self._direction_getter is not None
                        else ""
                    )
                except Exception as exc:
                    log_event(_LOG, "app.request.failed", level=logging.ERROR, exc_info=True)
                    msg = str(exc)
                    self._run_on_ui(
                        lambda m=msg: self.dispatch(
                            DetailFailedIntent(m, request_id=effect.request_id)
                        )
                    )
                    return
                self._run_on_ui(
                    lambda d=detail, do=dir_override: self.dispatch(
                        DetailLoadedIntent(
                            d, request_id=effect.request_id, direction_override=do
                        )
                    )
                )

            self._submit(_work_detail, "detail", effect.request_id)
            return

        if isinstance(effect, ToggleBookmarkEffect):
            def _work_bookmark() -> None:
                if self._closed:
                    return
                bookmarked = self._library_uc.toggle_bookmark(effect.series)
                self._run_on_ui(
                    lambda bm=bookmarked: self.dispatch(
                        BookmarkUpdatedIntent(effect.series.series_id, bm)
                    )
                )

            self._submit(_work_bookmark, "bookmark")
            return

        if isinstance(effect, LoadLibraryAndHistoryEffect):
            def _work_library() -> None:
                if self._closed:
                    return
                bookmarks = self._library_uc.list_bookmarks()
                history = self._library_uc.list_history()
                self._run_on_ui(
                    lambda b=bookmarks, h=history: self.dispatch(
                        LibraryLoadedIntent(bookmarks=b, history=h)
                    )
                )

            self._submit(_work_library, "library", executor=self._persistence_executor)
            return

        if isinstance(effect, ResolveReadingProgressEffect):
            def resolve_progress() -> None:
                if not self._chapter_request_is_active(effect.request_id):
                    return
                series_id = effect.progress.series_id
                try:
                    detail = self._detail_uc.execute_for_resume(effect.progress)
                    direction = self._direction_getter(series_id) if self._direction_getter else ""
                except Exception as exc:
                    log_event(_LOG, "app.request.failed", level=logging.ERROR, exc_info=True)
                    message = str(exc)
                    self._run_on_ui(
                        lambda: self.dispatch(RemoteChapterFailedIntent(message, effect.request_id))
                    )
                    return
                self._run_on_ui(lambda: self.dispatch(
                    ReadingProgressResolvedIntent(detail, direction or "", effect.request_id)
                ))

            self._submit(resolve_progress, "chapter", effect.request_id)
            return

        if isinstance(effect, DownloadChapterEffect):
            self._reader_store.dispatch(UnloadChapterIntent())

            def _work_download() -> None:
                if not self._chapter_request_is_active(effect.request_id):
                    return
                try:
                    loaded = self._load_chapter_uc.execute(
                        effect.chapter,
                        is_cancelled=lambda: not self._chapter_request_is_active(effect.request_id),
                    )
                    if not any(loaded.page_images):
                        raise ValueError("Không tải được ảnh nào của chương này.")
                except CancelledError:
                    return
                except Exception as exc:
                    log_event(_LOG, "app.request.failed", level=logging.ERROR, exc_info=True)
                    msg = str(exc)
                    self._run_on_ui(
                        lambda: self.dispatch(RemoteChapterFailedIntent(msg, effect.request_id))
                    )
                    return
                log_event(
                    _LOG, "app.chapter.downloaded", chapter_id=effect.chapter.chapter_id,
                    page_count=len(loaded.page_images), missing_count=len(loaded.page_errors),
                )
                self._run_on_ui(lambda: self._start_chapter_gate(effect, loaded))

            self._submit(_work_download, "chapter", effect.request_id)
            return

        if isinstance(effect, CancelChapterPipelineEffect):
            self._reader_store.cancel_pending("")
            return

        if isinstance(effect, UnloadReaderChapterEffect):
            self._reader_store.dispatch(UnloadChapterIntent())
            return

        if isinstance(effect, SaveReadingProgressEffect):
            def _work_progress() -> None:
                with bind_diagnostic_context(
                    chapter_id=effect.progress.chapter_id, page_index=effect.progress.page_index,
                ):
                    self._library_uc.save_progress(effect.progress)
                    log_event(_LOG, "app.progress.saved")

            self._submit(_work_progress, "progress", executor=self._persistence_executor)
            return

        if isinstance(effect, SaveSettingsEffect):
            settings_obj = effect.settings
            if isinstance(settings_obj, AppSettings):
                if settings_obj.translation_backend != self._last_backend:
                    self._last_backend = settings_obj.translation_backend
                    if self._on_backend_changed is not None:
                        self._on_backend_changed(settings_obj.translation_backend)
                if settings_obj.ocr_gemini_batch_size != self._last_ocr_batch_size:
                    self._last_ocr_batch_size = settings_obj.ocr_gemini_batch_size
                    if self._on_ocr_batch_size_changed is not None:
                        self._on_ocr_batch_size_changed(settings_obj.ocr_gemini_batch_size)
                effective_batch = (
                    settings_obj.ocr_gemini_batch_size
                    if settings_obj.translation_backend == "ocr_gemini_api"
                    else 5
                )
                self._reader_store.dispatch(
                    SetPreferHighQualityIntent(settings_obj.prefer_high_quality)
                )
                self._reader_store.dispatch(SetBatchSizeIntent(effective_batch))
                save_settings = self._settings_saver
                if save_settings is not None:
                    self._submit(
                        lambda: save_settings(settings_obj), "settings",
                        executor=self._persistence_executor,
                    )
            return

        if isinstance(effect, SaveSeriesDirectionEffect):
            if self._direction_saver is not None:
                def _work_dir() -> None:
                    if not self._closed:
                        assert self._direction_saver is not None
                        self._direction_saver(effect.series_id, effect.direction)

                self._submit(_work_dir, "reading_direction")
            return

        if isinstance(effect, DispatchLoadChapterToReaderEffect):
            series = effect.series
            series_id = series.series_id if series else effect.chapter.series_id
            series_title = series.title if series else "Truyện trực tuyến"
            direction = effect.reading_direction
            glossary = self._glossary_uc.get_glossary(series_id)
            log_event(
                _LOG, "app.chapter.handoff", level=logging.INFO,
                chapter_id=effect.chapter.chapter_id,
                page_count=len(effect.page_images), page_index=effect.initial_index,
                reading_direction=direction,
            )
            src_lang = effect.chapter.language.strip() or effect.fallback_source_language or "auto"
            effective_batch = (
                self.state.settings.ocr_gemini_batch_size
                if self.state.settings.translation_backend == "ocr_gemini_api"
                else 5
            )
            self._reader_store.dispatch(
                LoadChapterIntent(
                    series_id=series_id,
                    series_title=series_title,
                    chapter_id=effect.chapter.chapter_id,
                    chapter_label=effect.chapter.display_label,
                    page_images=effect.page_images,
                    initial_index=effect.initial_index,
                    source_language=src_lang,
                    reading_direction=direction,
                    glossary=glossary,
                    prefer_high_quality=effect.prefer_high_quality,
                    page_errors=effect.page_errors,
                    pre_translated=effect.pre_translated,
                    batch_size=effective_batch,
                )
            )
            try:
                desired_mode = ReaderMode(self.state.settings.default_reader_mode)
                self._reader_store.dispatch(SwitchModeIntent(desired_mode))
            except ValueError:
                pass
            return

        if isinstance(effect, ShowInfoBannerEffect):
            return

    def _chapter_request_is_active(self, request_id: int) -> bool:
        state = self.state
        return (
            not self._closed and state.screen == AppScreen.LOADING and state.chapter_loading
            and request_id == state.chapter_request_id
        )

    def _start_chapter_gate(
        self, effect: DownloadChapterEffect, loaded: LoadedRemoteChapter,
    ) -> None:
        if not self._chapter_request_is_active(effect.request_id):
            log_event(_LOG, "app.request.ignored", reason="stale_chapter_after_download")
            return

        page_errors = dict(loaded.page_errors)
        pre_translated: dict[int, TranslatedPageArtifact] = {}
        total = len(loaded.page_images)
        current = max(0, min(total - 1, effect.initial_index))
        gate_size = max(0, int(self.state.settings.reader_gate_size))
        series = effect.series
        direction = resolve_reading_direction(self.state, effect.chapter, series)
        source = effect.chapter.language.strip() or self.state.settings.default_source_language
        trace = str(get_diagnostic_context().get("trace_id") or f"chapter-{effect.request_id}")

        def _make_page_input(index: int) -> PageInput:
            return PageInput(
                series_id=series.series_id if series else effect.chapter.series_id,
                series_title=series.title if series else "Truyện trực tuyến",
                chapter_id=effect.chapter.chapter_id,
                chapter_label=effect.chapter.display_label,
                page_index=index,
                image_bytes=loaded.page_images[index],
                source_language=source if source not in ("", "all") else "auto",
                reading_direction=direction,
                trace_id=trace,
                chapter_generation=-effect.request_id,
            )

        # Prewarm local ONNX detection cache for upcoming pages off the network worker lane
        sched = getattr(self._reader_store, "_scheduler", None)
        prewarm = getattr(sched, "prewarm_detection", None)
        if callable(prewarm):
            for idx in range(current, min(total, current + 3)):
                if loaded.page_images[idx]:
                    prewarm(_make_page_input(idx))

        def handoff() -> None:
            if not self._chapter_request_is_active(effect.request_id):
                log_event(_LOG, "app.request.ignored", reason="stale_chapter_after_gate")
                return
            self.dispatch(
                RemoteChapterLoadedIntent(
                    chapter=loaded.chapter, page_images=loaded.page_images,
                    initial_index=effect.initial_index, series=series,
                    request_id=effect.request_id,
                    page_errors=tuple(sorted(page_errors.items())),
                    pre_translated=tuple(sorted(pre_translated.items())),
                )
            )

        if gate_size == 0:
            handoff()
            return

        start = current if gate_size == 1 else current // gate_size * gate_size
        end = min(total, start + gate_size)
        pages = tuple(
            _make_page_input(index)
            for index in range(start, end)
            if loaded.page_images[index]
        )

        if not pages:
            handoff()
            return

        count = len(pages)

        def report_progress(done: int) -> None:
            message = f"Đang phân tích & dịch trang {start + 1}–{end} ({done}/{count})..."
            self.dispatch(
                UpdateChapterLoadingIntent(message, done, count, effect.request_id, "translate")
            )

        def on_page(index: int, artifact: TranslatedPageArtifact) -> None:
            if not self._chapter_request_is_active(effect.request_id) or index in pre_translated:
                return
            pre_translated[index] = artifact
            done = len(pre_translated)
            self._run_on_ui(lambda: report_progress(done))

        def mark_missing() -> None:
            for page in pages:
                if page.page_index not in pre_translated:
                    page_errors.setdefault(
                        page.page_index, "Không dịch được trang. Hãy thử dịch lại.",
                    )

        def complete(future: Future[tuple[TranslatedPageArtifact, ...]]) -> None:
            if not self._chapter_request_is_active(effect.request_id):
                return
            try:
                artifacts = future.result()
            except CancelledError:
                log_event(_LOG, "app.chapter.gate_cancelled")
            except Exception:
                log_event(_LOG, "app.chapter.gate_fallback", level=logging.WARNING, exc_info=True)
            else:
                for page, artifact in zip(pages, artifacts, strict=False):
                    pre_translated.setdefault(page.page_index, artifact)
            mark_missing()
            self._run_on_ui(handoff)

        report_progress(0)
        if not self._chapter_request_is_active(effect.request_id):
            return
        try:
            future = self._reader_store.submit_gate_batch(
                pages, high_quality=self.state.settings.prefer_high_quality, on_page_done=on_page,
            )
        except Exception:
            log_event(_LOG, "app.chapter.gate_fallback", level=logging.WARNING, exc_info=True)
            mark_missing()
            handoff()
        else:
            context = copy_context()
            future.add_done_callback(lambda done: context.run(complete, done))

    def shutdown(self, *, wait: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        self._reader_store.cancel_pending("")
        self._executor.shutdown(wait=wait, cancel_futures=True)
        self._persistence_executor.shutdown(wait=wait)
