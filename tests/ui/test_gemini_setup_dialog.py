"""First-run Gemini key dialog: submit is gated on at least one parsed key."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget


def test_dialog_submits_parsed_keys_only_when_present(qtbot) -> None:
    from nelmantrans.presentation.views.gemini_setup_dialog import GeminiSetupDialog

    host = QWidget()
    host.resize(900, 700)
    qtbot.addWidget(host)
    submitted: list[tuple[str, ...]] = []
    dialog = GeminiSetupDialog(host, on_submit=submitted.append)

    assert dialog.yesButton.text() == "Lưu và kiểm tra"
    assert dialog.cancelButton.text() == "Để sau"
    assert not dialog.yesButton.isEnabled()

    dialog.keys_edit.setPlainText("a, b\nb")
    assert dialog.yesButton.isEnabled()

    qtbot.mouseClick(dialog.yesButton, Qt.MouseButton.LeftButton)
    assert submitted == [("a", "b")]


def test_dialog_mentions_ai_studio_and_advanced_agy(qtbot) -> None:
    from nelmantrans.presentation.views.gemini_setup_dialog import GeminiSetupDialog

    host = QWidget()
    host.resize(900, 700)
    qtbot.addWidget(host)
    dialog = GeminiSetupDialog(host, on_submit=lambda keys: None)
    assert "https://aistudio.google.com/apikey" in dialog.body_label.text()
    assert "Antigravity CLI" in dialog.body_label.text()


def test_settings_key_button_runs_injected_action(qtbot) -> None:
    from nelmantrans.presentation.app.reducer import reduce_app
    from nelmantrans.presentation.app.state import AppState
    from nelmantrans.presentation.mvi import Store
    from nelmantrans.presentation.views.settings_interface import SettingsInterface

    view = SettingsInterface(Store(AppState(), reduce_app))
    qtbot.addWidget(view)
    assert view.gemini_key_btn.text() == "Nhập key…"
    assert not view.gemini_key_btn.isEnabled()

    opened: list[bool] = []
    view.set_gemini_key_action(lambda: opened.append(True))
    assert view.gemini_key_btn.isEnabled()
    view.gemini_key_btn.click()
    assert opened == [True]


def test_settings_key_row_stacks_status_above_buttons(qtbot) -> None:
    from nelmantrans.presentation.app.reducer import reduce_app
    from nelmantrans.presentation.app.state import AppState
    from nelmantrans.presentation.mvi import Store
    from nelmantrans.presentation.views.settings_interface import SettingsInterface

    view = SettingsInterface(Store(AppState(), reduce_app))
    qtbot.addWidget(view)
    view.resize(1100, 900)
    view.set_gemini_status("2 key · AIzaFA...67890 · biến môi trường hệ thống ghi đè .env")
    view.show()
    qtbot.waitExposed(view)

    status = view.gemini_status_label
    key_btn = view.gemini_key_btn
    assert key_btn.mapTo(view, key_btn.rect().topLeft()).y() >= status.mapTo(
        view, status.rect().bottomLeft()
    ).y()
