"""Live diagnostics view with bounded rendering and local export."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QThreadPool, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from nelmantrans.presentation.diagnostics import DiagnosticsSource, LogRow
from nelmantrans.presentation.theme import ThemePalette, style_with_palette

_LEVEL_NAMES = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def _diagnostics_style(palette: ThemePalette) -> str:
    return (
        f"#diagnosticsDialog {{ background-color: {palette.canvas_bg}; }}"
        f"QWidget {{ color: {palette.text_primary}; }}"
        "QLineEdit, QComboBox, QPushButton, QPlainTextEdit, QTableWidget, "
        "QAbstractItemView, QHeaderView::section { "
        f"background-color: {palette.card_bg}; "
        f"border: 1px solid {palette.border_subtle}; "
        f"selection-color: {palette.on_accent}; selection-background-color: {palette.accent}; }}"
        "QLineEdit, QComboBox, QPushButton { padding: 4px 7px; border-radius: 5px; }"
        f"QPushButton:hover {{ background-color: {palette.elevated_bg}; }}"
    )


class DiagnosticsDialog(QDialog):
    _export_finished = Signal(bool)

    def __init__(
        self,
        read_since: DiagnosticsSource,
        set_level: Callable[[str], None],
        open_log_dir: Callable[[], None],
        export: Callable[[Path], Path],
        status: Callable[[], tuple[str, bool]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("diagnosticsDialog")
        style_with_palette(self, _diagnostics_style)
        self.setWindowTitle("Chẩn đoán NelManTrans")
        self.resize(1000, 620)
        self._read_since, self._set_level = read_since, set_level
        self._export, self._get_status = export, status
        self._cursor = self._missed = 0
        self._rows: deque[LogRow] = deque(maxlen=2000)
        self._visible: list[LogRow] = []

        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.search = QLineEdit(placeholderText="Tìm sự kiện, nội dung hoặc mã truy vết")
        self.component = QLineEdit(placeholderText="Thành phần")
        self.minimum = QComboBox()
        self.minimum.addItems(("Mọi mức", *_LEVEL_NAMES))
        self.capture = QComboBox()
        self.capture.addItems(_LEVEL_NAMES[:4])
        self.capture.setCurrentText(status()[0])
        self.pause = QCheckBox("Tạm dừng cuộn")
        for widget in (self.search, self.component, self.minimum, self.capture, self.pause):
            controls.addWidget(widget)
        self.capture.setToolTip("Mức log đang thu")
        controls.addWidget(QLabel("Mức thu"))
        layout.addLayout(controls)
        self.status = QLabel()
        layout.addWidget(self.status)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("UTC", "Mức", "Thành phần", "Mã truy vết", "Sự kiện"))
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 3)
        self.details = QPlainTextEdit(readOnly=True)
        layout.addWidget(self.details, 1)

        buttons = QHBoxLayout()
        for text, callback in (
            ("Sao chép mã", self._copy_trace),
            ("Mở thư mục log", open_log_dir),
            ("Xuất ZIP…", self._start_export),
        ):
            button = QPushButton(text)
            button.clicked.connect(callback)
            buttons.addWidget(button)
            if callback == self._start_export:
                self._export_button = button
        self._export_status = QLabel()
        buttons.addWidget(self._export_status)
        layout.addLayout(buttons)

        self.table.itemSelectionChanged.connect(self._show_details)
        self.search.textChanged.connect(self._rebuild)
        self.component.textChanged.connect(self._rebuild)
        self.minimum.currentTextChanged.connect(self._rebuild)
        self.capture.currentTextChanged.connect(self._set_level)
        self._export_finished.connect(self._finish_export)
        self._timer = QTimer(self, interval=100)
        self._timer.timeout.connect(self._poll)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._poll()
        self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def _poll(self) -> None:
        batch = self._read_since(self._cursor, limit=200)
        self._cursor, self._missed = batch.next_seq, self._missed + batch.dropped
        if batch.records:
            overflow = max(0, len(self._rows) + len(batch.records) - (self._rows.maxlen or 2000))
            for _ in range(overflow):
                removed = self._rows.popleft()
                if self._visible and self._visible[0] is removed:
                    self._visible.pop(0)
                    self.table.removeRow(0)
            self._rows.extend(batch.records)
            self._append_matching(batch.records)
            if not self.pause.isChecked():
                self.table.scrollToBottom()
        level, file_available = self._get_status()
        file_label = "File hoạt động" if file_available else "File log không ghi được"
        self.status.setText(f"Đang thu {level} · {file_label} · Bỏ lỡ {self._missed} dòng")

    def _rebuild(self) -> None:
        self._visible.clear()
        self.table.setRowCount(0)
        self._append_matching(tuple(self._rows))
        self._show_details()

    def _append_matching(self, rows: tuple[LogRow, ...]) -> None:
        query = self.search.text().strip().casefold()
        component = self.component.text().strip().casefold()
        selected = self.minimum.currentText()
        minimum = _LEVEL_NAMES.index(selected) if selected in _LEVEL_NAMES else 0
        for row in rows:
            rank = _LEVEL_NAMES.index(row.level) if row.level in _LEVEL_NAMES else 0
            trace_id = str(row.context.get("trace_id", ""))
            search = f"{row.event} {row.message} {trace_id} {row.context}".casefold()
            if rank < minimum or component not in row.component.casefold() or query not in search:
                continue
            position = self.table.rowCount()
            self.table.insertRow(position)
            self._visible.append(row)
            for column, value in enumerate(
                (row.ts, row.level, row.component, trace_id, row.event)
            ):
                self.table.setItem(position, column, QTableWidgetItem(value))

    def _selected_row(self) -> LogRow | None:
        index = self.table.currentRow()
        return self._visible[index] if 0 <= index < len(self._visible) else None

    def _show_details(self) -> None:
        row = self._selected_row()
        if row is None:
            self.details.clear()
            return
        lines = [row.message, *(f"{key} = {value}" for key, value in row.context.items())]
        for error in row.errors:
            lines.append(str(error.get("type", "Exception")))
            lines.extend(str(frame) for frame in error.get("frames", ()))
        self.details.setPlainText("\n".join(lines))

    def _copy_trace(self) -> None:
        if (row := self._selected_row()) is not None:
            trace_id = row.context.get("trace_id", row.context.get("request_id", ""))
            QApplication.clipboard().setText(str(trace_id))

    def _start_export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Xuất gói chẩn đoán", "nelmantrans-diagnostics.zip", "ZIP (*.zip)"
        )
        if not path:
            return
        self._export_button.setEnabled(False)
        self._export_status.setText("Đang xuất…")

        def work() -> None:
            try:
                self._export(Path(path))
            except (OSError, RuntimeError, ValueError):
                self._export_finished.emit(False)
            else:
                self._export_finished.emit(True)

        QThreadPool.globalInstance().start(work)

    def _finish_export(self, ok: bool) -> None:
        self._export_button.setEnabled(True)
        self._export_status.setText("Đã xuất ZIP" if ok else "Không xuất được ZIP")
