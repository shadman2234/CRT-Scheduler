"""Application entry point and composition root."""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from crt.analytics.weekly import AnalyticsService
from crt.repositories.sqlite_repository import SQLiteRepository
from crt.scheduling.fsrs_scheduler import FSRSScheduler
from crt.services.review_service import ReviewService
from crt.services.task_service import TaskService
from crt.ui.main_window import LOGO_PATH, MainWindow

APP_NAME = "CRT Scheduler"


def build_application_window(
    db_path: Path | str | None = None,
) -> tuple[MainWindow, SQLiteRepository]:
    """Wire persistence, FSRS scheduling, and services into a `MainWindow`."""
    repository = SQLiteRepository(db_path=db_path)
    scheduler = FSRSScheduler()
    review_service = ReviewService(repository=repository, scheduler=scheduler)
    task_service = TaskService(repository=repository, review_service=review_service)
    analytics_service = AnalyticsService(repository=repository)
    timer_state_path = Path(repository.db_path).with_name("review_timer_state.json")
    usage_stats_path = Path(repository.db_path).with_name("app_usage_stats.json")
    window = MainWindow(
        task_service=task_service,
        review_service=review_service,
        analytics_service=analytics_service,
        timer_state_path=timer_state_path,
        usage_stats_path=usage_stats_path,
    )
    return window, repository


def main() -> int:
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "CRT.Scheduler.Desktop.1"
        )
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_NAME)
    if LOGO_PATH.is_file():
        app.setWindowIcon(QIcon(str(LOGO_PATH)))

    base_font = app.font()
    base_font.setPointSize(13)
    app.setFont(base_font)

    app.setStyleSheet(
        """
        QWidget {
            font-size: 13pt;
        }
        QListWidget#sidebar::item {
            padding: 12px 16px;
            font-size: 13.5pt;
        }
        QGroupBox {
            font-weight: bold;
            font-size: 13pt;
            margin-top: 14px;
            padding-top: 12px;
        }
        QGroupBox::title {
            subcontrol-origin: margin;
            left: 10px;
            padding: 0 6px;
        }
        QTableWidget {
            gridline-color: #3a3a3a;
            font-size: 12.5pt;
        }
        QHeaderView::section {
            padding: 8px 10px;
            font-size: 12.5pt;
            font-weight: bold;
        }
        QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {
            font-size: 13pt;
            padding: 6px 10px;
            min-height: 32px;
        }
        QPushButton {
            font-size: 13pt;
            padding: 8px 16px;
            min-height: 34px;
        }
        """
    )

    window, repository = build_application_window()
    try:
        window.showMaximized()
        return app.exec()
    finally:
        repository.close()


if __name__ == "__main__":
    sys.exit(main())
