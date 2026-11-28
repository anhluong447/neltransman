"""Desktop entry point launching the Fluent MangaDex Client & Live AI Reader."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from nelmantrans.composition.container import AppConfig, AppContainer
from nelmantrans.infrastructure.bridge import LocalBridgeServer
from nelmantrans.presentation.app.intents import NavigateScreenIntent
from nelmantrans.presentation.app.state import AppScreen
from nelmantrans.presentation.reader.intents import LoadChapterIntent, NavigateToPageIntent
from nelmantrans.presentation.views import MainWindow, QtUiInvoker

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
    args = parser.parse_args(argv)

    qt_args = sys.argv if argv is None else [sys.argv[0], *argv]
    app = QApplication.instance() or QApplication(qt_args)
    invoker = QtUiInvoker()
    cfg = AppConfig()
    container: AppContainer | None = None
    window: MainWindow | None = None
    bridge: LocalBridgeServer | None = None
    try:
        container = AppContainer(cfg, ui_invoker=invoker.invoke)
        window = MainWindow(
            app_store=container.app_store,
            reader_store=container.reader_store,
            cover_fetcher=container.catalog.fetch_image,
            auto_load_initial=not bool(args.dir),
        )

        def _on_chapter_sync(
            series_id: str,
            series_title: str,
            chapter_id: str,
            chapter_label: str,
            images: tuple[bytes, ...],
            initial_index: int,
        ) -> None:
            def _apply() -> None:
                assert container is not None
                container.reader_store.dispatch(
                    LoadChapterIntent(
                        series_id=series_id,
                        series_title=series_title,
                        chapter_id=chapter_id,
                        chapter_label=chapter_label,
                        page_images=images,
                        initial_index=initial_index,
                    )
                )
                container.app_store.dispatch(NavigateScreenIntent(AppScreen.READER))

            invoker.invoke(_apply)

        def _on_page_focus(chapter_id: str, page_index: int) -> None:
            def _dispatch_focus() -> None:
                assert container is not None
                if container.reader_store.state.chapter_id == chapter_id:
                    container.reader_store.dispatch(NavigateToPageIntent(page_index))

            invoker.invoke(_dispatch_focus)

        if not args.no_bridge:
            bridge = LocalBridgeServer(
                on_chapter_sync=_on_chapter_sync,
                on_page_focus=_on_page_focus,
                host=cfg.bridge_host,
                port=cfg.bridge_port,
            )
            bridge.start()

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

        return app.exec()
    finally:
        if bridge is not None:
            bridge.stop()
        if window is not None:
            window.close()
        if container is not None:
            container.close()


if __name__ == "__main__":
    raise SystemExit(main())
