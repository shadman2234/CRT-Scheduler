"""Dashboard page: overview of active tasks, due/overdue workload, and today's progress."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from crt.analytics.weekly import AnalyticsService, _local_day_bounds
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

        self.health_bar_label = QLabel(
            "Active: 0  |  Due (incl. Overdue): 0  |  Oldest Untouched: —  |  Orphans: 0"
        )
        self.health_bar_label.setObjectName("healthBarLabel")
        self.health_bar_label.setTextFormat(Qt.TextFormat.RichText)
        self.health_bar_label.setStyleSheet(
            "color: #b0bec5; font-size: 11pt; padding: 6px 12px; "
            "background-color: #242424; border: 1px solid #3a3a3a; border-radius: 6px;"
        )
        self.open_time_label = QLabel("Open Today: 0 min")
        self.open_time_label.setObjectName("openTimeLabel")
        self.open_time_label.setStyleSheet(
            "color: #80cbc4; font-size: 11pt; padding: 6px 12px; "
            "background-color: #242424; border: 1px solid #3a3a3a; border-radius: 6px;"
        )
        self.monthly_report_button = QPushButton("Monthly Report")
        self.monthly_report_button.setObjectName("monthlyReportButton")
        self.monthly_report_button.setStyleSheet(
            "QPushButton { color: #80cbc4; font-size: 10.5pt; padding: 5px 12px; "
            "min-height: 26px; border: 1px solid #4db6ac; border-radius: 6px; }"
            "QPushButton:hover { background-color: #4db6ac; color: #121212; }"
        )
        health_row = QHBoxLayout()
        health_row.setSpacing(10)
        health_row.addWidget(self.health_bar_label, stretch=1)
        health_row.addWidget(self.open_time_label)
        health_row.addWidget(self.monthly_report_button)
        root.addLayout(health_row)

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
        self.due_today_value, self.view_due_today_button = self._add_metric_card_with_button(
            grid, 1, 0, "Today's Session Overview", accent="#ffb74d", button_text="View Tasks"
        )
        self.view_due_today_button.setObjectName("viewDueTodayButton")
        self.view_due_today_button.clicked.connect(self._on_view_due_today)

        self.overdue_value = self._add_metric_card(
            grid, 1, 1, "Overdue Tasks", accent="#ef5350"
        )

        self.completed_today_value, self.view_completed_today_button = (
            self._add_metric_card_with_button(
                grid, 2, 0, "Completed Today", accent="#66bb6a", button_text="View Tasks"
            )
        )
        self.view_completed_today_button.setObjectName("viewCompletedTodayButton")
        self.view_completed_today_button.clicked.connect(self._on_view_completed_today)

        backlog_box, self.backlog_time_value, self.backlog_count_label = (
            self._build_split_card("Total Backlog", accent="#9575cd")
        )
        grid.addWidget(backlog_box, 2, 1)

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

    @staticmethod
    def _build_split_card(title: str, *, accent: str) -> tuple[QGroupBox, QLabel, QLabel]:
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
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(2)

        value_label = QLabel("0 min")
        value_font = value_label.font()
        value_font.setPointSize(value_font.pointSize() + 10)
        value_font.setBold(True)
        value_label.setFont(value_font)
        value_label.setStyleSheet(f"color: {accent};")
        layout.addWidget(value_label)

        sub_label = QLabel("0 tasks")
        sub_label.setStyleSheet("color: #b0bec5; font-size: 11pt;")
        layout.addWidget(sub_label)

        return box, value_label, sub_label

    @staticmethod
    def _add_metric_card_with_button(
        grid: QGridLayout,
        row: int,
        col: int,
        title: str,
        *,
        accent: str = "#90caf9",
        button_text: str = "View Tasks",
    ) -> tuple[QLabel, QPushButton]:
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
        layout = QHBoxLayout(box)
        layout.setContentsMargins(16, 16, 16, 16)

        value_label = QLabel("0")
        value_font = value_label.font()
        value_font.setPointSize(value_font.pointSize() + 12)
        value_font.setBold(True)
        value_label.setFont(value_font)
        value_label.setStyleSheet(f"color: {accent};")
        value_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(value_label, stretch=1)

        action_button = QPushButton(button_text)
        action_button.setStyleSheet(
            f"QPushButton {{ border: 1px solid {accent}; color: {accent}; "
            "border-radius: 5px; padding: 6px 14px; }"
            f"QPushButton:hover {{ background-color: {accent}; color: #121212; }}"
        )
        layout.addWidget(action_button, alignment=Qt.AlignmentFlag.AlignVCenter)

        grid.addWidget(box, row, col)
        return value_label, action_button

    def _show_tasks_dialog(
        self, title: str, headers: list[str], rows: list[list[str]], empty_message: str
    ) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(860, 460)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        if not rows:
            empty_label = QLabel(empty_message)
            empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(empty_label, stretch=1)
        else:
            table = QTableWidget(len(rows), len(headers))
            table.setHorizontalHeaderLabels(headers)
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            table.verticalHeader().setVisible(False)
            table.verticalHeader().setDefaultSectionSize(34)
            header = table.horizontalHeader()
            header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
            header.setStretchLastSection(True)
            for r_idx, row in enumerate(rows):
                for c_idx, text in enumerate(row):
                    table.setItem(r_idx, c_idx, QTableWidgetItem(text))
            table.resizeColumnsToContents()
            layout.addWidget(table, stretch=1)

        close_row = QHBoxLayout()
        close_row.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dialog.accept)
        close_row.addWidget(close_btn)
        layout.addLayout(close_row)
        dialog.exec()

    def _on_view_due_today(self) -> None:
        if self._analytics_service is None:
            return
        try:
            now = self._now_provider()
            due_tasks = self._analytics_service._repository.get_due_tasks(as_of=now)
            plan = pack_review_session(due_tasks, as_of=now)
        except (RepositoryError, ValueError) as exc:
            self._show_status(f"Could not load today's session: {exc}", is_error=True)
            return

        rows = [
            [
                item.task.task_code,
                item.task.task_type.value,
                item.task.title,
                f"{item.concept.domain} / {item.concept.topic}",
                item.due_at.astimezone().strftime("%Y-%m-%d %H:%M"),
                f"{item.task.expected_minutes} min",
            ]
            for item in plan.session_items
        ]
        self._show_tasks_dialog(
            f"Today's Session ({plan.session_count} tasks · {plan.session_minutes} min)",
            ["Code", "Type", "Title", "Topic", "Due At", "Minutes"],
            rows,
            "No tasks selected for today's session.",
        )

    def _on_view_completed_today(self) -> None:
        if self._analytics_service is None:
            return
        try:
            now = self._now_provider()
            start_utc, end_utc, _ = _local_day_bounds(now)
            repo = self._analytics_service._repository
            reviews = repo.list_review_details(start_at=start_utc, end_at=end_utc)
            tasks_by_id = {t.id: t for t in repo.list_tasks(active_only=False)}
        except (RepositoryError, ValueError) as exc:
            self._show_status(f"Could not load completed today tasks: {exc}", is_error=True)
            return

        rows = []
        for rev in reviews:
            task = tasks_by_id.get(rev.task_id)
            code = task.task_code if task is not None else f"#{rev.task_id}"
            title = task.title if task is not None else ""
            mins, secs = divmod(rev.duration_seconds, 60)
            dur = f"{mins}m {secs:02d}s" if mins else f"{secs}s"
            rows.append(
                [
                    code,
                    rev.task_type.value,
                    title,
                    rev.rating.name.title(),
                    dur,
                    rev.reviewed_at.astimezone().strftime("%Y-%m-%d %H:%M"),
                ]
            )
        self._show_tasks_dialog(
            "Tasks Completed Today",
            ["Code", "Type", "Title", "Rating", "Duration", "Reviewed At"],
            rows,
            "No reviews completed today.",
        )

    def refresh(self) -> None:
        """Reload dashboard metrics from `AnalyticsService`."""
        if self._analytics_service is None:
            return
        try:
            now = self._now_provider()
            summary = self._analytics_service.get_dashboard_summary(now=now)
            due_tasks = self._analytics_service._repository.get_due_tasks(as_of=now)
            plan = pack_review_session(due_tasks, as_of=now)
            health = self._analytics_service._repository.get_health_metrics(now=now)
        except (RepositoryError, ValueError) as exc:
            self._show_status(f"Could not load dashboard metrics: {exc}", is_error=True)
            return

        self._apply_health_bar(*health)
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
        session_word = "task" if session_count == 1 else "tasks"
        backlog_word = "task" if total_backlog_count == 1 else "tasks"
        self.due_today_value.setText(
            f"{session_minutes} min  ·  {session_count} {session_word}"
        )
        self.overdue_value.setText(str(summary.overdue_count))
        self.completed_today_value.setText(str(summary.reviews_completed_today))
        self.backlog_time_value.setText(f"{total_backlog_minutes} min")
        self.backlog_count_label.setText(f"{total_backlog_count} {backlog_word}")

    def _apply_health_bar(
        self,
        active_count: int,
        due_today_count: int,
        oldest_days: int | None,
        orphan_count: int,
    ) -> None:
        oldest_text = f"{oldest_days}d" if oldest_days is not None else "—"
        if orphan_count > 0:
            orphans_html = (
                f'<span style="color:#ef5350; font-weight:bold;">'
                f"Orphans: {orphan_count}</span>"
            )
        else:
            orphans_html = f'<span style="color:#90a4ae;">Orphans: {orphan_count}</span>'
        self.health_bar_label.setText(
            f"Active: {active_count}&nbsp;&nbsp;|&nbsp;&nbsp;"
            f"Due (incl. Overdue): {due_today_count}&nbsp;&nbsp;|&nbsp;&nbsp;"
            f"Oldest Untouched: {oldest_text}&nbsp;&nbsp;|&nbsp;&nbsp;"
            f"{orphans_html}"
        )

    def set_open_today_seconds(self, seconds: int) -> None:
        """Update the displayed open-and-not-minimized duration for today."""
        minutes = max(0, int(seconds)) // 60
        self.open_time_label.setText(f"Open Today: {minutes} min")

    def show_monthly_usage_report(
        self,
        monthly_rows: list[list[str]],
        *,
        total_seconds: int,
    ) -> None:
        """Display the persisted monthly app usage breakdown dialog."""
        total_minutes = max(0, int(total_seconds)) // 60
        hours, rem_mins = divmod(total_minutes, 60)
        total_text = f"{hours}h {rem_mins}m ({total_minutes} min)" if hours else f"{total_minutes} min"
        self._show_tasks_dialog(
            f"Monthly App Usage Report  ·  All-Time Total: {total_text}",
            ["Month", "Total Time", "Active Days", "Avg / Active Day"],
            monthly_rows,
            "No app usage time recorded yet.",
        )

    def _show_status(self, message: str, *, is_error: bool) -> None:
        self.status_label.setText(message)
        color = "#ef5350" if is_error else "#b0bec5"
        self.status_label.setStyleSheet(f"color: {color};")
