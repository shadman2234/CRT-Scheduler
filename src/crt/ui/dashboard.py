"""Dashboard page: will show due and overdue tasks."""

from PySide6.QtWidgets import QWidget

from crt.ui.placeholder import PlaceholderPage


class DashboardPage(PlaceholderPage):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Dashboard", "Tasks due today and overdue tasks will appear here.", parent)
