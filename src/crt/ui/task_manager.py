"""Task management page: concept management and SRC/ACR recall task CRUD."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from crt.models import Concept, Task, TaskType
from crt.services.task_service import TaskService, TaskServiceError, TaskValidationError
from crt.ui.bulk_import_dialog import BulkImportDialog

TASK_TYPE_LABELS: dict[TaskType, str] = {
    TaskType.SRC: "SRC — Small Recall Chunk",
    TaskType.ACR: "ACR — Adversarial Cold Recall",
}

STATUS_ALL = "all"
STATUS_ACTIVE = "active"
STATUS_ARCHIVED = "archived"


class TaskManagerPage(QWidget):
    """Manage concepts and create, search, filter, edit, and archive recall tasks."""

    def __init__(
        self,
        task_service: TaskService | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._task_service = task_service
        self._concepts_by_id: dict[int, Concept] = {}
        self._tasks_by_id: dict[int, Task] = {}
        self._editing_task_id: int | None = None

        self._build_ui()
        self._connect_signals()

        if self._task_service is not None:
            self.refresh()
        else:
            self._set_controls_enabled(False)
            self._show_status("Task service is not configured.", is_error=False)

    # ------------------------------------------------------------------ UI construction

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(10)

        header_row = QHBoxLayout()
        heading = QLabel("Tasks")
        heading.setObjectName("pageHeading")
        font = heading.font()
        font.setPointSize(font.pointSize() + 8)
        font.setBold(True)
        heading.setFont(font)
        header_row.addWidget(heading)
        header_row.addStretch(1)

        self.status_label = QLabel("")
        self.status_label.setObjectName("statusLabel")
        self.status_label.setWordWrap(True)
        header_row.addWidget(self.status_label, stretch=2)

        self.open_create_task_button = QPushButton("Create Task")
        self.open_create_task_button.setObjectName("openCreateTaskButton")
        header_row.addWidget(self.open_create_task_button)

        self.bulk_import_button = QPushButton("Bulk Import")
        self.bulk_import_button.setObjectName("bulkImportButton")
        header_row.addWidget(self.bulk_import_button)
        root_layout.addLayout(header_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._build_left_pane())
        form_group = self._build_task_form_group()
        form_group.setVisible(False)
        splitter.addWidget(form_group)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        root_layout.addWidget(splitter, stretch=1)

    def _build_left_pane(self) -> QWidget:
        left_widget = QWidget()
        layout = QVBoxLayout(left_widget)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(10)

        layout.addWidget(self._build_concepts_group(), stretch=0)
        layout.addWidget(self._build_tasks_list_group(), stretch=1)
        return left_widget

    def _build_concepts_group(self) -> QGroupBox:
        group = QGroupBox("Concepts")
        layout = QVBoxLayout(group)
        layout.setSpacing(8)

        form_row = QHBoxLayout()
        self.concept_domain_input = QLineEdit()
        self.concept_domain_input.setPlaceholderText("Domain (e.g. DSA)")
        self.concept_topic_input = QLineEdit()
        self.concept_topic_input.setPlaceholderText("Topic (e.g. Graphs)")
        self.concept_name_input = QLineEdit()
        self.concept_name_input.setPlaceholderText("Concept name (e.g. Dijkstra)")
        self.create_concept_button = QPushButton("Add Concept")

        form_row.addWidget(self.concept_domain_input)
        form_row.addWidget(self.concept_topic_input)
        form_row.addWidget(self.concept_name_input)
        form_row.addWidget(self.create_concept_button)
        layout.addLayout(form_row)

        self.concepts_table = QTableWidget(0, 4)
        self.concepts_table.setHorizontalHeaderLabels(["ID", "Domain", "Topic", "Name"])
        self.concepts_table.setColumnHidden(0, True)
        self.concepts_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.concepts_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.concepts_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.concepts_table.verticalHeader().setVisible(False)
        self.concepts_table.verticalHeader().setDefaultSectionSize(32)
        self.concepts_table.setMaximumHeight(175)
        header = self.concepts_table.horizontalHeader()
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.concepts_table)
        group.setMaximumHeight(260)
        return group

    def _build_tasks_list_group(self) -> QGroupBox:
        group = QGroupBox("Recall Tasks")
        layout = QVBoxLayout(group)
        layout.setSpacing(8)

        filter_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search title, prompt, or concept...")

        self.domain_filter = QComboBox()
        self.topic_filter = QComboBox()

        self.type_filter = QComboBox()
        self.type_filter.addItem("All Types", None)
        for task_type, label in TASK_TYPE_LABELS.items():
            self.type_filter.addItem(label, task_type)

        self.status_filter = QComboBox()
        self.status_filter.addItem("All Statuses", STATUS_ALL)
        self.status_filter.addItem("Active Only", STATUS_ACTIVE)
        self.status_filter.addItem("Archived Only", STATUS_ARCHIVED)

        filter_row.addWidget(self.search_input, stretch=2)
        filter_row.addWidget(self.domain_filter)
        filter_row.addWidget(self.topic_filter)
        filter_row.addWidget(self.type_filter)
        filter_row.addWidget(self.status_filter)
        layout.addLayout(filter_row)

        self.tasks_table = QTableWidget(0, 3)
        self.tasks_table.setHorizontalHeaderLabels(
            ["Code", "Task Type", "Prompt"]
        )
        self.tasks_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tasks_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tasks_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tasks_table.verticalHeader().setVisible(False)
        self.tasks_table.verticalHeader().setDefaultSectionSize(36)
        header = self.tasks_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        self.tasks_table.setColumnWidth(0, 190)
        self.tasks_table.setColumnWidth(1, 100)
        layout.addWidget(self.tasks_table, stretch=1)

        action_row = QHBoxLayout()
        self.edit_task_button = QPushButton("Edit Selected")
        self.archive_task_button = QPushButton("Archive Selected")
        self.delete_task_button = QPushButton("Delete Selected")
        self.delete_task_button.setStyleSheet(
            "QPushButton { background-color: #c62828; color: white; border-radius: 5px; } "
            "QPushButton:disabled { background-color: #3a3a3a; color: #888888; border-radius: 5px; }"
        )
        self.edit_task_button.setEnabled(False)
        self.archive_task_button.setEnabled(False)
        self.delete_task_button.setEnabled(False)

        action_row.addWidget(self.edit_task_button)
        action_row.addWidget(self.archive_task_button)
        action_row.addWidget(self.delete_task_button)
        action_row.addStretch(1)
        layout.addLayout(action_row)
        return group

    def _build_task_form_group(self) -> QGroupBox:
        self.task_form_group = QGroupBox("Create Task")
        layout = QVBoxLayout(self.task_form_group)
        layout.setSpacing(8)

        form = QFormLayout()
        self.task_concept_combo = QComboBox()
        self.task_type_combo = QComboBox()
        for task_type, label in TASK_TYPE_LABELS.items():
            self.task_type_combo.addItem(label, task_type)

        self.task_title_input = QLineEdit()
        self.task_title_input.setPlaceholderText("Task title")

        self.task_minutes_input = QSpinBox()
        self.task_minutes_input.setRange(1, 240)
        self.task_minutes_input.setValue(15)
        self.task_minutes_input.setSuffix(" min")

        self.task_prompt_input = QPlainTextEdit()
        self.task_prompt_input.setPlaceholderText("Describe the cold-recall prompt...")
        self.task_prompt_input.setMinimumHeight(90)

        self.task_criteria_input = QPlainTextEdit()
        self.task_criteria_input.setPlaceholderText("Define what counts as successful recall...")
        self.task_criteria_input.setMinimumHeight(80)

        form.addRow("Concept:", self.task_concept_combo)
        form.addRow("Task Type:", self.task_type_combo)
        form.addRow("Title:", self.task_title_input)
        form.addRow("Duration:", self.task_minutes_input)
        form.addRow("Prompt:", self.task_prompt_input)
        form.addRow("Success Criteria:", self.task_criteria_input)
        layout.addLayout(form, stretch=1)

        button_row = QHBoxLayout()
        self.save_task_button = QPushButton("Create Task")
        self.cancel_edit_button = QPushButton("Cancel Edit")
        self.cancel_edit_button.setEnabled(False)
        button_row.addWidget(self.save_task_button)
        button_row.addWidget(self.cancel_edit_button)
        button_row.addStretch(1)
        layout.addLayout(button_row)
        return self.task_form_group

    def _connect_signals(self) -> None:
        self.create_concept_button.clicked.connect(self._on_create_concept)
        self.search_input.textChanged.connect(self._refresh_tasks_table)
        self.domain_filter.currentIndexChanged.connect(self._on_domain_filter_changed)
        self.topic_filter.currentIndexChanged.connect(self._refresh_tasks_table)
        self.type_filter.currentIndexChanged.connect(self._refresh_tasks_table)
        self.status_filter.currentIndexChanged.connect(self._refresh_tasks_table)

        self.tasks_table.itemSelectionChanged.connect(self._update_selection_actions)
        self.tasks_table.cellDoubleClicked.connect(lambda _r, _c: self._on_edit_selected())

        self.edit_task_button.clicked.connect(self._on_edit_selected)
        self.archive_task_button.clicked.connect(self._on_archive_selected)
        self.delete_task_button.clicked.connect(self._on_delete_selected)
        self.open_create_task_button.clicked.connect(self._on_open_create_task)
        self.bulk_import_button.clicked.connect(self._on_bulk_import)
        self.save_task_button.clicked.connect(self._on_save_task)
        self.cancel_edit_button.clicked.connect(self._reset_task_form)

    # ------------------------------------------------------------------ Public helpers

    def refresh(self) -> None:
        """Reload concepts, filter options, and tasks from `TaskService`."""
        if self._task_service is None:
            return
        self._refresh_concepts()
        self._refresh_tasks_table()

    def selected_task_id(self) -> int | None:
        """Return the ID of the currently selected row in the tasks table, if any."""
        selected_rows = self.tasks_table.selectionModel().selectedRows()
        if not selected_rows:
            return None
        row_idx = selected_rows[0].row()
        id_item = self.tasks_table.item(row_idx, 0)
        if id_item is None:
            return None
        task_id = id_item.data(Qt.ItemDataRole.UserRole)
        return int(task_id) if task_id is not None else None

    # ------------------------------------------------------------------ Internal helpers

    def _set_controls_enabled(self, enabled: bool) -> None:
        for widget in (
            self.concept_domain_input,
            self.concept_topic_input,
            self.concept_name_input,
            self.create_concept_button,
            self.search_input,
            self.domain_filter,
            self.topic_filter,
            self.type_filter,
            self.status_filter,
            self.bulk_import_button,
            self.task_concept_combo,
            self.task_type_combo,
            self.task_title_input,
            self.task_minutes_input,
            self.task_prompt_input,
            self.task_criteria_input,
            self.save_task_button,
        ):
            widget.setEnabled(enabled)

    def _show_status(self, message: str, *, is_error: bool) -> None:
        self.status_label.setText(message)
        color = "#ef5350" if is_error else "#81c784"
        self.status_label.setStyleSheet(f"color: {color}; font-weight: 500;")

    def _refresh_concepts(self) -> None:
        assert self._task_service is not None
        concepts = self._task_service.list_concepts()
        self._concepts_by_id = {c.id: c for c in concepts}

        self.concepts_table.setRowCount(len(concepts))
        for row_idx, concept in enumerate(concepts):
            id_item = QTableWidgetItem(str(concept.id))
            id_item.setData(Qt.ItemDataRole.UserRole, concept.id)
            self.concepts_table.setItem(row_idx, 0, id_item)
            self.concepts_table.setItem(row_idx, 1, QTableWidgetItem(concept.domain))
            self.concepts_table.setItem(row_idx, 2, QTableWidgetItem(concept.topic))
            self.concepts_table.setItem(row_idx, 3, QTableWidgetItem(concept.name))

        # Preserve selected concept in task form if possible.
        previous_concept_id = self.task_concept_combo.currentData()
        self.task_concept_combo.blockSignals(True)
        self.task_concept_combo.clear()
        for concept in concepts:
            label = f"{concept.domain} / {concept.topic} — {concept.name}"
            self.task_concept_combo.addItem(label, concept.id)
        if previous_concept_id is not None:
            idx = self.task_concept_combo.findData(previous_concept_id)
            if idx >= 0:
                self.task_concept_combo.setCurrentIndex(idx)
        self.task_concept_combo.blockSignals(False)

        # Refresh domain filter while preserving current choice.
        previous_domain = self.domain_filter.currentData()
        domains = sorted({c.domain for c in concepts})
        self.domain_filter.blockSignals(True)
        self.domain_filter.clear()
        self.domain_filter.addItem("All Domains", None)
        for domain in domains:
            self.domain_filter.addItem(domain, domain)
        if previous_domain is not None:
            idx = self.domain_filter.findData(previous_domain)
            if idx >= 0:
                self.domain_filter.setCurrentIndex(idx)
        self.domain_filter.blockSignals(False)

        self._refresh_topic_filter()

    def _refresh_topic_filter(self, *, preserve_selection: bool = True) -> None:
        selected_domain = self.domain_filter.currentData()
        previous_topic = self.topic_filter.currentData() if preserve_selection else None

        topics = sorted(
            {
                c.topic
                for c in self._concepts_by_id.values()
                if selected_domain is None or c.domain == selected_domain
            }
        )
        self.topic_filter.blockSignals(True)
        self.topic_filter.clear()
        self.topic_filter.addItem("All Topics", None)
        for topic in topics:
            self.topic_filter.addItem(topic, topic)
        if previous_topic is not None:
            idx = self.topic_filter.findData(previous_topic)
            if idx >= 0:
                self.topic_filter.setCurrentIndex(idx)
        self.topic_filter.blockSignals(False)

    def _on_domain_filter_changed(self) -> None:
        self._refresh_topic_filter(preserve_selection=False)
        self._refresh_tasks_table()

    def _refresh_tasks_table(self) -> None:
        if self._task_service is None:
            return

        selected_id = self.selected_task_id()
        domain = self.domain_filter.currentData()
        topic = self.topic_filter.currentData()
        task_type = self.type_filter.currentData()
        status_mode = self.status_filter.currentData()
        search_text = self.search_input.text()

        is_active_filter: bool | None = None
        active_only = False
        if status_mode == STATUS_ACTIVE:
            is_active_filter = True
        elif status_mode == STATUS_ARCHIVED:
            is_active_filter = False

        try:
            tasks = self._task_service.list_tasks(
                domain=domain,
                topic=topic,
                task_type=task_type,
                active_only=active_only,
                is_active=is_active_filter,
                search=search_text,
            )
        except (TaskValidationError, TaskServiceError) as exc:
            self._show_status(f"Failed to load tasks: {exc}", is_error=True)
            return

        self._tasks_by_id = {task.id: task for task in tasks}
        self.tasks_table.setRowCount(len(tasks))

        archived_color = QColor("#757575")
        archived_font = QFont()
        archived_font.setItalic(True)

        row_to_reselect: int | None = None
        for row_idx, task in enumerate(tasks):
            concept = self._concepts_by_id.get(task.concept_id)
            domain_text = concept.domain if concept is not None else ""
            topic_text = concept.topic if concept is not None else ""
            concept_text = concept.name if concept is not None else f"#{task.concept_id}"
            status_text = "Active" if task.is_active else "Archived"

            values = [
                task.task_code,
                task.task_type.value,
                task.prompt,
            ]
            for col_idx, text in enumerate(values):
                item = QTableWidgetItem(text)
                if col_idx == 0:
                    item.setData(Qt.ItemDataRole.UserRole, task.id)
                if not task.is_active:
                    item.setForeground(archived_color)
                    item.setFont(archived_font)
                self.tasks_table.setItem(row_idx, col_idx, item)

            if selected_id is not None and task.id == selected_id:
                row_to_reselect = row_idx

        if row_to_reselect is not None:
            self.tasks_table.selectRow(row_to_reselect)
        else:
            self.tasks_table.clearSelection()
        self._update_selection_actions()

    def _update_selection_actions(self) -> None:
        task_id = self.selected_task_id()
        task = self._tasks_by_id.get(task_id) if task_id is not None else None
        self.edit_task_button.setEnabled(task is not None)
        self.archive_task_button.setEnabled(task is not None and task.is_active)
        self.delete_task_button.setEnabled(task is not None)

    # ------------------------------------------------------------------ Actions

    def _on_create_concept(self) -> None:
        if self._task_service is None:
            return
        domain = self.concept_domain_input.text().strip()
        topic = self.concept_topic_input.text().strip()
        name = self.concept_name_input.text().strip()

        if not domain or not topic or not name:
            self._show_status(
                "Domain, topic, and concept name are all required.", is_error=True
            )
            return

        try:
            concept = self._task_service.create_concept(
                domain=domain,
                topic=topic,
                name=name,
            )
        except (TaskValidationError, TaskServiceError) as exc:
            self._show_status(f"Could not create concept: {exc}", is_error=True)
            return

        self.concept_domain_input.clear()
        self.concept_topic_input.clear()
        self.concept_name_input.clear()
        self._refresh_concepts()

        idx = self.task_concept_combo.findData(concept.id)
        if idx >= 0:
            self.task_concept_combo.setCurrentIndex(idx)
        self._show_status(
            f"Concept '{concept.name}' added ({concept.domain} / {concept.topic}).",
            is_error=False,
        )

    def _on_edit_selected(self) -> None:
        task_id = self.selected_task_id()
        if task_id is None:
            return
        task = self._tasks_by_id.get(task_id)
        if task is None:
            return

        self._editing_task_id = task.id
        self.task_form_group.setTitle(f"Edit Task #{task.id}")
        self.save_task_button.setText("Save Changes")
        self.cancel_edit_button.setEnabled(True)
        self.task_form_group.setVisible(True)

        concept_idx = self.task_concept_combo.findData(task.concept_id)
        if concept_idx >= 0:
            self.task_concept_combo.setCurrentIndex(concept_idx)

        type_idx = self.task_type_combo.findData(task.task_type)
        if type_idx >= 0:
            self.task_type_combo.setCurrentIndex(type_idx)

        self.task_title_input.setText(task.title)
        self.task_minutes_input.setValue(task.expected_minutes)
        self.task_prompt_input.setPlainText(task.prompt)
        self.task_criteria_input.setPlainText(task.success_criteria)
        self._show_status(f"Editing task #{task.id}.", is_error=False)

    def _on_open_create_task(self) -> None:
        self._reset_task_form()
        self.cancel_edit_button.setEnabled(True)
        self.task_form_group.setVisible(True)

    def _reset_task_form(self) -> None:
        self._editing_task_id = None
        self.task_form_group.setTitle("Create Task")
        self.save_task_button.setText("Create Task")
        self.cancel_edit_button.setEnabled(False)
        self.task_form_group.setVisible(False)

        self.task_title_input.clear()
        self.task_minutes_input.setValue(15)
        self.task_prompt_input.clear()
        self.task_criteria_input.clear()
        self.task_type_combo.setCurrentIndex(0)

    def _on_save_task(self) -> None:
        if self._task_service is None:
            return

        concept_id = self.task_concept_combo.currentData()
        if concept_id is None:
            self._show_status(
                "Create and select a concept before saving a task.", is_error=True
            )
            return

        task_type = self.task_type_combo.currentData()
        title = self.task_title_input.text().strip()
        expected_minutes = int(self.task_minutes_input.value())
        prompt = self.task_prompt_input.toPlainText().strip()
        success_criteria = self.task_criteria_input.toPlainText().strip()

        if not title or not prompt or not success_criteria:
            self._show_status(
                "Title, prompt, and success criteria are required.", is_error=True
            )
            return

        if self._editing_task_id is None:
            try:
                created = self._task_service.create_task(
                    concept_id=int(concept_id),
                    task_type=task_type,
                    title=title,
                    prompt=prompt,
                    expected_minutes=expected_minutes,
                    success_criteria=success_criteria,
                )
            except (TaskValidationError, TaskServiceError) as exc:
                self._show_status(f"Could not create task: {exc}", is_error=True)
                return

            self._reset_task_form()
            self._refresh_tasks_table()
            self._show_status(
                f"Created {created.task_type.value} task '{created.title}'.",
                is_error=False,
            )
            return

        editing_id = self._editing_task_id
        try:
            updated = self._task_service.update_task(
                editing_id,
                concept_id=int(concept_id),
                task_type=task_type,
                title=title,
                prompt=prompt,
                expected_minutes=expected_minutes,
                success_criteria=success_criteria,
            )
        except (TaskValidationError, TaskServiceError, LookupError) as exc:
            self._show_status(f"Could not update task: {exc}", is_error=True)
            return

        self._reset_task_form()
        self._refresh_tasks_table()
        self._show_status(f"Updated task '{updated.title}'.", is_error=False)

    def _on_archive_selected(self) -> None:
        if self._task_service is None:
            return
        task_id = self.selected_task_id()
        if task_id is None:
            return

        try:
            archived = self._task_service.archive_task(task_id)
        except (TaskValidationError, TaskServiceError, LookupError) as exc:
            self._show_status(f"Could not archive task: {exc}", is_error=True)
            return

        if self._editing_task_id == archived.id:
            self._reset_task_form()
        self._refresh_tasks_table()
        self._show_status(f"Archived task '{archived.title}'.", is_error=False)

    def _on_delete_selected(self) -> None:
        if self._task_service is None:
            return
        task_id = self.selected_task_id()
        if task_id is None:
            return
        task = self._tasks_by_id.get(task_id)
        if task is None:
            return

        reply = QMessageBox.warning(
            self,
            "Delete Task",
            f"Permanently delete '{task.title}'?\n\n"
            "This also removes its FSRS scheduling card and review history.\n"
            "Use 'Archive Selected' if you want to keep history.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            self._task_service.delete_task(task.id)
        except (TaskValidationError, TaskServiceError, LookupError) as exc:
            self._show_status(f"Could not delete task: {exc}", is_error=True)
            return

        if self._editing_task_id == task.id:
            self._reset_task_form()
        self._refresh_tasks_table()
        self._show_status(f"Deleted task '{task.title}'.", is_error=False)

    def _on_bulk_import(self) -> None:
        if self._task_service is None:
            return
        dialog = BulkImportDialog(self._task_service, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
            self._show_status(
                f"Imported {len(dialog.imported_tasks)} task(s).", is_error=False
            )
