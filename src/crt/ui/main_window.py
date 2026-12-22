"""Main window: sidebar navigation on the left, page stack on the right."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidget,
    QMainWindow,
    QStackedWidget,
    QWidget,
)

from crt.analytics.weekly import AnalyticsService
from crt.services.review_service import ReviewService
from crt.services.task_service import TaskService
from crt.ui.analytics import AnalyticsPage
from crt.ui.dashboard import DashboardPage
from crt.ui.review import ReviewPage
from crt.ui.task_manager import TaskManagerPage

SIDEBAR_WIDTH = 180


class MainWindow(QMainWindow):
    def __init__(
        self,
        *,
        task_service: TaskService | None = None,
        review_service: ReviewService | None = None,
        analytics_service: AnalyticsService | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._task_service = task_service
        self._review_service = review_service
        self._analytics_service = analytics_service

        self.setWindowTitle("CRT Scheduler")
        self.resize(1000, 650)

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(SIDEBAR_WIDTH)

        self.pages = QStackedWidget()
        self._page_labels: list[str] = []

        self.dashboard_page = DashboardPage(analytics_service=analytics_service)
        self.task_manager_page = TaskManagerPage(task_service=task_service)
        self.review_page = ReviewPage(review_service=review_service)
        self.analytics_page = AnalyticsPage(analytics_service=analytics_service)

        self.review_page.review_completed.connect(self.dashboard_page.refresh)
        self.review_page.review_completed.connect(self.analytics_page.refresh)

        self._add_page("Dashboard", self.dashboard_page)
        self._add_page("Tasks", self.task_manager_page)
        self._add_page("Review", self.review_page)
        self._add_page("Analytics", self.analytics_page)

        # Keep the sidebar selection and the visible page in sync.
        self.sidebar.currentRowChanged.connect(self._on_page_changed)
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

    def _on_page_changed(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        current = self.pages.currentWidget()
        if current is self.review_page:
            self.review_page.refresh_if_idle()
        elif current is self.dashboard_page:
            self.dashboard_page.refresh()
        elif current is self.analytics_page:
            self.analytics_page.refresh()

    def current_page(self) -> QWidget:
        return self.pages.currentWidget()
