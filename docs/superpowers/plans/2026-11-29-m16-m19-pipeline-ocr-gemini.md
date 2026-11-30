# NelManTrans — Kế hoạch chi tiết các Milestone tiếp theo (M16 → M19)

**Baseline:** `develop` @ `b867530` (sau khi hoàn thành M15 Native UI & sửa live MangaDex).  
**Tài liệu đầu vào:**
- `docs/neltransman-pipeline-improvement-proposal.md` (Phase 1–6: Shared Region Pipeline + Dual Translation Backend)
- `docs/trash bin/ocr/` (`chrome-lens-ocr` + `lens_ocr.js` với bản patch `rotationZ`)
- `E:\Games\RJ179471\Nelir-Wolf\openrouter.py` (cơ chế xoay vòng đa API key + chuỗi model fallback)
- `docs/evd/` (bằng chứng thực tế lỗi đè chữ bong bóng đôi, tràn viền lên tóc/ngón tay, gộp nhầm bong bóng nhỏ)

**Nguyên tắc bắt buộc (`AGENTS.md`):**
- Clean Architecture nghiêm ngặt (`composition` → `presentation`/`infrastructure` → `application` → `domain`), pass 100% `test_architecture_boundaries.py`.
- Mỗi milestone tách nhánh riêng từ `develop` (`m<n>-<slug>`), commit nhỏ theo tính năng, kiểm chứng đầy đủ (`ruff`, `pytest`, kiểm tra trực quan/tương tác thật), chạy **Brainstorm & Audit Checkpoint** rồi mở PR vào `develop`.
- Giữ **Antigravity CLI** làm mặc định và hoạt động độc lập; **Chrome Lens OCR + Gemini API** là phương thức tùy chọn bật trong Settings, không tự ý fallback chéo giữa 2 backend khi lỗi.
- Tuyệt đối không lưu API key plaintext vào SQLite, repo, log, prompt, cache key hoặc gói ZIP diagnostics.

---

## M16 (`m16-region-detection-safe-render`) — Shared Region Pipeline, Tách Bong Bóng & Mask-Aware Renderer

**Mục tiêu:** Giải quyết dứt điểm 4 lỗi đã tái hiện trên ảnh thật `docs/evd/` và đặt nền móng hình học dùng chung cho cả AGY lẫn OCR+Gemini.

### 1. Phạm vi & Thay đổi theo tầng
- **Domain (`src/nelmantrans/domain/`):**
  - `models.py`: Thêm `MaskArtifact` (value object lưu PNG bytes + `BoundingBox` offset, không chứa NumPy/OpenCV) và `DetectedRegion` (`region_id`, `reading_order`, `text_boxes`, `bubble_bbox`, `text_mask`, `bubble_mask`, `box_type`, `is_vertical`, `confidence`, `geometry_status: reliable | ambiguous | free_text`). Giữ adapter tương thích ngược với `DetectedBox` cho pipeline hiện có.
  - `ports.py`: Thêm `BubbleDetectorPort` (`detect_bubbles(image_bytes) -> tuple[BubbleInstance, ...]`) và `RegionDetectorPort`.
  - `region_fusion.py` (mới, pure Python trên metadata/geometry): Ghép text boxes với bubble instances theo tỷ lệ containment/khoảng cách/confidence; không merge 2 bong bóng liền nhau chỉ vì chung nền trắng; hỗ trợ tách 1 text box phủ 2 bong bóng nếu có đủ bằng chứng hình học; bảo toàn vùng `free_text` (SFX/narration ngoài bong bóng).
- **Infrastructure (`src/nelmantrans/infrastructure/`):**
  - `detectors/comic_text_detector.py`: Bổ sung chế độ debug overlay (raw `blk_raw`, sau NMS, sau `merge_slice_boxes`, `seg_raw`), bổ sung `detector_fingerprint` (hash model + ngưỡng + version). Đánh giá sweep `nms_thresh` / `conf_thresh` và kiểm tra khả năng tách cụm text dựa trên `seg_raw` khi 2 bong bóng sát nhau.
  - `detectors/bubble_detector.py` (mới): Adapter ONNX nhẹ cho bubble instance segmentation (hoặc baseline hình thái học có ranh giới chống tràn qua cổ thắt trước, benchmark với model YOLO bubble seg ONNX để chọn theo recall/latency/license).
  - `detectors/som_annotator.py`: Map `1..N` ↔ `region_id` bất biến trong snapshot; cải thiện vị trí badge SoM không che chữ và không đặt nhầm vào bong bóng kế bên.
  - `renderers/adaptive_renderer.py`:
    - **Chống chồng lấn `draw_box` tuyệt đối:** Mỗi `region` có ownership mask riêng không giao nhau; kẹp mở rộng ngang dừng trước trung điểm / biên của vùng lân cận (diệt lỗi đè chữ góc trên phải ở `docs/evd/`).
    - **Safe interior theo toàn bộ chiều cao vẽ chữ (inscribed box):** Không còn đo ở dải giữa `1/5..4/5` rồi vẽ hết `bbox.height`; kiểm tra mọi dòng text/glyph/dấu tiếng Việt nằm gọn trong `safe_interior` (diệt lỗi đè tóc, ngón tay, viền đen ở `docs/evd/`).
    - **Transactional render:** Tính layout trước khi xóa chữ gốc; nếu `overflow` hoặc `unsafe_geometry` → giữ nguyên vùng gốc + trả trạng thái rõ ràng, không xóa trắng bong bóng rồi bỏ trống (diệt lỗi bong bóng `"Um..."` trống trơn).
    - Xóa chữ bằng `text_mask` giới hạn trong `ownership_mask`, giữ nguyên nét viền bong bóng và artwork xung quanh.
- **Storage (`src/nelmantrans/infrastructure/storage/sqlite_repositories.py`):**
  - Migration SQLite v4: thêm cột `detector_fingerprint` cho `page_detections` (và khóa tổng hợp `(page_hash, detector_fingerprint)`), tách dữ liệu cũ không tương thích nhưng giữ nguyên `bookmarks`, `reading_history`, `glossary`.

### 2. Kiểm thử & Exit Gate (M16)
- Unit tests: `test_region_fusion.py` (2 bong bóng dính cổ, nhiều text fragment cùng bong bóng, free-text/SFX, ownership masks không giao nhau), `test_safe_renderer_invariants.py` (**0 pixel glyph vượt ownership mask**, không xóa vùng overflow/missing translation).
- Regression trực quan bắt buộc: chạy trực tiếp trên ảnh gốc `docs/evd/Screenshot 2026-11-28 170639.png` + `sample_page_01.jpg` + tập ảnh test có bong bóng đôi/nền tối/webtoon, chụp ảnh kết quả và đối chiếu bằng mắt đến khi hết sạch lỗi chồng chữ và tràn viền.
- `ruff` + full `pytest` + `test_architecture_boundaries.py` xanh 100%.

---

## M17 (`m17-chrome-lens-ocr`) — `OcrPort` & Tích hợp `ChromeLensOcrAdapter`

**Mục tiêu:** Đưa phương pháp `chrome-lens-ocr` (từ `docs/trash bin/ocr`) vào đúng Clean Architecture qua `OcrPort`, đạt tốc độ cao, đọc đa ngôn ngữ (Nhật dọc/ngang, Trung, Hàn, Anh, châu Âu) và chịu tải ổn định.

### 1. Phạm vi & Thay đổi theo tầng
- **Domain (`src/nelmantrans/domain/`):**
  - `models.py`: Thêm `OcrSegment` (`text`, `bbox`, `rotation_rad`, `confidence`), `RegionOcrResult` (`region_id`, `raw_text`, `detected_language`, `status: ok | empty | failed`, `segments`), `PageOcrResult` (`page_hash`, `ocr_fingerprint`, `regions`).
  - `ports.py`: Thêm `OcrPort` (`recognize_page(image_bytes, regions, *, source_language, cancel_event) -> PageOcrResult`).
- **Infrastructure (`src/nelmantrans/infrastructure/ocr/` — gói mới):**
  - Đóng gói gọn runtime Node cho `chrome-lens-ocr` (chỉ giữ script worker + `package.json` tối giản, tuyệt đối không commit `node_modules/` vào git; cung cấp cơ chế phát hiện `node` / hướng dẫn setup tự động hoặc port thuần Python `httpx` + protobuf nếu gọn hơn — quyết định ở bước spike đầu M17).
  - `chrome_lens_worker.mjs`: Worker Node chạy dài hạn (persistent stdin/stdout NDJSON giống `AgyCliTranslator`) dùng `chrome-lens-ocr` đã giữ bản patch `rotationZ`, giữ cookie phiên để tránh lặp consent, nhận `{id, image_path}` → trả `{id, language, segments}` mà **không** tự sort LTR làm hỏng manga dọc.
  - `chrome_lens_ocr.py` (`ChromeLensOcrAdapter` triển khai `OcrPort`):
    - **Trang manga thường:** Gửi **1 request toàn trang** lên Lens rồi ánh xạ từng `OcrSegment` về đúng `DetectedRegion` bằng `bubble_mask` / `text_boxes` containment, sau đó gom các dòng trong từng region theo đúng chiều chữ (`is_vertical`: cột phải→trái; ngang: trên→dưới).
    - **Webtoon / trang dài (long-strip):** Không để Sharp bóp cả trang dài về `1200px` làm mờ chữ — tự động chia theo `plan_slices` (hoặc crop nhóm vùng) rồi ánh xạ tọa độ về trang gốc trước khi map vào `DetectedRegion`.
    - **Ổn định & kiểm soát tải:** Giới hạn concurrency (mặc định 1–2), timeout theo trang, hỗ trợ `cancel_event`, backoff có giới hạn khi gặp `429`/lỗi mạng, auto-restart nếu worker crash.
- **Storage (`sqlite_repositories.py`):**
  - Migration SQLite v5: thêm bảng `page_ocr_cache` keyed by `(page_hash, detector_fingerprint, ocr_fingerprint, source_language)` để đổi model/backend dịch không phải OCR lại.

### 2. Kiểm thử & Exit Gate (M17)
- Unit tests: ánh xạ `OcrSegment` → `DetectedRegion` (chữ dọc Nhật RTL, chữ ngang LTR, chữ nghiêng `rotationZ`, bong bóng sát nhau không lấy nhầm segment của nhau, webtoon slicing).
- Integration tests: mock worker NDJSON (multi-turn, crash auto-restart, timeout/cancel, lỗi HTTP 429/5xx không bịa text, đánh dấu `failed`).
- Live benchmark trên máy thật (`benchmarks/results/m17_lens_ocr_benchmark.md`): đo tốc độ P50/P95 và độ chính xác OCR trên tối thiểu 10–15 trang đa ngôn ngữ (Nhật dọc, Anh, Hungary từ `docs/evd/`, webtoon dài).

---

## M18 (`m18-gemini-api-key-rotation`) — `GeminiApiTranslator` (Xoay Key Xoành Xoạch), `.env` & Settings Dual-Backend

**Mục tiêu:** Mang trọn phương pháp xoay đa API key + fallback chuỗi model từ `Nelir-Wolf/openrouter.py` vào NelManTrans dưới dạng `TextTranslatorPort` sạch kiến trúc, tích hợp toggle chọn backend trong Settings.

### 1. Thiết kế cơ chế "Xoay Key Xoành Xoạch" (nâng cấp từ `Nelir-Wolf/openrouter.py`)
- **`src/nelmantrans/infrastructure/translators/key_rotation.py` (`KeyModelRotator`):**
  - Quản lý vòng tròn `api_keys: tuple[str, ...]` (giữ `active_key_index`) và chuỗi ưu tiên `models_priority: tuple[str, ...]` (mặc định đọc từ `.env`: `gemini-3.5-flash-lite` → `gemini-3-flash-preview` → `gemini-2.5-flash` → `gemini-3.1-flash-lite` → `gemini-2.5-flash-lite`).
  - **Thuật toán xoay vòng (kế thừa & cải tiến từ `OpenRouterTranslator._run`):**
    1. Bắt đầu từ `(current_key_idx, model_idx=0)`.
    2. Gặp **`401` / `403` (auth lỗi):** đánh dấu key đó hỏng/bị từ chối, **nhảy ngay sang key kế tiếp** (`(idx + 1) % n_keys`) mà không thử các model còn lại trên key hỏng.
    3. Gặp **`429` (rate limit / hết quota):** gắn **cooldown có thời hạn** (vd 30–60s hoặc theo `Retry-After`) cho cặp `(key, model)`, lập tức fallback sang model kế tiếp trên cùng key; nếu mọi model trên key đều `429`/lỗi → xoay sang key tiếp theo.
    4. Gặp **`404` (model không tồn tại):** bỏ qua model đó, chuyển model kế tiếp.
    5. Gặp **`5xx` / timeout / lỗi mạng:** retry nhanh tối đa 1 lần có kiểm tra `cancel_event`, sau đó fallback model/xoay key.
    6. Gặp **JSON sai định dạng (`format_only`):** thử model kế tiếp; tách rõ lỗi format với lỗi quota/auth để không báo sai nguyên nhân.
  - **Thread-safety & Bảo mật:** Khóa `threading.Lock` khi xoay `current_key_idx` và cập nhật cooldown; mọi log/diagnostics/callback chỉ được dùng `mask_key(key)` (`AQ.Ab8...4cm5Q`), tuyệt đối không lộ full key.
- **Nạp cấu hình `.env` & Secrets (`src/nelmantrans/composition/env_loader.py`):**
  - Tự đọc file `.env` tại gốc dự án / thư mục dữ liệu người dùng (ưu tiên biến môi trường hệ thống nếu đã set), hỗ trợ nạp `GEMINI_API_KEYS`, `GEMINI_BASE_URL`, `GEMINI_MODELS`, `GEMINI_ACTIVE_KEY_INDEX`.
  - Ở Settings UI: cho phép nhập/chỉnh danh sách key (lưu vào Windows Credential Manager / `.env` cục bộ ngoài DB, **không ghi vào `nelmantrans.db`**) + nút **"Kiểm tra kết nối"** (test từng key/model tương tự `test_connection` của `Nelir-Wolf`, hiển thị latency và model khả dụng).

### 2. `GeminiApiTranslator` & Tích hợp Dual-Backend
- **Infrastructure (`src/nelmantrans/infrastructure/translators/gemini_api_translator.py`):**
  - Triển khai `TextTranslatorPort` bằng `httpx.Client` (connection pooling) gọi endpoint OpenAI-compatible `POST {GEMINI_BASE_URL}/chat/completions` (`https://generativelanguage.googleapis.com/v1beta/openai/chat/completions`).
  - Input: payload text-only có cấu trúc gồm `source_language`, `target_language="vi"`, `glossary` (lọc các term xuất hiện trong trang + giới hạn số lượng), `chapter_summary`, `recent_dialogues` (ngữ cảnh hội thoại của các trang *trước đó*, không lấy trang tương lai), và danh sách `regions: [{"id", "order", "src"}]`.
  - Output: JSON chuẩn tương thích `boxes / summary / glossary_updates`, đi qua cùng validator `domain/validation.py`; giữ nguyên `src` từ OCR, không cho LLM âm thầm sửa nguồn; vùng OCR rỗng/lỗi được đánh dấu unresolved.
  - Hỗ trợ cả dịch đơn trang và micro-batch nhiều trang text-only; hủy nhanh qua `cancel_event`.
- **Application & Storage:**
  - `use_cases.py`: Chiến lược điều phối theo `TranslationBackend` (`AGY_CLI` mặc định | `OCR_GEMINI_API`). Cả hai dùng chung Detection/Fusion, Validation, Glossary merge và Mask-aware Renderer.
  - Cache translation tách namespace theo `(page_hash, backend, detector_fingerprint, ocr_fingerprint, model_profile, source_language, reading_direction)` → đổi backend không ghi đè cache của nhau.
- **Presentation (MVI + Settings UI):**
  - `AppSettings`: thêm `translation_backend: str = "agy_cli"`, lưu non-secret preferences; giữ UI nhất quán cho cả **Vườn Mơ** và **Đêm Sao**.
  - Settings mục **Dịch**: chọn phương thức (`Antigravity CLI` / `Google Lens OCR + Gemini API`), hiển thị trạng thái key đang có (đã mask), chuỗi model ưu tiên, nút `Kiểm tra kết nối`.
  - Khi đổi backend giữa chừng: hủy generation cũ, bỏ qua kết quả stale, giữ nguyên vị trí trang và detection cache dùng chung, không tự đổi ngược backend nếu gặp lỗi.

### 3. Kiểm thử & Exit Gate (M18)
- Unit tests: `test_key_rotation.py` (xoay vòng 3 key trên 429, nhảy key ngay khi 401/403, bỏ model 404, cooldown chống spam key đã hết quota, thread-safe, `mask_key` đảm bảo 0 secret leak).
- Integration tests: `httpx.MockTransport` kiểm tra `GeminiApiTranslator` (structured JSON, fallback khi 1 model trả format lỗi, cancellation, cache isolation giữa `agy_cli` và `ocr_gemini_api`, kiểm tra log/DB/ZIP export không chứa chuỗi key).
- Live smoke test trên máy thật dùng 3 key trong `.env` (chạy opt-in với env flag giống `NELMANTRANS_LIVE_TEST=1`): xác nhận gọi thành công endpoint Gemini, đo latency P50/P95 và chất lượng bản dịch tiếng Việt.

---

## M19 (`m19-reader-first-scheduling`) — Tối ưu Độ Trễ Reader, Prefetch & Benchmark A/B

**Mục tiêu:** Loại bỏ cảm giác chờ lâu ở cổng 5 trang đầu, tối ưu trải nghiệm lật trang mượt cho cả AGY và Lens+Gemini, và hoàn thiện đánh giá tổng thể.

### 1. Phạm vi & Thay đổi chính
- **Reader-first handoff (`presentation/app/`, `presentation/reader/`, `application/scheduler.py`):**
  - Mở Reader ngay khi ảnh trang đầu tải xong (hiển thị ảnh gốc + badge trạng thái dịch tinh gọn, giữ Space-peek), không bắt người đọc đứng chờ cả lô 5 trang dịch xong mới vào màn đọc (hoặc cho tùy chọn cấu hình `gate_size` từ `0/1` đến `5`).
  - Tách pool xử lý **local inference** (CTD/Bubble ONNX + Renderer) khỏi **network worker** (AGY tuần tự / Lens+Gemini song song có giới hạn concurrency).
  - Ưu tiên tuyệt đối trang đang xem (`HIGH`), prefetch 1–2 trang kế (`PREFETCH`), gom micro-batch cho các trang xa hơn; nhảy trang hoặc đổi chương lập tức hủy/đảo ưu tiên.
  - Giữ nhất quán `chapter_summary` và `recent_dialogues` theo đúng thứ tự trang (snapshot context theo trang trước đó).
- **A/B Benchmark & Docs (`benchmarks/`, `README.md`, `docs/PLAN.md`):**
  - Đo thực tế cùng một chương manga (15–20 trang) giữa **Antigravity CLI** vs **Chrome Lens OCR + Gemini API**: thời gian đến trang dịch đầu tiên (TTFP), P50/P95 mỗi trang, cache-hit rate, tỷ lệ lỗi/429, và đánh giá chất lượng dịch (xưng hô, sắc thái, tự nhiên).
  - Cập nhật `README.md` (hướng dẫn `.env`, thiết lập 2 phương thức dịch, phím tắt) và sửa test path cross-platform (`test_packaging_and_paths.py`).

### 2. Kiểm thử & Exit Gate (M19)
- Soak test mở liên tiếp nhiều chương, nhảy trang nhanh, đổi backend giữa chừng: không leak thread/VRAM, không hiển thị "trang ma" từ chương cũ.
- Báo cáo benchmark A/B lưu tại `benchmarks/results/m19_backend_comparison.md` làm cơ sở quyết định có đổi backend mặc định hay giữ AGY.
- Toàn bộ `ruff`, `pytest -v`, `test_architecture_boundaries.py` và live smoke test pass 100%.
