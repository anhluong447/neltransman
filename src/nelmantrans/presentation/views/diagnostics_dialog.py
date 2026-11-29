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
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import SubtitleLabel, TitleLabel

from nelmantrans.presentation.diagnostics import DiagnosticsSource, LogRow
from nelmantrans.presentation.theme import ThemePalette, style_with_palette

_LEVEL_NAMES = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def _diagnostics_style(palette: ThemePalette) -> str:
    return (
        f"#diagnosticsDialog {{ background-color: {palette.canvas_bg}; }}"
        f"QWidget {{ color: {palette.text_primary}; font-family: 'Segoe UI', sans-serif; }}"
        f"#diagnosticsPanel {{ background-color: {palette.card_bg}; "
        f"border: 1px solid {palette.border_subtle}; border-radius: 14px; }}"
        f"#diagnosticsStatus {{ color: {palette.text_secondary}; }}"
        "QLineEdit, QComboBox, QPushButton, QPlainTextEdit, QTableWidget, "
        "QAbstractItemView { "
        f"background-color: {palette.card_bg}; "
        f"border: 1px solid {palette.border_subtle}; "
        f"selection-color: {palette.on_accent}; selection-background-color: {palette.accent}; }}"
        f"QTableWidget {{ alternate-background-color: {palette.elevated_bg}; border-radius: 8px; }}"
        f"QHeaderView::section {{ background: {palette.elevated_bg}; padding: 7px 9px; "
        f"font-weight: 600; border: 0; border-bottom: 1px solid {palette.border_subtle}; }}"
        "QLineEdit, QComboBox, QPushButton { padding: 6px 9px; border-radius: 7px; }"
        f"QLineEdit:focus, QComboBox:focus, QPushButton:focus {{ border-color: {palette.accent}; }}"
        f"QPushButton:hover {{ background-color: {palette.elevated_bg}; }}"
        f"#exportDiagnostics {{ background-color: {palette.accent}; color: {palette.on_accent}; }}"
        f"#exportDiagnostics:disabled {{ background-color: {palette.elevated_bg}; "
        f"color: {palette.text_muted}; }}"
        "QPlainTextEdit { font-family: 'Cascadia Mono', 'Consolas', monospace; "
        "border-radius: 8px; padding: 7px; }"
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
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)
        heading = QHBoxLayout()
        headings = QVBoxLayout()
        headings.setSpacing(2)
        headings.addWidget(TitleLabel("Chẩn đoán", self))
        self.status = QLabel()
        self.status.setObjectName("diagnosticsStatus")
        headings.addWidget(self.status)
        heading.addLayout(headings, 1)
        self._export_status = QLabel()
        heading.addWidget(self._export_status)
        self._export_button = QPushButton("Xuất ZIP…")
        self._export_button.setObjectName("exportDiagnostics")
        self._export_button.clicked.connect(self._start_export)
        heading.addWidget(self._export_button)
        layout.addLayout(heading)

        panel = QFrame(self)
        panel.setObjectName("diagnosticsPanel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(14, 14, 14, 14)
        panel_layout.setSpacing(10)
        layout.addWidget(panel, 1)

        controls = QHBoxLayout()
        self.search = QLineEdit(placeholderText="Tìm sự kiện, nội dung hoặc mã truy vết")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("Tìm nhật ký")
        self.component = QLineEdit(placeholderText="Thành phần")
        self.component.setClearButtonEnabled(True)
        self.component.setAccessibleName("Lọc theo thành phần")
        self.minimum = QComboBox()
        self.minimum.addItems(("Mọi mức", *_LEVEL_NAMES))
        self.minimum.setAccessibleName("Mức log tối thiểu để hiển thị")
        self.capture = QComboBox()
        self.capture.addItems(_LEVEL_NAMES[:4])
        self.capture.setCurrentText(status()[0])
        self.pause = QCheckBox("Tạm dừng cuộn")
        controls.addWidget(self.search, 3)
        controls.addWidget(self.component, 1)
        controls.addWidget(self.minimum)
        controls.addWidget(self.pause)
        panel_layout.addLayout(controls)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("UTC", "Mức", "Thành phần", "Mã truy vết", "Sự kiện"))
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(29)
        table_header = self.table.horizontalHeader()
        table_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table_header.setStretchLastSection(True)
        for index, width in enumerate((180, 75, 120, 145)):
            self.table.setColumnWidth(index, width)
        panel_layout.addWidget(self.table, 3)

        details_heading = QHBoxLayout()
        details_heading.addWidget(SubtitleLabel("Nội dung sự kiện", panel), 1)
        self._copy_button = QPushButton("Sao chép mã truy vết")
        self._copy_button.setEnabled(False)
        self._copy_button.clicked.connect(self._copy_trace)
        details_heading.addWidget(self._copy_button)
        panel_layout.addLayout(details_heading)
        self.details = QPlainTextEdit(readOnly=True)
        self.details.setAccessibleName("Nội dung sự kiện được chọn")
        panel_layout.addWidget(self.details, 1)

        buttons = QHBoxLayout()
        capture_label = QLabel("Mức thu")
        capture_label.setBuddy(self.capture)
        self.capture.setAccessibleName("Mức log đang thu")
        buttons.addWidget(capture_label)
        buttons.addWidget(self.capture)
        buttons.addStretch(1)
        folder_button = QPushButton("Mở thư mục log")
        folder_button.clicked.connect(open_log_dir)
        buttons.addWidget(folder_button)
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
        self._copy_button.setEnabled(
            row is not None and bool(row.context.get("trace_id") or row.context.get("request_id"))
        )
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
            trace_id = row.context.get("trace_id") or row.context.get("request_id", "")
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
