"""MVI AppStore wiring catalog/library effects to Application use cases and ReaderStore."""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from time import perf_counter

from nelmantrans.application.catalog_use_cases import (
    GetMangaDetailUseCase,
    LoadRemoteChapterUseCase,
    ManageLibraryUseCase,
    SearchMangaUseCase,
)
from nelmantrans.application.diagnostic_context import (
    bind_diagnostic_context,
    get_diagnostic_context,
    log_event,
)
from nelmantrans.application.dtos import PageInput
from nelmantrans.application.use_cases import UpdateGlossaryUseCase
from nelmantrans.domain.models import GlossaryEntry
from nelmantrans.presentation.app.effects import (
    AppEffect,
    CancelChapterPipelineEffect,
    DispatchLoadChapterToReaderEffect,
    DownloadChapterEffect,
    FetchDetailEffect,
    LoadLibraryAndHistoryEffect,
    RunSearchEffect,
    SaveReadingProgressEffect,
    SaveSeriesDirectionEffect,
    SaveSettingsEffect,
    ShowInfoBannerEffect,
    ToggleBookmarkEffect,
)
from nelmantrans.presentation.app.intents import (
    AppIntent,
    BookmarkUpdatedIntent,
    DetailFailedIntent,
    DetailLoadedIntent,
    ExploreFailedIntent,
    ExploreLoadedIntent,
    LibraryLoadedIntent,
    RemoteChapterFailedIntent,
    RemoteChapterLoadedIntent,
    UpdateChapterLoadingIntent,
)
from nelmantrans.presentation.app.reducer import reduce_app
from nelmantrans.presentation.app.state import AppSettings, AppState
from nelmantrans.presentation.mvi import Store
from nelmantrans.presentation.reader.intents import (
    LoadChapterIntent,
    SetPreferHighQualityIntent,
    SwitchModeIntent,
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
        self._executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="app_io")
        self._settings_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="settings_io"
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
        elif isinstance(intent, (RemoteChapterLoadedIntent, RemoteChapterFailedIntent)):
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

            self._submit(_work_library, "library")
            return

        if isinstance(effect, DownloadChapterEffect):
            def _work_download() -> None:
                if self._closed or effect.request_id != self.state.chapter_request_id:
                    log_event(_LOG, "app.request.ignored", reason="stale_chapter")
                    return
                try:
                    loaded = self._load_chapter_uc.execute(effect.chapter)
                except Exception as exc:
                    log_event(_LOG, "app.request.failed", level=logging.ERROR, exc_info=True)
                    msg = str(exc)
                    self._run_on_ui(
                        lambda m=msg: self.dispatch(
                            RemoteChapterFailedIntent(m, request_id=effect.request_id)
                        )
                    )
                    return
                page_errors = tuple(sorted(getattr(loaded, "page_errors", {}).items()))
                log_event(
                    _LOG, "app.chapter.downloaded", chapter_id=effect.chapter.chapter_id,
                    page_count=len(loaded.page_images), missing_count=len(page_errors),
                )
                if self._closed or effect.request_id != self.state.chapter_request_id:
                    log_event(_LOG, "app.request.ignored", reason="stale_chapter_after_download")
                    return

                # Batch-5 Gate: prepare initial 5-page batch before opening Reader
                pre_translated: dict[int, object] = {}
                total_imgs = len(loaded.page_images)
                if total_imgs > 0:
                    clamp_idx = max(0, min(total_imgs - 1, effect.initial_index))
                    gate_start = (clamp_idx // 5) * 5
                    gate_end = min(total_imgs, gate_start + 5)
                    series = effect.series
                    series_id = series.series_id if series else effect.chapter.series_id
                    series_title = series.title if series else "MangaDex"
                    direction = (
                        self.state.series_direction_override
                        or (
                            series.default_reading_direction.value
                            if series is not None
                            else ("rtl" if effect.chapter.language == "ja" else "ltr")
                        )
                    )
                    src_lang = effect.chapter.language.strip() or (
                        self.state.settings.default_source_language
                        if self.state.settings.default_source_language not in ("", "all")
                        else "auto"
                    )
                    gate_trace = str(
                        get_diagnostic_context().get("trace_id") or f"chapter-{effect.request_id}"
                    )
                    gate_pages = tuple(
                        PageInput(
                            series_id=series_id,
                            series_title=series_title,
                            chapter_id=effect.chapter.chapter_id,
                            chapter_label=effect.chapter.display_label,
                            page_index=i,
                            image_bytes=loaded.page_images[i],
                            source_language=src_lang,
                            reading_direction=direction,
                            trace_id=gate_trace,
                        )
                        for i in range(gate_start, gate_end)
                        if loaded.page_images[i]
                    )
                    gate_total = len(gate_pages)
                    if gate_total > 0:
                        done_count = 0
                        stage_txt = (
                            f"Đang phân tích & dịch trang {gate_start + 1}–{gate_end} "
                            f"(0/{gate_total})..."
                        )
                        self._run_on_ui(
                            lambda st=stage_txt, tot=gate_total: self.dispatch(
                                UpdateChapterLoadingIntent(
                                    st, done=0, total=tot, request_id=effect.request_id
                                )
                            )
                        )

                        def _on_gate_page(p_idx: int, art: object) -> None:
                            nonlocal done_count
                            pre_translated[p_idx] = art
                            done_count += 1
                            if self._closed or effect.request_id != self.state.chapter_request_id:
                                return
                            st_msg = (
                                f"Đang dịch & xóa chữ trang {gate_start + 1}–{gate_end} "
                                f"({done_count}/{gate_total})..."
                            )
                            dc = done_count
                            self._run_on_ui(
                                lambda m=st_msg, d=dc, tot=gate_total: self.dispatch(
                                    UpdateChapterLoadingIntent(
                                        m, done=d, total=tot, request_id=effect.request_id
                                    )
                                )
                            )

                        try:
                            fut = self._reader_store.submit_gate_batch(
                                gate_pages,
                                high_quality=self.state.settings.prefer_high_quality,
                                on_page_done=_on_gate_page,
                            )
                            fut.result()
                        except Exception:
                            log_event(
                                _LOG, "app.chapter.gate_fallback", level=logging.WARNING,
                                exc_info=True,
                            )

                if self._closed or effect.request_id != self.state.chapter_request_id:
                    log_event(_LOG, "app.request.ignored", reason="stale_chapter_after_gate")
                    return

                pre_tuple = tuple(sorted(pre_translated.items()))
                self._run_on_ui(
                    lambda res=loaded, pe=page_errors, pt=pre_tuple: self.dispatch(
                        RemoteChapterLoadedIntent(
                            chapter=res.chapter,
                            page_images=res.page_images,
                            initial_index=effect.initial_index,
                            series=effect.series,
                            request_id=effect.request_id,
                            page_errors=pe,
                            pre_translated=pt,
                        )
                    )
                )

            self._submit(_work_download, "chapter", effect.request_id)
            return

        if isinstance(effect, CancelChapterPipelineEffect):
            self._reader_store.cancel_pending("")
            return

        if isinstance(effect, SaveReadingProgressEffect):
            def _work_progress() -> None:
                if self._closed:
                    return
                with bind_diagnostic_context(
                    chapter_id=effect.progress.chapter_id, page_index=effect.progress.page_index,
                ):
                    self._library_uc.save_progress(effect.progress)
                    log_event(_LOG, "app.progress.saved")

            self._submit(_work_progress, "progress")
            return

        if isinstance(effect, SaveSettingsEffect):
            settings_obj = effect.settings
            if isinstance(settings_obj, AppSettings):
                self._reader_store.dispatch(
                    SetPreferHighQualityIntent(settings_obj.prefer_high_quality)
                )
                save_settings = self._settings_saver
                if save_settings is not None:
                    self._submit(
                        lambda: save_settings(settings_obj), "settings",
                        executor=self._settings_executor,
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
            series_title = series.title if series else "MangaDex"
            direction = effect.reading_direction
            glossary = self._glossary_uc.get_glossary(series_id)
            log_event(
                _LOG, "app.chapter.handoff", level=logging.INFO,
                chapter_id=effect.chapter.chapter_id,
                page_count=len(effect.page_images), page_index=effect.initial_index,
                reading_direction=direction,
            )
            src_lang = effect.chapter.language.strip() or effect.fallback_source_language or "auto"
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

    def shutdown(self, *, wait: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        self._executor.shutdown(wait=wait, cancel_futures=True)
        self._settings_executor.shutdown(wait=wait)
