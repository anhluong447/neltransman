# NelManTrans M11 Diagnostics Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement task by task. Steps use checkboxes for tracking.

**Mục tiêu.** Hiển thị log chi tiết của ứng dụng trong terminal, file xoay vòng và bảng Chẩn đoán, với dấu vết nối được một thao tác xuyên các thread.
 
**Kiến trúc.** Module logging theo từng nhóm chức năng ghi sự kiện có kiểu. Composition cài runtime logging, một worker ghi các sink và UI chỉ đọc snapshot đã lọc qua cổng được inject.
 
**Stack.** Python >=3.12, stdlib `logging`, PySide6/QFluentWidgets hiện có, pytest và pytest-qt.
 
**Spec.** [M11 Diagnostics Design](../specs/2026-11-28-m11-diagnostics-design.md)

## Ràng buộc chung

- Cắt `m11-diagnostics` từ `develop` lúc triển khai. Dùng venv dự án, test trước mỗi nhóm commit, audit M11 trong `docs/PLAN.md` rồi mở PR về `develop` theo `AGENTS.md`.
- Giữ reducer và domain thuần. Application dùng stdlib và domain. Store dùng stdlib để phát log. View chỉ nhận nguồn đọc và lệnh chẩn đoán do composition inject. Giữ API runtime hiện có với tham số tùy chọn cho phần wiring mới.
- Dùng `INFO` mặc định và `--log-level DEBUG` khi debug. Dùng `resolve_default_data_dir()/logs` mặc định và `--log-dir` để ghi đè. Theo spec về chuỗi ID, lọc dữ liệu, giới hạn queue/sink và không gửi log ra mạng.

## Các ca cần review kỹ

- Khởi tạo Qt hoặc adapter thất bại trước khi có cửa sổ. Task 2 phải kiểm tra log đã tồn tại.
- Kết quả cũ đến từ thread khác hoặc job gộp. Task 3 phải kiểm tra ID và kết quả loại bỏ.
- URL lỗi, exception lồng, token và raw stderr có dữ liệu nhạy cảm. Task 1, 4 và 5 phải thử chuỗi sentinel trên mọi sink.
- Hết dung lượng, hai instance và queue đầy khi shutdown. Task 1, 2 và 7 phải kiểm tra các giới hạn và đường thoát.
- Bảng log được mở trong Reader và nhận burst dữ liệu. Task 6 phải kiểm tra shortcut, lọc, cursor và độ phản hồi.

## Task 1 — Runtime cho terminal, JSONL và bộ đệm Chẩn đoán

**Mã.** Tạo `src/nelmantrans/infrastructure/diagnostics/runtime.py` cho khởi tạo/đóng, queue và ring. Tạo `infrastructure/diagnostics/records.py` cho allowlist, chuẩn hóa, logger adapter và JSONL. Test tại `tests/unit/test_diagnostics_runtime.py`.

**Interface.** `start_diagnostics(log_dir: Path, level: str, *, context_provider: Callable[[], Mapping[str, object]] | None = None) -> DiagnosticsRuntime`. Runtime có `session_id`, `session_dir`, `set_level(level: str) -> None`, `read_since(after_seq: int, *, limit: int = 200) -> LogBatch`, `flush(timeout_s: float = 2.0) -> bool`, `close() -> None`. `LogBatch` có records bất biến, `next_seq` và số mục đã mất trước cursor. Producer ghi `logging.getLogger(__name__).log(level, message, extra={"event": event, "context": safe_fields})`. Handler đọc context provider trên thread phát log, hợp nhất với context tường minh và lọc theo allowlist trước khi enqueue. Chuỗi `message` xuất từ template nội bộ.

- [ ] Viết `test_structured_log_redacts_all_sinks`, `test_rotation_and_session_isolation`, `test_backpressure_and_unwritable_sink` và `test_ring_cursor_reports_gap`. Assert schema/Unicode, thiếu chuỗi bí mật đã gài, mỗi phiên tối đa 4 segment 5 MiB, giữ phiên đang dùng, queue hữu hạn, ưu tiên lỗi và báo overflow. Dùng ngưỡng nhỏ qua cấu hình test để kiểm tra xoay vòng.
- [ ] Chạy `.venv\Scripts\pytest.exe -v tests/unit/test_diagnostics_runtime.py` và xác nhận fail do chưa có runtime.
- [ ] Cài async writer, JSONL UTF-8, terminal stderr, snapshot ring và fallback độc lập theo spec. Giới hạn queue 4.096 bản ghi, dành 512 chỗ cho warning/error. Ghi thống kê khi mất bản ghi. Chỉ dọn phiên đánh dấu đã đóng.
- [ ] Chạy lại test runtime và xác nhận pass.
- [ ] Commit `feat(diagnostics): add bounded structured log runtime`.

## Task 2 — Khởi động, hook runtime và đóng ứng dụng

**Mã.** `composition/main.py`, `composition/container.py`, `composition/paths.py` và `infrastructure/diagnostics/runtime.py`. Test tại `tests/integration/test_diagnostics_lifecycle.py`.

**Interface.** `main(argv: list[str] | None = None) -> int` giữ chữ ký. `configure_diagnostics(args: argparse.Namespace) -> DiagnosticsRuntime` tại composition. CLI chấp nhận `--log-level {DEBUG,INFO,WARNING,ERROR}` và `--log-dir PATH`. Context startup không ghi `argv` hay đường dẫn đầu vào thô.

- [ ] Viết `test_startup_failure_precedes_qt`, `test_shutdown_logs_component_outcomes_and_flushes` và `test_worker_and_qt_errors_are_reported_once`. Assert session start/terminal event xuất hiện khi Qt hoặc container ném lỗi, hook được gỡ khi đóng, logger không cài lặp và lỗi từ một bước close vẫn hiện cùng kết quả các bước còn lại.
- [ ] Chạy `.venv\Scripts\pytest.exe -v tests/integration/test_diagnostics_lifecycle.py` và xác nhận fail.
- [ ] Tách resolver đường dẫn dữ liệu dùng stdlib vào `composition/paths.py` và giữ re-export hiện có. Sau khi parse CLI, cài logging rồi mới import Qt và khởi tạo adapter. Cài và khôi phục hook exception/Qt. Ghi startup health, bridge bind, thiếu model/CLI, thời gian/kết quả cleanup. Đóng sink sau khi producer dừng, giữ giới hạn drain 2 giây.
- [ ] Chạy lại test lifecycle và xác nhận pass.
- [ ] Commit `feat(diagnostics): log startup failures and shutdown lifecycle`.

## Task 3 — Truy vết AppStore, ReaderStore và scheduler

**Mã.** `presentation/app/store.py`, `presentation/app/effects.py`, `presentation/app/intents.py`, `presentation/reader/store.py`, `presentation/reader/effects.py`, `presentation/reader/intents.py`, `application/dtos.py`, `application/diagnostic_context.py` và `application/scheduler.py` theo các điểm thực sự phải chuyển context. Test tại `tests/integration/test_diagnostics_trace.py`.

**Interface.** `application/diagnostic_context.py` cung cấp `get_diagnostic_context() -> Mapping[str, object]` và `bind_diagnostic_context(**fields: str | int) -> AbstractContextManager[None]` dựa trên stdlib `ContextVar`. Composition truyền getter vào runtime của Task 1 để các adapter ghi log trong scope qua stdlib. `PageInput` có metadata chẩn đoán tùy chọn `trace_id: str = ""`. Scheduler sinh `job_id` từ sequence phiên và mở scope trước khi gọi use case. Chỉ khi cần chuyển qua thread/UI thì đưa ID tùy chọn vào DTO hoặc callback hiện có. `app.request.*`, `reader.page.*` và `scheduler.job.*` là họ event. Retry, request/generation cũ và dedup phải ghi outcome cùng ID đang xử lý.

- [ ] Viết `test_trace_survives_ui_and_worker_handoff`, `test_stale_result_has_a_reason` và `test_dedup_links_to_original_job`. Dùng Event/callback queue để đảo thứ tự. Assert mỗi sự kiện truy ra đúng request/chapter/generation/job và sự kiện từ request khác không bị trộn context.
- [ ] Chạy `.venv\Scripts\pytest.exe -v tests/integration/test_diagnostics_trace.py tests/unit/test_prefetch_scheduler.py` và xác nhận ca mới fail.
- [ ] Ghi route, intent/effect chính, enqueue/start/end, cancel, dedup, priority upgrade, callback stale, tác vụ chỉnh box và tiến độ. Sử dụng `contextvars.copy_context()` ở chỗ worker do lớp hiện tại sở hữu; dùng ID tường minh ở Qt callback và handoff bridge. Ghi cụ thể consumer quyết định bỏ kết quả, thông qua store ở biên reducer.
- [ ] Chạy lại test trace, scheduler và kiến trúc. Xác nhận hiện đủ ngữ cảnh và các test cũ pass.
- [ ] Commit `feat(diagnostics): correlate app reader and scheduler events`.

## Task 4 — Từng bước xử lý trang và adapter lưu dữ liệu

**Mã.** `application/use_cases.py`, `infrastructure/detectors/comic_text_detector.py`, `infrastructure/detectors/som_annotator.py`, `infrastructure/translators/agy_cli_translator.py`, `infrastructure/renderers/adaptive_renderer.py`, `infrastructure/storage/sqlite_repositories.py`. Test tại `tests/integration/test_translation_diagnostics.py`.

**Interface.** Họ event `cache.*`, `pipeline.stage.*`, `detector.*`, `agy.turn.*`, `renderer.*` và `storage.*`. Các stage dùng cùng context job. Ghi `duration_ms` từ `perf_counter`. Dùng số liệu `TurnMetrics` của chính lượt dịch lúc phát log, cùng `attempt`, `outcome` và reason code trên mọi nhánh.

- [ ] Viết `test_pipeline_trace_covers_cache_miss_then_hit`, `test_fake_agy_timeout_restart_and_invalid_output_are_visible` và `test_sqlite_failure_and_original_fallback_are_visible`. Assert stage và reason, attempts, cache status, provider/metrics khi có, exception chain đã lọc và token/prompt/stderr giả không xuất hiện.
- [ ] Chạy `.venv\Scripts\pytest.exe -v tests/integration/test_translation_diagnostics.py` và xác nhận fail.
- [ ] Bổ sung event ở biên các bước và điểm đang nuốt lỗi. Ghi số box/slices, model tier, usage, warnings theo loại, render/rollback, partial/cache/fallback. Log stack có lớp lỗi và frame đã lọc, giữ kết quả nghiệp vụ như hiện tại.
- [ ] Chạy lại test mới cùng `tests/integration/test_agy_cli_translator_contract.py`, `tests/integration/test_renderer_and_sqlite.py` và `tests/unit/test_use_cases.py`. Xác nhận pass.
- [ ] Commit `feat(diagnostics): instrument translation pipeline and storage`.

## Task 5 — MangaDex, bridge và userscript

**Mã.** `infrastructure/catalog/mangadex_client.py`, `infrastructure/bridge/http_server.py`, `composition/main.py`, `userscripts/nelmantrans_mangadex.user.js`. Test tại `tests/integration/test_network_diagnostics.py` và mở rộng `tests/integration/test_userscript_sync.py`.

**Interface.** Họ event `catalog.http.*`, `bridge.request.*`, `bridge.sync.*`. Bridge tự sinh request ID, bổ sung `request_id` vào phản hồi sync thành công, giữ các trường hiện có và tương thích với userscript cũ. Chuyển ID vào callback sync mới qua tham số bổ sung tương thích hoặc adapter composition. Log userscript trên console gồm reason, attempt và ID trả về, dùng ID local cho ca bridge offline.

- [ ] Viết `test_catalog_429_logs_attempt_delay_and_outcome`, `test_bridge_trace_has_safe_rejection_and_success_metadata` và `test_userscript_reports_retry_and_correlation`. Dùng MockTransport và Node VM hiện có. Assert status/route mẫu/aggregate, dùng chung ID với app handoff thành công và không log header, raw URL, body hay token.
- [ ] Chạy `.venv\Scripts\pytest.exe -v tests/integration/test_network_diagnostics.py tests/integration/test_userscript_sync.py` và xác nhận ca mới fail.
- [ ] Ghi API pagination, retry, tải ảnh/cache, báo lỗi ảnh, bridge lifecycle, policy/auth reason code và sync/retry. Route dùng mẫu hoặc nhãn nội bộ. Uvicorn/HTTPX chỉ đưa dữ liệu qua formatter đã lọc. Làm rõ log của request bị lỗi trước khi callback được gọi.
- [ ] Chạy lại hai test và `tests/integration/test_local_bridge_api.py`. Xác nhận pass.
- [ ] Commit `feat(diagnostics): log MangaDex and bridge handoffs`.

## Task 6 — Bảng Chẩn đoán trong ứng dụng

**Mã.** Tạo `presentation/diagnostics.py` cho kiểu dữ liệu/cổng Qt-free tại biên UI và trạng thái bảng nhỏ nếu cần MVI. Tạo `presentation/views/diagnostics_dialog.py`. Sửa `presentation/views/main_window.py`, `presentation/views/settings_interface.py`, `composition/main.py` và tạo `infrastructure/diagnostics/export.py`. Test `tests/ui/test_diagnostics_dialog.py` và `tests/integration/test_diagnostics_export.py`.

**Interface.** Composition inject `DiagnosticsSource` với `read_since(after_seq: int, *, limit: int = 200) -> LogBatch`, cùng callbacks `set_level(level: str) -> None`, `open_log_dir() -> None` và `export_diagnostics(destination: Path) -> Path`. Convert runtime DTO sang kiểu Qt-free của UI tại composition. Export chạy qua worker, trả kết quả an toàn về UI. Runtime cung cấp `snapshot_segments(destination_dir: Path) -> tuple[Path, ...]` để lấy bản sao segment cùng phiên dưới quy tắc đồng bộ với writer. Tạo ZIP từ bản sao ngoài lock. ZIP chỉ gồm log đã lọc và một manifest.

- [ ] Viết `test_diagnostics_shortcut_in_reader`, `test_live_filters_pause_and_overflow`, `test_export_contains_only_approved_files`. Assert shortcut trong Reader, dữ liệu truy được theo trace, nhận sự kiện khi pause, ring <=2.000, cursor gap visible, tick QT bơm được khi worker phát 10.000 dòng, và ZIP sạch fixture bí mật.
- [ ] Chạy `.venv\Scripts\pytest.exe -v tests/ui/test_diagnostics_dialog.py tests/integration/test_diagnostics_export.py` và xác nhận fail.
- [ ] Nối Cài đặt và shortcut vào dialog. Đọc theo batch và lọc bằng level/component/trace/text, có drawer chi tiết lỗi, mã sao chép, trạng thái ghi file, mở thư mục và export qua nút có chọn đích. Giữ hành vi Space và điều hướng Reader khi đóng dialog.
- [ ] Chạy lại test UI và export cùng `tests/ui/test_zen_reader_mvi.py`. Xác nhận pass.
- [ ] Commit `feat(diagnostics): add live diagnostics dialog and support export`.

## Task 7 — E2E, tài liệu vận hành và checkpoint

**Mã.** `tests/e2e/test_diagnostics_e2e.py`, `README.md`, `docs/PLAN.md`.

- [ ] Viết `test_catalog_to_reader_has_one_queryable_page_trace` và `test_bridge_to_reader_failure_is_explained`. Dùng fixtures E2E hiện có, kiểm tra file/bảng có thể tìm được request, job timeline, fallback và shutdown. Cài một lỗi chủ động để kiểm tra phân biệt nguyên nhân. Khóa không có log payload nhạy cảm.
- [ ] Chạy `.venv\Scripts\pytest.exe -v tests/e2e/test_diagnostics_e2e.py`. Nếu đã đạt ngay, đảo một hook hoặc dùng baseline để chứng minh assertion thực sự phát hiện thiếu dấu vết.
- [ ] Viết README cho lệnh `.venv\Scripts\nelmantrans.exe --log-level DEBUG`, vị trí file, bảng, cách lọc theo ID và xuất ZIP. Cập nhật mục M11 và audit vào `docs/PLAN.md`. Ghi rõ các kiểm tra live thực sự thực hiện được.
- [ ] Chạy `.venv\Scripts\pytest.exe -v` và `.venv\Scripts\ruff.exe check src tests benchmarks` trên Windows với Qt offscreen và môi trường encoding mặc định. Smoke UI tương tác với thư mục ảnh local, catalog/bridge fixture, log-level đổi trong phiên, dịch cache hit, lỗi adapter và đóng khi có việc. Kiểm chứng wheel cài ngoài repo vẫn ghi log đến đúng thư mục dữ liệu.
- [ ] Commit `test(diagnostics): verify end-to-end traces and document troubleshooting`. Push và mở PR về `develop` theo `AGENTS.md` sau checkpoint.
