# NelManTrans — Kế hoạch triển khai chi tiết (Clean Architecture + MVI)

Tài liệu này mô tả lộ trình phát triển đầy đủ cho **NelManTrans** — ứng dụng đọc và dịch manga live trên desktop Windows, sử dụng **Userscript MangaDex → Local Python App (PySide6 MVI + `comic-text-detector` ONNX + Antigravity CLI `agy`)**.

Mọi milestone tuân thủ nghiêm ngặt **Clean Architecture** (`domain` ← `application` ← `infrastructure` / `presentation` ← `composition`), **MVI** ở tầng giao diện, môi trường `.venv` cô lập, và **bắt buộc có bộ test tự động** trước khi chuyển sang milestone tiếp theo.

> **Quy tắc Git theo Milestone (`M0`, `M1`, ...):**
> - `main` chỉ giữ bản release (hiện tại chỉ có `README.md` rỗng). `develop` hiện là nền tảng **M0** đã hoàn thiện.
> - Từ **M1** trở đi, mỗi milestone bắt buộc phải tách nhánh riêng từ `develop` (đặt tên `m<n>-<slug>`, ví dụ `m1-agy-translator`).
> - Trong nhánh milestone, **commit và push thường xuyên ngay sau mỗi feature/sub-task hoàn chỉnh** (kèm test tương ứng).
> - Sau khi xong code + test của mỗi `M<n>`, **bắt buộc thực hiện bước Brainstorm & Kiểm chứng hậu-Milestone** (rà soát Clean Architecture/MVI, edge cases, test tương tác/smoke thật, cập nhật lại plan cho `M<n+1>` nếu cần).
> - **Quy trình MR chuẩn (từ M3 trở đi):** Đẩy đầy đủ nhánh `m<n>-<slug>` lên `origin` → **tạo Pull Request (MR) vào `develop` với tiêu đề & mô tả đầy đủ** → chỉ merge PR vào `develop` khi toàn bộ `pytest` + `ruff` pass ổn định.

---

## Tổng quan kiến trúc

```text
[Tampermonkey Userscript (MangaDex)]
        │ POST localhost (series, chapter, current_page, page_urls)
        ▼
[infrastructure/bridge] ──► [application: PrefetchScheduler & UseCases]
                                    │
        ┌───────────────────────────┼───────────────────────────┐
        ▼                           ▼                           ▼
[domain: Ports & Models]   [infrastructure/detectors]  [infrastructure/translators]
(BoundingBox, Glossary,    (comic-text-detector ONNX    (agy CLI: gemini-3.8-flash-low
 ReadingOrder, Schemas)     + Set-of-Mark Annotator)     live / Pro re-translate)
        │                                                       │
        └───────────────────────────┬───────────────────────────┘
                                    ▼
                     [infrastructure/renderers & storage]
                     (OpenCV+Pillow adaptive render, SQLite cache/glossary)
                                    │
                                    ▼
                     [presentation (MVI): Intent -> Reducer -> State / Effect -> PySide6 View]
```

---

## Milestone 0 (M0) — Foundation, Guardrails & Phase 0 `agy` Benchmark

### Mục tiêu
- Thiết lập repository sạch, `.venv` cô lập hoàn toàn, rule bền vững (`AGENTS.md`), bộ khung Clean Architecture + MVI, JSON Schema chuẩn cho output của `agy`, và chạy benchmark thực tế `agy` (`gemini-3.8-flash-low`, `--effort low`) trên trang manga thật.

### Phạm vi Clean Architecture & MVI
- `AGENTS.md`: Khai báo luật `.venv`, Dependency Rule, MVI contract và quy tắc test cho mọi AI/contributor.
- `schemas/manga_page_translation.schema.json`: Hợp đồng dữ liệu JSON giữa `agy` và app.
- `src/nelmantrans/domain/models.py`, `ports.py`: Entities (`BoundingBox`, `DetectedBox`, `TranslatedBox`, `GlossaryEntry`, `TranslationContext`, `PageTranslationResult`) và `Protocol` ports.
- `src/nelmantrans/presentation/mvi.py`: Core `Store[StateT, IntentT, EffectT]` độc lập hoàn toàn với PySide6.
- `benchmarks/`: Script tạo Set-of-Mark mẫu + benchmark `agy -p` vs `agy --input-format stream-json --output-format stream-json`.

### Thiết kế & Edge cases chính
- Chặn ngay từ đầu việc tầng `domain`/`application`/`presentation` import nhầm thư viện hạ tầng (`PySide6`, `cv2`, `onnxruntime`, `sqlite3`, `subprocess`).
- Đo rõ trong benchmark: cold-start vs warm turn trong `stream-json`, hành vi của `--json-schema` ở từng turn, xử lý UTF-8 trên Windows pipe, và token usage tích lũy theo turn.

### Bộ Test bắt buộc
- `tests/unit/test_architecture_boundaries.py`: AST import-boundary guard kiểm tra toàn bộ `src/nelmantrans/`.
- `tests/unit/test_translation_schema.py`: Kiểm tra validate schema hợp lệ, thiếu trường bắt buộc, sai enum, thừa field (`additionalProperties: false`).
- `tests/unit/test_mvi_core.py`: Kiểm tra `Store.dispatch`, tính bất biến của `State`, thứ tự emit `State`/`Effect`, và `unsubscribe`.

### Tiêu chí hoàn thành
- `.venv\Scripts\pytest.exe -v` và `.venv\Scripts\ruff.exe check` pass 100%.
- Có số liệu benchmark thực tế tại `benchmarks/results/phase0_benchmark.md` để chốt phương án cho M1.

---

## Milestone 1 (M1) — `agy` Translation Gateway Adapter

### Mục tiêu
- Xây dựng adapter `AgyCliTranslator` triển khai `PageTranslatorPort`, tối ưu theo kết quả benchmark M0 (persistent `stream-json` hoặc single-shot / SDK tùy số liệu đo thực tế).

### Phạm vi Clean Architecture & MVI
- `src/nelmantrans/domain/validation.py`: Parser + JSON schema validator + fallback khôi phục từng box khi output bị lỗi một phần.
- `src/nelmantrans/infrastructure/translators/agy_cli_translator.py`: Quản lý subprocess `agy`, truyền prompt + ảnh Set-of-Mark + `TranslationContext`, tính delta token usage theo turn, tự reset worker sau mỗi `N` trang (10–15 trang) để tránh phình context.
- Hỗ trợ 2 profile model: `live` (`gemini-3.8-flash-low`, `--effort low`) và `high_quality` (`gemini-4-neon-medium` / `claude-sonnet-5-5-medium`).

### Thiết kế & Edge cases chính
- Tự động restart worker nếu process crash hoặc vượt timeout (`--print-timeout` / watchdog).
- Đảm bảo encoding `utf-8` trên `stdin`/`stdout`/`stderr` ở Windows.
- Dùng `--disable-slash-commands` để văn bản manga chứa `/` không kích hoạt nhầm slash command.

### Bộ Test bắt buộc
- `tests/unit/test_translation_validation.py`: Test parse JSON sạch, JSON bọc trong markdown code fence, JSON thiếu box hoặc sai kiểu, fallback an toàn không làm crash app.
- `tests/integration/test_agy_cli_translator_contract.py`: Dùng fake subprocess script mô phỏng NDJSON `stream-json` (multi-turn success, usage delta calculation, session reset tại trang `N+1`, timeout/crash auto-restart).

### Tiêu chí hoàn thành
- Toàn bộ test M0 + M1 pass; adapter chạy ổn định với mock NDJSON và smoke test 1 trang thật qua `agy`.
- **M1 Post-Milestone Brainstorm & Audit (Đã kiểm chứng):**
  - Đã fix bug khóa file `mkstemp` trên Windows khi stage ảnh ngoài `work_dir`.
  - Live smoke test `AgyCliTranslator` trên `sample_page_01_som.jpg` chạy `8.101s` CLI (`10.449s` wall), `0` warnings, SFX trả sạch `"Rẹt"` không dính `*...*`.
  - **Lưu ý cho M2/M4:** Ở `M4` Composition Root, cấu hình SoM temp directory trùng với `AgyTranslatorConfig.work_dir` để tránh copy file mỗi lượt; ở `M2` cần kiểm tra exact input/output tensor của `comictextdetector.pt.onnx` và ExecutionProvider (`DmlExecutionProvider` / `CUDAExecutionProvider` / `CPUExecutionProvider`) trong `.venv` Python 3.12.

---

## Milestone 2 (M2) — Local Text Detector (`comic-text-detector` ONNX) & Set-of-Mark Annotator

### Mục tiêu
- Detect toàn bộ vùng chữ (thoại + SFX + narration) bằng `comic-text-detector` ONNX tận dụng GPU RTX 3050 Ti (CUDA/DirectML, fallback CPU), sắp xếp đúng thứ tự đọc manga, và vẽ ảnh Set-of-Mark đánh số rõ ràng không che mất chữ gốc.

### Phạm vi Clean Architecture & MVI
- `src/nelmantrans/domain/reading_order.py`: Thuật toán thuần sắp xếp `DetectedBox` theo thứ tự đọc manga (cột phải → trái, trên → dưới, gom nhóm theo dải Y giao nhau).
- `src/nelmantrans/infrastructure/detectors/comic_text_detector.py`: Tải/kiểm tra model `comictextdetector.pt.onnx` vào `models/`, chạy ONNX Runtime inference trả về `DetectionOutput` (boxes + mask PNG).
- `src/nelmantrans/infrastructure/detectors/som_annotator.py`: Vẽ khung mỏng + badge số `[1]..[k]` đặt lệch ra mép ngoài box (tự tránh đè chữ trong box nhỏ và tránh vượt biên ảnh).

### Thiết kế & Edge cases chính
- Tự phát hiện Execution Provider tối ưu (`CUDAExecutionProvider` / `DmlExecutionProvider` / `CPUExecutionProvider`) không làm crash nếu thiếu DLL CUDA.
- Trang đôi (double-page spread) hoặc trang không có chữ (tranh toàn cảnh / trang bìa) trả về `boxes = ()` sạch sẽ, bỏ qua bước gọi `agy`.

### Bộ Test bắt buộc
- `tests/unit/test_reading_order.py`: Test sắp xếp 1 cột, 2 cột phải→trái, hai bong bóng cùng hàng ngang nhưng hơi lệch Y.
- `tests/unit/test_som_annotator.py`: Test nhãn số nằm trong kích thước ảnh, không che trung tâm box nhỏ.
- `tests/integration/test_comic_text_detector.py`: Smoke test trên `sample_page_01.jpg` xác nhận phát hiện được box và mask hợp lệ.

### Tiêu chí hoàn thành
- Detect + Set-of-Mark chạy dưới 300ms/trang trên máy local; toàn bộ test M0–M2 pass.
- **M2 Post-Milestone Brainstorm & Audit (Đã kiểm chứng):**
  - `ComicTextDetectorOnnx` chạy qua `DmlExecutionProvider` trên RTX 3050 Ti: cold `147.7ms`, warm `111.2ms` (nhanh gần gấp 3 ngưỡng `300ms`).
  - Kiểm tra trực quan `m2_detected_som_preview.jpg`: phát hiện chính xác 6 khung thoại và nhãn `[1]..[6]` nằm gọn ngoài viền chữ không che nét Nhật.
  - **Lưu ý quan trọng cho M3:** Các box thoại dọc như `[4]` (`51x92`) hay `[6]` (`17x61`) ôm sát cột chữ Nhật trong khi bong bóng trắng xung quanh rộng hơn nhiều → M3 bắt buộc phải mở rộng vùng vẽ ngang bên trong bong bóng đồng màu trước khi wrap/co giãn chữ Việt.

---

## Milestone 3 (M3) — Adaptive Vietnamese Renderer & SQLite Storage

### Mục tiêu
- Render chữ Việt đẹp, dễ đọc lên trang manga gốc và lưu bền vững cache theo `page_hash`, `glossary` theo bộ truyện, `summary` theo chương.

### Phạm vi Clean Architecture & MVI
- `src/nelmantrans/domain/glossary.py`: Hàm thuần `merge_glossary(existing, updates)` giữ bền vững term cũ và bổ sung/cập nhật hợp lệ.
- `src/nelmantrans/infrastructure/renderers/adaptive_renderer.py`:
  - Kiểm tra **color variance** ở rìa box:
    - Thấp (bong bóng trơn): tìm vùng đồng màu để **nới rộng chiều ngang** cho chữ Việt nằm ngang không bị co bé xíu, rồi phủ hình bo tròn cùng màu.
    - Cao (SFX / chữ đè tranh): dùng `mask` từ CTD + `cv2.inpaint` (Telea) xóa nét chữ gốc, vẽ chữ Việt có viền (stroke) tương phản.
  - Tự tính cỡ chữ và xuống dòng hỗ trợ đầy đủ dấu tiếng Việt (font comic chuẩn Unicode).
- `src/nelmantrans/infrastructure/storage/sqlite_repositories.py`: Triển khai `TranslationCachePort` và `GlossaryRepositoryPort` trên SQLite (WAL mode).

### Thiết kế & Edge cases chính
- Hỗ trợ chỉnh tay lại nội dung 1 box và re-render tức thì từ cache `DetectionOutput` + ảnh gốc mà không phải gọi lại `agy`.
- Fallback sang box gốc nếu flood-fill tràn ra ngoài bong bóng hở viền.

### Bộ Test bắt buộc
- `tests/unit/test_glossary_merge.py`: Test merge delta không làm mất term cũ, chuẩn hóa khoảng trắng/case.
- `tests/unit/test_text_layout.py`: Test auto-fit font size + wrap tiếng Việt có dấu (tránh cắt chữ/tràn box).
- `tests/integration/test_renderer_and_sqlite.py`: Render ảnh synthetic (1 bong bóng trắng trơn + 1 vùng nền gradient phức tạp) kiểm tra ảnh đầu ra hợp lệ; test CRUD + WAL + cache hit trên SQLite temp file.

### Tiêu chí hoàn thành
- Render đọc mượt tiếng Việt cả bong bóng dọc lẫn chữ đè nền; test M0–M3 pass 100%.
- **M3 Post-Milestone Brainstorm & Audit (Đã kiểm chứng):**
  - Kiểm tra ảnh render thật phát hiện `comicbd.ttf` trên Windows thiếu 48 glyph tiếng Việt (`ơ, ư, ả, ạ...`) gây ô vuông tofu dù `getbbox()` vẫn khác `None`. Đã thêm bộ kiểm tra `.notdef` (`\uffff`) trong `load_comic_font` + unit test phủ toàn bộ bảng chữ cái có dấu (`segoeuib.ttf`, `tahomabd.ttf`, `arialbd.ttf` đều pass 0 tofu).
  - Phát hiện thêm lỗi bẻ giữa từ (`Asam / i`) ở bong bóng hẹp và đã sửa `_wrap_words_to_width(..., allow_word_split=False)` để ưu tiên giảm cỡ chữ trước khi buộc cắt từ.
  - **Lưu ý cho M4/M5:** SQLite cache đã lưu cả `page_detections` lẫn `page_translations`, giúp `EditBoxTranslationUseCase` và `RetranslatePageUseCase` ở M4/M5 không phải chạy lại ONNX detection.

---

## Milestone 4 (M4) — Application Use Cases & Prefetch Scheduler

### Mục tiêu
- Hoàn thiện tầng `application` điều phối luồng đọc thực tế: ưu tiên trang đang xem (`HIGH`), tự prefetch `N+1`, `N+2` (`PREFETCH`), hủy tác vụ cũ khi người dùng lật trang nhanh, và sửa tay / dịch lại bằng model Pro.

### Phạm vi Clean Architecture & MVI
- `src/nelmantrans/application/use_cases.py`: `TranslatePageUseCase`, `RetranslatePageUseCase`, `EditBoxTranslationUseCase`, `UpdateGlossaryUseCase`.
- `src/nelmantrans/application/scheduler.py`: Priority queue worker pool với cancellation token theo `page_hash` / `chapter_id`.

### Thiết kế & Edge cases chính
- Trang đang hiển thị `N` luôn chen lên đầu hàng đợi nếu đang bận prefetch `N-1`.
- Nếu `agy` trả lỗi mạng/quota ở trang prefetch, không văng popup làm phiền người đọc mà chỉ đánh dấu trạng thái để retry khi người dùng thực sự mở trang đó.

### Bộ Test bắt buộc
- `tests/unit/test_use_cases.py`: Test với fake ports (in-memory) kiểm tra cache-hit bỏ qua detector/translator, `high_quality=True` gọi model Pro, `EditBoxTranslationUseCase` cập nhật đúng box & cache.
- `tests/unit/test_prefetch_scheduler.py`: Test thứ tự ưu tiên `HIGH` vượt mặt `PREFETCH`, và hủy đúng các job cũ khi chuyển chương.

### Tiêu chí hoàn thành
- Logic ứng dụng độc lập hoàn toàn với PySide6 và SQLite; mọi test M0–M4 pass.
- **M4 Post-Milestone Brainstorm & Audit (Đã kiểm chứng):**
  - Đã bổ sung `SomAnnotatorPort` và `DetectionCachePort` vào `domain/ports.py` để tầng `application` hoàn toàn sạch bóng `infrastructure` (đã pass `test_architecture_boundaries.py`).
  - Lỗi dịch của `agy` (empty boxes + warnings) không bị ghi đè vào cache, đảm bảo quay lại trang sẽ tự retry sạch; trang không có chữ bỏ qua `agy` ngay.
  - **Lưu ý cho M5:** Callback `on_success` / `on_error` từ `PrefetchScheduler` chạy trên worker thread → `ReaderStore` / Qt bridge ở M5 phải marshal về Qt main thread qua Signal/Slot trước khi chạm widget, còn `reduce_reader` và `ReaderState` giữ 100% pure Python không phụ thuộc `PySide6`.

---

## Milestone 5 (M5) — PySide6 Fullscreen MVI Reader UI

### Mục tiêu
- Xây dựng trình đọc desktop toàn màn hình theo chuẩn **MVI** thuần túy: hiện ảnh gốc ngay lập tức, fade-in lớp bản dịch, giữ `Space` để soi ảnh gốc, hỗ trợ Single/Double Page & Long Strip, sidebar sửa nhanh & quản lý Glossary.

### Phạm vi Clean Architecture & MVI
- `src/nelmantrans/presentation/reader/state.py`: `ReaderState`, `PageViewModel`, `ReaderMode` (`SINGLE`, `DOUBLE`, `LONG_STRIP`).
- `src/nelmantrans/presentation/reader/intents.py`: `LoadChapterIntent`, `NextPageIntent`, `PrevPageIntent`, `TogglePeekOriginalIntent`, `EditBoxIntent`, `RetranslatePageIntent`, `UpsertGlossaryIntent`, `SwitchModeIntent`...
- `src/nelmantrans/presentation/reader/effects.py`: `RequestPageTranslationEffect`, `TriggerPrefetchEffect`, `ShowToastEffect`, ...
- `src/nelmantrans/presentation/reader/reducer.py`: Pure `reduce_reader(state, intent)`.
- `src/nelmantrans/presentation/reader/store.py`: `ReaderStore` nối effect handlers tới `Application` use cases.
- `src/nelmantrans/presentation/views/`: Thin PySide6 fullscreen reader + collapsible glossary/edit sidebar + opacity fade-in animation.
- `src/nelmantrans/composition/container.py` & `main.py`.

### Bộ Test bắt buộc
- `tests/unit/test_reader_reducer.py`: Test 100% các transition của `reduce_reader` (không cần Qt).
- `tests/ui/test_reader_window_mvi.py`: Dùng `pytest-qt` chạy headless kiểm tra `ReaderWindow` render đúng từ `ReaderState`, phím `Space` / mũi tên phát đúng `Intent`, và view không import trực tiếp `infrastructure`.

### Tiêu chí hoàn thành
- Mở được app đọc folder ảnh local mượt mà với fade-in và sidebar; mọi test M0–M5 pass.
- **M5 Post-Milestone Brainstorm & Audit (Đã kiểm chứng):**
  - `pytest-qt` test phát hiện lỗi PySide6 `QComboBox.itemData` chuyển `StrEnum` thành `QVariant`/`str` làm `SwitchModeIntent` không bắn; đã sửa dùng `.value` + parse `ReaderMode(raw)` và verify xanh 32/32 tests.
  - Phát hiện và sửa closure bug tiềm ẩn ở `ReaderStore` (`except Exception as exc` trong lambda) trước khi chạy UI thật.
  - `test_mvi_core_is_qt_independent` đã mở rộng quét toàn bộ `presentation/reader/` xác nhận MVI core tách bạch hoàn toàn khỏi `PySide6`.
  - **Lưu ý cho M6:** Bridge HTTP chạy trên thread riêng của uvicorn/FastAPI → dùng `QtUiInvoker` + `ReaderStore.dispatch(...)` để đẩy `LoadChapterIntent` / `NavigateToPageIntent` từ MangaDex về UI thread an toàn.

---

## Milestone 6 (M6) — Local HTTP Bridge & MangaDex Tampermonkey Userscript (E2E)

### Mục tiêu
- Kết nối trực tiếp tab MangaDex trên trình duyệt với app desktop **NelManTrans** để vừa mở chương trên web là app tự nhận danh sách trang, metadata bộ truyện/chương, tải ảnh gốc và prefetch trước 2 trang.

### Phạm vi Clean Architecture & MVI
- `src/nelmantrans/infrastructure/bridge/http_server.py`: FastAPI/aiohttp server chỉ bind `127.0.0.1` nhận `POST /v1/chapter/sync` và `POST /v1/page/focus`.
- `userscripts/nelmantrans_mangadex.user.js`: Userscript Tampermonkey gọn nhẹ (~50 dòng) theo dõi URL/DOM/API MangaDex, gửi `{series_id, series_title, chapter_id, chapter_label, current_page, page_urls}` về local bridge.

### Thiết kế & Edge cases chính
- Chỉ bind `127.0.0.1` + kiểm tra origin/token cục bộ để an toàn.
- Xử lý SPA navigation của MangaDex (chuyển chương không reload trang) bằng `history.pushState` / `MutationObserver`.

### Bộ Test bắt buộc
- `tests/integration/test_local_bridge_api.py`: Test endpoint `/v1/chapter/sync` & `/v1/page/focus` (payload hợp lệ, payload thiếu field trả 422, CORS check).
- `tests/e2e/test_full_pipeline_e2e.py`: Server HTTP giả lập MangaDex phát 3 trang mẫu → Bridge nhận sync → Detector + Fake `agy` + Renderer + SQLite chạy hoàn chỉnh → kiểm tra cache hit ở lần truy cập thứ 2.

### Tiêu chí hoàn thành
- Đọc live MangaDex mượt, lật trang kế tiếp gần như 0ms khi prefetch xong; toàn bộ test M0–M6 pass và `ruff` sạch 0 lỗi.
- **M6 Post-Milestone Brainstorm & Audit (Đã kiểm chứng):**
  - `LocalBridgeServer` chỉ bind `127.0.0.1`, kiểm tra CORS (`mangadex.org` + `localhost`), validate Pydantic (`422` cho payload lỗi), và tải song song ảnh gốc qua `httpx.AsyncClient`.
  - Test E2E toàn pipeline (`test_full_pipeline_e2e.py`) với mock CDN + `LocalBridgeServer` + `ComicTextDetectorOnnx` + `OpenCvPillowRenderer` + `SqliteMangaRepository` + `PrefetchScheduler` + `ReaderStore` đã pass 100% (xác nhận cache hit ở lần reload tiếp theo với 0 lần gọi lại translator).
  - Entry point `nelmantrans` (`nelmantrans --windowed` / `--dir ...` / `--no-bridge`) hoạt động ổn định trong `.venv`.

---

## Giai đoạn 2: MangaDex Desktop Clone & Fluent UI/UX Overhaul (M7 → M9)

> Spec chi tiết: [`docs/superpowers/specs/2026-11-28-mangadex-fluent-ui-redesign-design.md`](superpowers/specs/2026-11-28-mangadex-fluent-ui-redesign-design.md)
> Kế hoạch & Checklist chi tiết: [`docs/superpowers/plans/2026-11-28-mangadex-fluent-ui-redesign.md`](superpowers/plans/2026-11-28-mangadex-fluent-ui-redesign.md)

- **M7 (`m7-mangadex-catalog`):** `MangaCatalogPort`, `LibraryRepositoryPort`, hỗ trợ đa ngôn ngữ nguồn (`ja`/`zh`/`ko`/`en`/`auto`) + `rtl`/`ltr`, `MangaDexApiClient` (`api.mangadex.org` + rate-limit `<= 4 req/s` + cache bìa), lưu tủ truyện/lịch sử đọc SQLite, catalog use cases + unit/contract tests.
- **M8 (`m8-fluent-shell-catalog-ui`):** Cài `PySide6-Fluent-Widgets`, MVI Qt-free `AppStore`/`reduce_app`, `MainWindow` (`FluentWindow`) + `ExploreInterface`, `MangaDetailInterface`, `LibraryInterface`, `SettingsInterface` + unit & `pytest-qt` tests. *(Đã hoàn thành & kiểm chứng: `PySide6-Fluent-Widgets 1.11.3`, 46/46 `pytest` + `ruff` xanh, `navigationInterface` tự ẩn khi vào Reader. Lưu ý M9: chuẩn hóa public method `AppStore.get_glossary`/`upsert_glossary` thay vì chạm `_glossary_uc`, và thay `ReaderWindow` cũ bằng `ZenReaderInterface` auto-hide HUD + bubble-click Flyout).*
- **M9 (`m9-zen-reader-ux`):** `ZenReaderInterface` nhúng trong `FluentWindow` (auto-hide HUD, click bong bóng mở `Flyout` sửa trực tiếp, đọc xuyên chương + prefetch, `InfoBar`) + E2E test Catalog → Reader. *(Đã hoàn thành & kiểm chứng: `domain/geometry.py` map tọa độ letterbox/scale ↔ box id chính xác, `ZenReaderInterface` auto-hide HUD sau inactivity, click bong bóng mở `Flyout` sửa trực tiếp + cập nhật SQLite/render ngay, đọc xuyên chương Next/Prev qua `AppStore`, glossary drawer qua public `AppStore.get_glossary`/`upsert_glossary`, `50 passed` unit/UI/integration/E2E + `ruff check` All checks passed + live `MainWindow`/`AppContainer` smoke `SMOKE_OK 0`).*

---

## Giai đoạn 3: Hardening & Bug Fixes hậu M9 (M10)

> Nguồn ticket QC: `NelManTrans-M9-hardening-ticket.md` & `NMT-HARDEN-1-ticket.md` (đã đối chiếu trực tiếp với mã nguồn `dd201dc` — toàn bộ lỗi được xác nhận hợp lý và gom thành 7 gói việc).

- **M10 (`m10-hardening`):**
  1. **WP1 — SQLite/Cache/LTR/Glossary:** Transaction rollback nguyên tử (`with self._conn:`), `PRAGMA user_version` migrations v1→v3, `prune_detections`, thống nhất `resolve_reading_order` ở đường LTR cache-hit/edit/Zen Reader, metadata cache (`pipeline_version`, `model_tier`, `source_language`, `reading_direction`, `status=partial`), bảo vệ `glossary.origin="user"`, chọn lọc glossary liên quan khi vượt 40 mục & sanitize chống prompt poisoning.
  2. **WP2 — Renderer/Slicing/UTF-8:** Sửa `fit_vietnamese_text` chọn font nhỏ nhất khi tràn khung, đồng bộ `ImageOps.exif_transpose`, webtoon long-strip slicing (`plan_slices`, `merge_slice_boxes`) cho ảnh tỷ lệ dài, ép `PYTHONUTF8=1`/`PYTHONIOENCODING=utf-8` ở subprocess `agy` (Windows UTF-8 safe).
  3. **WP3 — Async Race/Scheduler/ImageStore/Chapter Grouping:** Request-ID & thế hệ tác vụ chặn phản hồi cũ ghi đè/nhảy màn hình sai truyện, dedup tác vụ đang chạy + sentinel shutdown an toàn trong `PrefetchScheduler`, `PageImageStore` (LRU theo byte) tách khỏi `ReaderState`, `group_chapters` + natural sort ảnh local, `zh` mặc định `ltr`, đẩy I/O nặng khỏi UI thread & `Store.dispatch` bỏ qua listener khi state không đổi.
  4. **WP4 — MangaDex Pagination/@Home/Caches:** Phân trang `get_chapter_feed` vượt mốc 100 chương, tách rate limiter API khỏi luồng tải ảnh song song, gửi báo cáo `POST https://api.mangadex.network/report`, tách cache đĩa cho bìa (atomic + giới hạn byte) khỏi cache RAM cho trang, chịu lỗi từng trang khi tải chương.
  5. **WP5 — Bridge Security & Userscript Sync:** Token `X-NelManTrans-Token`, allowlist host + kiểm tra IP/redirect chống SSRF, giới hạn trang/dung lượng/đồng thời, `BridgeStartError` khi cổng bận, userscript retry/dedup/sequence guard khi bridge offline hoặc chuyển trang nhanh.
  6. **WP6 — Zen Reader UX, Progress Debounce & Settings:** Double Spread đúng thứ tự LTR/RTL, Long Strip đồng bộ 2 chiều, glossary refresh theo nội dung, Flyout sửa/dịch lại đúng trang mục tiêu, `focusOutEvent` nhả Space-peek, debounce lưu tiến độ & flush khi đóng, lưu bền & nối thật `default_source_language`, `prefer_high_quality`, override `reading_direction` theo bộ truyện.
  7. **WP7 — Packaging/README/Architecture Boundary Tests:** Đóng gói schema JSON vào `nelmantrans.resources` (`importlib.resources`), thư mục dữ liệu ghi được ngoài checkout, cảnh báo thiếu ONNX/`agy` lúc khởi động, viết `README.md` + Third-Party Licenses (`GPLv3`), siết test ranh giới kiến trúc với relative/package/`importlib` imports, kiểm chứng wheel ngoài repo.

### Post-Milestone Audit & Kết quả kiểm chứng M10 (`m10-hardening`)
- **Kiểm chứng trên Windows 11 (đã gỡ `PYTHONIOENCODING`, `PYTHONUTF8`; đặt `QT_QPA_PLATFORM=offscreen`):**
  - `.\.venv\Scripts\ruff.exe check src tests benchmarks`: **`All checks passed!`**
  - `.\.venv\Scripts\pytest.exe -v`: **`74 passed`** (gồm unit, integration, Node userscript VM test `test_userscript_sync.py`, PySide6/Fluent UI `pytest-qt`, Clean Architecture AST negative tests, ONNX detector thật trên `sample_page_01.jpg`, và E2E).
  - **Wheel smoke check ngoài repo (`uv build --offline --wheel`):** build ra `nelmantrans-0.1.0-py3-none-any.whl`, kiểm tra zip chứa `nelmantrans/resources/manga_page_translation.schema.json`, giải nén vào `%TEMP%` ngoài repo → `get_translation_schema_path().exists() == True`, `resolve_default_data_dir()` trỏ đúng `%LOCALAPPDATA%\NelManTrans`, và `ComicTextDetectorOnnx` detect được `15` khung chữ trên ảnh mẫu.
- **Phạm vi chưa kiểm chứng trực tiếp bằng dịch vụ ngoài:** độ trễ/chất lượng `agy` CLI thật trên chap thực và phản hồi trực tiếp của `https://api.mangadex.network/report` từ IP live (các ca này được kiểm chứng bằng contract test `MockTransport` và giả lập subprocess).
- **Bài học kiến trúc:** tách `PageImageStore` khỏi `ReaderState` và giữ `request_id`/`generation` thuần trong reducer giúp MVI không bao giờ giữ blob lớn trong snapshot bất biến và chặn triệt để race condition khi chuyển màn hình hoặc chuyển chương nhanh.

---

## Giai đoạn 4 — Chẩn đoán vận hành M11

- **M11 (`m11-diagnostics`)** thêm log có cấu trúc vào terminal và file JSONL xoay
  vòng, bảng Chẩn đoán trong Reader, truy vết từ catalog hoặc bridge qua scheduler
  đến xử lý trang và SQLite, cùng gói ZIP đã lọc dữ liệu.
- Kế hoạch chi tiết nằm trong [plan M11](superpowers/plans/2026-11-28-m11-diagnostics.md).

### Kiểm chứng hậu milestone M11

- Windows, Qt offscreen và encoding mặc định. Pytest đạt **96 pass, 1 skip**.
  Ruff đạt. Các bài E2E catalog và bridge dùng fixture HTTP, ONNX thực và adapter
  dịch giả lập. Bảng Chẩn đoán phản hồi đến hết lượt thử 10.000 sự kiện.
- Wheel build ngoại tuyến và nạp ngoài checkout. Entry point mở/đóng ứng dụng
  thành công, ghi log khởi động, lưu trữ và shutdown đúng thư mục dữ liệu.
- Review độc lập kiểm tra log riêng tư, giới hạn khi stderr nghẽn, chẩn đoán lỗi
  riêng từng ảnh và từng lần sửa box. Các ca hồi quy này đã chạy qua.
- Bài kiểm thử MangaDex live yêu cầu kết nối ngoài. Lần chạy bổ sung gặp
  `WinError 10013` khi kết nối qua HTTPX. Chưa đánh giá lượt dịch qua dịch vụ
  `agy` thực trong môi trường này.

## Giai đoạn 5 — Pipeline Batch-5, xóa bong bóng & Reader UX (M12)

- **M12 (`m12-batch5-pipeline-ux`)** nâng cấp trọn luồng đọc theo yêu cầu thực tế
  theo kiến trúc [tổng quan v2](2026-11-28-reader-pipeline-v2.md) và
  [plan M12](superpowers/plans/2026-11-28-batch5-pipeline-ux-overhaul.md):
  - **Chọn tập theo từng chương (`Detail`)**: gộp các bản dịch cùng số chương
    thành một dòng với `ComboBox` (`EN - Nhóm A`, `EN - Nhóm B`, `VI - ...`) và nút
    `Đọc` cập nhật theo lựa chọn hiện tại.
  - **Màn hình Loading & Cổng Batch-5**: khi bấm `Đọc`, app chuyển sang
    `AppScreen.LOADING` (`LoadingInterface` có nút hủy), tải trang, chạy ONNX
    detect, bỏ qua trang bìa/0-box khỏi lượt gọi `agy`, gom tối đa 5 trang có
    chữ thành một lệnh `TranslateBatchUseCase` (`manga_batch_translation.schema.json`),
    render xong 5 trang đầu mới mở Reader, và tiếp tục nạp ngầm các lô 5 trang
    tiếp theo (bao gồm phần dư 1–4 trang cuối) qua `PrefetchScheduler.submit_batch`.
  - **Xóa bong bóng & render trực tiếp (`PIPELINE_VERSION = 3`)**: ước lượng nền
    bong bóng + connected-component interior cleaning bảo toàn viền đen của thoại,
    bổ sung `INPAINT_NS` cho SFX và co cỡ chữ linh hoạt cho khung dọc hẹp.
  - **Reader UX "1 phát ăn luôn"**: gỡ popup chỉnh từng khung khi click bong bóng;
    sửa `FadePageCanvas` z-order/opacity và `ScrollArea` nền tối đồng nhất; giữ
    tiêu điểm bàn phím cho phím mũi tên/Space; rê chuột gọi HUD, 1 click ẩn/hiện
    HUD; và hiện `corner_loading_pill` ở góc trên phải nếu người đọc tua nhanh
    hơn lô đang dịch ngầm.

### Kiểm chứng hậu milestone M12

- **Kiểm tra tĩnh & bộ test tự động**: `ruff check src tests benchmarks` đạt
  (`All checks passed!`); toàn bộ bộ test offline đạt **100 passed, 1 skipped**
  (bao gồm unit tests `test_batch_pipeline.py`, `test_packaging_and_paths.py`,
  integration, E2E và UI interaction).
- **Kiểm thử MangaDex live (`NELMANTRANS_LIVE_TEST=1`)**:
  `test_live_mangadex_explore_detail_reader_and_library_flow` đạt **1 passed**
  (11.39s) qua luồng Explore -> Search -> Detail variant ComboBox -> Loading ->
  MangaDex@Home -> Reader -> Library -> History.
- **Kiểm chứng tương tác trực quan E2E**: chạy `MainWindow` với ONNX
  `ComicTextDetectorOnnx` thật trên `sample_page_01.jpg`, chụp và đối chiếu
  trực quan từng màn hình (Explore, Detail dropdown, Loading gate, Reader trang
  đã xóa bong bóng & điền tiếng Việt kèm HUD, tua nhanh hiện `corner_loading_pill`
  và tự biến mất + fade-in khi batch 2 hoàn tất).

## Giai đoạn 6 — Ổn định pipeline đọc M13

Nhánh `m13-reader-pipeline-hardening` bắt đầu từ `develop@e252ad0`.
[Checklist M13](superpowers/plans/2026-11-29-m13-reader-pipeline-hardening.md)
và [thiết kế](superpowers/specs/2026-11-29-m13-reader-pipeline-hardening-design.md)
ghi lại các trường hợp tái hiện và tiêu chí nghiệm thu.

- Trang lỗi giữ ảnh gốc và chờ lệnh dịch lại. Một trang lỗi không làm batch mất
  kết quả đã có. Khi lật trang, scheduler tăng độ ưu tiên của batch hiện hữu.
- Reader kiểm tra phiên chương và thế hệ trang trước khi cập nhật state hoặc
  lưu ảnh đã render. Bộ đệm ảnh có vùng tạm trên đĩa cho ảnh vượt giới hạn RAM.
  Quay lại khỏi Reader, đổi chương và đóng ứng dụng giải phóng vùng tạm.
- Hủy cổng mở chương giải phóng luồng điều phối. AGY áp dụng timeout và hủy
  cho cả lúc gửi prompt lẫn lúc chờ phản hồi. Log ghi cùng mã job cho batch
  và gắn đúng chỉ số, thế hệ trang cho từng thao tác.

### Kiểm chứng hậu milestone M13

- Suite đầy đủ bằng venv dự án đạt **118 passed, 1 skipped**. Ruff và ba test
  ranh giới Clean Architecture/MVI đều đạt. Test chạy detector ONNX với ảnh
  manga thật, SQLite qua luồng mở lại chương, Qt offscreen và AGY subprocess giả.
- Review độc lập kiểm tra thoát Reader, chỉnh ô thoại ở thế hệ 0, lỗi dịch dự
  phòng, hủy khi kẹt ghi stdin và đọc lại ảnh khi dùng Space. Các đường lỗi
  này có test tự động.
- Lần chạy MangaDex live dừng do socket Windows `WinError 10013`. AGY thật
  chưa được kiểm chứng trong phiên này. Kết nối GitHub cổng 443 thất bại khi
  push nhánh, nên bước mở PR vào `develop` còn chờ kết nối.
- Hướng kiểm chứng cho M14 là đo RSS và độ trễ cuộn Long Strip trên chương dài.
  Bộ đệm 128 MiB áp dụng cho ảnh mã hóa trong Reader. Ảnh giải mã trong Qt và
  dữ liệu giữ trong hàng đợi có vòng đời riêng. Detector và renderer native
  nhận hủy giữa các bước, còn HTTP đang chạy chịu timeout của adapter.

## M14 — Vườn Mơ và Đêm Sao

Nhánh `m14-reader-theme` tách từ `develop@e252ad0`. Cài đặt và nút trong HUD
của Reader dùng chung một giá trị. Vườn Mơ là mặc định, Đêm Sao là chế độ tối.
Đổi chế độ áp dụng ngay. Tùy chọn được ghi theo thứ tự người dùng chọn và hoàn
tất khi đóng ứng dụng. Thiết lập thiếu hoặc lạ được đọc thành Vườn Mơ.

### Kiểm chứng hậu milestone M14

- Mock HTML offline chạy qua Edge với hai chế độ. Đã thử giữ vị trí cuộn,
  focus bàn phím, đổi khi đang dịch lại, cửa sổ hẹp, khởi động lại và dữ liệu
  Tiệm Mèo lưu từ mock cũ.
- App Qt qua **104 test, 1 test live bỏ qua mặc định** với venv dự án. Ruff
  và các test ranh giới Clean Architecture/MVI đạt. Kiểm tra ảnh Qt thật ở
  Cài đặt và Reader cho cả hai bảng màu, dùng một trang manga fixture.
- Review độc lập xác nhận bảo toàn ảnh, trang và cuộn khi đổi màu. Các test hồi quy
  kiểm tra stylesheet ổn định qua nhiều lần chuyển, màu chữ phụ áp dụng đúng,
  focus nhìn thấy và màn chi tiết ẩn không đọc lại từ điển khi chỉ chuyển theme.
- Qt dùng chuyển nền Fluent 170 ms khi hiệu ứng được bật, hoặc 0 ms khi Windows
  tắt ảnh động vùng nội dung. Nút HUD có nhãn trợ năng cố định. Tab vào nút đổi
  giao diện, G mở từ điển và Space giữ chức năng xem ảnh gốc trong khung đọc.
  [Tùy chọn ảnh động Windows](https://learn.microsoft.com/en-us/windows/win32/winauto/client-area-animation)
- Khi cập nhật QFluentWidgets ở milestone sau, chạy lại test chuyển theme
  liên tiếp. Phiên bản đang dùng có thể lồng quy tắc QSS ở API refresh mặc định.

## M15 — Giao diện Qt theo mock đã duyệt

Nhánh `m15-native-ui` kết hợp M13 và M14 trên nền `develop@e252ad0`. Các màn Khám phá,
Chi tiết, Tủ truyện, Lịch sử, Reader, Cài đặt và Chẩn đoán dùng giao diện PySide6. Vườn Mơ
và Đêm Sao đồng bộ giữa Cài đặt và Reader. Bố cục, chiều đọc và giảm chuyển động có tùy
chọn riêng. Bộ lọc thể loại áp dụng trên kết quả hiện tại của Khám phá.

### Kiểm chứng hậu milestone M15

- Suite cuối trên Windows với venv dự án đạt **145 passed, 1 skipped**. Ruff và
  `git diff --check` đạt. Suite ghi hai cảnh báo từ Starlette TestClient và QFluentWidgets.
- Test Qt bao phủ tìm truyện bằng bàn phím, lưu truyện, mở lại vị trí đọc chính xác, tải
  chương lỗi rồi thử lại, hủy tải trước khi dữ liệu chi tiết về, tải muộn giữa hai truyện,
  chiều đọc, bố cục, chế độ tập trung, đổi giao diện và mở lại với cài đặt đã lưu.
- Review độc lập bổ sung lấy metadata theo ID của bản chương đã lưu nếu feed thiếu bản
  đó. Cover cache được kiểm tra riêng để xác nhận xóa ảnh bìa giữ được cache trang và
  các tệp khác. Bridge và xuất chẩn đoán có test tích hợp.
- Kiểm tra trực quan từ app Qt với dữ liệu fixture ở cả hai bảng màu. Chuyển cột Cài
  đặt ra khỏi sự kiện đổi kích thước và giữ ngăn từ điển trong cùng một layout để xử lý
  lỗi native khi thu hẹp cửa sổ.
- Smoke test khởi động đường dẫn desktop với ảnh manga cục bộ. Detector ONNX tìm 15
  vùng chữ. Tiến trình AGY nhận lượt và được hủy khi app đóng. Kiểm thử kết quả dịch
  từ model thật còn chờ đăng nhập AGY.
- Kiểm chứng bổ sung trên máy Windows chính (ngoài sandbox) trước khi mở PR:
  `ruff check src tests benchmarks` đạt, `pytest -v` đạt **145 passed, 1 skipped**,
  đã sửa lỗi `MangaDexApiClient.get_chapter_feed(..., include_external=True)`
  gửi `includeExternalUrl=1` (làm MangaDex trả 0 chương thường) bằng cách bỏ tham số
  này khi muốn lấy đủ cả chương thường và chương ngoài, giúp test MangaDex live
  (`NELMANTRANS_LIVE_TEST=1`) đạt **1 passed** (cùng `test_mangadex_client.py`: **5 passed
  in 10.03s**), và đã chụp kiểm tra giao diện thật ở cả **Vườn Mơ** và **Đêm Sao**.

## M27 — Sửa hồi quy sau audit M26

Nhánh `m27-audit-hardening` bắt đầu từ `develop@90886f4`. SQLite khôi phục được bản ghi
trong bảng đệm v4/v6 và thực hiện các bước nâng cấp trong một giao dịch. Cache OCR ghép
lại văn bản theo tọa độ, cache bản dịch dùng lại hình học phù hợp theo backend và phiên
bản detector. Reader cuộn dọc giải phóng ảnh đã giải mã ngoài vùng nhìn và loại kết quả
render font cũ. Catalog chặn phản hồi sai ảnh, hủy yêu cầu còn chờ và đồng bộ bộ lọc với
truyện đang chọn.

Hậu kiểm trên Windows đạt **290 test**, 2 test live bỏ qua mặc định và Ruff đạt. ZIP
portable được giải nén và chạy thử với detector DirectML. Test thiếu DLL trả mã 1 và ghi
chẩn đoán. Chạy riêng MangaDex live gặp `WinError 10013`. Gemini và GitHub chưa xác minh
được kết nối trong phiên này. Xem
[checklist M27](superpowers/plans/m27-audit-hardening.md) để đối chiếu.

## Phụ lục: Kết quả Phase 0 Benchmark (M0)

Đã chạy thực tế trên `benchmarks/data/sample_page_01_som.jpg` (6 box) và `sample_page_02_som.jpg` (4 box) bằng `benchmarks/bench_agy_manga.py` với `gemini-3.8-flash-low` (`--effort low`, `--disable-slash-commands`, `--json-schema`, `--add-dir`).

| Chế độ / Lượt | Trạng thái | Wall (s) | CLI Delta (s) | Input Tok | Cached Tok | Output Tok | Schema OK |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | :---: |
| `single_shot` / `cold_page1` | `SUCCESS` | `12.131` | `8.612` | `16,175` | `10,874` | `380` | `YES` |
| `single_shot` / `page2` | `SUCCESS` | `18.840` | `15.677` | `16,232` | `10,921` | `346` | `YES` |
| `stream_json` / `turn_1` | `SUCCESS` | `10.197` | `7.687` | `16,177` | `10,876` | `393` | `YES` |
| `stream_json` / `turn_2` | `SUCCESS` | **`8.136`** | `8.154` | **`5,765`** | **`25,558`** | `328` | `YES` |

### Kết luận kỹ thuật cho M1
1. **`stream-json` thắng rõ rệt:** Bỏ được ~2.5–3s startup overhead mỗi trang, tái sử dụng cache tới `25,558` tokens ở turn 2 (chỉ tốn `5,765` input token mới), và `--json-schema` điền `structured_output` đầy đủ ở **mọi turn** (`turn_1` lẫn `turn_2`), không cần `--dangerously-skip-permissions` (chỉ cần `--add-dir`).
2. **Đủ nhanh cho đọc live kèm Prefetch:** ~8s/trang kết hợp prefetch `N+1`, `N+2` giúp lật trang gần như 0s chờ (thời gian đọc trung bình mỗi trang manga ~10–20s).
3. **Lưu ý cần xử lý ở M1/M3:** Model có xu hướng bọc SFX bằng markdown (`*Roẹt!*`) → cần strip dấu `*` hoặc nhắc trong prompt không dùng markdown formatting; reset session `stream-json` mỗi 10–12 trang để tránh context phình quá mức.

