# NelManTrans M11 Diagnostics Design

Đề xuất cho milestone `m11-diagnostics`, lấy `develop` tại `0123a900ac2a86b601f521b1973f51de76fe03db` làm baseline khảo sát. M10 hardening đã merge. M11 giúp người dùng mở Chẩn đoán, nhìn thấy ứng dụng đang làm gì và gửi lại đúng log của một ca lỗi.

## Điểm xuất phát

Bridge và MangaDex client có vài lời gọi `logging`, Uvicorn chạy ở mức warning, userscript ghi một số dòng ra console và adapter `agy` giữ `TurnMetrics` của lượt gần nhất. AppStore đã có request ID, ReaderStore có generation, scheduler có số thứ tự tác vụ. Có thể dùng các định danh này để ghi lại quyết định hủy, bỏ kết quả cũ và nối từ thao tác người dùng đến từng bước dịch. Không cần định nghĩa lại quy tắc xử lý các tác vụ.

## Cách hiển thị

- Terminal cho phản hồi ngay khi khởi động hoặc khi chạy bằng lệnh. Mặc định `INFO`. `--log-level DEBUG` bật chi tiết, và `--log-dir` ghi đè thư mục mặc định nằm dưới đường dẫn dữ liệu hiện có. Log vào stderr để stdout vẫn dùng được với pipeline. Terminal Windows hiển thị được Unicode hoặc thoát ký tự an toàn nếu code page không hỗ trợ.
- JSON Lines UTF-8 giữ bằng chứng sau khi đóng app. Mỗi phiên có thư mục riêng, tối đa 4 file gồm file hiện hành, xoay vòng ở 5 MiB/file. Dọn phiên đã đóng quá 7 ngày khi khởi động. Các phiên đang dùng hoặc có trạng thái chưa rõ được giữ. File được khởi tạo trước Qt và adapter khi chạy ứng dụng.
- Bảng **Chẩn đoán** trong app mở được từ Cài đặt hoặc `Ctrl+Shift+L`, kể cả trong Reader. Có mức log đang thu, lọc mức/thành phần/mã truy vết, tìm kiếm, tạm dừng cuộn, chi tiết stack, sao chép mã, mở thư mục log và xuất gói chẩn đoán. Giới hạn 2.000 sự kiện gần nhất trong bộ nhớ. Tạm dừng cuộn vẫn tiếp tục thu log. Bộ lọc áp dụng trên các sự kiện đang có trong bảng. Đổi mức log trong phiên ghi rõ thời điểm bật. Log lỗi có mã truy vết để tìm lại trong bảng khi còn phiên.
- Gói chẩn đoán chỉ tạo khi người dùng chọn lưu. Chụp snapshot ổn định của các segment để export trong lúc xoay file. Dùng ZIP chứa các segment log đã lọc dữ liệu nhạy cảm của phiên và manifest gồm phiên bản app, nền tảng, mức log, sự hiện diện model/CLI, thống kê sự kiện bị bỏ và phạm vi thời gian xuất.

Terminal, file và bảng cùng lấy sự kiện từ một pipeline. Terminal giúp khi chưa mở được UI, file dùng để tái dựng phiên, bảng đưa lỗi vào ngay luồng đọc. Dùng `logging` chuẩn Python và Qt hiện có để giữ triển khai cục bộ.

## Dữ liệu và truy vết

Mỗi dòng JSON có `schema_version=1`, `ts` UTC ISO 8601, `seq` trong phiên, `level`, `component`, `event`, `session_id`, nội dung mô tả ngắn và context có kiểu. Có thể thêm `trace_id`, `request_id`, `chapter_id` đã chuẩn hoá khi thích hợp, `page_index` bắt đầu từ 0, `generation`, `job_id`, `duration_ms` và `outcome`. Đo thời gian bằng đồng hồ monotonic. `session_id` là ID ứng dụng tự sinh. Dùng request ID có sẵn với namespace theo loại yêu cầu, sinh ID phía bridge cho mỗi request và nối lần giao việc sang UI. Một công việc scheduler có một job ID. Các thao tác được gộp ghi liên kết đến job đang dùng. Chuyển context tường minh qua effect, future, callback Qt và worker hoặc sao chép context ở lúc submit rồi reset ngay khi xong. Luồng dịch trên cùng thread chia sẻ context trong scope. ID log không tham gia cache key, dedup hoặc quyết định request còn hợp lệ.

| Thành phần | Các sự kiện phải thấy |
|---|---|
| Startup và shutdown | Phiên bản, nền tảng, mức log, model/CLI có hay thiếu, bridge bind, đóng theo từng thành phần, số việc còn chờ, thời gian chờ, lỗi và kết quả. |
| AppStore và ReaderStore | Route, intent/effect có ý nghĩa, yêu cầu bắt đầu/thành công/lỗi, callback đến muộn hoặc bị bỏ, đổi chương/trang, dịch lại, sửa box, lưu tiến độ và lựa chọn fallback. |
| Catalog và bridge | Route mẫu và nhóm đích HTTP, status, retry/backoff, API pagination, tải ảnh tổng hợp và lỗi riêng, bridge auth/policy outcome, handoff sang app. Userscript ghi vòng đời sync/retry và tham chiếu ID đã được bridge trả về. |
| Scheduler và xử lý trang | Enqueue, dedup, nâng ưu tiên, cancel, start/finish, thời gian chờ, cache hit/miss/partial, các bước detector/SoM/agy/renderer và kết quả fallback. |
| Adapter | ONNX provider, kích thước/số lát/số box, lượt và thời lượng `agy`, model tier/model, usage nếu có, restart, timeout, lỗi parse/schema, số box hợp lệ/thiếu, kết quả render và số thao tác inpaint. |
| SQLite và runtime | WAL/schema version/migration, lỗi giao dịch/rollback, lưu cache, delta glossary và lưu tiến độ theo loại thao tác. Thu exception ở các biên worker bị nuốt, hook main thread/worker và cảnh báo Qt đã chuẩn hóa. |

`INFO` ghi mốc vận hành, `DEBUG` mở sự kiện từng bước và quyết định chi tiết, `WARNING/ERROR` giữ lỗi và fallback kể cả ở mức mặc định. Lỗi lặp do polling được đếm và gom theo reason code. Log một lỗi kèm stack tại biên tạo hoặc thấy lỗi thực sự, những biên phía trên dùng outcome và ID liên kết.

## Bảo mật, giới hạn và lỗi của chính hệ thống log

Producer chỉ đưa trường đã chuẩn hóa vào queue. Mặc định và DEBUG đều lọc dữ liệu tại nguồn, trước file, terminal, bảng và export. Giữ exception class, reason code, mã lỗi hệ điều hành/SQLite, stack dạng tên module/fn/dòng và nguyên nhân lồng nhau ở giới hạn hữu hạn. Loại token/headers/cookie, query string, URL có chữ ký, đường dẫn cá nhân, câu tìm kiếm, payload, ảnh, SQL values, glossary, prompt, NDJSON và raw stderr của `agy`. Với lỗi CLI, dùng exit code, nhóm lỗi (ví dụ timeout, auth, parse), số dòng stderr và metrics có kiểu. Dùng allowlist event fields và tình huống redaction có chuỗi giả làm bí mật để khóa hành vi.

Một writer thread tiêu thụ queue hữu hạn. Ưu tiên `WARNING/ERROR` khi quá tải, đếm số bỏ theo mức và phát summary khi sink hoạt động lại. UI lấy batch tối đa 200 dòng mỗi 100 ms, chạy cập nhật widget trên Qt thread, dùng cursor để biết chính xác khoảng mất vì ring buffer đã quay vòng. Khi thư mục log không ghi được hoặc đĩa đầy, các sink còn dùng được vẫn hoạt động và hiển thị nguyên nhân. Shutdown dừng producer trước, drain writer tối đa 2 giây và thoát có ghi chú khi quá hạn nếu còn sink hoạt động. Phần dữ liệu đang đợi có thể mất nếu hệ điều hành cưỡng bức dừng tiến trình.

MVI reducer và domain vẫn thuần. Store có thể ghi sự kiện ở biên dispatch/effect, chỉ trích tên intent và trường chẩn đoán cho phép. Hạ tầng logging giữ cấu hình, chuẩn hóa và file writer. Composition cài logger/hook và truyền nguồn đọc log cho UI. Không tự tải log ra ngoài máy. Milestone này tập trung quan sát hành vi. Các thay đổi thuật toán, cache, bridge auth và giao diện ngoài bảng Chẩn đoán giữ theo roadmap tương ứng.

## Tiêu chí chấp nhận

- Chạy từ terminal với DEBUG, chọn một trang bằng catalog và truy ra request, job, queue wait, detector, `agy`, renderer và cache theo cùng dấu vết. Mở lại cùng trang phải phân biệt được cache hit. Cùng quy trình áp dụng cho chapter qua bridge.
- Với fixture tạo HTTP 429/502, ảnh lỗi, request cũ, ONNX thiếu, `agy` timeout hoặc trả dữ liệu lỗi schema, SQLite lỗi và lỗi worker, log phải chỉ ra bước lỗi, nguyên nhân, lần thử, tác động và fallback. Lỗi khởi động/thoát phải thấy được khi UI chưa xuất hiện hoặc đã đóng.
- Chạy trên Windows với UTF-8 và code page mặc định, Qt offscreen và UI tương tác. Kiểm tra áp lực log, xoay vòng, lỗi ghi file, hai phiên đồng thời, đóng khi có việc và nội dung ZIP sạch dữ liệu nhạy cảm.
- So sánh thời gian UI xử lý batch log bằng fixture cố định. Trong test bơm 10.000 bản ghi từ worker, Qt vẫn xử lý sự kiện thăm dò, ring không vượt 2.000 mục, queue có giới hạn, và log có số liệu overflow. Số liệu smoke thật nếu có được ghi kèm trạng thái xác minh.
