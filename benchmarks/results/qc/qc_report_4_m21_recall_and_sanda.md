# Báo cáo QC #4 & M21 Recall Hardening — Komi Ch. 288 + SANDA Ch. 4

- **Ngày đánh giá:** 2026-11-29
- **Nhánh kiểm thử:** `m21-recall-rescue-hardening` (`ctd-m21v2` + OCR-Assisted Closed-Bubble Rescue)
- **Mục tiêu M21:** Xử lý triệt để nguyên nhân bỏ sót khung thoại phát hiện trên 3 ảnh `docs/evd/` (*Komi Can't Communicate* Comm. 288) và các ô 1-từ bị sót ở QC #2/#3, đồng thời giữ Precision cực cao (0 bắt rác lề/số trang/tên tác giả/SFX vẽ tay trên tranh).

---

## 1. Xác nhận gốc rễ & Kết quả khắc phục trên *Komi Can't Communicate* Ch. 288 (12/12 trang)

### Nguyên nhân gốc đã xác định
1. Nhánh **YOLO `blk_raw >= 0.40`** của `comictextdetector.pt.onnx` tụt điểm mạnh (`conf = 0.00 .. 0.25`) trên font tiếng Anh viết tay nghiêng mảnh, bong bóng 1 dòng ngắn (`HAAH...`), hoặc hộp chữ nhật có chibi đè góc — trong khi nhánh **DBNet `det_raw` + `seg_raw`** chạy cùng 1 lần suy luận đã đánh dấu rõ 100% các khung thoại đó.
2. Trong `bubble_detector.py`, `interior_art_ratio` trước đây đo trên `det.bbox ± 4px` (lấn ra viền đen của bong bóng hẹp như `THAT'S BECAUSE ...!` trên P02), làm hiểu nhầm viền bong bóng là nét vẽ artwork (`art = 0.12` → `is_closed = False`).
3. Trên `ocr_gemini_api`, các cụm chữ Chrome Lens OCR đọc được rất rõ nằm gọn trong bong bóng kín nhưng chưa có `DetectedBox` (ví dụ bóng minh họa bé `I got 1!` trên P06) trước đây bị vứt bỏ.

### Đối chiếu Trước vs Sau M21 trên 12 trang gốc *Komi* Ch. 288 (100% Vision Verified)

| Trang | Trước M21 (`ctd-m20v2`) | Sau M21 (`ctd-m21v2` + OCR Rescue) | Kết quả Vision kiểm chứng |
| --- | :---: | :---: | --- |
| P01 | 7 box (sót `HAAH...`, `Comm. 288`) | 11 box (`fits: 8, inpainted: 2, skipped: 1`) | Cứu `HÀ...`, `Comm. 288 Rumiko-chan và Kometani-kun`; **bảo vệ nguyên vẹn** `Komi Can't Communicate`, `ODA TOMOHITO`, credit khe panel |
| P02 | 4 box (**sót sạch 3/3 bong bóng khung đáy!**) | **7 box (`fits: 6, skipped: 1`)** | **Cứu đủ 3/3 bong bóng đáy** (`Đó là bởi vì`, `Tại sao tớ lại muốn...`, `T-Tớ chỉ muốn được ở bên Tadano thôi mà!`), xóa sạch cả dòng `TADANO!` không chạm chibi |
| P03 | 3 box | **5 box (`fits: 4, skipped: 1`)** | Cứu sạch `*?!` (hết ghost dấu `!`); **chặn 100% SFX khổng lồ `EEEEH?!`** không xóa hỏng tóc/khăn |
| P04 | 12 box | **12 box (`fits: 12`)** | 12/12 hoàn hảo |
| P05 | 7 box | **8 box (`+1 OCR rescue`, `fits: 7, skipped: 1`)** | Cứu thêm bong bóng tròn `HM?` |
| P06 | 7 box (sót `I got 1!`) | **8 box (`+1 OCR rescue`, `fits: 8`)** | **OCR Rescue cứu luôn bóng minh họa siêu bé `I got 1!` → `Tớ bốc được số 1!`** |
| P07 | 9 box | **9 box (`fits: 8, skipped: 1`)** | 8/8 sạch đẹp |
| P08 | 4 box (**sót cặp 2 hộp vuông đáy phải!**) | **5 box (`fits: 5`)** | **Cứu 100% cặp hộp vuông** `*SAO CẬU KHÔNG CHỌN TRÙNG SỐ VỚI TADANO-KUN? *HAY CẬU QUÊN MẤT BỨC TƯỜNG SỐ 1 NẰM Ở ĐÂU RỒI?` |
| P09–P11 | 17 box | **17 box (`fits: 17`)** | 100% sạch đẹp, thẳng trục |
| P12 | 6 box (sót ô giữa & `Omake`) | **8 box (`+1 OCR rescue`, `fits: 7, inpainted: 1`)** | Cứu đủ ô `Bàn tay cậu ấy to quá...` + tiêu đề `Omake` → `Phần phụ` |

### Kiểm chứng cứu hộ trên các ca sót QC #2 & QC #3
- `QC2 P07` (`WAH!`): **7 → 9 boxes** (cứu được `WAH!`)
- `QC3 P04` (`WHAT!?`): **0 → 1 boxes** (cứu được `WHAT!?`)
- `QC3 P10` (`ANYWAY.`): **2 → 3 boxes** (cứu được `ANYWAY.`)

---

## 2. Kiểm định độc lập QC #4 — *SANDA* Ch. 4 (20/20 trang chưa từng thấy)

- `series_id`: `b04582e8-d98b-4f6e-b605-c300f3a5e3bd` · `chapter_id`: `5120d8fe-3e10-4f89-9d6e-7974241025a8` (Chapter 4, `en`, `rtl`, 20 trang, gồm cả trang đôi rộng `1643×1200`).
- **Kiểm tra bằng Vision:** **20/20 trang (100%)**.

### Tổng hợp Telemetry & Điểm Visual QC (19 trang truyện chính P01–P19 + P20 credit)
- **Speech bubble recall trên 19/19 trang truyện chính:** **100.0%** (0 khung thoại chính bị sót trên toàn bộ 19 trang!).
- **Render statuses:** `79 fits`, `5 inpainted`, `2 skipped` (ô `!!` / `B...` giữ gốc an toàn), `1 overflow` (ô `...` P02 preserved an toàn không xóa nhầm), **`0 unsafe_geometry`**.
- **Hard Blockers:** **0** (0 phá tranh, 0 xóa nhầm SFX vẽ tay `SNAP`, `CRA-`, `-ACK`, `SWISH`, 0 chạm viền, 0 ghost glyph).

| # | Tiêu chí Visual QC | Trọng số | QC #1 | QC #2 | QC #3 | **QC #4 (*SANDA* Ch. 4)** |
| --- | --- | :---: | :---: | :---: | :---: | :---: |
| 1 | Độ vừa ô bong bóng & cỡ chữ cân đối | 20 | 13.0 | 17.0 | 19.0 | **19.5 / 20** (97.5%) |
| 2 | Recall & Không lệch pha / gộp-tách sai | 20 | 10.0 | 16.0 | 19.0 | **19.5 / 20** (97.5%) |
| 3 | Xóa sạch trong bóng & không xóa nhầm ngoài bóng | 20 | 13.0 | 13.0 | 19.0 | **19.0 / 20** (95.0%) |
| 4 | Không tràn ra khỏi bong bóng (0 đè viền) | 15 | 12.0 | 15.0 | 15.0 | **15.0 / 15** (100%) |
| 5 | Chữ nằm chính giữa bong bóng (Optical X & Y) | 15 | 8.0 | 14.0 | 14.5 | **14.5 / 15** (96.7%) |
| 6 | Căn lề giữa trên 1 trục dọc thẳng tắp + ngắt dòng đẹp | 10 | 7.0 | 9.5 | 9.5 | **9.5 / 10** (95.0%) |
| | **TỔNG ĐIỂM VISUAL QC** | **100** | **63.0** | **84.5** | **96.0** | **97.0 / 100 (PASS)** |

---

## 3. Kết luận
**M21 Recall & Precision Hardening: PASS XUẤT SẮC (97.0 / 100 · 100% speech-bubble recall trên *SANDA* Ch. 4 · cứu sạch các ca sót trên *Komi* Ch. 288 · 0 Hard Blockers).**
