"""MVI AppStore wiring catalog/library effects to Application use cases and ReaderStore."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from nelmantrans.application.catalog_use_cases import (
    GetMangaDetailUseCase,
    LoadRemoteChapterUseCase,
    ManageLibraryUseCase,
    SearchMangaUseCase,
)
from nelmantrans.application.use_cases import UpdateGlossaryUseCase
from nelmantrans.domain.models import GlossaryEntry
from nelmantrans.presentation.app.effects import (
    AppEffect,
    DispatchLoadChapterToReaderEffect,
    DownloadChapterEffect,
    FetchDetailEffect,
    LoadLibraryAndHistoryEffect,
    RunSearchEffect,
    SaveReadingProgressEffect,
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
)
from nelmantrans.presentation.app.reducer import reduce_app
from nelmantrans.presentation.app.state import AppState
from nelmantrans.presentation.mvi import Store
from nelmantrans.presentation.reader.intents import LoadChapterIntent, SwitchModeIntent
from nelmantrans.presentation.reader.state import ReaderMode
from nelmantrans.presentation.reader.store import ReaderStore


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
        self._executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="app_io")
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
        self._ui_invoker(fn)

    def _handle_effect(self, effect: AppEffect) -> None:
        if isinstance(effect, RunSearchEffect):
            def _work_search() -> None:
                try:
                    items = self._search_uc.execute(effect.query)
                except Exception as exc:
                    msg = str(exc)
                    self._run_on_ui(lambda m=msg: self.dispatch(ExploreFailedIntent(m)))
                    return
                self._run_on_ui(lambda res=items: self.dispatch(ExploreLoadedIntent(res)))

            self._executor.submit(_work_search)
            return

        if isinstance(effect, FetchDetailEffect):
            def _work_detail() -> None:
                try:
                    detail = self._detail_uc.execute(
                        effect.series_id,
                        languages=effect.languages,
                    )
                except Exception as exc:
                    msg = str(exc)
                    self._run_on_ui(lambda m=msg: self.dispatch(DetailFailedIntent(m)))
                    return
                self._run_on_ui(lambda d=detail: self.dispatch(DetailLoadedIntent(d)))

            self._executor.submit(_work_detail)
            return

        if isinstance(effect, ToggleBookmarkEffect):
            bookmarked = self._library_uc.toggle_bookmark(effect.series)
            self.dispatch(BookmarkUpdatedIntent(effect.series.series_id, bookmarked))
            return

        if isinstance(effect, LoadLibraryAndHistoryEffect):
            bookmarks = self._library_uc.list_bookmarks()
            history = self._library_uc.list_history()
            self.dispatch(LibraryLoadedIntent(bookmarks=bookmarks, history=history))
            return

        if isinstance(effect, DownloadChapterEffect):
            def _work_download() -> None:
                try:
                    loaded = self._load_chapter_uc.execute(effect.chapter)
                except Exception as exc:
                    msg = str(exc)
                    self._run_on_ui(lambda m=msg: self.dispatch(RemoteChapterFailedIntent(m)))
                    return
                self._run_on_ui(
                    lambda res=loaded: self.dispatch(
                        RemoteChapterLoadedIntent(
                            chapter=res.chapter,
                            page_images=res.page_images,
                            initial_index=effect.initial_index,
                        )
                    )
                )

            self._executor.submit(_work_download)
            return

        if isinstance(effect, SaveReadingProgressEffect):
            self._library_uc.save_progress(effect.progress)
            return

        if isinstance(effect, DispatchLoadChapterToReaderEffect):
            series = effect.series
            series_id = series.series_id if series else effect.chapter.series_id
            series_title = series.title if series else "MangaDex"
            direction = (
                series.default_reading_direction.value if series else "rtl"
            )
            glossary = self._glossary_uc.get_glossary(series_id)
            self._reader_store.dispatch(
                LoadChapterIntent(
                    series_id=series_id,
                    series_title=series_title,
                    chapter_id=effect.chapter.chapter_id,
                    chapter_label=effect.chapter.display_label,
                    page_images=effect.page_images,
                    initial_index=effect.initial_index,
                    source_language=effect.chapter.language or "auto",
                    reading_direction=direction,
                    glossary=glossary,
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

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False)
