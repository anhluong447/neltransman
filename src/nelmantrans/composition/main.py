"""Desktop entry point launching the Fluent MangaDex Client & Live AI Reader."""

from __future__ import annotations

import argparse
import logging
import re
import shutil
import sys
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter

from nelmantrans import __version__
from nelmantrans.application.diagnostic_context import (
    bind_diagnostic_context,
    get_diagnostic_context,
    log_event,
)
from nelmantrans.composition.paths import resolve_default_data_dir
from nelmantrans.infrastructure.diagnostics import DiagnosticsRuntime, start_diagnostics

_LOG = logging.getLogger(__name__)
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
_NAT_CHUNK_RE = re.compile(r"(\d+)")


def _natural_sort_key(path: Path) -> tuple[tuple[int, int | str], ...]:
    parts = _NAT_CHUNK_RE.split(path.stem)
    key: list[tuple[int, int | str]] = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            key.append((0, int(part)))
        else:
            key.append((1, part.casefold()))
    key.append((1, path.suffix.casefold()))
    return tuple(key)


def load_images_from_dir(directory: Path) -> tuple[bytes, ...]:
    files = sorted(
        (p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in _IMAGE_EXTS),
        key=_natural_sort_key,
    )
    return tuple(p.read_bytes() for p in files)


def configure_diagnostics(args: argparse.Namespace) -> DiagnosticsRuntime:
    log_dir = args.log_dir or resolve_default_data_dir() / "logs"
    return start_diagnostics(log_dir, args.log_level, context_provider=get_diagnostic_context)


@contextmanager
def _python_exception_hooks() -> Iterator[None]:
    previous = sys.excepthook, threading.excepthook, sys.unraisablehook

    def main_error(exc_type, exc, traceback) -> None:
        _LOG.error(
            "Uncaught application error", extra={"event": "runtime.unhandled_exception"},
            exc_info=(exc_type, exc, traceback),
        )

    def thread_error(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is not SystemExit:
            _LOG.error(
                "Uncaught worker error", extra={"event": "runtime.worker_exception"},
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )

    def unraisable(args) -> None:
        _LOG.error(
            "Unraisable runtime error", extra={"event": "runtime.unraisable_exception"},
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook, threading.excepthook, sys.unraisablehook = main_error, thread_error, unraisable
    try:
        yield
    finally:
        sys.excepthook, threading.excepthook, sys.unraisablehook = previous


class _ShutdownError(ExceptionGroup):
    """One or more desktop components failed to close."""


def _close_components(components: tuple[tuple[str, Callable[[], object] | None], ...]) -> None:
    failures: list[Exception] = []
    for name, close in components:
        if close is None:
            continue
        started = perf_counter()
        try:
            close()
        except Exception as exc:
            failures.append(exc)
            log_event(
                _LOG, "shutdown.component_failed", level=logging.ERROR, exc_info=True,
                component_name=name, duration_ms=round((perf_counter() - started) * 1000, 2),
            )
        else:
            log_event(
                _LOG, "shutdown.component_closed", level=logging.INFO,
                component_name=name, duration_ms=round((perf_counter() - started) * 1000, 2),
            )
    if failures:
        raise _ShutdownError("Desktop cleanup failed", failures)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NelManTrans MangaDex AI Reader")
    parser.add_argument("--dir", type=Path, help="Optional local folder of manga page images")
    parser.add_argument(
        "--windowed", action="store_true", help="Start windowed (default in Fluent shell)"
    )
    parser.add_argument(
        "--fullscreen", action="store_true", help="Start maximized/fullscreen"
    )
    parser.add_argument(
        "--no-bridge", action="store_true", help="Disable the optional local HTTP bridge"
    )
    parser.add_argument(
        "--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO",
        help="Diagnostic verbosity (default INFO)",
    )
    parser.add_argument("--log-dir", type=Path, help="Override the diagnostics directory")
    args = parser.parse_args(argv)
    with configure_diagnostics(args) as diagnostics, _python_exception_hooks():
        log_event(
            _LOG, "startup.begin", level=logging.INFO, app_version=__version__,
            python_version=".".join(map(str, sys.version_info[:3])), platform=sys.platform,
            bridge_enabled=not args.no_bridge, level_name=args.log_level,
        )
        try:
            return _run_app(args, argv, diagnostics)
        except KeyboardInterrupt:
            log_event(_LOG, "shutdown.interrupted", level=logging.WARNING)
            return 130
        except _ShutdownError:
            log_event(_LOG, "shutdown.failed", level=logging.ERROR, exc_info=True)
            return 1
        except Exception:
            log_event(_LOG, "startup.failed", level=logging.ERROR, exc_info=True)
            return 1


def _run_app(
    args: argparse.Namespace, argv: list[str] | None, diagnostics: DiagnosticsRuntime
) -> int:
    from PySide6.QtCore import QtMsgType, qInstallMessageHandler

    def qt_message(kind, context, message) -> None:
        levels = {
            QtMsgType.QtWarningMsg: logging.WARNING,
            QtMsgType.QtCriticalMsg: logging.ERROR,
            QtMsgType.QtFatalMsg: logging.CRITICAL,
        }
        if (level := levels.get(kind)) is not None:
            log_event(_LOG, "runtime.qt_message", level=level, reason=kind.name)
            if kind == QtMsgType.QtFatalMsg:
                diagnostics.flush(0.25)

    previous = qInstallMessageHandler(qt_message)
    try:
        return _run_desktop(args, argv, diagnostics)
    finally:
        qInstallMessageHandler(previous)


def _run_desktop(
    args: argparse.Namespace, argv: list[str] | None, diagnostics: DiagnosticsRuntime
) -> int:
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QApplication

    from nelmantrans.composition.container import (
        AppConfig,
        AppContainer,
        resolve_or_create_bridge_token,
    )
    from nelmantrans.domain.catalog_models import ChapterInfo, MangaSeries
    from nelmantrans.infrastructure.bridge.http_server import BridgeStartError, LocalBridgeServer
    from nelmantrans.infrastructure.diagnostics.export import export_diagnostics
    from nelmantrans.presentation.app.intents import NavigateScreenIntent, SyncBridgeChapterIntent
    from nelmantrans.presentation.app.state import AppScreen
    from nelmantrans.presentation.reader.intents import LoadChapterIntent, NavigateToPageIntent
    from nelmantrans.presentation.views import MainWindow, QtUiInvoker
    from nelmantrans.presentation.views.diagnostics_dialog import DiagnosticsDialog

    qt_args = sys.argv if argv is None else [sys.argv[0], *argv]
    app = QApplication.instance() or QApplication(qt_args)
    invoker = QtUiInvoker()
    cfg = AppConfig()
    model_present = cfg.detector_model_path.exists()
    cli_present = shutil.which("agy") is not None
    log_event(
        _LOG, "startup.dependencies", level=logging.INFO,
        model_present=model_present, cli_present=cli_present,
    )
    container: AppContainer | None = None
    window: MainWindow | None = None
    bridge: LocalBridgeServer | None = None
    local_tasks = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local_maintenance")
    try:
        container = AppContainer(cfg, ui_invoker=invoker.invoke)
        window = MainWindow(
            app_store=container.app_store,
            reader_store=container.reader_store,
            cover_fetcher=container.catalog.fetch_image,
            auto_load_initial=not bool(args.dir),
        )
        window.attach_diagnostics(DiagnosticsDialog(
            diagnostics.read_since,
            diagnostics.set_level,
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(diagnostics.session_dir))),
            lambda path: export_diagnostics(
                diagnostics, path, model_present=model_present, cli_present=cli_present,
            ),
            lambda: (diagnostics.level, diagnostics.file_available),
        ))

        def update_cover_cache(clear: bool) -> None:
            assert container is not None and window is not None
            settings = window.settings_interface
            if not settings.cover_cache_btn.isEnabled():
                return
            settings.cover_cache_btn.setEnabled(False)

            def update_in_background() -> None:
                size = None
                try:
                    if clear:
                        container.catalog.clear_cover_cache()
                    size = container.catalog.cover_cache_bytes()
                except OSError:
                    log_event(
                        _LOG, "catalog.cover_cache.failed", level=logging.WARNING, exc_info=True,
                    )
                invoker.invoke(lambda: settings.set_cover_cache_size(size))

            local_tasks.submit(update_in_background)

        window.settings_interface.set_cover_cache_action(update_cover_cache)
        window.reader_view.set_font_selector(
            container.get_font_options(),
            container.active_font_id,
            lambda fid: container.set_active_font(
                fid, on_updated=window.reader_view.refresh_rendered_pages
            ),
        )

        def _on_chapter_sync(
            series_id: str,
            series_title: str,
            chapter_id: str,
            chapter_label: str,
            images: tuple[bytes, ...],
            initial_index: int,
            source_language: str = "auto",
            original_language: str = "",
            request_id: str = "",
        ) -> None:
            def _apply() -> None:
                assert container is not None
                orig_lang = original_language or (
                    "ja" if source_language == "auto" else source_language
                )
                series = MangaSeries(
                    series_id=series_id,
                    title=series_title,
                    original_language=orig_lang,
                )
                ch_num = chapter_label.removeprefix("Ch.").strip()
                chapter = ChapterInfo(
                    chapter_id=chapter_id,
                    series_id=series_id,
                    chapter_number=ch_num,
                    title="",
                    language=source_language or "auto",
                    pages_count=len(images),
                )
                with bind_diagnostic_context(request_id=request_id, trace_id=request_id):
                    container.app_store.dispatch(
                        SyncBridgeChapterIntent(
                            series=series,
                            chapter=chapter,
                            chapters=(chapter,),
                            page_images=images,
                            initial_index=initial_index,
                        )
                    )

            invoker.invoke(_apply)

        def _on_page_focus(chapter_id: str, page_index: int) -> None:
            def _dispatch_focus() -> None:
                assert container is not None
                if container.reader_store.state.chapter_id == chapter_id:
                    container.reader_store.dispatch(NavigateToPageIntent(page_index))

            invoker.invoke(_dispatch_focus)

        if not args.no_bridge:
            token = resolve_or_create_bridge_token(cfg.work_dir)

            def start_bridge() -> LocalBridgeServer:
                server = LocalBridgeServer(
                    on_chapter_sync=_on_chapter_sync,
                    on_page_focus=_on_page_focus,
                    on_chapter_sync_traced=_on_chapter_sync,
                    host=cfg.bridge_host,
                    port=cfg.bridge_port,
                    auth_token=token,
                )
                try:
                    server.start()
                except BridgeStartError:
                    server.stop()
                    raise
                log_event(_LOG, "bridge.listening", level=logging.INFO)
                return server

            try:
                bridge = start_bridge()
            except BridgeStartError as exc:
                log_event(_LOG, "bridge.bind_failed", level=logging.WARNING, exc_info=True)
                window.show_banner("warning", "Local Bridge", f"Không thể bật Local Bridge: {exc}")

            def toggle_bridge() -> None:
                assert window is not None
                window.settings_interface.set_bridge_busy(True)

                def toggle_in_background() -> None:
                    nonlocal bridge
                    error = ""
                    try:
                        if bridge is None:
                            bridge = start_bridge()
                        else:
                            bridge.stop()
                            bridge = None
                    except Exception as exc:
                        log_event(
                            _LOG, "bridge.toggle_failed", level=logging.WARNING, exc_info=True,
                        )
                        error = str(exc)

                    def show_result() -> None:
                        assert window is not None
                        window.set_bridge_status(bridge.url if bridge is not None else None)
                        window.settings_interface.set_bridge_busy(False)
                        if error:
                            window.show_banner("warning", "Local Bridge", error)

                    invoker.invoke(show_result)

                local_tasks.submit(toggle_in_background)

            window.settings_interface.set_bridge_toggle(toggle_bridge)
        window.set_bridge_status(bridge.url if bridge is not None else None)

        masked_keys = container.gemini_translator.rotator.masked_keys
        if masked_keys:
            preview = ", ".join(masked_keys[:2])
            if len(masked_keys) > 2:
                preview += f" (+{len(masked_keys) - 2})"
            window.settings_interface.set_gemini_status(
                f"{len(masked_keys)} key ({container.gemini_env.source}) · {preview}"
            )
        else:
            window.settings_interface.set_gemini_status("Chưa có GEMINI_API_KEYS trong .env")

        def test_gemini_connection() -> None:
            assert window is not None
            window.settings_interface.set_gemini_test_busy(True)

            def _probe() -> None:
                try:
                    probes = container.gemini_translator.test_connection()
                except Exception as exc:
                    probes = ()
                    err_msg = str(exc)
                else:
                    err_msg = ""

                def _show() -> None:
                    assert window is not None
                    window.settings_interface.set_gemini_test_busy(False)
                    if err_msg:
                        window.show_banner("warning", "Gemini API", err_msg)
                        return
                    if not probes:
                        window.show_banner(
                            "warning", "Gemini API", "Chưa cấu hình GEMINI_API_KEYS trong .env."
                        )
                        return
                    ok_probes = [p for p in probes if p.ok]
                    if ok_probes:
                        first = ok_probes[0]
                        window.settings_interface.set_gemini_status(
                            f"{len(ok_probes)}/{len(probes)} key sẵn sàng · "
                            f"{first.model_used} ({first.latency_ms:.0f} ms)"
                        )
                        window.show_banner(
                            "info",
                            "Gemini API",
                            f"Kết nối thành công {len(ok_probes)}/{len(probes)} key "
                            f"({first.masked_key} · {first.model_used}).",
                        )
                    else:
                        summary = "; ".join(f"{p.masked_key}: {p.error}" for p in probes[:2])
                        window.show_banner("warning", "Gemini API", f"Thất bại: {summary}")

                invoker.invoke(_show)

            local_tasks.submit(_probe)

        if masked_keys:
            window.settings_interface.set_gemini_test_action(test_gemini_connection)

        if not model_present:
            log_event(_LOG, "startup.model_missing", level=logging.WARNING)
            window.show_banner(
                "warning",
                "Thiếu model nhận diện chữ",
                f"Không tìm thấy ONNX model tại {cfg.detector_model_path}. "
                "Đặt comictextdetector.pt.onnx vào đó hoặc đặt biến môi trường "
                "NELMANTRANS_MODEL_PATH.",
            )
        if not cli_present:
            log_event(_LOG, "startup.cli_missing", level=logging.WARNING)
            window.show_banner(
                "warning",
                "Thiếu Antigravity CLI (agy)",
                "Không tìm thấy lệnh 'agy' trên PATH. Cần cài agy để dịch trang live.",
            )

        if args.dir and args.dir.is_dir():
            images = load_images_from_dir(args.dir)
            if images:
                container.reader_store.dispatch(
                    LoadChapterIntent(
                        series_id=args.dir.parent.name or "local",
                        series_title=args.dir.parent.name or "Local Manga",
                        chapter_id=args.dir.name,
                        chapter_label=args.dir.name,
                        page_images=images,
                    )
                )
                container.app_store.dispatch(NavigateScreenIntent(AppScreen.READER))

        if args.fullscreen:
            window.showFullScreen()
        else:
            window.show()

        log_event(_LOG, "startup.ready", level=logging.INFO)
        result = app.exec()
        log_event(_LOG, "shutdown.event_loop_exited", level=logging.INFO, exit_code=result)
        return result
    finally:
        _close_components((
            ("local_maintenance", local_tasks.shutdown),
            ("bridge", lambda: bridge.stop() if bridge is not None else None),
            ("window", window.close if window is not None else None),
            ("container", container.close if container is not None else None),
        ))


if __name__ == "__main__":
    raise SystemExit(main())
