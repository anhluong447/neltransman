# Báo cáo QC #1 — *Kage no Jitsuryokusha ni Naritakute!* Ch. 60.1 (19 trang)

**Ngày phân tích:** 2026-11-29  
**Nguồn Manga:** MangaDex · *Kage no Jitsuryokusha ni Naritakute!* (`77bee52c-d2d6-44ad-a33a-1734c1fe696a`), Chapter `60.1` (`en`, `rtl`, `1114x1600`, 19 trang).  
**Pipeline kiểm thử:** `ComicTextDetectorOnnx (M16)` → `LocalBubbleDetector` → `ChromeLensOcrAdapter (M17)` → `GeminiApiTranslator (M18 xoay 3 key)` → `OpenCvPillowRenderer (M16)`.  
**Phạm vi soi Vision:** **19/19 trang (100%)** đối chiếu ảnh gốc ↔ ảnh đã render.

---

## 1. Telemetry Tổng quan

| Chỉ số | Kết quả QC #1 |
|---|---:|
| Tổng số trang chạy thành công | 19 / 19 (0 crash) |
| Tổng khung phát hiện / đã dịch | 141 / 128 |
| Trạng thái render | `fits`: 108 · `inpainted`: 16 · `skipped`: 13 · `overflow`: 3 · `unsafe_geometry`: 1 |
| Thời gian xử lý trung bình / trang | ~5.8s (P50 ~4.9s, max 13.8s) |
| Tỷ lệ `fits` trên thoại bong bóng đã dịch | 108 / 112 (96.4%) — nhưng nhiều lỗi lệch tâm/chẻ khung |

---

## 2. Chấm điểm Visual QC (Tập trung 100% Hình học & Typesetting)

| Tiêu chí | Điểm | Đánh giá trực quan (Vision) |
|---|---:|---|
| 1. **Độ vừa ô bong bóng** (cỡ chữ, lấp đầy cân đối, không quá bé/overflow) | **12 / 20** | P04/P13/P14 `"!!"` bị ép bé tí (`max_font=26`); P05 `"CÚM LA-MÁC~"` bị đẩy sang free-text `inpainted` nên chữ bé xíu giữa bong bóng to; P08 dính 3 `overflow`. |
| 2. **Không lệch pha / chẻ khung** (đúng bong bóng, không tách sai) | **10 / 20** | **BLOCKER:** `_refine_text_boxes` chẻ sai bong bóng chữ in nghiêng đậm thành 2–3 mảnh trên P06 (`[7]+[8]`), P08 (`raw=8 → 13`), P16 (`[3]+[4]`, `[7]+[8]`). P18 `[3]` gộp cả bong bóng `"..."` trên đầu. |
| 3. **Không xóa nhầm ngoài bong bóng & sạch chữ gốc** | **14 / 20** | Không ăn lẹm vào tóc/mặt/nét vẽ chính, **nhưng** sót nhiều vệt chữ gốc (ghost glyphs) ngay trong nền trắng: P10 (`",S"`, `","`), P14 (`","`), P06 (`"e"`), P02 (`"杏梨"`), P16 (`"AS NOT..."`). |
| 4. **Chữ không tràn khỏi bong bóng** | **16 / 15 → 14 / 15** | Phần lớn chữ nằm gọn trong viền; P07 `[5]` sát mép phải ~1px; P08 `[10]` chữ Việt đè sát chữ gốc do bị chẻ khung. |
| 5. **Chữ nằm chính giữa bong bóng (tâm ngang & dọc)** | **8 / 15** | **MAJOR:** Nhiều bong bóng lệch trục dọc (P03 `[10]`, P07 `[2]`, P18 `[3]` bị kéo tuốt lên cổ bong bóng đôi) và lệch trục ngang do đo tâm theo bounding box/mép nghiêng thay vì tâm quang học (`distanceTransform`). |
| 6. **Căn lề giữa từng dòng & ngắt dòng cân đối** | **5 / 10** | **MAJOR:** `fit_text_in_mask` căn giữa từng dòng độc lập theo `[blx, brx]` riêng của hàng đó → trên bong bóng vát chéo hoặc bị cắt Voronoi một bên (P10 `[3]`, P11 `[2]`, P12 `[2]`, P18 `[1]`), các dòng bị **so le zigzag** như căn trái; ngắt dòng tham lam tạo nhiều dòng 1 từ mồ côi (`"ĐI."`, `"ĐÓ."`, `"VÀ"`, `"rồi."`). |
| **TỔNG ĐIỂM QC #1** | **63 / 100** | **CHƯA ĐẠT (cần ≥ 90/100 & 0 Blockers)** |

---

## 3. Bảng Lỗi Chi Tiết & Nguyên Nhân Gốc (Root Cause)

| # | Mức độ | Trang bị ảnh hưởng | Hiện tượng soi được bằng Vision | Nguyên nhân gốc trong code |
|---|---|---|---|---|
| **RC-1** | **BLOCKER** | P06 `[7]+[8]`, P08 `[1]+[2]`, `[3]+[5]`, `[10]+[11]+[12]`, P16 `[3]+[4]`, `[7]+[8]` | Một bong bóng chữ in nghiêng đậm bị chẻ làm 2–3 mảnh nhỏ chồng lên nhau → 1 mảnh `overflow`/trống, 1 mảnh vẽ đè tiếng Việt cạnh chữ Anh sót lại (`P08` từ `raw=8` nổ thành `13`; `P16` từ `7` thành `9`). | `comic_text_detector.py`: `_build_structural_wall` nhận nhầm nét chữ in nghiêng đậm ngoài `seg_u8` (`area>=24`) là "tường viền bong bóng", đồng thời Pass 1 thu gọn khung cha thay vì loại bỏ khung con trùng lặp nằm gọn bên trong không có tường ngăn. |
| **RC-2** | **BLOCKER** | P03 `[10]`, P05 `[4]`, P07 `[2]`/`[5]`, P10 `[3]`/`[5]`, P11 `[2]`, P12 `[2]`, P18 `[1]`/`[3]` | Khối chữ bị lệch lên nửa trên hoặc so le zigzag trái-phải giữa các dòng, mất cảm giác căn lề giữa; dòng đầu/cuối bị mồ côi 1 từ (`"VÀ"`, `"ĐI."`, `"ĐÓ."`). | `adaptive_renderer.py`: `fit_text_in_mask` dùng `lx = blx + (bw-lw)//2` độc lập từng hàng (không khóa chung 1 trục `axis_x`), lấy `center_y` bằng trung vị toàn mask (bị đuôi/cổ bong bóng kéo lệch), và ngắt dòng tham lam không cân bằng chiều rộng. |
| **RC-3** | **MAJOR** | P02 `[5]`, P06 `[8]`, P10 `[2]`/`[4]`, P14 `[2]` | Sót dấu chấm, phẩy, chữ nghiêng thò ra mép (`",S"`, `","`) ngay trong lòng bong bóng trắng tinh. | `adaptive_renderer.py`: `_erase_bubble_text_safely` chỉ xóa trong `det_bbox ± 3px` + `seg_mask`; không xóa các thành phần liên thông đen cô lập nằm hoàn toàn bên trong `erode(own_m, 3px)` (không chạm viền bong bóng). |
| **RC-4** | **MAJOR** | P04 `[1]`, P05 `[1]`, P13 `[1]`, P14 `[1]` | `"CÚM LA-MÁC~"` trên P05 bị ép bé xíu vì rơi vào nhánh `inpainted` thay vì `bubble`; `"!!"` trên P04/P13/P14 quá nhỏ so với bong bóng. | `adaptive_renderer.py`: dòng `if own is not None and tr.box_type != TextBoxType.SFX:` bỏ rơi `own` khi LLM gắn nhãn `SFX` cho thoại trong bong bóng sạch; `max_font_size=26` hơi thấp cho thán từ cực ngắn (`<=4` ký tự). |
| **RC-5** | **MAJOR** | P09 `[5]`, P11 `[1]` | P09 hiển thị ô vuông lỗi font `☐☐☐` do dính SFX Nhật `カッパ` bên ngoài viền; P11 dính SFX `TKRACK` sát viền bong bóng. | `ocr_mapping.py`: `margin_px=8.0` hút nhầm segment SFX sát bên ngoài bong bóng; renderer không lọc/fallback ký tự thiếu glyph trong font Latin (`☐`). |
| **RC-6** | **MINOR** | P18 `[3]` | Bong bóng `"..."` trên đầu bị nối chung vùng với `"...HOW NAIVE."`, kéo chữ lên cổ thắt và xóa mất `"..."`. | `bubble_detector.py`: flood-fill tràn qua cổ thắt hẹp vào lobe thứ 2 không chứa chữ chính. |

---

## 4. Hướng Cải Thiện Ưu Tiên Cho Lượt Sửa #1

1. **Sửa dứt điểm RC-1 (`comic_text_detector.py`):**
   - Nâng chuẩn nhận diện **tường viền thật** trong `_build_structural_wall`: chỉ giữ thành phần tối đủ dài/lớn (`max(bw, bh) >= 28` hoặc chạm mép ROI), không bao giờ lấy nét chữ in nghiêng đậm làm tường chia!
   - Không chia sub-cluster quá bé (`area < 450` hoặc `max(w, h) < 26`).
   - Pass 1 nested box: khi box nhỏ `A` nằm gọn `>= 0.72` trong box lớn `B` **mà không có tường viền thật ngăn giữa `A` và phần còn lại của `B`**, coi `A` là mảnh phát hiện trùng và **loại bỏ `A`** (thay vì cắt xẻ `B`). Vẫn giữ tách riêng khi có tường viền cong thật (như trang Hungary M16!).
2. **Đại tu Căn Giữa Quang Học & Cân Bằng Dòng RC-2 (`adaptive_renderer.py`):**
   - Tính **tâm quang học `(opt_cx, opt_cy)`** của vùng bong bóng bằng `cv2.distanceTransform` (điểm sâu nhất + lõi rộng nhất quanh `det_bbox`, miễn nhiễm hoàn toàn với đuôi bong bóng và cổ thắt!).
   - Khóa **chung 1 trục tâm ngang `axis_x`** cho mọi dòng trong bong bóng (tính độ rộng đối xứng khả dụng `sym_w = 2 * min(axis_x - blx, brx - axis_x)` trên mỗi hàng) → mọi dòng **căn lề giữa tuyệt đối thẳng hàng trên 1 trục dọc**, không còn zigzag!
   - Dùng thuật toán **ngắt dòng cân bằng (balanced line wrapping DP)** để phân bổ từ đều nhau theo hình bầu dục bong bóng, loại bỏ từ mồ côi 1 chữ (`"ĐI."`, `"ĐÓ."`, `"VÀ"`).
3. **Xóa Sạch Ghost Glyphs An Toàn RC-3 (`adaptive_renderer.py`):**
   - Trong `inner_safe = erode(own_m, 3px)`, tìm mọi thành phần liên thông khác nền **không chạm biên `own_m`** (nằm lơ lửng hoàn toàn trong nền bong bóng) và xóa sạch về `bg_color` → sạch 100% vệt `",S"`, dấu chấm phẩy lạc, mà tuyệt đối không đụng 1 pixel viền hay nét vẽ ngoài bong bóng!
4. **Sửa RC-4 + RC-5 (`adaptive_renderer.py` + `ocr_mapping.py`):**
   - Nếu `own is not None` và vùng bong bóng sạch có diện tích đủ lớn (`own_area >= det_area * 1.15`), luôn dùng **bubble mask renderer** (kể cả khi LLM gắn nhãn `SFX` như `"!!"`, `"CÚM LA-MÁC~"`).
   - Cho phép cỡ chữ lớn hơn (tới `38px`) cho thán từ ngắn (`<= 4` ký tự) trong bong bóng rộng; tự động kiểm tra glyph hoặc loại ký tự CJK rơi rớt để không bao giờ vẽ ô vuông `☐☐☐`.
   - Siết `ocr_mapping.py`: chỉ nhận segment nằm trong `text_boxes` (hoặc overlap `>= 0.25`) khi vùng đã có text box, không hút SFX bên ngoài viền.
5. **Kiểm chứng chéo sau sửa:**
   - Re-render lại đúng các trang điểm nóng của QC #1 (`P05, P06, P08, P09, P10, P11, P12, P16, P18`) + trang Hungary M16 (`Screenshot 2026-11-28 170639.png`) + Nhật dọc (`sample_page_01.jpg`) để đảm bảo **hết sạch lỗi mới và 0 hồi quy lỗi cũ**.
   - Sau đó chuyển sang **QC #2 trên 1 bộ Manga hoàn toàn khác** để viết Báo cáo QC #2!
