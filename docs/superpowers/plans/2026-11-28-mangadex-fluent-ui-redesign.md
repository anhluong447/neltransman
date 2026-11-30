# MangaDex Fluent UI/UX Overhaul (M7–M9) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Transform NelManTrans into a standalone MangaDex Desktop Client + Live AI Vietnamese Translator using `PySide6-Fluent-Widgets` (`qfluentwidgets`), direct `api.mangadex.org` integration, Clean Architecture, and Qt-free MVI.

**Architecture:** `M7` builds the MangaDex catalog domain contracts, multilingual (`ja`/`zh`/`ko`/`en`/`auto`) prompt + RTL/LTR reading-order support, rate-limited `MangaDexApiClient`, and SQLite library/history persistence. `M8` builds the Qt-free `AppStore` MVI shell + `PySide6-Fluent-Widgets` `MainWindow` with Explore, Manga Detail, Library, History, and Settings interfaces. `M9` replaces the legacy reader with an embedded `ZenReaderInterface` featuring auto-hiding floating HUD, widget-to-image coordinate bubble-click `Flyout` editing, and seamless cross-chapter navigation/prefetch.

**Tech Stack:** Python 3.12 (`.venv` only), `PySide6>=6.8.0`, `PySide6-Fluent-Widgets>=1.11.0`, `httpx>=0.27.0`, `sqlite3` (WAL), `pytest`, `pytest-qt`, `ruff`.

**Spec:** [`docs/superpowers/specs/2026-11-28-mangadex-fluent-ui-redesign-design.md`](../specs/2026-11-28-mangadex-fluent-ui-redesign-design.md)

## Global Constraints
- Strictly use `D:\Shits\Prj\nelmantrans\.venv` (`uv pip install --python .venv\Scripts\python.exe ...`, `.venv\Scripts\pytest.exe`, `.venv\Scripts\ruff.exe`). Never install globally.
- Clean Architecture boundaries in `tests/unit/test_architecture_boundaries.py` MUST pass (`domain` pure, `application` imports only `domain` + stdlib, `presentation/app/` & `presentation/reader/` zero `PySide6`, `presentation/views/` zero `infrastructure`).
- Each milestone (`M7`, `M8`, `M9`) runs on its own branch `m<n>-<slug>` cut from `develop`, commits per completed feature, runs a Post-Milestone Brainstorm & Audit Checkpoint, and merges via GitHub PR (`gh pr create` + `gh pr merge`) into `develop`.
- Dark-first palette: Canvas `#0F1014`, Zen `#090A0D`, Card `#181A20`, Elevated `#222530`, Border `#2B2F3B`, Accent `#FF6740`, Text `#F4F4F6` / `#A1A6B5`.

## Review Focus
- MangaDex `429 Too Many Requests` / network failures: token-bucket rate limiter (`<= 4 req/s`) + `Retry-After` backoff + non-blocking UI `InfoBar` error surfacing.
- External/licensed chapters (`externalUrl` non-null or `pages == 0`): flagged `is_external=True` and disabled cleanly rather than crashing on empty `@Home` `data[]`.
- Missing cover art or missing English/Vietnamese manga titles: deterministic title fallback (`vi -> en -> ja-ro -> ja -> first -> "Untitled"`) and safe placeholder cover rendering.
- Embedded `ZenReaderInterface` inside `FluentWindow`: hides `navigationInterface` on enter and restores it cleanly when navigating back (`◀ Quay lại`) or pressing `Esc`.
- Aspect-ratio letterboxed `FadePageCanvas` click-to-bubble hit-testing: exact `widget_point_to_image_coords()` mapping verified across arbitrary widget sizes.

---

## Milestone 7 (`m7-mangadex-catalog`) — Multilingual Domain, MangaDex Client & Library Storage

### Task 1: Domain Catalog Models, Multilingual Context & Ports
**Files:**
- Create: `src/nelmantrans/domain/catalog_models.py`
- Modify: `src/nelmantrans/domain/models.py`
- Modify: `src/nelmantrans/domain/ports.py`
- Modify: `src/nelmantrans/domain/reading_order.py`
- Test: `tests/unit/test_catalog_domain.py`, `tests/unit/test_reading_order.py`

**Interfaces:**
- Produces: `MangaSeries`, `ChapterInfo`, `ReadingProgress`, `CatalogQuery`, `CatalogSort`, `ReadingDirection`, `MangaCatalogPort`, `LibraryRepositoryPort`, `sort_boxes_manga_order(boxes, *, rtl=True)`.

- [ ] **Step 1: Write failing unit tests for catalog models & LTR/RTL sorting**
  - `tests/unit/test_catalog_domain.py`: test `MangaSeries`, `ChapterInfo` external chapter detection, `CatalogQuery` defaults.
  - `tests/unit/test_reading_order.py`: add `test_ltr_reading_order_sorts_left_to_right_within_band` (`rtl=False`).
- [ ] **Step 2: Run tests to verify failure**
  - `.venv\Scripts\pytest.exe tests/unit/test_catalog_domain.py tests/unit/test_reading_order.py -v`
- [ ] **Step 3: Implement `catalog_models.py`, extend `TranslationContext` (`source_language`, `reading_direction`), add `rtl: bool = True` to `sort_boxes_manga_order`, add `MangaCatalogPort` & `LibraryRepositoryPort` to `ports.py`**
- [ ] **Step 4: Run tests + `ruff` and verify PASS**
- [ ] **Step 5: Commit & push** (`feat(m7): add catalog domain models, ports, and RTL/LTR reading order`)

### Task 2: Multilingual Prompt Adaptation & `PageInput` Source Language
**Files:**
- Modify: `src/nelmantrans/application/dtos.py`
- Modify: `src/nelmantrans/application/use_cases.py`
- Modify: `src/nelmantrans/infrastructure/translators/agy_cli_translator.py`
- Test: `tests/unit/test_multilingual_prompt.py`

**Interfaces:**
- Consumes: `TranslationContext.source_language`, `TranslationContext.reading_direction`.
- Produces: `PageInput.source_language`, `build_manga_translation_prompt(...)` adapting cleanly for `ja`, `zh`, `ko`, `en`, `auto`.

- [ ] **Step 1: Write failing test `tests/unit/test_multilingual_prompt.py`** verifying Japanese, Chinese, Korean, and English prompts emit appropriate source-language instructions without mentioning "tiếng Nhật" when `source_language="en"` or `"zh"`.
- [ ] **Step 2: Run test to verify failure**
- [ ] **Step 3: Update `PageInput`, `TranslatePageUseCase`, and `build_manga_translation_prompt`**
- [ ] **Step 4: Run tests + `ruff` and verify PASS**
- [ ] **Step 5: Commit & push** (`feat(m7): support multilingual source_language hints in prompts and DTOs`)

### Task 3: Rate-Limited `MangaDexApiClient` + Disk/Memory Cover Cache
**Files:**
- Create: `src/nelmantrans/infrastructure/catalog/__init__.py`
- Create: `src/nelmantrans/infrastructure/catalog/mangadex_client.py`
- Test: `tests/integration/test_mangadex_client.py`

**Interfaces:**
- Produces: `MangaDexApiClient(MangaCatalogPort)` with `search_manga(query)`, `get_manga_detail(series_id)`, `get_chapter_feed(series_id, languages=...)`, `get_chapter_page_urls(chapter_id)`, `fetch_image(url)` + `httpx.MockTransport` contract tests (`search`, `feed`, `externalUrl` handling, `429 Retry-After` backoff, missing `cover_art` & title fallback).

- [ ] **Step 1: Write failing contract tests in `tests/integration/test_mangadex_client.py` using `httpx.MockTransport`**
- [ ] **Step 2: Run test to verify failure**
- [ ] **Step 3: Implement `MangaDexApiClient` with token-bucket limiter (`<= 4 req/s`), `Retry-After` handling, deterministic title fallback (`vi -> en -> ja-ro -> ja -> first`), and `.512.jpg` cover cache**
- [ ] **Step 4: Run tests + `ruff` and verify PASS**
- [ ] **Step 5: Commit & push** (`feat(m7): add rate-limited MangaDexApiClient and contract tests`)

### Task 4: SQLite Library & Reading Progress + Catalog Use Cases
**Files:**
- Modify: `src/nelmantrans/infrastructure/storage/sqlite_repositories.py`
- Create: `src/nelmantrans/application/catalog_use_cases.py`
- Modify: `src/nelmantrans/application/__init__.py`
- Test: `tests/integration/test_library_repository.py`, `tests/unit/test_catalog_use_cases.py`

**Interfaces:**
- Produces: `SqliteMangaRepository` implementing `LibraryRepositoryPort` (`save_bookmark`, `remove_bookmark`, `list_bookmarks`, `is_bookmarked`, `save_reading_progress`, `get_reading_progress`, `list_reading_history`, `count_cached_pages`); `SearchMangaUseCase`, `GetMangaDetailUseCase`, `LoadRemoteChapterUseCase`, `ManageLibraryUseCase`.

- [ ] **Step 1: Write failing tests for SQLite bookmarks/history and catalog use cases (including concurrent remote page download + external chapter guard)**
- [ ] **Step 2: Run tests to verify failure**
- [ ] **Step 3: Implement SQLite tables (`library_series`, `reading_progress`) and `catalog_use_cases.py`**
- [ ] **Step 4: Run full `pytest` + `ruff` and verify PASS**
- [ ] **Step 5: M7 Post-Milestone Brainstorm & Audit Checkpoint → update `docs/PLAN.md` → PR & merge to `develop`.**

---

## Milestone 8 (`m8-fluent-shell-catalog-ui`) — `PySide6-Fluent-Widgets` Shell, MVI `AppStore` & Catalog Screens

### Task 5: Install `PySide6-Fluent-Widgets` & Create Design Tokens
**Files:**
- Modify: `pyproject.toml`
- Create: `src/nelmantrans/presentation/theme.py`
- Test: verify `import qfluentwidgets` inside `.venv` + `test_architecture_boundaries.py`

- [ ] **Step 1: Install `PySide6-Fluent-Widgets>=1.11.0` strictly into `.venv` and add to `pyproject.toml`**
- [ ] **Step 2: Create `presentation/theme.py` defining dark-first MangaDex Fluent color tokens & QSS helpers**
- [ ] **Step 3: Run `pytest` + `ruff` and commit** (`chore(m8): add PySide6-Fluent-Widgets and dark-first Fluent theme tokens`)

### Task 6: Qt-Free MVI App Navigation, Catalog, Detail & Library Core
**Files:**
- Create: `src/nelmantrans/presentation/app/__init__.py`
- Create: `src/nelmantrans/presentation/app/state.py`
- Create: `src/nelmantrans/presentation/app/intents.py`
- Create: `src/nelmantrans/presentation/app/effects.py`
- Create: `src/nelmantrans/presentation/app/reducer.py`
- Create: `src/nelmantrans/presentation/app/store.py`
- Modify: `tests/unit/test_architecture_boundaries.py` (enforce `presentation/app/` is also Qt-independent!)
- Test: `tests/unit/test_app_reducer.py`

**Interfaces:**
- Produces: `AppScreen` (`EXPLORE`, `LIBRARY`, `HISTORY`, `DETAIL`, `READER`, `SETTINGS`), `AppState`, `AppIntent`, `AppEffect`, `reduce_app`, `AppStore`.

- [ ] **Step 1: Write failing pure unit tests in `tests/unit/test_app_reducer.py`** covering search query dispatch, manga selection → detail loading, bookmark toggle, remote chapter load → route switch to `READER`, and non-blocking error toast effects.
- [ ] **Step 2: Run test to verify failure**
- [ ] **Step 3: Implement `presentation/app/` and extend `test_mvi_core_is_qt_independent`**
- [ ] **Step 4: Run tests + `ruff` and verify PASS**
- [ ] **Step 5: Commit & push** (`feat(m8): add Qt-free MVI AppStore for catalog, detail, library, and navigation`)

### Task 7: FluentWindow Shell + Explore, Detail, Library, History & Settings Views
**Files:**
- Create: `src/nelmantrans/presentation/views/theme_apply.py` (or inside `views/main_window.py`)
- Create: `src/nelmantrans/presentation/views/widgets/manga_card.py`
- Create: `src/nelmantrans/presentation/views/explore_interface.py`
- Create: `src/nelmantrans/presentation/views/detail_interface.py`
- Create: `src/nelmantrans/presentation/views/library_interface.py`
- Create: `src/nelmantrans/presentation/views/settings_interface.py`
- Create: `src/nelmantrans/presentation/views/main_window.py`
- Modify: `src/nelmantrans/presentation/views/__init__.py`
- Modify: `src/nelmantrans/composition/container.py` & `main.py`
- Test: `tests/ui/test_fluent_shell_mvi.py`

- [ ] **Step 1: Write failing `pytest-qt` tests in `tests/ui/test_fluent_shell_mvi.py`** verifying `MainWindow` (`FluentWindow`) renders Explore cards, opens Detail view with chapter list + external badge, toggles bookmark, switches tabs cleanly, and collapses navigation when entering `AppScreen.READER`.
- [ ] **Step 2: Run test to verify failure**
- [ ] **Step 3: Implement Fluent interfaces + `MainWindow` + async `CoverImageLoader` + wire into `AppContainer` & `main.py`**
- [ ] **Step 4: Run full `pytest` + `ruff` and verify PASS**
- [ ] **Step 5: M8 Post-Milestone Brainstorm & Audit Checkpoint → update `docs/PLAN.md` → PR & merge to `develop`.**

---

## Milestone 9 (`m9-zen-reader-ux`) — Zen Reader Overhaul, Bubble-Click Flyout & Cross-Chapter Flow

### Task 8: Coordinate Hit-Testing & Cross-Chapter Reader State Enhancements
**Files:**
- Modify: `src/nelmantrans/presentation/reader/state.py`, `intents.py`, `effects.py`, `reducer.py`, `store.py`
- Create: `src/nelmantrans/presentation/views/coordinate_mapper.py` (or pure helper in `domain/geometry.py`)
- Test: `tests/unit/test_bubble_hit_test.py`, `tests/unit/test_reader_reducer.py`

**Interfaces:**
- Produces: `widget_point_to_image_point(wx, wy, widget_w, widget_h, img_w, img_h) -> tuple[int, int] | None` and `find_box_at_point(boxes, ix, iy) -> DetectedBox | None`; `ReaderState` stores `detected_boxes` per `PageViewModel` + `has_prev_chapter` / `has_next_chapter`; `NextChapterIntent` / `PrevChapterIntent` transitions.

- [ ] **Step 1: Write failing unit tests for letterboxed coordinate hit-testing and cross-chapter reader intents**
- [ ] **Step 2: Run tests to verify failure**
- [ ] **Step 3: Implement coordinate mapper + extend `PageViewModel`/`ReaderState` with `detected_boxes` & chapter boundary actions**
- [ ] **Step 4: Run tests + `ruff` and verify PASS**
- [ ] **Step 5: Commit & push** (`feat(m9): add bubble hit-testing and cross-chapter reader MVI transitions`)

### Task 9: ZenReaderInterface (Auto-Hide HUD, Bubble Flyout, InfoBar) + Full E2E Test
**Files:**
- Create: `src/nelmantrans/presentation/views/zen_reader_interface.py`
- Modify: `src/nelmantrans/presentation/views/main_window.py` (embed `ZenReaderInterface`, wire `Esc` / back button / `F11`)
- Create: `tests/ui/test_zen_reader_mvi.py`
- Create: `tests/e2e/test_mangadex_catalog_to_reader_e2e.py`

- [ ] **Step 1: Write failing `pytest-qt` tests (`test_zen_reader_mvi.py`) and E2E test (`test_mangadex_catalog_to_reader_e2e.py`)** verifying:
  - Auto-hide floating HUD shows on mouse move and hides after idle timer.
  - Clicking directly on a translated bubble opens the inline edit `Flyout` and dispatches `EditBoxIntent`.
  - Spacebar peeks original; slider scrubs pages; end-of-chapter triggers `NextChapterIntent` + saves `ReadingProgress` in SQLite.
  - Full E2E: mocked MangaDex API → `AppStore` search → detail → load remote chapter → detect/translate/render → Zen Reader ready → reload hits SQLite cache.
- [ ] **Step 2: Run tests to verify failure**
- [ ] **Step 3: Implement `ZenReaderInterface` and wire into `MainWindow` & `AppContainer`**
- [ ] **Step 4: Run full `pytest` + `ruff` and verify ALL tests pass with 0 errors**
- [ ] **Step 5: M9 Post-Milestone Brainstorm & Audit Checkpoint → update `docs/PLAN.md` → PR & merge to `develop`.**
