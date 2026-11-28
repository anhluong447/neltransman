"""Desktop entry point wiring ReaderWindow and LocalBridgeServer."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from nelmantrans.composition.container import AppConfig, AppContainer
from nelmantrans.infrastructure.bridge import LocalBridgeServer
from nelmantrans.presentation.reader.intents import LoadChapterIntent, NavigateToPageIntent
from nelmantrans.presentation.views import QtUiInvoker, ReaderWindow

_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def load_images_from_dir(directory: Path) -> tuple[bytes, ...]:
    files = sorted(
        p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in _IMAGE_EXTS
    )
    return tuple(p.read_bytes() for p in files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NelManTrans Live Manga Reader")
    parser.add_argument("--dir", type=Path, help="Optional local folder of manga page images")
    parser.add_argument(
        "--windowed", action="store_true", help="Start windowed instead of fullscreen"
    )
    parser.add_argument(
        "--no-bridge", action="store_true", help="Disable the local MangaDex HTTP bridge"
    )
    args = parser.parse_args(argv)

    app = QApplication(sys.argv)
    invoker = QtUiInvoker()
    cfg = AppConfig()
    container = AppContainer(cfg, ui_invoker=invoker.invoke)
    window = ReaderWindow(container.reader_store)

    def _on_chapter_sync(
        series_id: str,
        series_title: str,
        chapter_id: str,
        chapter_label: str,
        images: tuple[bytes, ...],
        initial_index: int,
    ) -> None:
        invoker.invoke(
            lambda: container.reader_store.dispatch(
                LoadChapterIntent(
                    series_id=series_id,
                    series_title=series_title,
                    chapter_id=chapter_id,
                    chapter_label=chapter_label,
                    page_images=images,
                    initial_index=initial_index,
                )
            )
        )

    def _on_page_focus(chapter_id: str, page_index: int) -> None:
        def _dispatch_focus() -> None:
            if container.reader_store.state.chapter_id == chapter_id:
                container.reader_store.dispatch(NavigateToPageIntent(page_index))

        invoker.invoke(_dispatch_focus)

    bridge: LocalBridgeServer | None = None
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

    if args.windowed:
        window.show()
    else:
        window.showFullScreen()

    try:
        return app.exec()
    finally:
        if bridge is not None:
            bridge.stop()
        window.close()
        container.close()


if __name__ == "__main__":
    raise SystemExit(main())
