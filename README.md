# NelManTrans — Trình đọc & dịch truyện tranh sang tiếng Việt bằng AI

Ứng dụng desktop để tìm, đọc và dịch truyện tranh sang tiếng Việt ngay trong lúc đọc. App tự nhận diện khung chữ, dịch bằng **Gemini API** và vẽ lại bản dịch lên trang, với hai giao diện **Vườn Mơ** (sáng) và **Đêm Sao** (tối).

- Tìm và mở truyện trực tuyến ngay trong app, có tủ truyện và lịch sử đọc.
- Dịch nhanh: mở màn đọc ngay, trang đang xem được dịch ưu tiên; bản dịch được lưu lại nên đọc lại không tốn quota.
- Hỗ trợ truyện Nhật, Hàn, Trung, Anh; chỉnh bản dịch từng bóng thoại, glossary riêng cho từng bộ, chọn font.

---

## Tải bản Windows (khuyên dùng — không cần cài Python)

1. Vào trang [GitHub Releases mới nhất](https://github.com/anhluong447/neltransman/releases/latest) và tải file `NelManTrans-*-win64.zip`.
2. Giải nén toàn bộ thư mục `NelManTrans` ra một nơi cố định rồi chạy **`NelManTrans.exe`**.
3. Nếu Windows SmartScreen hiện cảnh báo *"Windows protected your PC"* (vì bản chia sẻ nội bộ chưa ký chứng chỉ số), bấm **More info → Run anyway** để mở.
4. Ở lần mở đầu tiên:
   - App **tự tải model nhận diện chữ** (~90 MB, có thanh tiến trình và kiểm tra SHA-256).
   - App mở hộp **Bắt đầu với Gemini API** để bạn dán API key miễn phí (xem mục bên dưới).
5. Toàn bộ dữ liệu (tủ truyện, lịch sử, bản dịch đã lưu, model, log, file `.env`) được lưu tại `%LOCALAPPDATA%\NelManTrans`.

## Lấy Gemini API key (lần chạy đầu)

1. Vào [https://aistudio.google.com/apikey](https://aistudio.google.com/apikey), đăng nhập Google và bấm **Create API key** (miễn phí).
2. Ở lần mở đầu tiên, app hiện hộp **Bắt đầu với Gemini API**: dán key vào rồi bấm **Lưu và kiểm tra**.
3. Có nhiều key thì dán mỗi dòng một key; khi một key hết quota app tự chuyển sang key tiếp theo.

Đổi hoặc thêm key sau này: **Cài đặt → Dịch → Khóa Gemini API → Nhập key…**. Key chỉ được lưu trong file `.env` trên máy bạn, không ghi vào cơ sở dữ liệu hay log.

## Chạy từ mã nguồn

1. Cài [Python 3.12+](https://www.python.org/downloads/) và [uv](https://docs.astral.sh/uv/getting-started/installation/).
2. Tải mã nguồn (nút **Code → Download ZIP** trên GitHub, hoặc `git clone`), giải nén vào một nơi cố định rồi mở PowerShell trong thư mục đó.
3. Cài ứng dụng:
   ```powershell
   uv venv .venv --python 3.12
   uv pip install --python .\.venv\Scripts\python.exe -e .
   ```
4. Chạy:
   ```powershell
   .\.venv\Scripts\nelmantrans.exe
   ```
   Lần chạy đầu app tự tải model nhận diện chữ về `models\comictextdetector.pt.onnx` (hoặc bạn có thể tải sẵn từ [dmMaze/comic-text-detector](https://github.com/dmMaze/comic-text-detector/releases) và đặt đúng đường dẫn đó).

Linux/macOS dùng tương tự với `.venv/bin/nelmantrans`.

## Mẹo sử dụng

- **Cài đặt → Trải nghiệm đọc → Mở màn đọc**: chọn *Mở ngay* (xem ảnh gốc trước, dịch ở nền), *Chờ 1 trang đầu* (mặc định) hoặc *Chờ lô 5 trang*.
- **Cài đặt → Dịch → Gộp trang Text-Batch**: gom 1/3/5 trang mỗi lượt gọi Gemini; nhiều trang hơn thì mạch thoại liền hơn nhưng chậm hơn ở trang đầu.
- Giữ phím **Space** trong màn đọc để xem ảnh gốc.
- Đọc một thư mục ảnh có sẵn: `.\.venv\Scripts\nelmantrans.exe --dir D:\manga\chap1`

## Phương thức nâng cao: Antigravity CLI

Người đã dùng Antigravity CLI (`agy`) có thể chọn **Cài đặt → Dịch → Phương thức dịch → Antigravity CLI**. App không cài gì thêm cho phương thức này; chỉ cần lệnh `agy` đã có trên `PATH` và đã đăng nhập. Nếu chưa có, app sẽ báo ngay khi bạn chọn.

## Dữ liệu & khắc phục sự cố

- Với bản Windows đóng gói (`NelManTrans.exe`), dữ liệu (tủ truyện, bản dịch đã lưu, model, ảnh bìa, log, file `.env` chứa key) nằm tại `%LOCALAPPDATA%\NelManTrans`. Khi chạy từ mã nguồn, dữ liệu nằm trong thư mục `data\` cạnh mã nguồn (riêng nếu đã có file `.env` ở thư mục gốc mã nguồn thì key được lưu vào file đó).
- Gặp lỗi: mở **Chẩn đoán** (hoặc `Ctrl+Shift+L` trong màn đọc) để xem log và **xuất ZIP** gửi kèm khi báo lỗi. Gói log không chứa ảnh, nội dung truyện, prompt hay key.
- Nếu tải model lần đầu bị gián đoạn: kiểm tra kết nối mạng rồi mở lại ứng dụng, app sẽ tự tải lại từ đầu.

## Nguồn dữ liệu & miễn trừ

Dữ liệu truyện lấy từ MangaDex API. NelManTrans không liên kết với MangaDex; bản quyền truyện thuộc tác giả và nhóm dịch.

Bản dịch do AI tạo ra chỉ để đọc cá nhân. Hãy ủng hộ tác giả và bản phát hành chính thức.

## Dành cho nhà phát triển

Biến môi trường, cấu hình `.env`, kiến trúc và lệnh kiểm thử: xem [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## Giấy phép bên thứ ba

| Gói | Vai trò | Giấy phép |
| :--- | :--- | :--- |
| **`PySide6-Fluent-Widgets`** | Giao diện Fluent | **GPLv3** *(lưu ý ràng buộc copyleft khi phân phối bản dựng)* |
| `PySide6` | Qt 6 Python bindings | **LGPLv3** / Commercial |
| `onnxruntime` / `onnxruntime-directml` | Chạy model ONNX cục bộ | MIT |
| `opencv-python-headless` | Xử lý ảnh / inpainting | Apache-2.0 |
| `Pillow` | Xử lý ảnh & typesetting Unicode | MIT-CMU |
| `httpx` | HTTP client | BSD-3-Clause |
| `jsonschema` / `numpy` | Kiểm tra schema & mảng số | MIT / BSD-3-Clause |
| Font manga tiếng Việt đi kèm | Typesetting | SIL OFL 1.1 |
