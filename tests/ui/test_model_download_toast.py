"""Floating progress toast for the first-run model download."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget


def test_toast_shows_percent_and_megabytes(qtbot) -> None:
    from nelmantrans.presentation.views.model_download_toast import ModelDownloadToast

    host = QWidget()
    host.resize(900, 600)
    qtbot.addWidget(host)
    toast = ModelDownloadToast(host)

    toast.set_progress(47_334_878, 94_669_756)
    assert toast.content_text == "50% · 45/90 MB"

    toast.set_progress(0, 0)
    assert toast.content_text == "0%"


def test_toast_finish_marks_done(qtbot) -> None:
    from nelmantrans.presentation.views.model_download_toast import ModelDownloadToast

    host = QWidget()
    qtbot.addWidget(host)
    toast = ModelDownloadToast(host)
    toast.finish()
    assert toast.content_text == "Đã tải xong, sẵn sàng dịch."


def test_toast_stays_inside_parent_after_resize(qtbot) -> None:
    from nelmantrans.presentation.views.model_download_toast import ModelDownloadToast

    host = QWidget()
    host.resize(1600, 900)
    qtbot.addWidget(host)
    host.show()
    qtbot.waitExposed(host)
    toast = ModelDownloadToast(host)
    toast.show()
    host.resize(1000, 700)
    qtbot.waitUntil(lambda: toast.widget.geometry().right() <= host.width())
