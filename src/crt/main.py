"""Application entry point and composition root."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from crt.analytics.weekly import AnalyticsService
from crt.repositories.sqlite_repository import SQLiteRepository
from crt.scheduling.fsrs_scheduler import FSRSScheduler
from crt.services.review_service import ReviewService
from crt.services.task_service import TaskService
from crt.ui.main_window import MainWindow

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
    window = MainWindow(
        task_service=task_service,
        review_service=review_service,
        analytics_service=analytics_service,
    )
    return window, repository


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_NAME)

    window, repository = build_application_window()
    try:
        window.show()
        return app.exec()
    finally:
        repository.close()


if __name__ == "__main__":
    sys.exit(main())
