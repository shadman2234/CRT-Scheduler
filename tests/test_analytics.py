"""Focused pytest tests for Phase 5 Dashboard and Weekly Analytics."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import crt.analytics.weekly as weekly_module
import crt.ui.analytics as analytics_ui_module
import crt.ui.dashboard as dashboard_ui_module
from crt.analytics import AnalyticsService
from crt.main import build_application_window
from crt.models import ReviewRating, TaskType
from crt.repositories import SQLiteRepository
from crt.scheduling import FSRSScheduler
from crt.services import ReviewService
from crt.ui.analytics import AnalyticsPage
from crt.ui.dashboard import DashboardPage

NOW = datetime(2026, 12, 22, 15, 0, 0, tzinfo=UTC)


@pytest.fixture
def db_file(tmp_path: Path) -> Path:
    return tmp_path / "analytics.db"


@pytest.fixture
def env(
    db_file: Path,
) -> Iterator[tuple[SQLiteRepository, ReviewService, AnalyticsService]]:
    repo = SQLiteRepository(db_file)
    scheduler = FSRSScheduler(enable_fuzzing=False)
    review_service = ReviewService(repo, scheduler)
    analytics_service = AnalyticsService(repo)
    yield repo, review_service, analytics_service
    repo.close()


# ------------------------------------------------ Architecture boundaries


def test_analytics_and_ui_modules_respect_layer_boundaries() -> None:
    def imported_names(mod: object) -> tuple[set[str], set[str]]:
        tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
        roots: set[str] = set()
        modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    modules.add(alias.name)
                    roots.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
                roots.add(node.module.split(".")[0])
        return roots, modules

    w_roots, w_mods = imported_names(weekly_module)
    assert "PySide6" not in w_roots
    assert "sqlite3" not in w_roots
    assert "fsrs" not in w_roots
    assert not any(m.startswith("crt.ui") for m in w_mods)

    for ui_mod in (dashboard_ui_module, analytics_ui_module):
        u_roots, u_mods = imported_names(ui_mod)
        assert "sqlite3" not in u_roots
        assert "fsrs" not in u_roots
        assert not any(m.startswith("crt.scheduling") for m in u_mods)


# ------------------------------------------------ Empty database handling


def test_empty_database_returns_zeroed_dashboard_and_weekly_analytics(
    qapp, env
) -> None:
    _repo, _review_service, analytics_service = env

    summary = analytics_service.get_dashboard_summary(now=NOW)
    assert summary.total_active_tasks == 0
    assert summary.src_active_count == 0
    assert summary.acr_active_count == 0
    assert summary.due_today_count == 0
    assert summary.overdue_count == 0
    assert summary.reviews_completed_today == 0
    assert summary.estimated_remaining_minutes == 0

    weekly = analytics_service.get_weekly_analytics(now=NOW)
    assert weekly.total_reviews == 0
    assert weekly.total_duration_seconds == 0
    assert weekly.src_reviews == 0
    assert weekly.acr_reviews == 0
    assert len(weekly.daily_counts) == 7
    assert all(day.count == 0 for day in weekly.daily_counts)
    assert weekly.rating_counts == {
        ReviewRating.AGAIN: 0,
        ReviewRating.HARD: 0,
        ReviewRating.GOOD: 0,
        ReviewRating.EASY: 0,
    }
    assert weekly.topic_breakdown == ()

    dash_page = DashboardPage(analytics_service, now_provider=lambda: NOW)
    analytics_page = AnalyticsPage(analytics_service, now_provider=lambda: NOW)
    try:
        assert dash_page.total_active_value.text() == "0"
        assert dash_page.due_today_value.text() == "0 min  ·  0 tasks"
        assert dash_page.backlog_time_value.text() == "0 min"
        assert dash_page.backlog_count_label.text() == "0 tasks"
        assert analytics_page.total_reviews_value.text() == "0"
        assert analytics_page.daily_table.rowCount() == 7
        assert analytics_page.topic_table.rowCount() == 0
    finally:
        dash_page.close()
        dash_page.deleteLater()
        analytics_page.close()
        analytics_page.deleteLater()


# ------------------------------------------------ Dashboard metrics


def test_dashboard_summary_counts_active_due_overdue_completed_and_remaining_time(
    env,
) -> None:
    repo, review_service, analytics_service = env
    dsa = repo.create_concept(domain="DSA", topic="Graphs", name="BFS", created_at=NOW)
    ml = repo.create_concept(domain="ML", topic="Attention", name="Softmax", created_at=NOW)

    # 1. Overdue SRC task (due yesterday) -> 10 min
    overdue_src = review_service.create_task(
        concept_id=dsa.id,
        task_type=TaskType.SRC,
        title="Overdue BFS",
        prompt="Prompt",
        expected_minutes=10,
        success_criteria="Criteria",
        created_at=NOW - timedelta(days=1),
    )

    # 2. Due today ACR task -> 15 min
    due_today_acr = review_service.create_task(
        concept_id=ml.id,
        task_type=TaskType.ACR,
        title="Due Today Softmax",
        prompt="Prompt",
        expected_minutes=15,
        success_criteria="Criteria",
        created_at=NOW - timedelta(hours=2),
    )

    # 3. Reviewed today with EASY -> scheduled in future, counts toward reviews_completed_today
    reviewed_today_src = review_service.create_task(
        concept_id=dsa.id,
        task_type=TaskType.SRC,
        title="Reviewed Today",
        prompt="Prompt",
        expected_minutes=12,
        success_criteria="Criteria",
        created_at=NOW - timedelta(hours=3),
    )
    review_service.record_review(
        reviewed_today_src.id,
        ReviewRating.EASY,
        duration_seconds=600,
        reviewed_at=NOW - timedelta(hours=1),
    )

    # 4. Archived task -> excluded from active, due, and remaining time
    archived_acr = review_service.create_task(
        concept_id=ml.id,
        task_type=TaskType.ACR,
        title="Archived Task",
        prompt="Prompt",
        expected_minutes=20,
        success_criteria="Criteria",
        created_at=NOW - timedelta(days=2),
    )
    repo.archive_task(archived_acr.id)

    summary = analytics_service.get_dashboard_summary(now=NOW)
    assert summary.total_active_tasks == 3
    assert summary.src_active_count == 2  # overdue_src + reviewed_today_src
    assert summary.acr_active_count == 1  # due_today_acr
    assert summary.overdue_count == 1     # overdue_src
    assert summary.due_today_count == 1   # due_today_acr
    assert summary.reviews_completed_today == 1
    assert summary.estimated_remaining_minutes == 25  # 10 + 15
    assert overdue_src.id != due_today_acr.id


# ------------------------------------------------ Weekly analytics


def test_weekly_analytics_computes_daily_src_acr_ratings_and_topic_breakdown(
    env,
) -> None:
    repo, review_service, analytics_service = env
    dsa = repo.create_concept(domain="DSA", topic="Graphs", name="Dijkstra", created_at=NOW)
    sys_con = repo.create_concept(
        domain="Systems", topic="Storage", name="WAL", created_at=NOW
    )

    t_src = review_service.create_task(
        concept_id=dsa.id,
        task_type=TaskType.SRC,
        title="Dijkstra proof",
        prompt="Prompt",
        expected_minutes=10,
        success_criteria="Criteria",
        created_at=NOW - timedelta(days=10),
    )
    t_acr = review_service.create_task(
        concept_id=sys_con.id,
        task_type=TaskType.ACR,
        title="WAL recovery",
        prompt="Prompt",
        expected_minutes=15,
        success_criteria="Criteria",
        created_at=NOW - timedelta(days=10),
    )

    # Outside 7-day window (8 days ago) -> must be excluded
    review_service.record_review(
        t_src.id,
        ReviewRating.GOOD,
        duration_seconds=500,
        reviewed_at=NOW - timedelta(days=8),
    )

    # Inside 7-day window:
    # Day -5: 1 SRC (AGAIN, 300s)
    review_service.record_review(
        t_src.id,
        ReviewRating.AGAIN,
        duration_seconds=300,
        reviewed_at=NOW - timedelta(days=5),
    )
    # Day -2: 1 ACR (HARD, 720s)
    review_service.record_review(
        t_acr.id,
        ReviewRating.HARD,
        duration_seconds=720,
        reviewed_at=NOW - timedelta(days=2),
    )
    # Today: 1 SRC (GOOD, 480s) + 1 ACR (EASY, 600s)
    review_service.record_review(
        t_src.id,
        ReviewRating.GOOD,
        duration_seconds=480,
        reviewed_at=NOW - timedelta(hours=2),
    )
    review_service.record_review(
        t_acr.id,
        ReviewRating.EASY,
        duration_seconds=600,
        reviewed_at=NOW - timedelta(hours=1),
    )

    report = analytics_service.get_weekly_analytics(now=NOW)
    assert report.start_date == (NOW - timedelta(days=6)).date()
    assert report.end_date == NOW.date()
    assert report.total_reviews == 4
    assert report.total_duration_seconds == 300 + 720 + 480 + 600
    assert report.src_reviews == 2
    assert report.acr_reviews == 2
    assert report.rating_counts == {
        ReviewRating.AGAIN: 1,
        ReviewRating.HARD: 1,
        ReviewRating.GOOD: 1,
        ReviewRating.EASY: 1,
    }

    counts_map = {entry.day: entry.count for entry in report.daily_counts}
    assert len(counts_map) == 7
    assert counts_map[(NOW - timedelta(days=5)).date()] == 1
    assert counts_map[(NOW - timedelta(days=2)).date()] == 1
    assert counts_map[NOW.date()] == 2
    assert counts_map[(NOW - timedelta(days=1)).date()] == 0

    assert len(report.topic_breakdown) == 2
    by_topic = {(t.domain, t.topic): t for t in report.topic_breakdown}
    assert by_topic[("DSA", "Graphs")].count == 2
    assert by_topic[("DSA", "Graphs")].total_seconds == 780
    assert by_topic[("Systems", "Storage")].count == 2
    assert by_topic[("Systems", "Storage")].total_seconds == 1320


# ------------------------------------------------ Post-review UI refresh


def test_dashboard_and_analytics_refresh_automatically_after_review(
    qapp, db_file: Path
) -> None:
    window, repo = build_application_window(db_file)
    try:
        concept = repo.create_concept(domain="DSA", topic="Trees", name="Trie")
        window.task_manager_page.refresh()
        window.task_manager_page.task_title_input.setText("Implement Trie")
        window.task_manager_page.task_minutes_input.setValue(12)
        window.task_manager_page.task_prompt_input.setPlainText("Insert and search words.")
        window.task_manager_page.task_criteria_input.setPlainText("O(L) lookup.")
        window.task_manager_page.save_task_button.click()

        window.dashboard_page.refresh()
        assert window.dashboard_page.total_active_value.text() == "1"
        assert window.dashboard_page.completed_today_value.text() == "0"
        assert window.dashboard_page.due_today_value.text() == "12 min  ·  1 task"
        assert window.dashboard_page.backlog_time_value.text() == "12 min"
        assert window.dashboard_page.backlog_count_label.text() == "1 task"

        # Complete a review via ReviewPage; Dashboard & Analytics should auto-refresh.
        window.review_page._enable_mutation = False
        window.navigate_to("Review")
        window.review_page.start_button.click()
        window.review_page.finish_button.click()
        window.review_page.easy_button.click()

        assert window.dashboard_page.completed_today_value.text() == "1"
        assert window.dashboard_page.due_today_value.text() == "0 min  ·  0 tasks"
        assert window.dashboard_page.backlog_time_value.text() == "0 min"
        assert window.dashboard_page.backlog_count_label.text() == "0 tasks"
        assert window.analytics_page.total_reviews_value.text() == "1"
        assert window.analytics_page.topic_table.rowCount() == 1
    finally:
        window.close()
        window.deleteLater()
        repo.close()
