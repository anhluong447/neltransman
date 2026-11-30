# Design Spec: NelManTrans MangaDex Desktop Clone & Fluent UI/UX Overhaul

**Date:** 2026-11-28
**Branch Strategy:** Delivered via milestone branches `m7-*`..`m9-*` cut from `develop`, merged via GitHub PRs after tests & post-milestone brainstorm checkpoints.
**Status:** Approved — Zen Reader embedded inside `FluentWindow` (auto-collapsing nav with back button & `F11` fullscreen). Proceeding to implementation plan.

---

## 1. Intent & Why

Transform **NelManTrans** from a single-screen local reader into a standalone **MangaDex Desktop Client + Live AI Vietnamese Translator**. Instead of requiring a separate browser tab and Tampermonkey userscript, the desktop app connects directly to MangaDex using the user's own connection to browse, search, view manga details/chapters, track reading history/library, and read any language (`ja`, `en`, `zh`, `ko`, etc.) translated live into Vietnamese via the existing M1–M4 Clean Architecture pipeline (`ComicTextDetectorOnnx` → `AgyCliTranslator` → `OpenCvPillowRenderer` → `SqliteMangaRepository`).

### Goals
- Complete multi-screen desktop UX inspired by **MangaDex**, **Houdoku**, **Mangayomi**, and **Suwayomi**:
  1. **Explore & Search** (MangaDex catalog grid, cover art, language/status/sort filters)
  2. **Library & Reading History** (bookmarked series + "Continue Reading" progress)
  3. **Manga Detail & Chapter Feed** (cover hero, tags, language switcher `All / JA / EN / ZH / KO`, chapter list with per-chapter AI cache progress, integrated series Glossary tab)
  4. **Zen AI Reader** (auto-hide floating HUD, instant original → fade-in translation, `Space` peek, click-directly-on-bubble edit/retranslate popover, seamless chapter-to-chapter reading + cross-chapter prefetch)
- Multi-source-language translation support (`ja`, `zh`, `ko`, `en`, `auto` → `vi`).
- Strict **Clean Architecture + MVI** compliance (`presentation/views/` uses `PySide6-Fluent-Widgets`; all MVI state/reducers remain 100% Qt-free).

### Non-Goals & Anti-Goals
- **Non-goal:** Multi-user web hosting, account login/sync with MangaDex user tokens, or downloading entire series in bulk as CBZ/PDF for redistribution.
- **Anti-goal:** Never scrape HTML with a headless browser when MangaDex's official public REST API (`api.mangadex.org`) already returns clean JSON + full-resolution `@Home` image URLs; never block the Qt GUI thread during API/image/AI calls.

---

## 2. Approaches Considered & Selection

| Approach | Summary | Tradeoff | Decision |
| :--- | :--- | :--- | :--- |
| **A. `PySide6-Fluent-Widgets` (`qfluentwidgets`)** | WinUI 3 Fluent Design components (`FluentWindow`, `NavigationInterface`, `CardWidget`, `FlowLayout`, `InfoBar`, `CommandBar`, `Flyout`) directly on PySide6. | Keeps 100% Python single-process MVI architecture and existing `FadePageCanvas`; slightly less flashy than custom CSS animations. | **SELECTED** |
| **B. Embedded Web UI (`QWebEngineView` + React/Tailwind)** | FastAPI serves a React SPA inside `QWebEngineView`. | Closest visual parity to web apps, but splits codebase into Python + JS/TS, adds Chromium memory overhead, and duplicates MVI state across IPC. | Rejected |
| **C. Raw Qt Widgets + Manual QSS** | Hand-styled standard Qt widgets. | Zero new deps, but requires excessive custom QSS maintenance to reach modern desktop UX quality. | Rejected |

---

## 3. Multilingual Translation Capability (`JA / ZH / KO / EN → VI`)

1. **Detection (`ComicTextDetectorOnnx`)**: Model outputs classes covering both CJK (`ja`/`zh`/`ko`) and Latin (`eng`) text boxes plus pixel masks.
2. **Translation (`AgyCliTranslator`)**: `gemini-3.8-flash-low` reads Set-of-Mark images across Japanese, Chinese, Korean, and English naturally.
3. **Required M7 Enhancement**:
   - Add `source_language: str = "auto"` and `reading_direction: Literal["rtl", "ltr"] = "rtl"` to `TranslationContext` / `PageInput`.
   - Update `build_manga_translation_prompt()` to adapt translation guidance based on `source_language` (e.g., Japanese honorifics/SFX, Chinese Hán-Việt/idioms, Korean kinship terms, English natural localization).
   - Add optional `rtl=True/False` parameter to `sort_boxes_manga_order()` in `domain/reading_order.py` so Western/Korean LTR horizontal panels sort cleanly left-to-right when needed.

---

## 4. Visual Design System (Dark-First MangaDex Fluent Theme)

Guided by Fluent Design & `ui-ux-pro-max` contrast rules (`>= 4.5:1` text contrast, `>= 3:1` UI element contrast, crisp surface separation):
- **Palette:**
  - App Canvas / Reader Backdrop: `#0F1014` (Reader Zen mode `#090A0D`)
  - Surface / Cards (`CardWidget`): `#181A20` (Hover `#20232C`, Border `#2B2F3B`)
  - Elevated Panels / Floating HUD / Flyouts: `#222530` (90% opacity backdrop in Reader)
  - Primary Accent (MangaDex Coral-Orange): `#FF6740` (Hover `#FF7C59`)
  - Text: Primary `#F4F4F6`, Secondary `#A1A6B5`, Muted `#6E7385`
  - Semantic Badges: Cached/Ready `#34D399`, Translating `#FBBF24`, Error `#F87171`
- **Typography:** `Segoe UI Variable` / `Segoe UI` (system UI), `Segoe UI Semibold` for Vietnamese comic text rendering.

---

## 5. Screen Architecture & Clean Architecture Additions

### Screen Flow
1. **`FluentWindow` Shell (`MainWindow`)** — Left collapsible `NavigationInterface`:
   - `Khám phá` (Explore / Search MangaDex)
   - `Tủ truyện` (Saved Library + Bookmarks)
   - `Lịch sử đọc` (Recent Chapters + Resume Page)
   - `Đang đọc` (Quick jump back into active Zen Reader)
   - `Cài đặt` (Model tier live/Pro, default source language filter, reader mode)
2. **ExploreView (`explore`):** Top `SearchLineEdit` + filter pills (`Ngôn ngữ nguồn`, `Sắp xếp: Nổi bật / Mới cập nhật`, `Trạng thái`) + responsive `FlowLayout` of `MangaCoverCard` widgets (2:3 cover thumbnail `.512.jpg` async-loaded, title, language/status pill, hover elevation).
3. **MangaDetailView (`detail`):** Blurred cover hero header + crisp cover + title/author/synopsis/tags + `"Đọc tiếp Ch. X"` primary CTA + `Pivot` tabs:
   - **Danh sách chương:** Filter by translated/raw language (`Tất cả`, `JA`, `EN`, `ZH`, `KO`), chapter rows showing scan group, upload date, and cached/total pages indicator.
   - **Glossary bộ truyện:** Manage series character/term rules directly before or during reading.
4. **ZenReaderView (`reader`):**
   - **Auto-hide floating HUD** (top bar: back to detail, chapter title, chapter prev/next, mode switcher `Single / Double / Long Strip`, `Pro Retranslate`, `Glossary Drawer`; bottom bar: interactive page scrubber slider + page status). Idle cursor timer (2.0s) fades HUD out cleanly for distraction-free reading.
   - **Direct Bubble Inspection:** Click/right-click directly on a detected bounding box on the rendered page to open a lightweight `Flyout` anchored at that bubble — inspect original text, edit Vietnamese translation in place, and immediately re-render without opening a bulky permanent sidebar.
   - **Seamless Chapter Navigation:** Reaching the end of chapter `N` offers one-click / arrow-advance into chapter `N+1` and pre-triggers prefetch for page 0 of `N+1`.

### Clean Architecture Layers Touched
- **`domain/`**:
  - `catalog_models.py`: `MangaSeries`, `ChapterInfo`, `ReadingProgress`, `CatalogQuery`.
  - `ports.py`: Add `MangaCatalogPort` & `LibraryRepositoryPort`.
  - `reading_order.py`: Add `rtl: bool = True` option.
- **`application/`**:
  - `catalog_use_cases.py`: `SearchMangaUseCase`, `GetMangaDetailUseCase`, `LoadRemoteChapterUseCase`, `ManageLibraryUseCase`.
- **`infrastructure/`**:
  - `catalog/mangadex_client.py`: Implements `MangaCatalogPort` via `api.mangadex.org` + `uploads.mangadex.org` with rate-limiting (`<= 4 req/s`), `429 Retry-After` backoff, `User-Agent`, and in-memory/disk cover thumbnail cache.
  - `storage/sqlite_repositories.py`: Add `library_series`, `reading_progress`, and chapter page-cache count queries.
- **`presentation/` (Strict MVI, Qt-free core)**:
  - `presentation/app/` (`AppState`, `AppIntent`, `AppEffect`, `reduce_app`, `AppStore`) managing navigation (`explore` / `detail` / `library` / `history` / `reader` / `settings`), catalog queries, detail loading, and coordinating with `ReaderState`/`ReaderStore`.
  - `presentation/views/` (`FluentWindow`, `ExploreInterface`, `MangaDetailInterface`, `LibraryInterface`, `ZenReaderInterface`, `BubbleEditFlyout`, async `CoverImageLoader`).

---

## 6. Proposed Delivery Milestones (Continuing from M6)

- **M7 (`m7-mangadex-catalog`):** Domain catalog models/ports, `source_language` + `rtl/ltr` reading order & prompt support, `MangaDexApiClient` (with rate limiter & cover cache), SQLite library/history extensions, catalog use cases + full unit/contract tests.
- **M8 (`m8-fluent-shell-catalog-ui`):** Install `PySide6-Fluent-Widgets`, implement Qt-free `AppStore`/`reduce_app` MVI navigation/catalog/detail state, build `MainWindow` (`FluentWindow`), `ExploreInterface`, `MangaDetailInterface`, `LibraryInterface`, `HistoryInterface`, `SettingsInterface` + MVI unit & `pytest-qt` tests.
- **M9 (`m9-zen-reader-ux`):** Rebuild `ZenReaderInterface` (auto-hide floating HUD, click-on-bubble `Flyout` editor, cross-chapter seamless navigation + prefetch, `InfoBar` toasts, complete E2E MangaDex-catalog-to-Zen-Reader integration test).

---

## 7. Decisions Resolved
1. **Window Layout:** Zen Reader opens embedded inside `FluentWindow` (automatically hiding/collapsing the left navigation bar while reading, with a `◀ Quay lại chi tiết truyện` button and `F11` fullscreen toggle).
2. **Design Doc Approval:** Approved by user; see `docs/superpowers/plans/2026-11-28-mangadex-fluent-ui-redesign.md` for M7–M9 task breakdown and checklists.
