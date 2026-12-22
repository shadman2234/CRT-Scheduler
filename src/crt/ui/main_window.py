"""Main window: sidebar navigation on the left, page stack on the right."""

from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidget,
    QMainWindow,
    QStackedWidget,
    QWidget,
)

from crt.ui.analytics import AnalyticsPage
from crt.ui.dashboard import DashboardPage
from crt.ui.review import ReviewPage
from crt.ui.task_manager import TaskManagerPage

SIDEBAR_WIDTH = 180


class MainWindow(QMainWindow):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("CRT Scheduler")
        self.resize(1000, 650)

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(SIDEBAR_WIDTH)

        self.pages = QStackedWidget()
        self._page_labels: list[str] = []

        self._add_page("Dashboard", DashboardPage())
        self._add_page("Tasks", TaskManagerPage())
        self._add_page("Review", ReviewPage())
        self._add_page("Analytics", AnalyticsPage())

        # Keep the sidebar selection and the visible page in sync.
        self.sidebar.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.sidebar.setCurrentRow(0)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.sidebar)
        layout.addWidget(self.pages, stretch=1)
        self.setCentralWidget(central)

    def _add_page(self, label: str, page: QWidget) -> None:
        self.sidebar.addItem(label)
        self.pages.addWidget(page)
        self._page_labels.append(label)

    @property
    def page_labels(self) -> list[str]:
        return list(self._page_labels)

    def navigate_to(self, label: str) -> None:
        """Select a page by its sidebar label. Raises ValueError for unknown labels."""
        try:
            index = self._page_labels.index(label)
        except ValueError:
            raise ValueError(f"Unknown page: {label!r}") from None
        self.sidebar.setCurrentRow(index)

    def current_page(self) -> QWidget:
        return self.pages.currentWidget()
