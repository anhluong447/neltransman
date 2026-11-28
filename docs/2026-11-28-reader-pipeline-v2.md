# Reader Pipeline v2 — "Mở là đọc" (M12 → M16)

> Đặt tại: `docs/superpowers/plans/2026-11-28-reader-pipeline-v2.md`
> Nhánh gốc: `develop` @ `217952b` (M11 diagnostics đã merge). Mỗi milestone = 1 nhánh `m<n>-<slug>` cắt từ `develop`, theo `AGENTS.md` §3 (PR, Brainstorm Checkpoint, `ruff` + `pytest` + `test_architecture_boundaries.py` xanh).

---

## 0. Kết luận phân tích

**Nhận định chung: bản mô tả vấn đề hợp lý, nhưng có 1 tiền đề sai một phần (mục 3) và 1 ràng buộc bị bỏ sót (độ trễ dịch, mục 4).** Dưới đây là kết quả đối chiếu với code thật + thực nghiệm chạy được (Qt offscreen, ONNX detector thật, renderer thật).

| # | Phát biểu | Kết luận | Bằng chứng |
|---|---|---|---|
| 1 | Gọi UI đọc truyện phải click rất nhiều lần | **ĐÚNG — đã tái hiện, đã biết nguyên nhân** | §0.1 |
| 2 | Không chuyển trang bằng phím mũi tên | **ĐÚNG — đã tái hiện, đã biết nguyên nhân** | §0.2 |
| 3 | Chưa có kỹ thuật xóa bong bóng + áp bản dịch vào truyện | **ĐÚNG MỘT PHẦN.** Kỹ thuật đã có (`OpenCvPillowRenderer`), nhưng chất lượng chưa đạt "một phát ăn luôn" và UX vẫn bắt người dùng đi qua khung chỉnh sửa | §0.3 |
| 4 | Pipeline mong muốn (loading 5 trang → đọc → nạp ngầm từng 5 trang) | **HỢP LÝ, nhưng khả thi hay không phụ thuộc độ trễ dịch** — benchmark của chính repo cho thấy 8–19 s/trang, dịch tuần tự 5 trang = 40–95 s | §0.4 |

### 0.1 Vấn đề 1 — HUD khó gọi ra (root cause đã xác minh)

- `ZenReaderInterface.mouseMoveEvent` gọi `show_hud()`. Nhưng mỗi trang là `ZenFadeCanvas` chứa 2 `QLabel` (`base_label`, `overlay_label`) phủ kín canvas và **không bật mouse-tracking**.
- Với sự kiện hover (không giữ nút), Qt **bỏ sự kiện tại widget đầu tiên không có tracking và dừng lan truyền** → `ZenReaderInterface.mouseMoveEvent` không bao giờ được gọi khi chuột ở trên trang.
- **Tái hiện:** 6 lần `mouseMove` trên trang → `mouseMoveEvent` được gọi **0** lần, HUD vẫn ẩn. Đặt `WA_TransparentForMouseEvents` cho 2 label → **6** lần, HUD hiện.
- Lỗi phụ cùng khu vực: (a) `_hide_hud()` chạy theo idle-timer **kể cả khi chuột đang nằm trên HUD**; (b) khi HUD ẩn, click đúng chỗ nút "Quay lại/Ch. sau" rơi xuống trang (nút không còn ở đó) và nếu trúng bong bóng sẽ mở flyout sửa — góp phần vào cảm giác "click mãi không ăn". (Điểm (b) suy ra từ code, chưa tái hiện riêng.)

### 0.2 Vấn đề 2 — Phím mũi tên (root cause đã xác minh)

- `keyPressEvent` nằm ở `ZenReaderInterface`, nhưng không có code nào quản lý focus (`grep setFocus` = rỗng). Click lên trang → focus chuyển cho `QScrollArea` bên trong (focus policy mặc định `StrongFocus`), mà `QScrollArea` **nuốt Left/Right/PageUp/PageDown** để cuộn → sự kiện không bao giờ nổi lên `ZenReaderInterface`.
- **Tái hiện (MainWindow thật, 6 trang):** vừa mở reader, `Right` → trang 0→1 (OK). Click 1 lần lên trang rồi `Right`/`Left` → **không đổi trang**; `focusWidget` = `QScrollArea`.
- **Vì sao test hiện có không bắt được:** `test_zen_reader_mvi.py` gọi `qtbot.keyClick(view, …)` — gửi thẳng vào view, bỏ qua đường focus của người dùng thật.
- Thiếu thêm: phím chưa theo chiều đọc (RTL phải là `←` = trang tiếp), không có Home/End, không có phím chuyển chương.
- Lưu ý trung thực: thí nghiệm chạy trên Qt `offscreen` (Linux). Logic focus của Qt giống Windows nhưng **phải xác nhận lại bằng QA tay trên Windows** (mục M12).

### 0.3 Vấn đề 3 — Xóa chữ + áp bản dịch

Đã chạy `ComicTextDetectorOnnx` + `OpenCvPillowRenderer` thật trên trang giả lập 800×1200 (4 bong bóng thoại dọc tiếng Nhật, nền screentone/xám). Detector bắt đủ 4/4, render 89 ms. Kết quả:

- ✅ Pipeline đã xóa chữ gốc và đặt tiếng Việt vào; reader đã hiển thị ảnh render (fade-in).
- ❌ **Xóa chữ trong bong bóng không dùng mask chữ** — chỉ tô 1 hình chữ nhật bo góc = bbox mở rộng theo chiều ngang. Mask CTD chỉ được dùng ở nhánh không-phải-bong-bóng.
- ❌ **Tràn viền:** hình chữ nhật tô nền đè lên viền cong của bong bóng, lòi ra ngoài lên nền xám (2 bong bóng dưới trong ảnh thử).
- ❌ **Sót chữ:** dấu `、` nằm ngoài bbox còn nguyên; có 1 chấm rác ở mép dưới bong bóng 1.
- ❌ **Bố cục xấu với chữ dọc:** bbox hẹp (≈70 px) → tiếng Việt xuống dòng 1 từ/dòng, chữ nhỏ, bỏ phí lòng bong bóng.
- ❌ **UX:** click vào bong bóng mở flyout "Chỉnh sửa khung / Lưu & Render" — đúng thứ người dùng không muốn.
- Giới hạn của thử nghiệm: trang giả lập, **chưa phải manga thật** → M14 phải dựng bộ golden-set.

### 0.4 Vấn đề 4 — Pipeline mong muốn: đã có gì, thiếu gì

| Bước | Hiện trạng | Khoảng trống |
|---|---|---|
| Home / search / chọn từ dashboard | Có (`ExploreInterface` + `SearchLineEdit`, Tủ truyện, Lịch sử) | — |
| Detail: ngôn ngữ, chiều đọc | Có, nhưng "ngôn ngữ" là **bộ lọc gọi lại API** mỗi lần đổi; chiều đọc có override theo bộ truyện | Lọc nên chạy cục bộ; thêm nhớ lựa chọn |
| Danh sách chương | **Phẳng:** mỗi (ngôn ngữ × nhóm dịch) là 1 card riêng ("quăng vào 1 rổ") | Gom theo số chương + dropdown phiên bản. `group_chapters()` có sẵn trong domain nhưng chỉ dùng cho Next/Prev và chỉ lọc 1 ngôn ngữ |
| Màn hình loading | **Không có.** Tải *toàn bộ* trang rồi mới mở reader; chỉ có vòng xoay 22 px ở Detail | Loading overlay có tiến độ theo giai đoạn |
| Gom 5 trang để dịch trước khi đọc | Không. Mở reader ngay, hiện ảnh gốc, bản dịch fade-in sau | Cổng "5 trang đầu sẵn sàng" |
| Nạp ngầm 5 trang/lượt đến hết truyện | Chỉ prefetch **2 trang** (`prefetch_count=2` cứng), chỉ kích hoạt khi chuyển trang | Cửa sổ trượt có "lead", tự chạy đến hết chương |
| Thông lượng dịch | **1 worker, 1 trang/lượt gọi `agy`**, đo được **8–19 s/trang** (`benchmarks/results/phase0_benchmark.md`) | Spike S1 (batch nhiều ảnh/lượt hoặc nhiều worker) — **quyết định sống còn** |

**Hệ quả:** nếu giữ dịch tuần tự, màn loading 5 trang kéo dài ~40–95 s và chương 20 trang cần ~3–6 phút dịch trong khi người đọc lật 1 trang/10–30 s → luồng "không ngắt quãng" sẽ vỡ. M15 mở đầu bằng spike đo thực tế rồi mới chốt thiết kế.

---

## 1. Quyết định & giả định (cần bạn xác nhận — mặc định đã chọn để không bị chặn)

| ID | Câu hỏi | Giả định mặc định trong plan |
|---|---|---|
| Q1 | "Chọn ngôn ngữ" ở trang Detail nghĩa là gì? Có thể là (a) ngôn ngữ **bản gốc/phiên bản** hoặc (b) ngôn ngữ **dịch sang** | Dropdown theo chương = **phiên bản nguồn** (En/Vi/It/Ja…). Ngôn ngữ đích **cố định tiếng Việt** (domain đang hard-code `TranslatedBox.vi`, prompt, font). Dịch sang ngôn ngữ khác = milestone riêng **M17 (ngoài phạm vi)**, ước tính lớn |
| Q2 | Khung "Chỉnh sửa khung / Lưu & Render": xóa hẳn hay giữ? | **Ẩn khỏi luồng mặc định**, giữ sau chế độ "Chỉnh sửa" (phím `E`, mặc định tắt). Use case `EditBoxTranslationUseCase` + cache giữ nguyên |
| Q3 | Phím theo chiều đọc? | Có: RTL → `←` = trang tiếp; LTR → `→` = trang tiếp; có tùy chọn "Đảo phím" |
| Q4 | Kích thước cổng/cửa sổ | `gate_size=5`, `window_size=5`, `lead=2`, đều cấu hình được |
| Q5 | Phiên bản nguồn đã là tiếng Việt | **Bỏ qua pipeline dịch**, vào đọc thẳng (không loading) |
| Q6 | SFX (hiệu ứng âm thanh) | Mặc định **giữ nguyên art SFX**, không xóa/vẽ đè; bật dịch SFX bằng cài đặt |
| Q7 | Người dùng lật nhanh hơn tốc độ dịch | Hiện khung chờ "Đang dịch trang n…" (**không** chớp ảnh gốc). Quá `page_timeout` (mặc định 60 s) → hiện ảnh gốc + nút "Thử lại" |

---

## 2. Kiến trúc đích

```
Home(Explore) → Detail ──(chọn chương + phiên bản)──► OpenRemoteChapterIntent
                                                          │
                       tải trang (song song, có tiến độ)  ▼
                                    ┌─ ReaderPhase.LOADING ─────────────────────┐
                                    │ dịch cổng [0..gate) → xóa chữ → áp bản dịch│
                                    └──────────────┬─────────────────────────────┘
                                          GateCompleted (hoặc cache-hit / vi-edition)
                                                   ▼
                                    ┌─ ReaderPhase.READING ─────────────────────┐
                                    │ PageBatchPlanner: khi frontier − current  │
                                    │ ≤ lead → xếp lượt [frontier..+window)     │
                                    │ (PREFETCH) cho đến hết chương             │
                                    └───────────────────────────────────────────┘
```

Ràng buộc kiến trúc (`AGENTS.md`): logic lập lịch cửa sổ là **hàm thuần** ở `application/` (hoặc reducer); view chỉ render `State` và gửi `Intent`; mọi adapter mới (renderer, translator) ở `infrastructure/`, nối dây ở `composition/`.

---

## 3. Lộ trình

| Milestone | Nhánh | Ưu tiên | Ước tính | Phụ thuộc |
|---|---|---|---|---|
| M12 Input & HUD | `m12-reader-input-hud` | P0 | ~1 ngày | — |
| M13 Gom chương theo phiên bản | `m13-chapter-editions` | P1 | ~2 ngày | — (song song với M12/M14) |
| M14 Render "một phát ăn luôn" | `m14-oneshot-render` | P1 | ~4 ngày | — |
| M15 Batch + Loading + Prefetch | `m15-batch-loading-prefetch` | P0 | ~5 ngày (gồm spike) | M13 (chọn phiên bản), nên sau M14 |
| M16 Hardening/E2E/Docs | `m16-hardening-v2` | P1 | ~2 ngày | M12–M15 |

Tổng ≈ 14 ngày công (1 dev hoặc agent tuần tự). Thứ tự khuyến nghị: **M12 → (M13 ∥ M14) → M15 → M16.** M12 làm trước vì rẻ, chặn trải nghiệm hằng ngày và cho hạ tầng test "input thật" dùng lại ở các milestone sau.

---

## M12 — Reader input & HUD

**Mục tiêu:** chuột/phím luôn hoạt động, bất kể focus hay vị trí chuột; HUD không còn "khó gọi".

### Việc cần làm
- [ ] **12.1 Mouse:** `FadePageCanvas` đặt `WA_TransparentForMouseEvents` cho `base_label`, `overlay_label` (nguyên nhân gốc §0.1). Xác nhận mọi widget trung gian (`viewport_container`, `_page_row_widget`, `canvas`) có mouse-tracking.
- [ ] **12.2 HUD:** (a) không tự ẩn khi `underMouse()` trên HUD; (b) vùng nóng 72 px mép trên/dưới giữ HUD hiện; (c) click vùng giữa trang bật/tắt HUD; (d) ngưỡng di chuyển ≥ 3 px để tránh rung chuột.
- [ ] **12.3 Focus & phím:** thay `QScrollArea` bằng lớp con `_ReaderScrollArea` có `setFocusPolicy(NoFocus)` (viewport cũng vậy) và **bỏ qua** phím điều hướng (`event.ignore()`) để nổi lên reader; `ZenReaderInterface.setFocus()` khi màn hình READER được hiển thị và sau mỗi click. *Phương án dự phòng:* `QShortcut` với `WidgetWithChildrenShortcut` (không cướp phím của `LineEdit` glossary vì `ShortcutOverride`).
- [ ] **12.4 Phím theo chiều đọc:** RTL: `←` tiếp/`→` lùi; LTR đảo lại; `↑/PageUp` lùi, `↓/PageDown` tiếp; `Home/End` đầu/cuối chương; `[` / `]` chương trước/sau; giữ `Space`=peek gốc, `F11`, `Esc`, `Tab`=glossary. Cài đặt "Đảo phím".
- [ ] **12.5 Click-để-lật (tùy chọn, bật mặc định):** click 1/3 trái/phải trang = lùi/tiếp theo chiều đọc; 1/3 giữa = bật/tắt HUD. Ở Long Strip tắt (dùng cuộn).
- [ ] **12.6 Hạ tầng test input thật:** `tests/ui/support/real_input.py` (xem Phụ lục A).

### Checklist test
**Unit**
- [ ] T12-U1 hàm thuần `resolve_nav_key(key, direction, invert) -> Intent|None` — ma trận 4 phím × RTL/LTR × invert.
- [ ] T12-U2 hàm thuần `click_zone(x, width, direction) -> {PREV,NEXT,HUD}` — biên 33%/67%, width nhỏ.

**UI (pytest-qt, đi qua `QApplication.focusWidget()`, không gọi thẳng view)**
- [ ] T12-UI1 mở reader → `→/←` đổi trang đúng chiều (RTL & LTR).
- [ ] T12-UI2 **click lên trang** rồi bấm phím → vẫn đổi trang (hồi quy §0.2).
- [ ] T12-UI3 click vào combobox chế độ/slider rồi bấm phím → vẫn đổi trang.
- [ ] T12-UI4 gõ trong ô glossary: phím mũi tên di chuyển con trỏ chữ, **không** lật trang.
- [ ] T12-UI5 HUD ẩn → `mouseMove` trên **canvas** (lấy `childAt`) → HUD hiện (hồi quy §0.1); 6 lần move ⇒ ≥ 1 lần `show_hud`.
- [ ] T12-UI6 chuột đứng yên trên HUD > `hud_idle_ms` → HUD **không** ẩn.
- [ ] T12-UI7 rời chuột khỏi HUD → ẩn sau `hud_idle_ms`.
- [ ] T12-UI8 click vùng trái/phải/giữa → lùi/tiếp/toggle HUD; Long Strip không lật.
- [ ] T12-UI9 `Home/End`, `[` `]`, `Space` giữ-nhả peek, `Esc` thứ tự (flyout → drawer → back).
- [ ] T12-UI10 sau `BackFromReader` rồi mở lại chương → focus vẫn về reader.
- [ ] T12-UI11 lật nhanh 30 lần liên tiếp (auto-repeat) không crash, không mất trạng thái.

**Manual QA (Windows 10/11, bắt buộc)**
- [ ] M12-Q1 lặp lại T12-UI2/UI5 bằng chuột + bàn phím thật; ghi OS/phiên bản.
- [ ] M12-Q2 màn hình scale 125%/150%, 2 màn hình, F11 toàn màn hình.

**Exit criteria:** toàn bộ test trên xanh; `test_architecture_boundaries` xanh; `ruff` sạch; Brainstorm Checkpoint ghi vào `docs/PLAN.md`.

---

## M13 — Gom chương theo số chương + dropdown phiên bản

**Mục tiêu:** "Chap 1 → [En ▾] [Vi] [It]" thay cho danh sách phẳng.

### Việc cần làm
- [ ] **13.1 Domain (thuần):** `ChapterGroup(number, volume, title, editions: tuple[ChapterInfo,...])`; `group_by_number(chapters, readable_only)`; `pick_default_edition(group, *, remembered_lang, lang_priority, preferred_group)`. Quy tắc mặc định: (1) ngôn ngữ đã nhớ cho bộ truyện → (2) thứ tự ưu tiên `vi, en, <ngôn ngữ gốc>, …` → (3) cùng ngôn ngữ chọn nhóm đã chọn/nhiều trang nhất/mới nhất (tái dùng `_pick_canonical`). Oneshot (không số chương) giữ nguyên thứ tự hiện tại.
- [ ] **13.2 Feed một lần:** `FetchDetailEffect` luôn lấy **tất cả ngôn ngữ**; `FilterDetailLanguageIntent` chuyển thành lọc **cục bộ** (không `detail_loading`, không gọi mạng). Giữ `detail_language_filter` làm "ngôn ngữ ưu tiên" (đổi phiên bản mặc định của mọi hàng).
- [ ] **13.3 Lưu lựa chọn:** mở rộng bảng `series_preferences` (đã có, đang lưu chiều đọc) thêm cột `preferred_edition_lang`; migration `PRAGMA user_version` +1, không mất dữ liệu.
- [ ] **13.4 UI Detail:** mỗi hàng = `Ch. N — tiêu đề` + `ComboBox` phiên bản (`EN · Nhóm X · 24 tr`), huy hiệu "VI – không cần AI" khi là tiếng Việt, nút Đọc. Phân trang 60 hàng giữ nguyên. Hàng chỉ có phiên bản ngoài MangaDex → disable + tooltip link.
- [ ] **13.5 Next/Prev chương:** dùng `ChapterGroup` + ngôn ngữ đang đọc; nếu chương kế không có ngôn ngữ đó → rơi về `pick_default_edition` và báo bằng banner.
- [ ] **13.6 "Đọc tiếp":** khớp theo `chapter_id`, nếu phiên bản đó không còn → khớp theo số chương.

### Checklist test
**Unit (domain/reducer)**
- [ ] T13-U1 gom theo số chương: trùng số, số thập phân (`10.5`), số rỗng (oneshot), thứ tự `1 < 2 < 10 < 10.5`.
- [ ] T13-U2 `pick_default_edition`: nhớ-lựa-chọn > ưu tiên ngôn ngữ > nhóm; tie-break ổn định (cùng input ⇒ cùng output).
- [ ] T13-U3 `readable_only`: nhóm toàn phiên bản không đọc được ⇒ hàng disable; có ≥1 đọc được ⇒ chỉ liệt kê phiên bản đọc được.
- [ ] T13-U4 reducer: đổi ngôn ngữ ưu tiên **không** phát `FetchDetailEffect`, không bật `detail_loading`.
- [ ] T13-U5 Next/Prev qua nhóm; biên đầu/cuối; chương kế thiếu ngôn ngữ đang đọc.

**Integration**
- [ ] T13-I1 repo: migration v→v+1 giữ nguyên dữ liệu cũ (tạo DB v3 giả → mở → kiểm tra bookmark/progress/glossary còn đủ).
- [ ] T13-I2 lưu/đọc `preferred_edition_lang` theo bộ truyện.
- [ ] T13-I3 `get_chapter_feed(languages=())` phân trang đủ > 500 chương (MockTransport), tôn trọng `max_feed_chapters`.

**UI**
- [ ] T13-UI1 hàng có ≥ 2 phiên bản hiển thị combobox; đổi combobox rồi bấm Đọc ⇒ `OpenRemoteChapterIntent` đúng `chapter_id`.
- [ ] T13-UI2 đổi "ngôn ngữ ưu tiên" ⇒ combobox từng hàng cập nhật, **không** hiện vòng xoay tải.
- [ ] T13-UI3 bộ truyện 800 chương: mở Detail < 300 ms dựng UI (đo bằng `perf_counter`, ngưỡng nới cho CI), cuộn không giật; "Tải thêm" hoạt động.
- [ ] T13-UI4 hàng VI hiển thị huy hiệu; hàng external bị disable.

**Exit criteria:** như M12 + migration test xanh.

---

## M14 — Render "một phát ăn luôn"

**Mục tiêu:** ảnh ra khỏi pipeline đã sạch chữ gốc, chữ Việt nằm gọn trong lòng bong bóng, không còn khung chỉnh sửa trong luồng đọc.

### Việc cần làm (infrastructure/renderers + presentation)
- [ ] **14.1 Xóa bằng mask:** với mọi box (kể cả bong bóng), xóa **đúng pixel chữ** (mask CTD giãn nhẹ) — bong bóng: tô bằng màu nền lòng bong bóng; nền phức tạp: `cv2.inpaint` (giữ nhánh hiện có).
- [ ] **14.2 Phân vùng lòng bong bóng:** từ tâm box, flood-fill/thành phần liên thông của pixel sáng, bị chặn bởi viền, trong ROI giới hạn → `bubble_mask`. **Chống rò:** nếu diện tích > `k × bbox` hoặc chạm biên ROI ⇒ coi như không phải bong bóng kín, rơi về xử lý hiện tại.
- [ ] **14.3 Không vẽ ngoài `bubble_mask`:** mọi thao tác tô/viết bị cắt theo `bubble_mask ∪ mask chữ` (sửa lỗi tràn viền §0.3).
- [ ] **14.4 Bố cục trong lòng bong bóng:** tính hình chữ nhật nội tiếp lớn nhất trong `bubble_mask` (kể cả khi box gốc là chữ dọc hẹp) → `fit_vietnamese_text` trong vùng đó; sàn font 11 px, tràn thì co chữ rồi mới cho phép viền chữ.
- [ ] **14.5 Dọn tàn dư:** sau khi xóa, loại các thành phần mực nhỏ nằm trong `bubble_mask`, gần box, không thuộc viền (dấu `、`, furigana, chấm rác).
- [ ] **14.6 SFX:** theo Q6 — mặc định không đụng; cờ `translate_sfx` trong `AdaptiveRendererConfig`.
- [ ] **14.7 Bỏ flyout khỏi luồng mặc định:** `ZenFadeCanvas.bubble_clicked` chỉ nối khi **Edit mode** bật (`E`/nút HUD); đổi nhãn nút "Lưu & Render" → "Áp dụng". Click bong bóng ở chế độ thường = lật/ toggle HUD (M12).
- [ ] **14.8 Golden-set:** `tests/support/synthetic_pages.py` (sinh trang giả: bong bóng ellipse/chữ nhật/đa giác, chữ dọc/ngang, nền trắng/xám/screentone, dấu câu ngoài box, SFX). Trang thật **không commit**: script `benchmarks/make_contact_sheet.py` đọc `NELMANTRANS_GOLDEN_DIR` và xuất ảnh so sánh để duyệt bằng mắt.
- [ ] **14.9 Bump `PIPELINE_VERSION` 2→3** để cache cũ (render kiểu cũ) tự làm mới; kiểm tra cache cũ không crash.

### Checklist test
**Unit (thuần, nhanh)**
- [ ] T14-U1 `segment_bubble`: ellipse kín ⇒ mask xấp xỉ ellipse (IoU ≥ 0.9); bong bóng hở ⇒ phát hiện rò, trả `None`.
- [ ] T14-U2 `largest_inscribed_rect` trên mask ellipse/chữ nhật/hình bất kỳ; mask rỗng.
- [ ] T14-U3 `fit_vietnamese_text`: từ dài hơn bề rộng, văn bản rất dài, hộp rất nhỏ (không ném lỗi, có sàn font).
- [ ] T14-U4 dọn tàn dư không xóa viền, không xóa chữ mới.

**Integration (renderer + synthetic pages, kiểm bằng số)**
- [ ] T14-I1 **Bất biến:** số pixel đổi **ngoài** `bubble_mask ∪ mask chữ` = 0 (không tràn viền/nền).
- [ ] T14-I2 tỉ lệ mực chữ gốc còn sót trong vùng mask < 2%.
- [ ] T14-I3 viền bong bóng giữ nguyên ≥ 99% pixel viền.
- [ ] T14-I4 chữ Việt: 0 tràn khỏi `bubble_mask`; font ≥ `min_font_size`; mỗi dòng ≥ 2 ký tự (trừ từ đơn dài).
- [ ] T14-I5 dấu tiếng Việt đủ glyph (`_VI_GLYPH_PROBE`) kể cả khi không có font Windows (fallback DejaVu).
- [ ] T14-I6 trang không có box / box rỗng / ảnh xám / ảnh RGBA / EXIF xoay / ảnh siêu lớn (4000×12000 webtoon-lát).
- [ ] T14-I7 hiệu năng renderer: p95 ≤ 250 ms/trang 1200×1800 (CPU), ghi số vào `benchmarks/results/`.
- [ ] T14-I8 cache cũ `pipeline_version=2` ⇒ bị coi không hợp lệ, dịch/render lại, không crash.

**UI**
- [ ] T14-UI1 click bong bóng ở chế độ thường ⇒ **không** mở flyout; bật Edit mode ⇒ mở được, sửa + "Áp dụng" re-render, đổi trang không rò flyout.
- [ ] T14-UI2 `Space` peek vẫn hoạt động; ảnh dịch fade-in chỉ khi trang READY.

**Manual / duyệt bằng mắt (bắt buộc — số liệu tổng hợp chưa thay được mắt người)**
- [ ] M14-Q1 ≥ 20 trang thật (ja/ko/zh/en; bong bóng tròn/vuông/không viền; nền screentone; webtoon): chụp contact sheet trước/sau, ghi lỗi.
- [ ] M14-Q2 tiêu chí đạt: ≥ 90% bong bóng thoại không cần sửa tay; không có chữ gốc nhìn thấy được trong bong bóng đã dịch.

**Exit criteria:** T14-I1…I4 xanh là **cổng cứng**; kết quả duyệt mắt đính kèm PR.

---

## M15 — Batch + Loading screen + Prefetch cửa sổ trượt

**Mục tiêu:** đúng luồng bạn mô tả: loading (5 trang đầu) → đọc → nạp ngầm 5 trang/lượt đến hết chương.

### S1 — Spike đo thật (0,5 ngày, *trước khi* chốt thiết kế)
Đo bằng `agy` thật, ≥ 3 lần/cấu hình, trên cùng 10 trang:
- [ ] S1-a baseline: 1 trang/lượt, 1 worker (số liệu hiện tại).
- [ ] S1-b 5 trang/lượt (một turn nhiều ảnh SoM, schema trả mảng).
- [ ] S1-c 1 trang/lượt × 2–3 worker song song.
- Ghi: wall time cổng 5 trang, giây/trang trung bình, tỉ lệ schema hợp lệ, chất lượng/nhất quán glossary, lỗi rate-limit.
- **Quy tắc quyết định:** chọn cấu hình có thời gian cổng 5 trang p50 ≤ **25 s** (mục tiêu). Nếu không cấu hình nào đạt ⇒ **phương án dự phòng đã ghi sẵn:** cổng nhỏ hơn (2 trang) + còn lại stream, loading hiển thị tiến độ thật; đồng thời báo lại để bạn quyết định (đổi model nhanh hơn / chấp nhận chờ).

### Việc cần làm
- [ ] **15.1 Port:** `PageTranslatorPort.translate_pages(batch, context) -> tuple[PageTranslationResult,...]` (mặc định lặp `translate_page` để tương thích). Nếu S1 chứng minh có lợi: adapter `agy` triển khai multi-ảnh + schema mới `manga_pages_translation.schema.json`; **lỗi từng trang ⇒ rơi về dịch đơn** cho trang đó, không hủy cả lượt; `recent_lines` truyền giữa các lượt để giữ mạch hội thoại.
- [ ] **15.2 Scheduler:** số worker cấu hình (1–3), ưu tiên `HIGH` cho cổng, `PREFETCH` cho phần còn lại, giữ hủy khi đổi chương/Back; không vượt `PageImageStore` (128 MB) — kiểm tra với cửa sổ 5 trang × ảnh lớn.
- [ ] **15.3 `PageBatchPlanner` (hàm thuần):** `plan(current, statuses, total, window, lead) -> tuple[int,...]` — trả danh sách trang cần xếp lượt; idempotent (gọi lại không xếp trùng); không xếp trang đã READY/TRANSLATING.
- [ ] **15.4 State/Reducer:** `ReaderState.phase: ReaderPhase{LOADING, READING}`, `gate_size`, `window_size`, `lead`, `ready_frontier` (suy ra), `gate_progress(done,total)`. `LoadChapterIntent` ⇒ `LOADING` + xếp lượt cổng. Cổng xong (READY hoặc lỗi chốt hẳn) ⇒ `READING` + xếp cửa sổ tiếp. Mỗi `Next/Navigate` gọi planner. **Xóa `prefetch_count=2` cứng.** Q5: phiên bản `vi` hoặc cache-hit toàn cổng ⇒ vào `READING` ngay.
- [ ] **15.5 Chặn lật vượt frontier (Q7):** trang chưa sẵn sàng hiển thị khung chờ + vòng xoay; hết `page_timeout` ⇒ ảnh gốc + banner + "Thử lại". Trang lỗi chốt hẳn không chặn người đọc.
- [ ] **15.6 View loading:** `ReaderLoadingOverlay` — "Đang chuẩn bị chương: 3/5 trang", giai đoạn (tải ảnh → nhận diện → dịch → xóa chữ & áp bản dịch), nút Hủy/Quay lại, trạng thái lỗi có "Thử lại" và "Đọc bản gốc". Chuyển chương (Next/Prev) dùng cùng overlay (hiện chưa có phản hồi nào).
- [ ] **15.7 Tải ảnh:** v1 giữ tải toàn bộ chương song song (đơn giản, hash sha256 cần byte) nhưng báo tiến độ lên overlay. Tải tăng dần = P3, ghi vào backlog.
- [ ] **15.8 Prefetch sang chương kế (P2, mặc định tắt):** khi frontier vào cửa sổ cuối và biết phiên bản chương kế ⇒ tải + dịch cổng của chương kế ngầm.
- [ ] **15.9 Cài đặt:** `gate_size`, `window_size`, `lead`, `workers`, `page_timeout`; ghi vào `AppSettings` (+ migration nếu cần).
- [ ] **15.10 Diagnostics (M11):** sự kiện `reader.gate.started/completed` (thời lượng, số trang, cache-hit), `reader.window.queued`; bảo toàn quy tắc riêng tư (không ghi ảnh/prompt/URL đầy đủ).

### Checklist test
**Unit (thuần)**
- [ ] T15-U1 `PageBatchPlanner`: đầu chương; giữa chương; cuối chương (cửa sổ cắt ngắn); `lead` kích hoạt đúng ngưỡng (frontier−current ≤ lead); idempotent; không xếp lại trang READY/TRANSLATING; tổng trang < `gate_size`.
- [ ] T15-U2 reducer: `LoadChapter` ⇒ LOADING + đúng N effect HIGH; cổng xong ⇒ READING + window PREFETCH; lỗi 1 trang trong cổng ⇒ cổng vẫn hoàn tất sau retry/chốt lỗi (không treo mãi).
- [ ] T15-U3 reducer: lật tới trang chưa sẵn sàng ⇒ trạng thái chờ, không phát effect trùng; quá timeout ⇒ fallback ảnh gốc.
- [ ] T15-U4 stale: kết quả của chương/`generation` cũ bị bỏ qua (giữ test hiện có, thêm trường hợp gate).
- [ ] T15-U5 cập nhật test cũ phụ thuộc `prefetch_count=2` (`test_reader_reducer.py`, `test_prefetch_scheduler.py`) — ghi rõ thay đổi hành vi.

**Integration (translator giả có độ trễ cấu hình được)**
- [ ] T15-I1 `translate_pages` mặc định ≡ lặp `translate_page` (kết quả giống hệt).
- [ ] T15-I2 adapter `agy` (nếu có): schema mảng hợp lệ; thiếu/thừa/sai thứ tự `page_hash` ⇒ phục hồi từng trang; JSON hỏng ⇒ dịch đơn.
- [ ] T15-I3 scheduler đa worker: không dịch trùng 1 trang (dedupe giữ), thứ tự ưu tiên HIGH trước PREFETCH, `set_active_chapter` hủy đúng, `shutdown` không treo.
- [ ] T15-I4 cache: lần đọc lại cùng chương ⇒ 0 lần gọi translator, cổng xong < 1 s.
- [ ] T15-I5 `PageImageStore` không vượt ngân sách với 20 trang lớn; trang đang hiển thị không bị đẩy ra.

**UI**
- [ ] T15-UI1 mở chương ⇒ overlay hiện ngay (≤ 100 ms), tiến độ tăng theo trang, biến mất khi cổng xong, trang 1 đã là **bản dịch** (không chớp ảnh gốc).
- [ ] T15-UI2 Hủy/Back khi đang loading ⇒ về Detail, không còn job chạy nền (kiểm `scheduler` rỗng), không dispatch muộn vào reader.
- [ ] T15-UI3 Next chương ⇒ overlay; lỗi ⇒ banner + Thử lại.
- [ ] T15-UI4 phiên bản `vi` ⇒ vào đọc ngay, không overlay, không gọi dịch.
- [ ] T15-UI5 lật vượt frontier ⇒ khung chờ, rồi tự hiện khi xong.

**E2E (mô phỏng người đọc)**
- [ ] T15-E1 translator giả 1,5 s/trang, chương 20 trang, người đọc lật mỗi 4 s: **0 lần** chờ sau khi qua cổng; `ready_frontier − current ≥ 1` tại mọi thời điểm đọc.
- [ ] T15-E2 người đọc lật nhanh gấp 3 lần tốc độ dịch ⇒ chỉ thấy khung chờ ngắn, không crash, thứ tự trang đúng.
- [ ] T15-E3 chương 3 trang (< gate), 1 trang, 0 trang (lỗi tải), 100 trang.
- [ ] T15-E4 chịu lỗi: translator timeout ở trang 3, JSON hỏng ở trang 7, detector ném lỗi ở trang 9, ảnh 404 ở trang 12 ⇒ chương vẫn đọc được, trang lỗi có "Thử lại".
- [ ] T15-E5 soak: 5 chương liên tiếp ≈ 100 trang, theo dõi RSS + số thread (không rò, `PageImageStore` ≤ ngân sách).
- [ ] T15-E6 đổi bộ truyện/chương giữa lúc loading ⇒ không rò job, không "trang ma" từ chương cũ.

**Manual QA (Windows, `agy` thật)**
- [ ] M15-Q1 đo thời gian cổng 5 trang thật, 3 chương khác nhau, ghi vào `benchmarks/results/`.
- [ ] M15-Q2 đọc liền 1 chương ≥ 20 trang theo nhịp bình thường; ghi số lần phải chờ.
- [ ] M15-Q3 ngắt mạng giữa chừng / `agy` chưa đăng nhập ⇒ thông báo dễ hiểu.

**Exit criteria:** T15-E1 và T15-U/I xanh; số đo S1 + M15-Q1 đính kèm PR.

---

## M16 — Hardening, E2E tổng, tài liệu

- [ ] **16.1** E2E "đường vàng": Home → search → Detail → chọn phiên bản → loading → đọc 1→5 → nạp ngầm → hết chương → Next chương (test theo `tests/e2e/test_mangadex_catalog_to_reader_e2e.py`).
- [ ] **16.2** Ma trận lỗi & hủy (mạng, `agy`, detector, đĩa đầy cache, DB khóa).
- [ ] **16.3** Hiệu năng tổng: thời gian tới trang đầu đã dịch (cache lạnh/nóng), CPU/RAM khi dịch ngầm, UI không giật (frame > 50 ms khi renderer chạy — renderer/detector phải ở thread nền).
- [ ] **16.4** Sửa test chỉ-đúng-trên-Windows `test_packaging_and_paths.py::test_resolve_default_data_and_model_paths_respect_env_and_fallback` (đang đỏ trên Linux vì dùng `%LOCALAPPDATA%`): mock `sys.platform` hoặc `skipif` — để CI đa nền tảng xanh.
- [ ] **16.5** Cập nhật `README.md` (luồng mới, phím tắt, cài đặt), `AGENTS.md` (quy tắc test input thật: *cấm* `keyClick(view)` thay cho đường focus trong test UI hành vi người dùng), `docs/PLAN.md`.
- [ ] **16.6** QA Windows toàn bộ checklist tay; build wheel; chạy `ruff`, `pytest -v`.

---

## 4. Chiến lược & cổng chất lượng (áp dụng mọi milestone)

| Tầng | Công cụ | Ghi chú |
|---|---|---|
| Unit | pytest | domain, reducer, planner, layout — thuần, không I/O/Qt |
| Integration | pytest + giả lập | `httpx.MockTransport`, SQLite tạm, translator/detector giả có độ trễ |
| UI | pytest-qt (`QT_QPA_PLATFORM=offscreen`) | **bắt buộc đi qua focus/hover thật** (Phụ lục A) |
| E2E | pytest | translator giả có đồng hồ ảo để không chậm CI |
| Hiệu năng | `benchmarks/` | ghi số vào `benchmarks/results/` mỗi milestone liên quan |
| Thủ công | Windows 10/11 | danh sách `Mxx-Q*`; ghi OS, GPU, phiên bản driver |

Cổng bắt buộc trước mỗi merge: `ruff check src tests benchmarks` = 0 lỗi · `pytest -v` xanh (trừ test đã được sửa ở 16.4) · `test_architecture_boundaries` xanh · Brainstorm Checkpoint cập nhật `docs/PLAN.md`.

**Baseline hiện tại (đã chạy):** 94 pass, 1 fail (test chỉ-đúng-trên-Windows), 2 skip (cần model/mạng).

## 5. Rủi ro

| Rủi ro | Mức | Giảm thiểu |
|---|---|---|
| Độ trễ `agy` làm vỡ luồng "không ngắt quãng" | **Cao** | Spike S1 trước thiết kế; batch/đa worker; cổng co giãn; tiến độ trung thực |
| Chất lượng xóa/áp chữ trên manga thật kém hơn trang giả lập | Cao | Golden-set + duyệt mắt ≥ 20 trang thật (M14-Q1); cổng cứng bất biến "không vẽ ngoài bong bóng" |
| Rate-limit/quota khi tăng worker | Trung bình | Giới hạn 1–3 worker, backoff, đo ở S1 |
| Nhất quán thuật ngữ khi dịch song song | Trung bình | Glossary chung + `recent_lines`; batch theo lượt liên tiếp |
| Hành vi Qt khác nhau Linux/Windows | Trung bình | Test offscreen + QA tay Windows |
| Cache cũ không tương thích | Thấp | Bump `PIPELINE_VERSION`, test T14-I8 |
| Giấy phép GPLv3 của `PySide6-Fluent-Widgets` khi phát hành | Lưu ý | Đã ghi trong README; ngoài phạm vi plan này |

## 6. Ngoài phạm vi (backlog)

- **M17 — Dịch sang ngôn ngữ khác tiếng Việt** (đổi `TranslatedBox.vi` → `text` + `target_language`, prompt, font, schema, khóa cache theo ngôn ngữ đích).
- Tải trang tăng dần (hiển thị trang 1 khi mới tải xong cổng).
- Mô hình phân vùng bong bóng bằng ML (nếu heuristic M14 chưa đủ).
- Prefetch chương kế mặc định bật (sau khi 15.8 ổn định).

---

## Phụ lục A — Khung test input thật (dùng từ M12)

Test hiện có gọi `qtbot.keyClick(view, …)` → bỏ qua đường focus. Test hành vi người dùng phải đi qua widget **đang giữ focus**, và hover trên widget **sâu nhất** dưới con trỏ:

```python
# tests/ui/support/real_input.py
from PySide6.QtCore import Qt, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

def press_key(key: Qt.Key) -> QWidget:
    """Gửi phím tới widget đang giữ focus — như bàn phím thật."""
    w = QApplication.focusWidget()
    assert w is not None, "không có widget nào giữ focus"
    QTest.keyClick(w, key)
    return w

def hover_deepest(root: QWidget, pos: QPoint) -> QWidget:
    """Di chuột tới widget sâu nhất tại pos (trong toạ độ root) — như chuột thật."""
    target = root.childAt(pos) or root
    QTest.mouseMove(target, target.mapFrom(root, pos))
    return target
```

Hai test hồi quy cốt lõi (rút từ thực nghiệm đã chạy — phải **đỏ trước khi sửa, xanh sau khi sửa**):

```python
def test_arrows_work_after_clicking_the_page(qtbot, reader_window_with_6_pages):
    win, rs = reader_window_with_6_pages
    canvas = win.reader_view._canvases[0]
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=QPoint(5, 5))  # góc trống, không có bong bóng
    before = rs.state.current_index
    press_key(Qt.Key.Key_Left)           # RTL: ← = trang tiếp
    assert rs.state.current_index == before + 1

def test_hud_shows_on_mouse_move_over_page(qtbot, reader_window_with_6_pages):
    win, _ = reader_window_with_6_pages
    rv = win.reader_view
    rv._hide_hud()
    canvas = rv._canvases[0]
    for i in range(6):
        QTest.mouseMove(canvas, QPoint(100 + i * 7, 140 + i * 7))
    assert rv.top_hud.isVisible()
```

## Phụ lục B — Số liệu thực nghiệm đã thu thập

| Thí nghiệm | Kết quả |
|---|---|
| Baseline test suite | 94 pass / 1 fail (Windows-only) / 2 skip |
| `Right` ngay sau khi mở reader | trang 0 → 1 (OK) |
| `Right`/`Left` sau 1 click lên trang | **không đổi trang** (focus = `QScrollArea`) |
| `mouseMove` ×6 trên trang, trước sửa | `mouseMoveEvent` 0 lần, HUD ẩn |
| `mouseMove` ×6 trên trang, label `WA_TransparentForMouseEvents` | `mouseMoveEvent` 6 lần, HUD hiện |
| Detector ONNX trên trang giả lập (4 bong bóng dọc) | 4/4 box (`conf` 0,93–0,97), có mask |
| Renderer trên cùng trang | 89 ms; tràn viền, sót dấu câu, chữ 1 từ/dòng |
| Độ trễ dịch (benchmark có sẵn của repo) | 8–19 s/trang, 1 worker |

Ghi chú: thời gian detector cold-start trong sandbox (~47 s, CPU) không đại diện cho máy thật (repo ghi ~111 ms warm trên DirectML) nên không dùng làm số liệu. Model dùng trong thí nghiệm lấy từ bản phát hành `zyddnys/manga-image-translator` (SHA-256 `1a86ace7…718f`) — chưa đối chiếu với bản `dmMaze` mà README yêu cầu; chỉ dùng cho thí nghiệm này.
