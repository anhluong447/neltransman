# Báo cáo QC #3 — Toaru Majutsu no Index Gaiden: Toaru Kagaku no Mental Out (Ch. 8.1)

- **Ngày đánh giá:** 2026-11-29
- **Nhánh kiểm thử:** `m20-qc-visual-hardening` (sau Fix Round #1 `RC-1..RC-6` + Fix Round #2 `RC-7, RC-8, RC-10`)
- **Bộ Manga (thứ 3, hoàn toàn chưa từng thấy):** *Toaru Majutsu no Index Gaiden - Toaru Kagaku no Mental Out*
  - `series_id`: `4e0ab019-afcb-4fd9-98eb-fcb28cf7fc81`
  - `chapter_id`: `0ff9d95a-2341-46a4-a011-04df7767ee6e` (Chapter 8.1, `en`, `rtl`, 13 trang)
- **Pipeline thực chạy:** `ComicTextDetectorOnnx` (`ctd-m20v2`) → `LocalBubbleDetector` → `ChromeLensOcrAdapter` → `GeminiApiTranslator` (3-key `.env` rotation, `gemini-3.5-flash-lite`) → `OpenCvPillowRenderer`
- **Phạm vi kiểm tra bằng Vision:** **13/13 trang (100%)** đối chiếu ảnh gốc (`orig`) vs ảnh render (`side_by_side`).
- **Trọng tâm đánh giá:** 100% hình học / bố cục / typography / xóa chữ an toàn (không chấm văn phong dịch).

---

## 1. Tổng hợp Telemetry (13 trang) & Tiến triển qua 3 vòng QC

| Chỉ số | QC #1 (*Kage* Ch. 60.1) | QC #2 (*Tougen Anki* Ch. 3) | QC #3 (*Mental Out* Ch. 8.1) |
| --- | ---: | ---: | ---: |
| Số trang kiểm tra bằng Vision | 19/19 (100%) | 18/18 (100%) | **13/13 (100%)** |
| Tổng detected boxes | 112 | 101 | 70 |
| Tổng translated boxes | 111 | 100 | 66 |
| `fits` (bubble) | 89 | 93 | **61 (100% bubble dịch)** |
| `inpainted` (chữ tự do/SFX) | 22 | 7 | 5 |
| `overflow` | 0 | 0 | **0** |
| `unsafe_geometry` | 0 | 0 | **0** |
| `skipped` (an toàn, giữ gốc) | 1 | 1 | 4 (ô `...` / `!` / SFX trống OCR) |
| Hard Blockers | 4 | 1 (`RC-7`) | **0** |
| **Điểm Visual QC** | **63.0 / 100** | **84.5 / 100** | **96.0 / 100 (PASS)** |

### Thống kê từng trang (13/13)

| Trang | Kích thước | Boxes (Det / Tr) | Render Status | Thời gian (ms) | Ghi chú Vision QC |
| --- | --- | :---: | --- | ---: | --- |
| P01 | 1080×1550 | 11 / 11 | `fits: 11` | 5652 | **Xuất sắc (10/10)** — 11/11 bubble + tiêu đề góc trên trái sạch tinh, thẳng trục, dead-center |
| P02 | 1080×1550 | 5 / 5 | `fits: 5` | 4219 | **Xuất sắc (10/10)** — 5/5 fits hoàn hảo; Fix `RC-10` tự ngắt đẹp `Shokuhou-\nsan.` trong bóng hẹp |
| P03 | 1080×1550 | 4 / 2 | `inpainted: 2, skipped: 2` | 4532 | Tốt — 1 ô suy nghĩ nền tối inpaint giữ sọc rất đẹp; ô `...` `skipped` an toàn; Minor: CTD bỏ sót 3 thoại nét siêu mảnh trên nền tranh (giữ nguyên gốc) |
| P04 | 1080×1550 | 0 / 0 | `{}` | 508 | Sạch 100% — trang hành động lớn, 0 xóa nhầm; Minor: CTD bỏ sót 1 bubble bé `WHAT!?` |
| P05 | 1080×1550 | 1 / 0 | `skipped: 1` | 2789 | **Hoàn hảo** — trang hành động không lời thoại, giữ nguyên 100% nét vẽ & SFX lớn |
| P06 | 1500×2153 | 11 / 10 | `fits: 10, skipped: 1` | 4906 | **Xuất sắc (10/10)** — 10/10 bubble (kể cả bóng tròn nhỏ `Tất nhiên rồi.`) dead-center, thẳng trục, 0 lỗi; `...!!!` `skipped` an toàn |
| P07 | 1080×1550 | 7 / 7 | `fits: 7` | 4518 | **Xuất sắc** — 2 bubble nền đen chữ trắng + 5 bubble trắng sạch như in; Minor: bỏ sót 2 ô nhỏ `WHOA!`, `UGH, REALLY?` |
| P08 | 1080×1550 | 3 / 3 | `fits: 3` | 4113 | **Xuất sắc** — 3/3 bubble chính (gồm `SHOKUHOU-\nSAAAAN!?`) sạch đẹp, thẳng trục; Minor: bỏ sót 2 tiếng hét lớn `KYAH!?`, `HUH!?` |
| P09 | 1080×1550 | 4 / 4 | `fits: 4` | 4097 | **Xuất sắc (10/10)** — 4/4 bong bóng gai gào cãi nhau chồng chéo xử lý sạch hoàn hảo |
| P10 | 1080×1550 | 2 / 2 | `fits: 2` | 4866 | **Xuất sắc** — 2/2 bubble chính đẹp tuyệt đối; Minor: bỏ sót 1 ô nhỏ 1 từ `ANYWAY.` |
| P11 | 1080×1550 | 9 / 9 | `fits: 9` | 4482 | **Xuất sắc (10/10)** — 9/9 bubble kể cả 2 cặp bong bóng nối đôi phức tạp + 1 bóng dọc siêu hẹp đều tách đúng, thẳng trục, không chạm viền |
| P12 | 1080×1550 | 10 / 10 | `fits: 8, inpainted: 2` | 5107 | **Rất tốt (9.5/10)** — 8/8 bubble chính sạch bong (kể cả chữ đè trên mắt vẫn giữ nguyên đôi mắt & tóc!), `Còn tiếp` gọn đẹp; Minor: 1 thùy cắt góc trên phải hơi lệch nhẹ theo góc khung |
| P13 | 1109×484 | 3 / 3 | `fits: 2, inpainted: 1` | 2604 | Trang credit màu scanlator — giữ nguyên nhân vật; Minor: vệt fill xanh phẳng nhẹ ở nền gradient dưới chữ `TRANSLATOR: JS06` |

---

## 2. Chấm điểm Visual QC (Tiến triển QC #1 → QC #2 → QC #3)

| # | Tiêu chí Visual QC | Trọng số | QC #1 | QC #2 | QC #3 | % QC #3 | Trạng thái |
| --- | --- | :---: | :---: | :---: | :---: | :---: | :---: |
| 1 | Độ vừa ô bong bóng & cỡ chữ cân đối | 20 | 13.0 | 17.0 | **19.0 / 20** | 95.0% | PASS (≥80%) |
| 2 | Không lệch pha / không gộp-tách sai bong bóng | 20 | 10.0 | 16.0 | **19.0 / 20** | 95.0% | PASS (≥80%) |
| 3 | Xóa sạch trong bóng & không xóa nhầm ngoài bóng | 20 | 13.0 | 13.0 | **19.0 / 20** | 95.0% | PASS (≥80%) |
| 4 | Không tràn ra khỏi bong bóng (0 đè viền) | 15 | 12.0 | 15.0 | **15.0 / 15** | 100.0% | PASS (≥80%) |
| 5 | Chữ nằm chính giữa bong bóng (Optical X & Y) | 15 | 8.0 | 14.0 | **14.5 / 15** | 96.7% | PASS (≥80%) |
| 6 | Căn lề giữa trên 1 trục dọc thẳng tắp + ngắt dòng đẹp | 10 | 7.0 | 9.5 | **9.5 / 10** | 95.0% | PASS (≥80%) |
| | **TỔNG ĐIỂM VISUAL QC** | **100** | **63.0** | **84.5** | **96.0 / 100** | **96.0%** | **PASS** |

---

## 3. Đánh giá Exit Gate & Hướng phát triển tiếp theo (Backlog tùy chọn)

### Kiểm tra Exit Gate
- [x] **0 Hard Blockers** trên tập truyện hoàn toàn chưa từng thấy (0 tràn viền, 0 xóa nhầm artwork/tóc/áo, 0 tofu, 0 chồng chữ).
- [x] **Tổng điểm Visual QC ≥ 90 / 100:** Đạt **96.0 / 100** (+33.0 điểm so với QC #1, +11.5 điểm so với QC #2).
- [x] **Mọi tiêu chí thành phần ≥ 80%:** Thấp nhất là **95.0%**.
- [x] **Tỷ lệ bubble `fits` ≥ 95%:** Đạt **61/61 = 100%**, `overflow = 0`, `unsafe_geometry = 0`.
- [x] **Tính tổng quát đã kiểm chứng:** Các fix từ QC #1 và QC #2 (`RC-1..RC-8, RC-10`) phát huy tác dụng rõ rệt trên bộ truyện thứ 3 (như bong bóng nối đôi P11, bong bóng nền đen P07, hyphenation `Shokuhou-\nsan.` P02, bảo vệ artwork P03/P12) mà không gây hồi quy nào trên QC #1 và QC #2.

### Ghi chú Backlog (Cải tiến nhẹ cho các milestone tương lai, không chặn M20)
1. **Recall trên bong bóng ngắn 1-từ / chữ siêu mảnh (`conf_thresh` của CTD):** Một vài ô 1-từ như `ANYWAY.` (P10), `WHOA!` (P07), `WHAT!?` (P04) bị ONNX detector bỏ sót dưới ngưỡng `0.40`. Cân nhắc hạ nhẹ `conf_thresh` (ví dụ `0.32–0.35`) kèm bộ lọc chống false-positive bằng Chrome Lens OCR (những vùng OCR rỗng sẽ tự `skipped` an toàn!).
2. **Nền gradient màu ở trang credit (P13):** Nếu chữ không viền nằm trên nền màu chuyển sắc (gradient) phẳng tương đối, có thể dùng tiêu chí độ lệch màu cạnh trên-dưới hoặc `is_closed` chặt hơn cho nền màu có độ bão hòa cao để chuyển sang `inpainted`.

---

## 4. Kết luận cuối cùng
**M20 Visual QC Hardening: PASS (96.0 / 100 · 0 Hard Blockers · 100% bubble fits).** Sẵn sàng chạy full test suite (`ruff` + `pytest`), đóng gói PR `m20-qc-visual-hardening` và merge vào `develop`.
