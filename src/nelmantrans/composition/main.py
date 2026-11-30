"""Desktop entry point launching the Fluent MangaDex Client & Live AI Reader."""

from __future__ import annotations

import argparse
import logging
import os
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
    parser = argparse.ArgumentParser(description="NelManTrans AI manga reader")
    parser.add_argument("--dir", type=Path, help="Optional local folder of manga page images")
    parser.add_argument(
        "--windowed", action="store_true", help="Start windowed (default in Fluent shell)"
    )
    parser.add_argument(
        "--fullscreen", action="store_true", help="Start maximized/fullscreen"
    )
    parser.add_argument(
        "--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO",
        help="Diagnostic verbosity (default INFO)",
    )
    parser.add_argument("--log-dir", type=Path, help="Override the diagnostics directory")
    parser.add_argument(
        "--self-check", action="store_true",
        help="Verify the installation headlessly and exit (0 = healthy)",
    )
    args = parser.parse_args(argv)
    with configure_diagnostics(args) as diagnostics, _python_exception_hooks():
        log_event(
            _LOG, "startup.begin", level=logging.INFO, app_version=__version__,
            python_version=".".join(map(str, sys.version_info[:3])), platform=sys.platform,
            level_name=args.log_level,
        )
        try:
            if args.self_check:
                from nelmantrans.composition.self_check import run_self_check

                return 1 if run_self_check() else 0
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
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QApplication

    from nelmantrans.composition.container import AppConfig, AppContainer
    from nelmantrans.composition.env_loader import save_gemini_keys
    from nelmantrans.composition.gemini_setup import (
        gemini_status_text,
        key_save_notice,
        key_target_path,
        probe_status_text,
    )
    from nelmantrans.composition.startup_checks import (
        AGY_MISSING_MESSAGE,
        AGY_MISSING_TITLE,
        startup_warnings,
    )
    from nelmantrans.infrastructure.diagnostics.export import export_diagnostics
    from nelmantrans.infrastructure.model_download import ModelDownloadError, download_model
    from nelmantrans.presentation.app.intents import NavigateScreenIntent
    from nelmantrans.presentation.app.state import AppScreen
    from nelmantrans.presentation.reader.intents import LoadChapterIntent
    from nelmantrans.presentation.views import MainWindow, QtUiInvoker
    from nelmantrans.presentation.views.diagnostics_dialog import DiagnosticsDialog
    from nelmantrans.presentation.views.gemini_setup_dialog import GeminiSetupDialog
    from nelmantrans.presentation.views.model_download_toast import ModelDownloadToast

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
    local_tasks = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local_maintenance")
    download_cancel = threading.Event()
    download_thread: threading.Thread | None = None

    def stop_model_download() -> None:
        download_cancel.set()
        if download_thread is not None:
            download_thread.join(timeout=0.5)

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

        settings_view = window.settings_interface
        gemini = container.gemini_translator

        def refresh_gemini_status() -> None:
            masked = gemini.rotator.masked_keys
            settings_view.set_gemini_status(
                gemini_status_text(masked, container.gemini_env.source)
            )
            settings_view.set_gemini_test_action(test_gemini_connection if masked else None)

        def probe_gemini_in_background() -> None:
            try:
                probes = gemini.test_connection()
            except Exception as exc:
                probes = ()
                err_msg = str(exc)
            else:
                err_msg = ""

            def _show() -> None:
                assert window is not None
                settings_view.set_gemini_test_busy(False)
                if err_msg:
                    window.show_banner("warning", "Gemini API", err_msg)
                    return
                if not probes:
                    window.show_banner("warning", "Gemini API", "Chưa có key Gemini.")
                    return
                ok_probes = [p for p in probes if p.ok]
                if ok_probes:
                    first = ok_probes[0]
                    settings_view.set_gemini_status(probe_status_text(
                        len(ok_probes), len(probes), first.model_used, first.latency_ms,
                        container.gemini_env.source,
                    ))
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

        def test_gemini_connection() -> None:
            settings_view.set_gemini_test_busy(True)
            local_tasks.submit(probe_gemini_in_background)

        def submit_gemini_keys(keys: tuple[str, ...]) -> None:
            settings_view.set_gemini_test_busy(True)
            target = key_target_path(container.gemini_env, cfg.db_path.parent)

            def save_in_background() -> None:
                try:
                    save_gemini_keys(target, keys)
                except OSError as exc:
                    log_event(_LOG, "gemini.keys.save_failed", level=logging.ERROR, exc_info=True)
                    message = f"Không lưu được key vào {target}: {exc.strerror or exc}"

                    def _fail() -> None:
                        assert window is not None
                        refresh_gemini_status()
                        settings_view.set_gemini_test_busy(False)
                        window.show_banner("error", "Gemini API", message)

                    invoker.invoke(_fail)
                    return
                if container.gemini_env.source != "env":
                    gemini.replace_keys(keys)
                log_event(_LOG, "gemini.keys.saved", level=logging.INFO, total=len(keys))
                invoker.invoke(refresh_gemini_status)
                notice = key_save_notice(container.gemini_env.source)
                if notice is not None:
                    invoker.invoke(
                        lambda: window.show_banner("warning", "Gemini API", notice)
                    )
                probe_gemini_in_background()

            local_tasks.submit(save_in_background)

        def open_gemini_setup() -> None:
            GeminiSetupDialog(window, on_submit=submit_gemini_keys).exec()

        settings_view.set_gemini_key_action(open_gemini_setup)
        refresh_gemini_status()

        # A user-supplied NELMANTRANS_MODEL_PATH is never overwritten by the downloader.
        auto_download_model = not model_present and not os.environ.get(
            "NELMANTRANS_MODEL_PATH", ""
        ).strip()
        if not model_present:
            log_event(_LOG, "startup.model_missing", level=logging.WARNING)
        for title, message in startup_warnings(
            backend=container.get_active_backend(),
            model_present=model_present,
            cli_present=cli_present,
            model_path=cfg.detector_model_path,
            model_auto_download=auto_download_model,
        ):
            window.show_banner("warning", title, message)

        def warn_if_agy_missing(backend: str) -> None:
            if backend != "agy_cli" or shutil.which("agy") is not None:
                return
            log_event(_LOG, "settings.backend.cli_missing", level=logging.WARNING)
            invoker.invoke(
                lambda: window.show_banner("warning", AGY_MISSING_TITLE, AGY_MISSING_MESSAGE)
            )

        container.add_backend_listener(warn_if_agy_missing)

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

        if auto_download_model:
            toast = ModelDownloadToast(window)
            toast.show()

            def download_in_background() -> None:
                assert window is not None
                log_event(_LOG, "model.download.started", level=logging.INFO)
                try:
                    download_model(
                        cfg.detector_model_path,
                        on_progress=lambda done, total: invoker.invoke(
                            lambda: toast.set_progress(done, total)
                        ),
                        is_cancelled=download_cancel.is_set,
                    )
                except ModelDownloadError as exc:
                    log_event(
                        _LOG, "model.download.failed", level=logging.WARNING,
                        reason=type(exc).__name__,
                    )
                    if download_cancel.is_set():
                        return
                    message = f"{exc}. Kiểm tra kết nối mạng rồi mở lại ứng dụng để tải lại."

                    def _fail() -> None:
                        assert window is not None
                        toast.close()
                        window.show_banner("error", "Không tải được model nhận diện chữ", message)

                    invoker.invoke(_fail)
                    return
                log_event(_LOG, "model.download.finished", level=logging.INFO)
                invoker.invoke(toast.finish)

            download_thread = threading.Thread(
                target=download_in_background, name="model_download", daemon=True
            )
            download_thread.start()

        if container.get_active_backend() == "ocr_gemini_api" and not gemini.has_keys:
            log_event(_LOG, "startup.gemini_keys_missing", level=logging.INFO)
            QTimer.singleShot(0, open_gemini_setup)

        log_event(_LOG, "startup.ready", level=logging.INFO)
        result = app.exec()
        log_event(_LOG, "shutdown.event_loop_exited", level=logging.INFO, exit_code=result)
        return result
    finally:
        _close_components((
            ("model_download", stop_model_download),
            ("local_maintenance", local_tasks.shutdown),
            ("window", window.close if window is not None else None),
            ("container", container.close if container is not None else None),
        ))


if __name__ == "__main__":
    raise SystemExit(main())
