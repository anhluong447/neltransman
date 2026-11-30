# M27 — Sửa các lỗi đã tái hiện sau M26

Nhánh `m27-audit-hardening` từ `develop@90886f4`. Sửa luồng đang dùng và bổ sung kiểm thử hồi quy cho từng lỗi. Dùng bản sao có quyền ghi, môi trường Python riêng và fixture kiểm thử.

## Checklist triển khai

- [x] **SQLite.** Đưa DDL, sao chép dữ liệu và phiên bản schema vào giao dịch đồng nhất. Khôi phục dữ liệu đã mắc kẹt trong bảng đệm v4/v6 khi có đủ cấu trúc. Kiểm tra DB mới, DB cũ, lỗi khi đổi tên hoặc xóa bảng đệm, khởi động lại và trường hợp đã mở qua phiên bản có lỗi.
- [x] **Dịch, OCR và renderer.** Ghép kết quả OCR vào hình học trang hiện tại, giữ cache nhận diện thô tách biệt kết quả bổ sung theo backend. Kiểm tra đổi RTL/LTR, AGY/Gemini, đổi phiên bản detector, dịch lại và bản cache cũ. Cứu hộ OCR khi detector trả rỗng, đánh dấu dịch trống là chưa hoàn tất và giữ vùng ảnh khi chữ không vừa.
- [x] **Reader.** Chỉ giữ ảnh giải mã quanh vùng đang xem trong chế độ cuộn dọc. Kiểm tra cuộn, kéo thanh trang, lướt nhanh, đổi bố cục/theme và xem ảnh gốc. Chặn kết quả font đến muộn, chạy render ngoài luồng Qt và xử lý spread cuối.
- [x] **Catalog và tải chương.** Khóa yêu cầu lọc theo truyện đang chọn. Gom chương theo tập và số chương. Hủy các lượt chờ slot mạng và retry. Kiểm tra đổi truyện khi phản hồi đến trễ, số chương lặp, ba lượt hủy liên tiếp và phản hồi HTTP 200 chứa HTML trước ảnh hợp lệ.
- [x] **Cấu hình và bản Windows.** Ưu tiên cả hai biến Gemini hệ điều hành trước file. Kết hợp các sửa M26 cho tệp tải model, fingerprint đến muộn, DirectML và log self-check. Kiểm tra tải đồng thời, hủy tiến trình đang đọc, thiếu DLL, lỗi ghi và build thực.
- [x] **Kiểm chứng cục bộ.** Chạy toàn bộ pytest gồm ca hover Reader, Ruff, ranh giới kiến trúc và `git diff --check`. Build PyInstaller và kiểm tra EXE đã giải nén với model ONNX cục bộ.
- [ ] **Xác minh mạng và PR.** MangaDex live gặp `WinError 10013`. Máy chạy kiểm thử không kết nối được cổng 443 của Gemini và GitHub. Dùng bundle để tiếp tục xác minh trong môi trường có mạng.

## Kết quả kiểm chứng

- Bản sửa ứng dụng ở commit `8a5ce2f`. Pytest đạt **290 passed, 2 live skipped**,
  với một cảnh báo API cũ từ QFluentWidgets. Ruff và ranh giới Clean Architecture/MVI đạt.
- EXE đã giải nén vượt qua self-check, báo lỗi khi thiếu DirectML.dll và nhận diện 15 vùng
  chữ trên ảnh manga mẫu. Lần mở đầu gặp lỗi mạng khi tải model và không để lại tệp `.part`.
- ZIP có 323 mục và 147.650.443 byte. SHA-256
  `593b8819857f7899ce78227f502eed98338f69b082fa3d2f6a1326c9b6e4b131`.
- Hủy chương giải phóng worker của app và các yêu cầu đang chờ. Yêu cầu HTTP đã chạy sẽ
  kết thúc khi có phản hồi hoặc đến timeout. Bản dịch cache cũ chỉ được dùng lại khi
  kiểm chứng được vị trí khung hoặc liên kết nguồn phù hợp.

## Phân vùng công việc

- Pipeline dịch sở hữu use case dịch, validator, renderer và test liên quan.
- Reader sở hữu Reader state/store/views và test Qt.
- Dữ liệu sở hữu migration SQLite, logic thứ tự chương, màn chi tiết và reducer App.
- Điều phối sở hữu tải chương, adapter catalog, cấu hình Gemini, đóng gói, kiểm chứng tích hợp và bàn giao.
