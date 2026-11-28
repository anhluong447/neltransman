# NelManTrans M12 — Batch-5 Translation Pipeline, Clean Bubble Rendering & Reader UX Overhaul

> **Mục tiêu:** Giải quyết dứt điểm 3 vấn đề UX/chất lượng khi đọc thật (HUD khó gọi, phím mũi tên không ăn, popup sửa khung thừa + xóa bong bóng chưa sạch) và chuyển toàn bộ luồng đọc sang pipeline **Dashboard → Detail (gom tập + dropdown ngôn ngữ/nhóm) → Loading (batch 5 trang đầu) → Reader (xóa sạch bong bóng & áp text Việt tự động 100%, âm thầm dịch tiếp từng lô 5 trang tới hết tập, fallback ảnh gốc + loading góc nếu user tua quá nhanh)**.

---

## Phân tích nguyên nhân các lỗi hiện tại (đã kiểm chứng từ mã nguồn)

1. **HUD rất khó gọi ra (`zen_reader_interface.py` + `reader_window.py`):**
   - `FadePageCanvas.base_label` và `overlay_label` không bật `setMouseTracking(True)`, nên sự kiện di chuột trên mặt trang bị nuốt ở widget con và không truyền lên `ZenReaderInterface.mouseMoveEvent`.
   - Khi HUD ẩn sau 2,2s, click lên mặt ảnh lại bị `ZenFadeCanvas.mousePressEvent` bắt để mở `_BubbleEditFlyoutView` (popup chỉnh khung) nếu bấm trúng bubble, còn bấm vùng ngoài cũng không gọi `show_hud()`.
2. **Phím mũi tên không chuyển trang (`main_window.py` + `zen_reader_interface.py`):**
   - Khi chuyển sang `AppScreen.READER`, focus vẫn nằm trên `MangaDetailInterface`; `ZenReaderInterface.setFocus()` chưa được gọi.
   - `QScrollArea` nội bộ mặc định nhận focus và nuốt `Key_Left` / `Key_Right` để cuộn thanh trượt thay vì chuyển tiếp cho `ZenReaderInterface.keyPressEvent`.
3. **Trải nghiệm bản dịch chưa "1 phát ăn luôn" (`adaptive_renderer.py` + `reader_window.py` + `application/`):**
   - App vào thẳng màn hình đọc ảnh gốc rồi mới dịch từng trang 1 tuần tự (`~8-10s/trang`), khiến user nhìn thấy trang chưa dịch và popup sửa khung gây hiểu nhầm.
   - `OpenCvPillowRenderer` tô `rounded_rectangle` cứng theo box hoặc rơi vào Telea/blur khi rìa box chạm viền đen (`edge_std >= 22`), chưa flood-fill/làm sạch ruột bong bóng nên dễ còn sót chữ gốc hoặc lem nền.

---

## Kiến trúc Pipeline mới (Clean Architecture + Qt-free MVI)

```text
[1. Explore / Dashboard]
   └─ Hiện danh sách hot/mới ngay khi mở + ô tìm kiếm tùy chọn
        │ click bìa truyện
        ▼
[2. Manga Detail]
   ├─ Chọn chiều đọc (RTL / LTR) & lọc ngôn ngữ
   ├─ Danh sách tập gom theo số tập: "Ch. N — Tên tập"
   └─ Mỗi dòng tập có ComboBox chọn biến thể: "EN - Nhóm A", "VI - Nhóm B", ... + nút [Đọc]
        │ click [Đọc] / [Đọc từ đầu / Đọc tiếp]
        ▼
[3. Loading Screen (AppScreen.LOADING)]
   ├─ Tải ảnh tập từ MangaDex@Home (hoặc --dir local)
   ├─ Xác định lô 5 trang chứa trang bắt đầu (thường trang 1..5)
   ├─ Detect tất cả trang trong lô (DML/CPU ~110ms/trang)
   ├─ Skip trang 0 text (trang bìa / tranh toàn cảnh) → đánh dấu READY ngay
   └─ Gom tối đa 5 trang có text thành 1 lệnh batch `agy` → Render xóa sạch bong bóng & áp text Việt → Lưu SQLite
        │ xong lô đầu (hoặc user bấm Quay lại hủy)
        ▼
[4. Reader View (100% auto, không popup sửa khung)]
   ├─ Hiển thị thẳng ảnh đã xóa bong bóng & gắn chữ Việt
   ├─ Nền âm thầm xử lý tuần tự từng lô 5 trang tiếp theo tới hết tập (lô cuối 1-4 trang cũng gom)
   ├─ Nếu user tua quá nhanh vào trang thuộc lô chưa xong:
   │     hiện ảnh gốc ngay + badge loading nhỏ ở góc trên phải ("Đang dịch trang X–Y...")
   │     + ưu tiên đẩy lô chứa trang đó lên đầu hàng đợi (HIGH priority)
   └─ Hover / tap 1 click bất kỳ trên trang bật HUD ngay; phím ← / → / Space hoạt động tức thì
```

---

## Danh sách hạng mục triển khai chi tiết

### Gói 1 — Gom tập theo số chương & Dropdown bản dịch trên Detail
- **Files:**
  - `src/nelmantrans/domain/chapter_order.py`
  - `src/nelmantrans/presentation/views/detail_interface.py`
- **Chi tiết:**
  - Thêm dataclass `ChapterVariantGroup` (`chapter_number`, `display_title`, `variants: tuple[ChapterInfo, ...]`) và hàm thuần `group_chapters_with_variants(chapters, *, preferred_language="", readable_only=False) -> tuple[ChapterVariantGroup, ...]`.
  - Format nhãn dropdown mỗi biến thể: `"{LANG} - {group}"` (ví dụ `EN - Nhóm A`, `VI - MangaDex`), giữ ổn định deterministic khi cùng ngôn ngữ nhiều nhóm.
  - Cập nhật `MangaDetailInterface._append_chapter_cards` để render mỗi tập 1 card gồm tiêu đề tập, `ComboBox` chọn biến thể ngôn ngữ/nhóm và nút `Đọc` (cập nhật enable/disable theo biến thể đang chọn; giữ thuộc tính `_chapter_buttons` theo từng nhóm để tương thích với các kiểm thử hiện có).

### Gói 2 — Nâng cấp kỹ thuật Xóa bong bóng & Áp bản dịch Việt trực tiếp (`adaptive_renderer.py`)
- **Files:**
  - `src/nelmantrans/infrastructure/renderers/adaptive_renderer.py`
  - `src/nelmantrans/application/use_cases.py` (`PIPELINE_VERSION = 3`)
- **Chi tiết:**
  - Phân tích vùng ROI quanh `det.bbox`:
    1. Nhận diện bong bóng có lòng đồng màu (trắng hoặc đen/xám) dựa trên histogram/median pixel nền bên trong lòng `det.bbox` + vùng giãn nhẹ (không bị nhiễu khi 1 cạnh box đè sát đường viền đen của bong bóng).
    2. Dùng **flood-fill từ pixel nền bên trong box** (bị chặn bởi đường viền tối của bong bóng) hoặc mask kết hợp CTD mask để **tô sạch hoàn toàn vùng chữ gốc bên trong lòng bong bóng** bằng màu nền đồng nhất (không dùng blur nhòe lên chữ trong bong bóng).
    3. Mở rộng khung đặt chữ Việt tối đa theo hình dạng vùng ruột bong bóng tìm được (tránh đè đường viền đen), cân giữa dọc/ngang với Unicode font đầy đủ dấu tiếng Việt (`fit_vietnamese_text`).
    4. Với chữ ngoài bong bóng / SFX trên nền tranh phức tạp: giãn CTD mask (`5x5`) + `cv2.inpaint` sạch hơn trước khi vẽ chữ Việt có viền tương phản.

### Gói 3 — Pipeline Batch-5 (`agy` 1 lệnh / lô) + Skip trang bìa không có text
- **Files:**
  - `schemas/manga_batch_translation.schema.json` + `src/nelmantrans/resources/__init__.py` (`get_batch_translation_schema_path`)
  - `src/nelmantrans/domain/models.py`, `src/nelmantrans/domain/ports.py`, `src/nelmantrans/domain/validation.py`
  - `src/nelmantrans/infrastructure/translators/agy_cli_translator.py`
  - `src/nelmantrans/application/dtos.py`, `src/nelmantrans/application/use_cases.py`, `src/nelmantrans/application/scheduler.py`
- **Chi tiết:**
  - Thêm `BatchPageTranslationRequest` / `parse_batch_translation_payload` (nhận kết quả mảng `pages` theo `page_index`, `chapter_summary`, `glossary_updates`, chịu lỗi từng trang nếu 1 trang bị thiếu).
  - Thêm `TranslateBatchUseCase` (gọi được cho mọi kích thước lô `1..5` trang):
    1. Kiểm tra SQLite cache từng trang; trang nào cache hit render thẳng không đưa vào batch `agy`.
    2. Chạy `detector.detect(...)` cho các trang chưa có cache; trang `boxes == ()` (trang bìa / tranh không chữ) **skip dịch `agy`**, lưu cache rỗng & trả ảnh gốc ngay (`READY`).
    3. Gom tất cả trang còn lại có text (1..5 trang) vào **1 lượt `agy` batch duy nhất** với SoM images đã stage trong `work_dir` → nhận JSON toàn lô → render song song/tuần tự và lưu SQLite cho cả lô.
    4. Nếu lô `agy` thất bại hoặc thiếu trang: ghi nhận lỗi/retry an toàn từng trang lỗi mà không làm mất trang đã thành công.
  - Nâng cấp `PrefetchScheduler` (hoặc thêm `submit_batch(...)` cùng hệ thống cancel khi đổi chương & upgrade priority lên `JobPriority.HIGH` khi user lật vào lô đang chờ).

### Gói 4 — Màn hình Loading lô 5 trang đầu & Rolling Prefetch lô 5 trang trong Reader
- **Files:**
  - `src/nelmantrans/presentation/app/state.py`, `intents.py`, `effects.py`, `reducer.py`, `store.py`
  - `src/nelmantrans/presentation/reader/state.py`, `intents.py`, `effects.py`, `reducer.py`, `store.py`
  - `src/nelmantrans/presentation/views/main_window.py`, `src/nelmantrans/presentation/views/loading_interface.py` (mới)
- **Chi tiết:**
  - Thêm `AppScreen.LOADING` (màn hình Loading sạch đẹp giữa Detail và Reader: hiển thị tên truyện/chương, progress ring + bước `"Đang tải trang..."` → `"Đang dịch & xử lý 5 trang đầu (lô X/Y)..."`, nút `Quay lại` để hủy an toàn).
  - Sau khi tải ảnh tập:
    - Tính các lô 5 trang (`chunk_size = 5`, lô cuối 1..4 trang cũng gom).
    - Xác định lô chứa `initial_index` → chạy `TranslateBatchUseCase` cho lô này xong **mới** chuyển sang `AppScreen.READER` (nếu user hủy giữa chừng thì không nhảy vào Reader).
  - Bên trong `ReaderStore` & `reduce_reader`:
    - Ngay khi vào Reader và mỗi khi user chuyển trang: luôn đảm bảo lô chứa `current_index` là `HIGH`, và tự động âm thầm xếp hàng lô kế tiếp (`PREFETCH`) dần cho tới hết tập (`batch 1 -> batch 2 -> ... -> cuối tập`).
    - Trang đang `IDLE` / `TRANSLATING` khi user tua tới trước lúc batch xong vẫn hiển thị **ảnh gốc ngay**, đi kèm trạng thái đang dịch để UI hiển thị loading badge ở góc.

### Gói 5 — Đại tu `ZenReaderInterface` & `FadePageCanvas` (Fix HUD, Phím mũi tên, Bỏ popup sửa khung, Loading góc)
- **Files:**
  - `src/nelmantrans/presentation/views/reader_window.py`
  - `src/nelmantrans/presentation/views/zen_reader_interface.py`
  - `src/nelmantrans/presentation/views/main_window.py`
- **Chi tiết:**
  - **Loại bỏ hoàn toàn** `_BubbleEditFlyoutView`, signal `bubble_clicked`, và việc mở popup `"Chỉnh sửa khung / Lưu & Render"` khi click lên ảnh.
  - **Fix HUD (`ZenReaderInterface`):**
    - Bật `setMouseTracking(True)` trên `base_label`, `overlay_label`, `FadePageCanvas`, `viewport_container`, `scroll_area.viewport()`.
    - Cài `installEventFilter(self)` của `ZenReaderInterface` bắt chuột di chuyển / click trên canvas & scroll viewport: rê chuột là gọi `show_hud()`, click 1 lần vào trang bật/tắt HUD dứt khoát (không ẩn ngay nếu chuột đang ở trên `top_hud` / `bottom_hud`).
  - **Fix Phím mũi tên:**
    - Tắt focus ở `scroll_area` (`Qt.FocusPolicy.NoFocus`), đặt `StrongFocus` ở `ZenReaderInterface`.
    - `MainWindow` tự focus vào `reader_view` khi chuyển sang `AppScreen.READER`.
    - `eventFilter` + `keyPressEvent` xử lý chắc chắn `Key_Right` / `Key_PageDown` (trang tiếp), `Key_Left` / `Key_PageUp` (trang trước), `Key_Space` (giữ để xem ảnh gốc), `Tab` (mở/đóng glossary drawer), `Escape` (quay lại).
  - **Hiển thị trực tiếp + Loading góc:**
    - `FadePageCanvas` khi trang `READY` & không giữ `Space` ưu tiên hiển thị ảnh đã render sắc nét (không dùng opacity gây mờ/chớp).
    - Thêm `corner_loading_pill` (nhỏ gọn ở góc trên bên phải `ZenReaderInterface` với spinner `IndeterminateProgressRing` + text `"Đang dịch ngầm..."` hoặc `"Đang dịch trang hiện tại..."`) tự hiện khi trang đang xem chưa `READY` (hoặc tùy chọn báo tiến độ nền tinh tế khi trang sau đang xử lý), tự tắt khi xong.

### Gói 6 — Bộ kiểm thử tự động & Kiểm chứng thực tế (sau khi hoàn tất code)
- Cập nhật & bổ sung unit / integration / UI / E2E tests:
  - Test `group_chapters_with_variants` (gom đúng `EN - Nhóm A`, `EN - Nhóm B`, lọc ngôn ngữ).
  - Test `OpenCvPillowRenderer` (kiểm tra pixel chữ gốc bên trong bong bóng thật sự bị xóa sạch, không còn nét đen chữ gốc, chữ Việt sắc nét).
  - Test `parse_batch_translation_payload` & `AgyCliTranslator.translate_batch` (mock NDJSON 5 trang + trường hợp trang bìa 0 box bị skip + trường hợp lô cuối 2 trang).
  - Test `AppStore` / `ReaderStore` flow Loading 5 trang đầu → Reader → rolling prefetch lô tiếp theo → hủy khi đang loading.
  - Test `pytest-qt` trên `MainWindow` & `ZenReaderInterface`: **1 click / rê chuột trên ảnh hiện HUD ngay**, **nhấn mũi tên `←` / `→` trên bàn phím ngay sau khi mở tập chuyển trang ngay**, **click vào bong bóng KHÔNG mở popup sửa khung**, và **hiện badge loading góc khi trang chưa `READY`**.
- Chạy `ruff check`, toàn bộ `pytest -v`, và live MangaDex test (`NELMANTRANS_LIVE_TEST=1`) để verify hoàn chỉnh.
