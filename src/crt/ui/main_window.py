"""Main window: sidebar navigation on the left, page stack on the right."""

from __future__ import annotations

import ctypes
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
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

logger = logging.getLogger(__name__)
SIDEBAR_WIDTH = 210
LOGO_PATH = Path(__file__).resolve().parents[1] / "assets" / "logo.png"
_USAGE_SAVE_INTERVAL_SECONDS = 15


def is_app_in_foreground() -> bool:
    """Return True only when this process owns the active foreground window."""
    if sys.platform == "win32":
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return False
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            return int(pid.value) == os.getpid()
        except Exception:
            return QApplication.activeWindow() is not None
    return QApplication.activeWindow() is not None


def _local_today_key() -> str:
    return datetime.now().astimezone().date().isoformat()


def _parse_usage_dict(path: Path) -> dict[str, int] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        parsed: dict[str, int] = {}
        for k, v in raw.items():
            if isinstance(k, str):
                parsed[k] = max(0, int(v))
        return parsed
    except (OSError, ValueError, TypeError):
        return None


def _atomic_write_json(path: Path, data: dict[str, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, sort_keys=True)
    tmp_path = path.with_name(f"{path.name}.tmp")
    with tmp_path.open("w", encoding="utf-8") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, path)
    # Keep a rolling backup so power loss / corruption never loses historical totals.
    bak_path = path.with_name(f"{path.name}.bak")
    with bak_path.open("w", encoding="utf-8") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())


def compute_monthly_usage_report(usage_data: dict[str, int]) -> tuple[list[list[str]], int]:
    """Aggregate daily usage seconds into monthly report rows (newest first)."""
    by_month: dict[str, list[int]] = {}
    total_seconds = 0
    for day_key, seconds in usage_data.items():
        if len(day_key) < 7 or seconds < 0:
            continue
        month_key = day_key[:7]
        by_month.setdefault(month_key, []).append(int(seconds))
        total_seconds += int(seconds)

    rows: list[list[str]] = []
    for month_key in sorted(by_month.keys(), reverse=True):
        day_secs = by_month[month_key]
        month_total_secs = sum(day_secs)
        active_days = sum(1 for s in day_secs if s > 0)
        month_mins = month_total_secs // 60
        hours, rem_mins = divmod(month_mins, 60)
        total_str = f"{hours}h {rem_mins}m ({month_mins} min)" if hours else f"{month_mins} min"
        avg_mins = (month_mins / active_days) if active_days > 0 else 0.0
        rows.append(
            [
                month_key,
                total_str,
                str(active_days),
                f"{avg_mins:.1f} min",
            ]
        )
    return rows, total_seconds


class MainWindow(QMainWindow):
    def __init__(
        self,
        *,
        task_service: TaskService | None = None,
        review_service: ReviewService | None = None,
        analytics_service: AnalyticsService | None = None,
        timer_state_path: Path | str | None = None,
        usage_stats_path: Path | str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._task_service = task_service
        self._review_service = review_service
        self._analytics_service = analytics_service
        self._usage_stats_path = Path(usage_stats_path) if usage_stats_path is not None else None
        self._usage_data: dict[str, int] = self._load_usage_stats()
        self._unsaved_usage_ticks: int = 0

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
        self.review_page = ReviewPage(
            review_service=review_service,
            timer_state_path=timer_state_path,
        )
        self.analytics_page = AnalyticsPage(analytics_service=analytics_service)

        self.review_page.review_completed.connect(self.dashboard_page.refresh)
        self.review_page.review_completed.connect(self.analytics_page.refresh)

        self._add_page("Dashboard", self.dashboard_page)
        self._add_page("Tasks", self.task_manager_page)
        self._add_page("Review", self.review_page)
        self._add_page("Analytics", self.analytics_page)

        # Keep the sidebar selection and the visible page in sync.
        self.sidebar.currentRowChanged.connect(self._on_page_changed)
        if self.review_page.is_paused:
            self.navigate_to("Review")
        else:
            self.sidebar.setCurrentRow(0)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(left_panel)
        layout.addWidget(self.pages, stretch=1)
        self.setCentralWidget(central)

        self.dashboard_page.set_open_today_seconds(self.open_today_seconds)
        self.dashboard_page.monthly_report_button.clicked.connect(
            self._on_show_monthly_usage_report
        )

        self._usage_timer = QTimer(self)
        self._usage_timer.setInterval(1000)
        self._usage_timer.timeout.connect(self._on_usage_tick)
        self._usage_timer.start()

    @property
    def open_today_seconds(self) -> int:
        return int(self._usage_data.get(_local_today_key(), 0))

    @property
    def open_today_minutes(self) -> int:
        return self.open_today_seconds // 60

    def _on_show_monthly_usage_report(self) -> None:
        self._save_usage_stats()
        rows, total_seconds = compute_monthly_usage_report(self._usage_data)
        self.dashboard_page.show_monthly_usage_report(rows, total_seconds=total_seconds)

    def _on_usage_tick(self) -> None:
        if not self.isVisible() or self.isMinimized() or not is_app_in_foreground():
            return
        today = _local_today_key()
        self._usage_data[today] = int(self._usage_data.get(today, 0)) + 1
        self._unsaved_usage_ticks += 1
        self.dashboard_page.set_open_today_seconds(self._usage_data[today])
        if self._unsaved_usage_ticks >= _USAGE_SAVE_INTERVAL_SECONDS:
            self._save_usage_stats()

    def _load_usage_stats(self) -> dict[str, int]:
        if self._usage_stats_path is None:
            return {}
        data = _parse_usage_dict(self._usage_stats_path)
        if data is not None:
            return data
        bak_path = self._usage_stats_path.with_name(f"{self._usage_stats_path.name}.bak")
        backup = _parse_usage_dict(bak_path)
        if backup is not None:
            logger.warning("Recovered app usage stats from backup file.")
            return backup
        return {}

    def _save_usage_stats(self) -> None:
        self._unsaved_usage_ticks = 0
        if self._usage_stats_path is None:
            return
        try:
            _atomic_write_json(self._usage_stats_path, self._usage_data)
        except OSError as exc:
            logger.warning("Could not persist app usage stats: %s", exc)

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

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._usage_timer.stop()
        self._save_usage_stats()
        self.review_page.save_paused_timer_state()
        super().closeEvent(event)
