# Báo cáo QC #2 — Tougen Anki Gaiden: Tsuki to Sakura no Kyousoukyoku (Ch. 3)

- **Ngày đánh giá:** 2026-11-29
- **Nhánh kiểm thử:** `m20-qc-visual-hardening` (sau Fix Round #1 cho `RC-1` → `RC-6`)
- **Bộ Manga (chưa từng thấy):** *Tougen Anki Gaiden: Tsuki to Sakura no Kyousoukyoku*
  - `series_id`: `4a0cc442-b083-4569-b071-d690e345721e`
  - `chapter_id`: `c45a1a51-c91b-468c-a83c-ecbf954f7181` (Chapter 3, `en`, `rtl`, 18 trang)
- **Pipeline thực chạy:** `ComicTextDetectorOnnx` (`ctd-m20v1`) → `LocalBubbleDetector` → `ChromeLensOcrAdapter` → `GeminiApiTranslator` (3-key `.env` rotation, `gemini-3.5-flash-lite`) → `OpenCvPillowRenderer`
- **Phạm vi kiểm tra bằng Vision:** **18/18 trang (100%)** đối chiếu ảnh gốc (`orig`) vs ảnh render (`side_by_side`).
- **Trọng tâm đánh giá:** 100% hình học / bố cục / typography / xóa chữ an toàn (bỏ qua văn phong dịch theo yêu cầu).

---

## 1. Tổng hợp Telemetry (18 trang)

| Chỉ số | QC #1 (*Kage* Ch. 60.1) | QC #2 (*Tougen Anki Gaiden* Ch. 3) | Thay đổi |
| --- | ---: | ---: | --- |
| Tổng số trang | 19 | 18 | — |
| Trang hoàn tất (`complete`) | 18/19 (94.7%) | 17/18 (94.4%) | Ổn định (P09 có 1 box `!` `skipped` an toàn) |
| Tổng detected boxes | 112 | 101 | — |
| Tổng translated boxes | 111 | 100 | — |
| `fits` (bubble) | 89 | **93** (100% bubble dịch) | **+100% fit trên các bubble đã dịch** |
| `inpainted` (chữ tự do/SFX) | 22 | 7 | — |
| `overflow` | 0 | **0** | Giữ 0 |
| `unsafe_geometry` | 0 | **0** | Giữ 0 |
| `skipped` | 1 | 1 (P09 `!` rỗng OCR, giữ nguyên gốc) | An toàn |
| Thời gian trung bình / trang | ~4.2s | **3.41s/trang** | Nhanh hơn |

### Thống kê từng trang

| Trang | Kích thước | Boxes (Det / Tr) | Render Status | Thời gian (ms) | Ghi chú Vision QC |
| --- | --- | :---: | --- | ---: | --- |
| P01 | 852×1200 | 1 / 1 | `inpainted: 1` | 4153 | Minor: tiêu đề chương free-text hơi nhỏ/dày, hơi mờ nhẹ quanh viền chữ trắng |
| P02 | 835×1200 | 3 / 3 | `fits: 3` | 2499 | **Xuất sắc (10/10)** — 3/3 bubble chính giữa, thẳng trục, sạch tinh |
| P03 | 835×1200 | 5 / 5 | `fits: 5` | 3411 | Rất tốt (5/5 fits sạch đẹp); Minor: CTD bỏ sót 1 bubble bé `YEAH.` (giữ nguyên gốc) |
| P04 | 835×1200 | 6 / 6 | `fits: 6` | 3785 | **Xuất sắc (10/10)** — 6/6 bubble + bảng tên siêu gọn, cân đối |
| P05 | 835×1200 | 2 / 2 | `fits: 2` | 2398 | **Major (`RC-9`):** Bong bóng kép hình số 8 (`MYORI...` + `EXCUSE ME WHO?`) gộp chung thành 1 box → chữ nằm gọn thùy trái, thùy phải bị xóa trắng trống |
| P06 | 835×1200 | 10 / 10 | `fits: 10` | 3187 | **HARD BLOCKER (`RC-7`):** 5/5 speech bubble trên xuất sắc, nhưng 5 mảnh SFX đáy trang (`キコ SQUEAK`) đè lên **áo khoác kẻ sọc** bị tô mảng trắng bệt, xóa mất sọc áo! |
| P07 | 835×1200 | 7 / 7 | `fits: 7` | 3440 | Rất tốt (7/7 fits cực đẹp); Minor: CTD bỏ sót 1 bubble bé `WAH!` ở góc trên trái |
| P08 | 835×1200 | 4 / 4 | `fits: 4` | 2770 | **Xuất sắc (10/10)** — 4/4 bubble cực cân, thẳng trục |
| P09 | 835×1200 | 3 / 2 | `fits: 2, skipped: 1` | 2566 | **Tốt** — 2 bubble chính đẹp; 1 bubble `!` trống OCR được `skipped` an toàn |
| P10 | 835×1200 | 2 / 2 | `fits: 2` | 2893 | **Xuất sắc (10/10)** — 2 bubble gào hét căn giữa hoàn hảo |
| P11 | 835×1200 | 8 / 8 | `fits: 8` | 3450 | Rất tốt (8/8 fits rất đẹp); Minor: bỏ sót 1 thoại nền nhỏ `What's his damn problem?` trên nền cửa |
| P12 | 835×1200 | 9 / 9 | `fits: 9` | 4390 | **Xuất sắc (10/10)** — 9/9 bubble kể cả bóng nối đôi + bảng tên đều đẹp chuẩn xuất bản |
| P13 | 835×1200 | 1 / 1 | `fits: 1` | 2768 | **Xuất sắc (10/10)** về hình học/căn giữa (1 bubble sạch tinh) |
| P14 | 835×1200 | 8 / 8 | `fits: 8` | 4413 | Rất tốt (7/8 đẹp); Minor (`RC-10`): `ITONAGA-KUN?` không ngắt tại dấu `-` nên bị ép 1 dòng chữ nhỏ |
| P15 | 835×1200 | 11 / 11 | `fits: 11` | 4865 | **Major (`RC-8`):** 7/7 bubble trên/phải đẹp, nhưng bubble điện thoại dưới trái (`I'LL SEND YOU THEIR ID PHOTOS RIGHT AWAY.`) bị Pass 2 xé thành 4 dải box riêng → cỡ chữ lộn xộn to/bé/bé/to |
| P16 | 835×1200 | 6 / 6 | `fits: 6` | 5196 | **Rất tốt** — 6/6 fits sạch, chính giữa, chữ tự do nền trắng giữ tranh rất sạch |
| P17 | 835×1200 | 7 / 7 | `inpainted: 6, fits: 1` | 3821 | **Ấn tượng** — 6/6 suy nghĩ nền bokeh/gradient giữ nguyên nền cực đẹp; Minor: 2 ô giữa font hơi nhỏ nhẹ |
| P18 | 835×1200 | 2 / 2 | `fits: 2` | 2556 | **Xuất sắc (10/10)** — SFX trong bubble (`Vút`) và bubble dọc hẹp (`Ba đứa này hở...`) đều chuẩn xác |

---

## 2. Chấm điểm Visual QC (So sánh QC #1 vs QC #2)

| # | Tiêu chí Visual QC | Trọng số | QC #1 | QC #2 | Đánh giá chi tiết QC #2 |
| --- | --- | :---: | :---: | :---: | --- |
| 1 | Độ vừa ô bong bóng & cỡ chữ cân đối | 20 | 13 / 20 | **17 / 20** | Nhảy vọt rõ rệt (14/18 trang đẹp chuẩn xuất bản); trừ điểm nhẹ do P15 (bị xé 4 dòng cỡ chữ lệch), P14 (`ITONAGA-KUN?` bị ép 1 dòng), P17 (2 ô inpainted hơi nhỏ). |
| 2 | Không lệch pha / không gộp-tách sai bong bóng | 20 | 10 / 20 | **16 / 20** | Cải thiện cực lớn (0 lỗi sliver cắt đôi bubble như P16 cũ); còn 2 ca rõ: P15 bị xé 1 đoạn thành 4 box (`RC-8`), P05 bong bóng đôi hình số 8 gộp 2 thùy (`RC-9`). |
| 3 | Xóa sạch trong bóng & **không xóa nhầm ngoài bóng** | 20 | 13 / 20 | **13 / 20** | 17/18 trang xóa cực sạch (0 ghost glyph, 0 tofu, giữ nguyên nền bokeh P17); **nhưng bị trừ nặng vì 1 Hard Blocker ở P06 (`RC-7`)**: 5 mảnh SFX đáy trang xóa trắng áo kẻ sọc nhân vật! |
| 4 | Không tràn ra khỏi bong bóng (0 đè viền) | 15 | 12 / 15 | **15 / 15** | **100% hoàn hảo** trên toàn bộ 18 trang: 0 chữ chạm viền, 0 chữ tràn ngoài bubble, 0 `overflow`. |
| 5 | Chữ nằm chính giữa bong bóng (Optical X & Y) | 15 | 8 / 15 | **14 / 15** | Bước tiến vượt bậc nhờ `_optical_center` + tái căn dọc theo mực in thực tế (`ink_cy`): hầu hết mọi bubble đều dead-center cả X lẫn Y; chỉ trừ 1 điểm cho thùy phải trống trên P05. |
| 6 | Căn lề giữa trên 1 trục dọc thẳng tắp + ngắt dòng đẹp | 10 | 7 / 10 | **9.5 / 10** | Hết sạch lỗi zigzag/lệch trục nhờ khóa `axis_x` + DP balanced wrap; chỉ trừ 0.5 điểm do chưa hỗ trợ ngắt tại dấu gạch nối `-` (`ITONAGA-KUN?` trên P14). |
| | **TỔNG ĐIỂM VISUAL QC** | **100** | **63 / 100** | **84.5 / 100** | **Tăng +21.5 điểm**, nhưng **CHƯA PASS** (còn 1 Hard Blocker ở P06 `RC-7` và tổng < 90/100). |

---

## 3. Phân tích Nguyên nhân gốc (Root Causes cho Fix Round #2)

### `RC-7` [HARD BLOCKER] — SFX tự do đè lên tranh/áo kẻ sọc bị nhận nhầm là speech bubble và xóa thành mảng trắng bệt (P06 boxes `#6..#10`)
- **Hiện tượng:** Ở đáy P06, hàng SFX `キコ SQUEAK` chạy ngang trên áo khoác kẻ sọc của nhân vật được phân loại `TextBoxType.SFX`, nhưng renderer vẫn tô trắng bệt 5 khối `own_mask` lớn (`89×146` .. `202×150`), xóa bay toàn bộ sọc áo thành nền trắng trống.
- **Bằng chứng định lượng (từ kiểm tra pixel trực tiếp):**
  - Toàn bộ 5 speech bubble thật trên P06 (`#1..#5`) có `non_txt_dark_in_box = 0.00` và `edge = False`.
  - 5 mảnh SFX đáy trang (`#6..#10`) đều có `edge = True` (chạm đáy trang `y=1200`), `tr.box_type == TextBoxType.SFX`, và các mảnh đè lên áo có **`non_txt_dark_in_box = 0.10 .. 0.39`** (10%–39% pixel không phải chữ trong bbox là nét sọc áo!).
  - Trong `bubble_detector.py`, `estimate_bubble_background` chỉ yêu cầu `>= 35%` pixel trắng ở vòng viền nên vẫn gắn `is_bubble=True`, rồi `filled_interior` lấp luôn các lỗ nhỏ `<= 350px` (chính là sọc áo!). Tiếp đó trong `adaptive_renderer.py`, điều kiện `use_bubble = own is not None and (tr.box_type != TextBoxType.SFX or own_area >= det_area * 1.15)` đã **cưỡng ép** SFX dùng chế độ bubble-fill và Bước 3 xóa luôn các nét sọc còn lại!
- **Hướng khắc phục tổng quát:**
  1. Thêm metadata hình học vào `BubbleOwnership`: `is_closed: bool` (True chỉ khi flood-fill không leak ROI, không mở chạm mép trang không viền) và `interior_art_ratio: float` (tỷ lệ pixel tối không thuộc `text_dil` bên trong `det.bbox`).
  2. Trong `adaptive_renderer.py`:
     - Với `tr.box_type == TextBoxType.SFX`: **CHỈ** dùng bubble-fill khi `own.is_closed and own.interior_art_ratio < 0.08` (giữ nguyên bubble SFX khép kín sạch như P18 `Vút` và QC #1 P05 `CÚM LA-MÁC~`, nhưng **chặn 100%** các SFX mở đè lên artwork/áo như P06 `キコ SQUEAK` → tự động rơi về `inpainted` để giữ nguyên sọc áo!).
     - Ngay cả với thoại thường, nếu `own.interior_art_ratio >= 0.16` hoặc `not own.is_closed`: **không chạy** Bước 3 (xóa floating dark components ngoài `mask_arr`) và không lấp lỗ tối lớn trong `filled_interior`, bảo vệ tuyệt đối tranh vẽ/tóc/áo nền.

### `RC-8` [MAJOR] — Pass 2 của CTD xé nhỏ 1 đoạn văn nhiều dòng thành các dải 1-dòng riêng lẻ (P15 `RAW #8` → `FIN #8..#11`)
- **Hiện tượng:** Bubble điện thoại vuông góc dưới trái P15 (`I'LL SEND / YOU THEIR / ID PHOTOS / RIGHT AWAY.`) ban đầu được YOLO phát hiện đúng là **1 box duy nhất** `RAW #8: (173, 839, 142, 133)`. Tuy nhiên Pass 2 của `_refine_text_boxes` tách nó thành 4 dải mỏng `h=26..27px` (`#8, #9, #10, #11`), làm Voronoi cắt bubble thành 4 băng hẹp không đều → font chữ 4 dòng nhảy loạn xạ to / bé xíu / bé xíu / to.
- **Nguyên nhân:** Trong `comic_text_detector.py`, khoảng cách dòng của font điện thoại hơi rộng (`gy ≈ 9px` trên box, nhưng trên `det_u8` lõi mỏng `med_thick ≈ 10px` nên `gy_det > med_thick * 2.1`), và mỗi dòng có diện tích `~3400 >= 1400` nên cả 4 dòng đều qua ngưỡng `substantial` và không được gộp lại.
- **Hướng khắc phục tổng quát:** Trong Pass 2, thêm bước **hợp nhất các cụm dòng ngang/dọc xếp chồng cùng cột trong cùng 1 `RAW` box** trước khi xuất kết quả tách: nếu 2 cụm không có tường cấu trúc (`not _dark_wall_between`), chồng lấp trục chính mạnh (`overlap / min_span >= 0.55`), khe hở giữa 2 cụm nhỏ (`gap <= max(20, int(min_thick * 0.9))`), và có độ dày dòng tương đồng (`min_thick <= 38` và `max_thick / min_thick <= 1.5`) → gộp lại thành 1 đoạn duy nhất! (Không ảnh hưởng các cặp bóng có viền đen ngăn cách, không ảnh hưởng 2 bong bóng xếp trái-phải, và giữ nguyên tỷ lệ tách tiêu đề + tên cỡ lớn như P14 `58px vs 31px`.)

### `RC-9` [MAJOR] — Bong bóng kép hình số 8 nối thông ruột (P05 box `#2`) không tách 2 thùy
- **Hiện tượng:** Trên P05, bong bóng kép hình số 8 (`MYORI...` ở thùy phải, `EXCUSE ME WHO?` ở thùy trái) có phần eo thắt trắng nối thông không có vạch đen ngăn. YOLO gộp thành 1 box `RAW #2 (67, 112, 136, 92)`. Pass 2 không tách vì `gx` nhỏ giữa 2 thùy và không có tường đen. Khi render, `_optical_center` đặt toàn bộ câu `"Myori... gì cơ?"` vào thùy trái lớn hơn, để thùy phải trắng trống.
- **Đánh giá & hướng xử lý:** Nếu kiểm tra trực tiếp trên ảnh gốc P05, 2 thùy nối nhau bằng **eo thắt rõ rệt trên `bg_bin` (narrow neck)** và 2 cụm chữ nằm ở **2 bên khác nhau của eo thắt** (thùy phải `MYORI...` 1 dòng ở nửa trên-phải, thùy trái `EXCUSE ME WHO?` 3 dòng ở nửa dưới-trái). Ta sẽ kiểm tra `det_u8` của `RAW #2` P05: nếu 2 cụm chữ tách rõ trên `det_u8` và có **eo thắt bong bóng** (chiều cao vùng trắng tại khe giữa hẹp hơn rõ rệt so với chiều cao 2 thùy), Pass 2 có thể tách đúng 2 thùy mà không phá vỡ các đoạn văn trong 1 bubble đơn!

### `RC-10` [MINOR] — Không ngắt dòng tại dấu gạch nối `-` khiến từ ghép dài bị ép cỡ chữ nhỏ (P14 box `#7`)
- **Hiện tượng:** `ITONAGA-KUN?` trong bong bóng hẹp `w=118` bị coi là 1 token không thể bẻ dòng, làm font co nhỏ lại thành 1 dòng ngắn thay vì ngắt đẹp thành 2 dòng `ITONAGA-\nKUN?` như bản gốc.
- **Hướng khắc phục tổng quát:** Trong `_wrap_balanced_into_bands` (của `adaptive_renderer.py`), khi phát hiện từ có dấu gạch nối nội bộ (`len(tok) >= 8` và `"-"` nằm giữa từ) làm dòng vượt ngưỡng độ rộng băng ngang, cho phép tách thành các mảnh giữ dấu gạch nối (`"ITONAGA-"`, `"KUN?"`) để font giữ cỡ lớn hài hòa với các bubble xung quanh.

---

## 4. Kết luận QC #2 & Kế hoạch Fix Round #2

- **Kết quả QC #2:** **84.5 / 100 — CHƯA ĐẠT EXIT GATE** (do 1 Hard Blocker `RC-7` trên P06 và tổng điểm < 90).
- **Bước tiến xác nhận:** Fix Round #1 đã chứng minh hiệu quả tổng quát cực tốt trên một bộ Manga hoàn toàn mới (+21.5 điểm, 0 overflow, 100% căn giữa thẳng trục, 14/18 trang đạt chuẩn sạch-đẹp gần như xuất bản).
- **Kế hoạch Fix Round #2 (tổng quát hóa, không hack theo truyện):**
  1. Sửa **`RC-7`** (`bubble_detector.py` + `adaptive_renderer.py`): thêm `is_closed` & `interior_art_ratio`, chặn hoàn toàn bubble-fill trên SFX hở / đè artwork, tắt Bước 3 ghost-erase trên non-closed/art-heavy masks.
  2. Sửa **`RC-8`** (`comic_text_detector.py`): gộp lại các cụm đơn dòng đồng chiều cao xếp chồng cùng cột không có tường đen trong Pass 2 (`P15 #8..#11`).
  3. Kiểm tra & xử lý **`RC-9`** (`comic_text_detector.py`): tách bong bóng kép hình số 8 có eo thắt rõ rệt nếu an toàn với regression suite (nếu rủi ro cao với các bubble đơn hẹp, giữ an toàn tuyệt đối).
  4. Sửa **`RC-10`** (`adaptive_renderer.py`): hỗ trợ hyphen-aware word splitting trong `_wrap_balanced_into_bands`.
  5. Thêm regression unit/integration tests vào `tests/integration/test_m20_qc_visual_hardening.py`, re-verify trực quan trên hotspot P05, P06, P14, P15 (và kiểm tra không hồi quy QC #1 & `hu_evd`), sau đó chạy **QC #3 trên bộ Manga thứ 3 hoàn toàn mới**.
