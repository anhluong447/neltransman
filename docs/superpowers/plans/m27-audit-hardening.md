# M27 — Sửa các lỗi đã tái hiện sau M26

Nhánh `m27-audit-hardening` từ `develop@90886f4`. Sửa luồng đang dùng và bổ sung kiểm thử hồi quy cho từng lỗi. Dùng bản sao có quyền ghi, môi trường Python riêng và fixture kiểm thử.

## Checklist triển khai

- [ ] **SQLite.** Đưa DDL, sao chép dữ liệu và phiên bản schema vào giao dịch đồng nhất. Khôi phục dữ liệu đã mắc kẹt trong bảng đệm v4/v6 khi có đủ cấu trúc. Kiểm tra DB mới, DB cũ, lỗi trước lúc đổi tên, khởi động lại và trường hợp đã mở qua phiên bản có lỗi.
- [ ] **Dịch, OCR và renderer.** Ghép kết quả OCR vào hình học trang hiện tại, giữ cache nhận diện thô tách biệt kết quả bổ sung theo backend. Kiểm tra đổi RTL/LTR, AGY/Gemini, dịch lại và bản cache cũ. Chạy cứu hộ OCR cả khi detector trả rỗng, đánh dấu phản hồi dịch trống là chưa hoàn tất và giữ vùng ảnh khi chữ không vừa.
- [ ] **Reader.** Chỉ giữ ảnh giải mã quanh vùng đang xem trong chế độ cuộn dọc. Kiểm tra cuộn, kéo thanh trang, lướt nhanh, đổi bố cục/theme và xem ảnh gốc. Chặn kết quả font đến muộn, làm công việc render ngoài luồng Qt. Xử lý nút và phím ở spread cuối và quay lùi đúng spread.
- [ ] **Catalog và tải chương.** Khóa yêu cầu lọc theo truyện đang chọn. Gom nhóm chương theo tập và số chương. Tín hiệu hủy đến hàng đợi tải ảnh. Kiểm tra đổi truyện khi phản hồi đến trễ, số chương lặp, các lần hủy liên tiếp, phản hồi HTTP 200 chứa HTML rồi ảnh hợp lệ và thử lại trang lỗi.
- [ ] **Cấu hình và bản Windows.** Ưu tiên cả hai biến Gemini hệ điều hành trước file. Kết hợp các sửa M26 đã xác minh cho tệp tải model, fingerprint đến muộn, DirectML và log self-check. Kiểm tra đồng thời, hủy luồng đang treo, thiếu DLL, lỗi ghi và kết quả của build thực.
- [ ] **Bàn giao.** Chạy toàn bộ pytest gồm ca hover Reader, Ruff, ranh giới kiến trúc và `git diff --check`. Build PyInstaller, kiểm tra EXE đã giải nén và model ONNX cục bộ, chạy kiểm thử live khi có kết nối. Ghi kết quả, xác minh bundle và thử đẩy nhánh milestone.

## Phân vùng công việc

- Pipeline dịch sở hữu use case dịch, validator, renderer và test liên quan.
- Reader sở hữu Reader state/store/views và test Qt.
- Dữ liệu sở hữu migration SQLite, logic thứ tự chương, màn chi tiết và reducer App.
- Điều phối sở hữu tải chương, adapter catalog, cấu hình Gemini, đóng gói, kiểm chứng tích hợp và bàn giao.
