"""Desktop entry point for launching NelManTrans on a local folder of manga pages."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from nelmantrans.composition.container import AppConfig, AppContainer
from nelmantrans.presentation.reader.intents import LoadChapterIntent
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
    args = parser.parse_args(argv)

    app = QApplication(sys.argv)
    invoker = QtUiInvoker()
    container = AppContainer(AppConfig(), ui_invoker=invoker.invoke)
    window = ReaderWindow(container.reader_store)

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
        window.close()
        container.close()


if __name__ == "__main__":
    raise SystemExit(main())
