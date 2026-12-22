"""Main window: sidebar navigation on the left, page stack on the right."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from crt.analytics.weekly import AnalyticsService
from crt.services.review_service import ReviewService
from crt.services.task_service import TaskService
from crt.ui.analytics import AnalyticsPage
from crt.ui.dashboard import DashboardPage
from crt.ui.review import ReviewPage
from crt.ui.task_manager import TaskManagerPage

SIDEBAR_WIDTH = 210
LOGO_PATH = Path(__file__).resolve().parents[1] / "assets" / "logo.png"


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
        if LOGO_PATH.is_file():
            self.setWindowIcon(QIcon(str(LOGO_PATH)))

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(SIDEBAR_WIDTH)

        brand_widget = QWidget()
        brand_widget.setFixedWidth(SIDEBAR_WIDTH)
        brand_layout = QHBoxLayout(brand_widget)
        brand_layout.setContentsMargins(12, 12, 12, 12)
        brand_layout.setSpacing(8)

        self.logo_label = QLabel()
        self.logo_label.setObjectName("appLogoLabel")
        if LOGO_PATH.is_file():
            pixmap = QPixmap(str(LOGO_PATH)).scaled(
                32,
                32,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.logo_label.setPixmap(pixmap)
        self.logo_label.setFixedSize(32, 32)

        brand_title = QLabel("CRT Scheduler")
        title_font = brand_title.font()
        title_font.setBold(True)
        brand_title.setFont(title_font)

        brand_layout.addWidget(self.logo_label)
        brand_layout.addWidget(brand_title, stretch=1)

        left_panel = QWidget()
        left_panel.setFixedWidth(SIDEBAR_WIDTH)
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(0)
        left_layout.addWidget(brand_widget)
        left_layout.addWidget(self.sidebar, stretch=1)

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

        # Top-right window controls (useful when launched fullscreen without a title bar).
        controls_row = QHBoxLayout()
        controls_row.setContentsMargins(0, 4, 8, 4)
        controls_row.setSpacing(6)
        controls_row.addStretch(1)

        self.minimize_button = QPushButton("—")
        self.minimize_button.setObjectName("minimizeButton")
        self.minimize_button.setToolTip("Minimize to taskbar")
        self.minimize_button.setFixedSize(44, 34)
        self.minimize_button.setStyleSheet("padding: 0; min-height: 0;")
        self.minimize_button.clicked.connect(self.showMinimized)

        self.close_button = QPushButton("×")
        self.close_button.setObjectName("closeButton")
        self.close_button.setToolTip("Close window")
        self.close_button.setFixedSize(44, 34)
        self.close_button.setStyleSheet("padding: 0; min-height: 0;")
        self.close_button.clicked.connect(self.close)

        controls_row.addWidget(self.minimize_button)
        controls_row.addWidget(self.close_button)

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        right_layout.addLayout(controls_row)
        right_layout.addWidget(self.pages, stretch=1)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(left_panel)
        layout.addWidget(right_panel, stretch=1)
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
