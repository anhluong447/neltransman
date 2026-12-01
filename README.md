<div align="center">

# NelManTrans

**Trình đọc & dịch truyện tranh sang tiếng Việt bằng AI ngay trong lúc đọc**

[![Release](https://img.shields.io/github/v/release/anhluong447/neltransman?label=Windows%20Portable&color=6d5bd0)](https://github.com/anhluong447/neltransman/releases/latest)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?logo=windows)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![UI](https://img.shields.io/badge/UI-PySide6%20%C2%B7%20Fluent-8a63d2)

[Tải bản Windows](https://github.com/anhluong447/neltransman/releases/latest) · [Xem giao diện](#giao-diện-ứng-dụng) · [Lấy Gemini API key](#lấy-gemini-api-key-lần-chạy-đầu) · [Chạy từ mã nguồn](#chạy-từ-mã-nguồn)

<br/>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/explore_night.png" />
  <source media="(prefers-color-scheme: light)" srcset="docs/screenshots/explore_dream.png" />
  <img alt="NelManTrans — Giao diện Khám phá" src="docs/screenshots/explore_dream.png" width="100%" />
</picture>

</div>

---

Ứng dụng desktop để tìm, đọc và dịch truyện tranh sang tiếng Việt ngay trong lúc đọc. App tự nhận diện khung chữ bằng model ONNX cục bộ, dịch bằng **Gemini API** (hỗ trợ gộp lô 1/3/5 trang giữ mạch thoại) và xóa nền, vẽ lại bản dịch căn giữa ngay trong bong bóng thoại với **10 font truyện tranh tiếng Việt**.

- **Đọc trực tuyến & lưu cục bộ:** tìm truyện, lưu tủ truyện, theo dõi lịch sử đọc tiếp; bản dịch được lưu cache nên đọc lại không tốn quota.
- **Nhận diện & căn chữ chính xác:** cứu sót bong bóng thoại 2 lớp, xóa nền an toàn không lem nét vẽ, tự căn giữa quang học và đổi trực tiếp 10 font Việt hóa ngay trong màn đọc.
- **Đa ngôn ngữ & tùy biến sâu:** hỗ trợ truyện Nhật, Hàn, Trung, Anh; chỉnh sửa từng bóng thoại, từ điển (glossary) riêng cho từng bộ, hai giao diện **Vườn Mơ** (sáng) và **Đêm Sao** (tối).

---

## Giao diện ứng dụng

### Dịch & vẽ chữ tự động (Trước / Sau)

Pipeline tự nhận diện khung thoại bằng ONNX cục bộ, trích xuất chữ, dịch sang tiếng Việt tự nhiên qua Gemini API rồi xóa chữ gốc và căn giữa bản dịch bằng font **Patrick Hand** *(minh họa trên trang truyện mẫu tự tạo)*:

<p align="center">
  <img alt="So sánh trước và sau khi dịch bằng NelManTrans AI" src="docs/screenshots/before_after.png" width="96%" />
</p>

### Màn hình đọc không phân tâm (Zen Reader)

Hiển thị ảnh đầy khung cửa sổ theo mặc định, hỗ trợ thu phóng (`Ctrl + ±` hoặc `Ctrl + Lăn chuột`), đổi nhanh **10 font truyện tranh tiếng Việt**, giữ **Space** để soi ảnh gốc, chỉnh sửa từng bóng thoại và quản lý từ điển theo bộ:

<p align="center">
  <img alt="NelManTrans Zen Reader — Đọc truyện đã dịch tiếng Việt" src="docs/screenshots/reader_translated.png" width="100%" />
</p>

### Hai giao diện: Vườn Mơ (Sáng) & Đêm Sao (Tối)

| Vườn Mơ · Sáng | Đêm Sao · Tối |
| :---: | :---: |
| ![Giao diện Vườn Mơ sáng](docs/screenshots/explore_dream.png) | ![Giao diện Đêm Sao tối](docs/screenshots/explore_night.png) |

### Cài đặt trực quan · Xoay nhiều Gemini Key & Text-Batch 1/3/5 trang

<p align="center">
  <img alt="NelManTrans Cài đặt Gemini API và Text-Batch" src="docs/screenshots/settings_gemini.png" width="96%" />
</p>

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
- **Cài đặt → Dịch → Gộp trang Text-Batch**: gom 1/3/5 trang mỗi lượt gọi Gemini; nhiều trang hơn thì mạch thoại liền hơn và tiết kiệm lượt gọi API hơn.
- Giữ phím **Space** trong màn đọc để xem ảnh gốc; dùng `Ctrl + ±` hoặc `Ctrl + Lăn chuột` để thu phóng (`Ctrl + 0` đặt lại 100%).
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
