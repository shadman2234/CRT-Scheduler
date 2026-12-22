"""Task management page: will create, edit, archive, search and filter tasks."""

from PySide6.QtWidgets import QWidget

from crt.ui.placeholder import PlaceholderPage


class TaskManagerPage(PlaceholderPage):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            "Tasks",
            "Create, edit, archive, search, and filter recall tasks here.",
            parent,
        )
