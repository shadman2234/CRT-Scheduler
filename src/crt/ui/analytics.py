"""Analytics page: weekly review counts, duration, ratings, topic breakdown, and charts."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from crt.analytics.weekly import AnalyticsService
from crt.models import ReviewRating, WeeklyAnalytics, utc_now
from crt.repositories.sqlite_repository import RepositoryError


def format_duration_minutes(total_seconds: int) -> str:
    """Format duration in seconds as human-readable hours/minutes/seconds."""
    if total_seconds <= 0:
        return "0 min"
    minutes, secs = divmod(total_seconds, 60)
    hours, rem_minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours}h {rem_minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s" if secs else f"{minutes} min"
    return f"{secs}s"


class AnalyticsPage(QWidget):
    """Displays 7-day review analytics and Matplotlib charts from `AnalyticsService`."""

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
            self._show_status("Analytics service is not configured.", is_error=False)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(12)

        header = QHBoxLayout()
        heading = QLabel("Weekly Analytics")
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
        self.status_label.setObjectName("analyticsStatusLabel")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        # Top summary cards
        summary_grid = QGridLayout()
        summary_grid.setSpacing(10)
        self.total_reviews_value = self._add_summary_card(
            summary_grid, 0, 0, "Reviews (Last 7 Days)"
        )
        self.total_time_value = self._add_summary_card(
            summary_grid, 0, 1, "Total Review Time"
        )
        self.src_acr_value = self._add_summary_card(
            summary_grid, 0, 2, "SRC vs ACR Reviews"
        )
        self.rating_dist_value = self._add_summary_card(
            summary_grid, 0, 3, "Ratings (A / H / G / E)"
        )
        root.addLayout(summary_grid)

        # Embedded Matplotlib charts
        charts_group = QGroupBox("Weekly Review Charts")
        charts_layout = QVBoxLayout(charts_group)
        self.charts_figure = Figure(figsize=(9, 3.0), dpi=100)
        self.charts_canvas = FigureCanvasQTAgg(self.charts_figure)
        self.charts_canvas.setMinimumHeight(230)
        charts_layout.addWidget(self.charts_canvas)
        root.addWidget(charts_group, stretch=1)

        # Tables: daily counts + domain/topic breakdown
        splitter = QSplitter(Qt.Orientation.Horizontal)

        daily_group = QGroupBox("Reviews Per Day (Last 7 Days)")
        daily_layout = QVBoxLayout(daily_group)
        self.daily_table = QTableWidget(0, 2)
        self.daily_table.setHorizontalHeaderLabels(["Date", "Reviews"])
        self.daily_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.daily_table.verticalHeader().setVisible(False)
        self.daily_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.daily_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        daily_layout.addWidget(self.daily_table)
        splitter.addWidget(daily_group)

        topic_group = QGroupBox("By Domain and Topic")
        topic_layout = QVBoxLayout(topic_group)
        self.topic_table = QTableWidget(0, 4)
        self.topic_table.setHorizontalHeaderLabels(["Domain", "Topic", "Reviews", "Time"])
        self.topic_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.topic_table.verticalHeader().setVisible(False)
        topic_header = self.topic_table.horizontalHeader()
        topic_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        topic_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        topic_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        topic_header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        topic_layout.addWidget(self.topic_table)
        splitter.addWidget(topic_group)

        root.addWidget(splitter, stretch=1)

    @staticmethod
    def _add_summary_card(
        grid: QGridLayout, row: int, col: int, title: str
    ) -> QLabel:
        box = QGroupBox(title)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(12, 12, 12, 12)
        value_label = QLabel("0")
        value_font = value_label.font()
        value_font.setPointSize(value_font.pointSize() + 4)
        value_font.setBold(True)
        value_label.setFont(value_font)
        layout.addWidget(value_label)
        grid.addWidget(box, row, col)
        return value_label

    def refresh(self) -> None:
        """Reload weekly analytics from `AnalyticsService`."""
        if self._analytics_service is None:
            return
        try:
            report = self._analytics_service.get_weekly_analytics(now=self._now_provider())
        except (RepositoryError, ValueError) as exc:
            self._show_status(f"Could not load weekly analytics: {exc}", is_error=True)
            return

        self._apply_report(report)
        if report.total_reviews == 0:
            self._show_status(
                "No reviews recorded in the last 7 days.", is_error=False
            )
        else:
            self._show_status(
                f"Showing {report.start_date.isoformat()} to {report.end_date.isoformat()}.",
                is_error=False,
            )

    def _apply_report(self, report: WeeklyAnalytics) -> None:
        self.total_reviews_value.setText(str(report.total_reviews))
        self.total_time_value.setText(format_duration_minutes(report.total_duration_seconds))
        self.src_acr_value.setText(
            f"SRC: {report.src_reviews}  |  ACR: {report.acr_reviews}"
        )

        ratings = report.rating_counts
        self.rating_dist_value.setText(
            f"{ratings[ReviewRating.AGAIN]} / {ratings[ReviewRating.HARD]} / "
            f"{ratings[ReviewRating.GOOD]} / {ratings[ReviewRating.EASY]}"
        )

        self.daily_table.setRowCount(len(report.daily_counts))
        for row_idx, entry in enumerate(report.daily_counts):
            self.daily_table.setItem(row_idx, 0, QTableWidgetItem(entry.day.isoformat()))
            self.daily_table.setItem(row_idx, 1, QTableWidgetItem(str(entry.count)))

        self.topic_table.setRowCount(len(report.topic_breakdown))
        for row_idx, item in enumerate(report.topic_breakdown):
            self.topic_table.setItem(row_idx, 0, QTableWidgetItem(item.domain))
            self.topic_table.setItem(row_idx, 1, QTableWidgetItem(item.topic))
            self.topic_table.setItem(row_idx, 2, QTableWidgetItem(str(item.count)))
            self.topic_table.setItem(
                row_idx, 3, QTableWidgetItem(format_duration_minutes(item.total_seconds))
            )

        self._render_charts(report)

    def _render_charts(self, report: WeeklyAnalytics) -> None:
        fig = self.charts_figure
        fig.clear()

        ax_daily = fig.add_subplot(1, 3, 1)
        ax_types = fig.add_subplot(1, 3, 2)
        ax_ratings = fig.add_subplot(1, 3, 3)

        # 1. Daily review activity bar chart
        day_labels = [entry.day.strftime("%m-%d") for entry in report.daily_counts]
        day_counts = [entry.count for entry in report.daily_counts]
        ax_daily.bar(day_labels, day_counts, color="#1976d2")
        ax_daily.set_title("Daily Reviews", fontsize=10)
        ax_daily.set_ylabel("Reviews", fontsize=9)
        ax_daily.tick_params(axis="x", labelsize=8, rotation=30)
        ax_daily.yaxis.set_major_locator(MaxNLocator(integer=True))
        ax_daily.set_ylim(bottom=0, top=max(day_counts, default=0) + 1)

        # 2. SRC vs ACR review distribution
        type_labels = ["SRC", "ACR"]
        type_counts = [report.src_reviews, report.acr_reviews]
        ax_types.bar(type_labels, type_counts, color=["#00897b", "#8e24aa"])
        ax_types.set_title("SRC vs ACR", fontsize=10)
        ax_types.tick_params(axis="x", labelsize=9)
        ax_types.yaxis.set_major_locator(MaxNLocator(integer=True))
        ax_types.set_ylim(bottom=0, top=max(type_counts, default=0) + 1)

        # 3. FSRS rating distribution
        rating_labels = ["Again", "Hard", "Good", "Easy"]
        rating_values = [
            report.rating_counts[ReviewRating.AGAIN],
            report.rating_counts[ReviewRating.HARD],
            report.rating_counts[ReviewRating.GOOD],
            report.rating_counts[ReviewRating.EASY],
        ]
        ax_ratings.bar(
            rating_labels,
            rating_values,
            color=["#d32f2f", "#f57c00", "#388e3c", "#0288d1"],
        )
        ax_ratings.set_title("FSRS Ratings", fontsize=10)
        ax_ratings.tick_params(axis="x", labelsize=9)
        ax_ratings.yaxis.set_major_locator(MaxNLocator(integer=True))
        ax_ratings.set_ylim(bottom=0, top=max(rating_values, default=0) + 1)

        fig.tight_layout()
        self.charts_canvas.draw_idle()

    def _show_status(self, message: str, *, is_error: bool) -> None:
        self.status_label.setText(message)
        color = "#b00020" if is_error else "#555555"
        self.status_label.setStyleSheet(f"color: {color};")
