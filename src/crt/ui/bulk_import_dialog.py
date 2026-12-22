"""PySide6 dialog for validating and bulk-importing tab-separated recall tasks."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from crt.models import Task
from crt.services.bulk_import import (
    EXPECTED_COLUMNS,
    BulkImportRow,
    parse_and_validate_tsv,
)
from crt.services.task_service import TaskService, TaskServiceError, TaskValidationError


class BulkImportDialog(QDialog):
    """Modal dialog for copy-paste TSV validation, preview, and atomic bulk import."""

    def __init__(
        self,
        task_service: TaskService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._task_service = task_service
        self._validated_rows: tuple[BulkImportRow, ...] = ()
        self.imported_tasks: list[Task] = []

        self.setWindowTitle("Bulk Import Tasks (TSV)")
        self.resize(960, 620)

        self._build_ui()
        self._connect_signals()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        format_hint = QLabel(
            "Paste tab-separated rows (optional header row):\n"
            + "\t".join(EXPECTED_COLUMNS)
        )
        format_hint.setWordWrap(True)
        root.addWidget(format_hint)

        self.paste_input = QPlainTextEdit()
        self.paste_input.setObjectName("bulkPasteInput")
        self.paste_input.setPlaceholderText(
            "DSA\tGraphs\tBFS\tSRC\tBFS Shortest Path\t"
            "Explain BFS unweighted shortest path.\t12\tProves queue monotonicity."
        )
        self.paste_input.setMinimumHeight(150)
        root.addWidget(self.paste_input, stretch=1)

        validate_row = QHBoxLayout()
        self.validate_button = QPushButton("Validate")
        self.status_label = QLabel("Paste TSV rows and click Validate.")
        self.status_label.setObjectName("bulkImportStatusLabel")
        self.status_label.setWordWrap(True)
        validate_row.addWidget(self.validate_button)
        validate_row.addWidget(self.status_label, stretch=1)
        root.addLayout(validate_row)

        self.errors_view = QPlainTextEdit()
        self.errors_view.setObjectName("bulkErrorsView")
        self.errors_view.setReadOnly(True)
        self.errors_view.setMaximumHeight(110)
        self.errors_view.setVisible(False)
        root.addWidget(self.errors_view)

        root.addWidget(QLabel("Preview:"))
        self.preview_table = QTableWidget(0, len(EXPECTED_COLUMNS))
        self.preview_table.setHorizontalHeaderLabels(list(EXPECTED_COLUMNS))
        self.preview_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.preview_table.verticalHeader().setVisible(False)
        header = self.preview_table.horizontalHeader()
        for idx in range(len(EXPECTED_COLUMNS)):
            mode = (
                QHeaderView.ResizeMode.ResizeToContents
                if idx in (3, 6)
                else QHeaderView.ResizeMode.Stretch
            )
            header.setSectionResizeMode(idx, mode)
        root.addWidget(self.preview_table, stretch=1)

        button_row = QHBoxLayout()
        button_row.addStretch(1)
        self.import_button = QPushButton("Import All")
        self.import_button.setEnabled(False)
        self.cancel_button = QPushButton("Cancel")
        button_row.addWidget(self.import_button)
        button_row.addWidget(self.cancel_button)
        root.addLayout(button_row)

    def _connect_signals(self) -> None:
        self.paste_input.textChanged.connect(self._on_input_changed)
        self.validate_button.clicked.connect(self._on_validate)
        self.import_button.clicked.connect(self._on_import_all)
        self.cancel_button.clicked.connect(self.reject)

    def _on_input_changed(self) -> None:
        # Any edit invalidates prior validation until re-validated.
        self._validated_rows = ()
        self.import_button.setEnabled(False)

    def _on_validate(self) -> None:
        result = parse_and_validate_tsv(self.paste_input.toPlainText())
        self._populate_preview(result.rows)

        if result.errors:
            self._validated_rows = ()
            self.import_button.setEnabled(False)
            self.errors_view.setPlainText(
                "\n".join(error.format_message() for error in result.errors)
            )
            self.errors_view.setVisible(True)
            self._show_status(
                f"Validation failed with {len(result.errors)} error(s). "
                "Fix all errors before importing.",
                is_error=True,
            )
            return

        self._validated_rows = result.rows
        self.errors_view.clear()
        self.errors_view.setVisible(False)
        self.import_button.setEnabled(result.is_valid)
        header_note = " (header skipped)" if result.has_header else ""
        self._show_status(
            f"Validated {len(result.rows)} row(s){header_note}. Ready to import.",
            is_error=False,
        )

    def _populate_preview(self, rows: tuple[BulkImportRow, ...]) -> None:
        self.preview_table.setRowCount(len(rows))
        for row_idx, row in enumerate(rows):
            values = [
                row.domain,
                row.topic,
                row.concept,
                row.task_type.value,
                row.title,
                row.prompt,
                str(row.expected_minutes),
                row.success_criteria,
            ]
            for col_idx, value in enumerate(values):
                self.preview_table.setItem(row_idx, col_idx, QTableWidgetItem(value))

    def _on_import_all(self) -> None:
        if not self._validated_rows:
            self._show_status("Validate the pasted rows before importing.", is_error=True)
            return

        self.import_button.setEnabled(False)
        try:
            self.imported_tasks = self._task_service.bulk_import_tasks(
                self._validated_rows
            )
        except (TaskValidationError, TaskServiceError) as exc:
            self._show_status(
                f"Import failed and all changes were rolled back: {exc}",
                is_error=True,
            )
            self.import_button.setEnabled(True)
            return
        except Exception:
            self._show_status(
                "An unexpected error occurred; all changes were rolled back.",
                is_error=True,
            )
            self.import_button.setEnabled(True)
            return

        self.accept()

    def _show_status(self, message: str, *, is_error: bool) -> None:
        self.status_label.setText(message)
        color = "#b00020" if is_error else "#1b5e20"
        self.status_label.setStyleSheet(f"color: {color}; font-weight: 500;")
