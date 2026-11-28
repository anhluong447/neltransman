# NelManTrans — MangaDex Desktop Client & Live AI Vietnamese Translator

Ứng dụng desktop đọc và dịch trực tiếp truyện tranh sang tiếng Việt (**Clean Architecture + Qt-free MVI + PySide6 Fluent UI**). Tích hợp duyệt catalog trực tiếp từ MangaDex (`api.mangadex.org`), phát hiện khung chữ cục bộ bằng `comic-text-detector` ONNX, dịch Set-of-Mark đa ngôn ngữ nguồn (`ja`/`zh`/`ko`/`en`/`auto`) qua Antigravity CLI (`agy`), render tiếng Việt thích ứng và đồng bộ trình duyệt qua Userscript + Local Bridge.

---

## Yêu cầu hệ thống

- **OS:** Windows 10/11 (khuyến nghị, hỗ trợ `DmlExecutionProvider`) hoặc Linux/macOS (Python 3.12+)
- **Python:** `>= 3.12`
- **Antigravity CLI (`agy`):** Cài đặt sẵn và có trên `PATH` để thực thi dịch AI live.
- **Model ONNX:** File trọng số `comictextdetector.pt.onnx` (không commit vào repo do dung lượng lớn).

---

## Cài đặt môi trường (Windows `.venv`)

```powershell
# Tạo và cài toàn bộ dependency vào venv cô lập của dự án
uv venv .venv --python 3.12
uv pip install --python .\.venv\Scripts\python.exe -e ".[dev]"
```

Khởi chạy ứng dụng:

```powershell
.\.venv\Scripts\nelmantrans.exe
# Hoặc đọc thư mục ảnh local và tắt HTTP bridge:
.\.venv\Scripts\nelmantrans.exe --dir D:\manga\chap1 --no-bridge
```

---

## Cấu hình Model ONNX & Thư mục dữ liệu

1. **Model `comictextdetector.pt.onnx`:**
   - Tải bản phát hành gốc `comictextdetector.pt.onnx` từ dự án [`dmMaze/comic-text-detector`](https://github.com/dmMaze/comic-text-detector/releases) (hoặc Hugging Face mirror tương ứng) và kiểm tra tính toàn vẹn SHA-256 trước khi sử dụng.
   - Đặt vào `models\comictextdetector.pt.onnx` (khi chạy trong checkout repo) hoặc chỉ định đường dẫn bất kỳ bằng biến môi trường:
     ```powershell
     $env:NELMANTRANS_MODEL_PATH = "D:\path\to\comictextdetector.pt.onnx"
     ```
2. **Thư mục dữ liệu người dùng (SQLite DB, cache bìa, bridge token):**
   - Trong repo checkout (`pyproject.toml` tồn tại): mặc định lưu tại `.\data\` (giữ nguyên database SQLite hiện có; các migration `PRAGMA user_version` tự động nâng cấp schema v1 → v3 không mất dữ liệu).
   - Khi cài đặt từ file `.whl` ngoài checkout: mặc định lưu tại `%LOCALAPPDATA%\NelManTrans` (Windows) hoặc `~/.local/share/nelmantrans` (Unix), hoặc ghi đè bằng `NELMANTRANS_DATA_DIR`.

---

## Tampermonkey Userscript & Local Bridge Token

1. Cài script `userscripts/nelmantrans_mangadex.user.js` vào Tampermonkey.
2. Khi desktop app khởi chạy với bridge (`127.0.0.1:18765`), app tự sinh token bí mật tại `<data_dir>/work/bridge_token.txt`.
3. Mở menu extension Tampermonkey trên trang `mangadex.org` → **NelManTrans: Đặt Bridge Token** → dán giá trị trong `bridge_token.txt` (chỉ cần nhập một lần).

---

## Xem log và xuất gói chẩn đoán

Mở **Chẩn đoán** trong Cài đặt hoặc nhấn `Ctrl+Shift+L` ngay trong Reader. Chọn
`DEBUG` ở mức thu để xem chi tiết của những thao tác tiếp theo. Lọc theo mã truy vết
để nối quá trình mở chương, tải trang, chờ scheduler, dịch và lưu cache.

Để thu cả lỗi lúc khởi động, chạy từ PowerShell.

```powershell
.\.venv\Scripts\nelmantrans.exe --log-level DEBUG
```

Log hiện trên stderr và được lưu dạng JSONL UTF-8 trong `logs` dưới thư mục dữ liệu
NelManTrans. Dùng `--log-dir PATH` để đổi nơi lưu. Bảng Chẩn đoán có nút mở thư mục
của phiên và nút xuất ZIP. Mỗi phiên giữ tối đa bốn file 5 MiB. Ứng dụng dọn các
phiên đã đóng quá bảy ngày khi khởi động.

File và ZIP dùng các trường chẩn đoán đã lọc như status HTTP, thời gian, mã truy vết
và loại ngoại lệ. Ảnh, prompt, dữ liệu truyện, token và URL đầy đủ nằm ngoài tập
trường được ghi. ZIP chỉ được tạo khi người dùng chọn lưu.

## Kiểm thử, Lint & Build Wheel

```powershell
Remove-Item Env:PYTHONIOENCODING, Env:PYTHONUTF8 -ErrorAction SilentlyContinue
$env:QT_QPA_PLATFORM = 'offscreen'

.\.venv\Scripts\ruff.exe check src tests benchmarks
.\.venv\Scripts\pytest.exe -v
uv build --wheel --python .\.venv\Scripts\python.exe
```

---

## Giới hạn đã biết

- Chất lượng và độ trễ dịch thực tế phụ thuộc vào `agy` CLI đang đăng nhập trên máy người dùng và không nằm trong bộ mock test offline.
- Tác vụ phát hiện chữ long-strip chia lát (`plan_slices`) cho webtoon đã được kiểm chứng logic hình học và session ONNX giả lập; hiệu năng DirectML trên phần cứng cụ thể có thể thay đổi tùy driver GPU.
- Chức năng gọi MangaDex và gửi báo cáo `@Home` (`https://api.mangadex.network/report`) tuân theo cấu trúc API hiện hành và được kiểm chứng bằng `httpx.MockTransport` trong bộ test tự động.

---

## Third-Party Licenses

Dự án sử dụng các thư viện bên thứ ba sau (chủ sở hữu repository tự quyết định giấy phép của mã nguồn gốc):

| Gói | Vai trò | Giấy phép |
| :--- | :--- | :--- |
| **`PySide6-Fluent-Widgets`** | Hệ thống UI WinUI 3 Fluent | **GPLv3** *(lưu ý ràng buộc copyleft khi phân phối bản dựng)* |
| `PySide6` | Qt 6 Python bindings | **LGPLv3** / Commercial |
| `onnxruntime` / `onnxruntime-directml` | Chạy model ONNX cục bộ | MIT |
| `opencv-python-headless` | Xử lý ảnh / inpainting | Apache-2.0 |
| `Pillow` | Xử lý ảnh & typesetting Unicode | MIT-CMU |
| `FastAPI` / `Uvicorn` / `httpx` | Local Bridge & HTTP client | MIT / BSD-3-Clause |
| `jsonschema` / `numpy` | Kiểm tra schema & mảng số | MIT / BSD-3-Clause |
