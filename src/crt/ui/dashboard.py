"""Dashboard page: overview of active tasks, due/overdue workload, and today's progress."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from crt.analytics.weekly import AnalyticsService
from crt.models import DashboardSummary, utc_now
from crt.repositories.sqlite_repository import RepositoryError
from crt.services.review_service import pack_review_session


class DashboardPage(QWidget):
    """Displays live task and review workload metrics from `AnalyticsService`."""

    def __init__(
        self,
        analytics_service: AnalyticsService | None = None,
        *,
        now_provider: Callable[[], datetime] = utc_now,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._analytics_service = analytics_service
        self._now_provider = now_provider

        self._build_ui()
        self.refresh_button.clicked.connect(self.refresh)

        if self._analytics_service is not None:
            self.refresh()
        else:
            self._apply_summary(
                DashboardSummary(
                    total_active_tasks=0,
                    src_active_count=0,
                    acr_active_count=0,
                    due_today_count=0,
                    overdue_count=0,
                    reviews_completed_today=0,
                    estimated_remaining_minutes=0,
                )
            )
            self._show_status("Analytics service is not configured.", is_error=False)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(14)

        header = QHBoxLayout()
        heading = QLabel("Dashboard")
        heading.setObjectName("pageHeading")
        font = heading.font()
        font.setPointSize(font.pointSize() + 8)
        font.setBold(True)
        heading.setFont(font)
        header.addWidget(heading)
        header.addStretch(1)

        self.refresh_button = QPushButton("Refresh")
        header.addWidget(self.refresh_button)
        root.addLayout(header)

        self.status_label = QLabel("")
        self.status_label.setObjectName("dashboardStatusLabel")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        grid = QGridLayout()
        grid.setSpacing(12)

        self.total_active_value = self._add_metric_card(
            grid, 0, 0, "Total Active Tasks", accent="#90caf9"
        )
        self.src_acr_value = self._add_metric_card(
            grid, 0, 1, "SRC / ACR Tasks", accent="#26c6da"
        )
        self.src_acr_value.setTextFormat(Qt.TextFormat.RichText)
        self.due_today_value = self._add_metric_card(
            grid, 1, 0, "Due Today", accent="#ffb74d"
        )
        self.overdue_value = self._add_metric_card(
            grid, 1, 1, "Overdue Tasks", accent="#ef5350"
        )
        self.completed_today_value = self._add_metric_card(
            grid, 2, 0, "Completed Today", accent="#66bb6a"
        )
        self.remaining_time_value = self._add_metric_card(
            grid, 2, 1, "Estimated Remaining Time", accent="#80deea"
        )

        root.addLayout(grid)
        root.addStretch(1)

    @staticmethod
    def _add_metric_card(
        grid: QGridLayout,
        row: int,
        col: int,
        title: str,
        *,
        accent: str = "#90caf9",
    ) -> QLabel:
        box = QGroupBox(title)
        box.setStyleSheet(
            "QGroupBox {"
            f"  border: 1px solid {accent};"
            f"  border-left: 5px solid {accent};"
            "  border-radius: 8px;"
            "  margin-top: 10px;"
            "  padding-top: 6px;"
            "  font-weight: bold;"
            "}"
            "QGroupBox::title {"
            "  subcontrol-origin: margin;"
            "  left: 12px;"
            "  padding: 0 6px;"
            f"  color: {accent};"
            "}"
        )
        layout = QVBoxLayout(box)
        layout.setContentsMargins(16, 16, 16, 16)

        value_label = QLabel("0")
        value_font = value_label.font()
        value_font.setPointSize(value_font.pointSize() + 12)
        value_font.setBold(True)
        value_label.setFont(value_font)
        value_label.setStyleSheet(f"color: {accent};")
        value_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(value_label)

        grid.addWidget(box, row, col)
        return value_label

    def refresh(self) -> None:
        """Reload dashboard metrics from `AnalyticsService`."""
        if self._analytics_service is None:
            return
        try:
            now = self._now_provider()
            summary = self._analytics_service.get_dashboard_summary(now=now)
            due_tasks = self._analytics_service._repository.get_due_tasks(as_of=now)
            plan = pack_review_session(due_tasks, as_of=now)
        except (RepositoryError, ValueError) as exc:
            self._show_status(f"Could not load dashboard metrics: {exc}", is_error=True)
            return

        self._apply_summary(
            summary,
            session_minutes=plan.session_minutes,
            session_count=plan.session_count,
            total_backlog_minutes=plan.total_backlog_minutes,
            total_backlog_count=plan.total_backlog_count,
        )
        if summary.total_active_tasks == 0:
            self._show_status(
                "No active tasks yet. Create tasks in the Tasks tab to get started.",
                is_error=False,
            )
        else:
            self._show_status("", is_error=False)

    def _apply_summary(
        self,
        summary: DashboardSummary,
        *,
        session_minutes: int = 0,
        session_count: int = 0,
        total_backlog_minutes: int = 0,
        total_backlog_count: int = 0,
    ) -> None:
        self.total_active_value.setText(str(summary.total_active_tasks))
        self.src_acr_value.setText(
            f'<span style="color:#26c6da;">SRC: {summary.src_active_count}</span>'
            f'<span style="color:#888888;">&nbsp;&nbsp;|&nbsp;&nbsp;</span>'
            f'<span style="color:#ba68c8;">ACR: {summary.acr_active_count}</span>'
        )
        self.due_today_value.setText(str(summary.due_today_count))
        self.overdue_value.setText(str(summary.overdue_count))
        self.completed_today_value.setText(str(summary.reviews_completed_today))
        self.remaining_time_value.setText(
            f"Today's Session: {session_minutes} min ({session_count} tasks)\n"
            f"Total Backlog: {total_backlog_minutes} min ({total_backlog_count} tasks)"
        )

    def _show_status(self, message: str, *, is_error: bool) -> None:
        self.status_label.setText(message)
        color = "#ef5350" if is_error else "#b0bec5"
        self.status_label.setStyleSheet(f"color: {color};")
