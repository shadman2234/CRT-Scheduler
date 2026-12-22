"""Dashboard and weekly analytics computations backed by persisted SQLite data.

This module must not import `PySide6` or `sqlite3` directly.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

from crt.models import (
    DailyReviewCount,
    DashboardSummary,
    DueTask,
    ReviewDetail,
    ReviewRating,
    Task,
    TaskType,
    TopicReviewCount,
    WeeklyAnalytics,
    utc_now,
)
from crt.repositories.sqlite_repository import SQLiteRepository


def _local_day_bounds(now: datetime | None = None) -> tuple[datetime, datetime, date]:
    """Return `(start_of_today_utc, end_of_today_utc, local_today)` for `now`.

    If `now` has an explicit timezone, its own tzinfo defines the local calendar day;
    if `now` is `None`, the system local timezone is used.
    """
    if now is None:
        local_now = utc_now().astimezone()
    else:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Timestamps must be timezone-aware.")
        local_now = now

    start_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC), start_local.date()


def compute_dashboard_summary(
    *,
    active_tasks: Sequence[Task],
    due_tasks: Sequence[DueTask],
    todays_reviews: Sequence[ReviewDetail],
    now: datetime | None = None,
) -> DashboardSummary:
    """Compute dashboard workload and today's completed review counts.

    - `overdue_count`: active due tasks with `due_at < start_of_today_utc`.
    - `due_today_count`: active due tasks with `start_of_today_utc <= due_at < end_of_today_utc`.
    - `estimated_remaining_minutes`: sum of `expected_minutes` for all overdue + due-today tasks.
    """
    start_utc, end_utc, _ = _local_day_bounds(now)

    src_count = sum(1 for t in active_tasks if t.task_type == TaskType.SRC)
    acr_count = sum(1 for t in active_tasks if t.task_type == TaskType.ACR)

    overdue_count = 0
    due_today_count = 0
    remaining_minutes = 0

    for item in due_tasks:
        if item.due_at < start_utc:
            overdue_count += 1
            remaining_minutes += item.task.expected_minutes
        elif item.due_at < end_utc:
            due_today_count += 1
            remaining_minutes += item.task.expected_minutes

    completed_today = sum(
        1 for rev in todays_reviews if start_utc <= rev.reviewed_at < end_utc
    )

    return DashboardSummary(
        total_active_tasks=len(active_tasks),
        src_active_count=src_count,
        acr_active_count=acr_count,
        due_today_count=due_today_count,
        overdue_count=overdue_count,
        reviews_completed_today=completed_today,
        estimated_remaining_minutes=remaining_minutes,
    )


def compute_weekly_analytics(
    reviews: Sequence[ReviewDetail],
    *,
    now: datetime | None = None,
) -> WeeklyAnalytics:
    """Compute 7-day analytics (today and the preceding 6 local calendar days)."""
    if now is None:
        local_now = utc_now().astimezone()
    else:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Timestamps must be timezone-aware.")
        local_now = now

    local_tz = local_now.tzinfo
    end_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    start_local = end_local - timedelta(days=7)
    start_utc = start_local.astimezone(UTC)
    end_utc = end_local.astimezone(UTC)

    start_date = start_local.date()
    end_date = (end_local - timedelta(days=1)).date()

    counts_by_day: dict[date, int] = {
        start_date + timedelta(days=offset): 0 for offset in range(7)
    }
    rating_counts: dict[ReviewRating, int] = {rating: 0 for rating in ReviewRating}
    topic_totals: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])

    total_reviews = 0
    total_duration = 0
    src_reviews = 0
    acr_reviews = 0

    for rev in reviews:
        if not (start_utc <= rev.reviewed_at < end_utc):
            continue
        total_reviews += 1
        total_duration += rev.duration_seconds

        local_day = rev.reviewed_at.astimezone(local_tz).date()
        if local_day in counts_by_day:
            counts_by_day[local_day] += 1

        if rev.task_type == TaskType.SRC:
            src_reviews += 1
        elif rev.task_type == TaskType.ACR:
            acr_reviews += 1

        rating_counts[rev.rating] = rating_counts.get(rev.rating, 0) + 1

        topic_bucket = topic_totals[(rev.domain, rev.topic)]
        topic_bucket[0] += 1
        topic_bucket[1] += rev.duration_seconds

    daily_counts = tuple(
        DailyReviewCount(day=day, count=counts_by_day[day])
        for day in sorted(counts_by_day)
    )
    topic_breakdown = tuple(
        TopicReviewCount(
            domain=domain,
            topic=topic,
            count=vals[0],
            total_seconds=vals[1],
        )
        for (domain, topic), vals in sorted(
            topic_totals.items(),
            key=lambda item: (-item[1][0], item[0][0], item[0][1]),
        )
    )

    return WeeklyAnalytics(
        start_date=start_date,
        end_date=end_date,
        daily_counts=daily_counts,
        total_reviews=total_reviews,
        total_duration_seconds=total_duration,
        src_reviews=src_reviews,
        acr_reviews=acr_reviews,
        rating_counts=rating_counts,
        topic_breakdown=topic_breakdown,
    )


class AnalyticsService:
    """Service querying persisted repository data to produce dashboard & weekly metrics."""

    def __init__(self, repository: SQLiteRepository) -> None:
        if not isinstance(repository, SQLiteRepository):
            raise TypeError("repository must be a SQLiteRepository instance.")
        self._repository = repository

    def get_dashboard_summary(self, *, now: datetime | None = None) -> DashboardSummary:
        start_utc, end_utc, _ = _local_day_bounds(now)
        active_tasks = self._repository.list_tasks(active_only=True)
        due_tasks = self._repository.get_due_tasks(as_of=end_utc - timedelta(microseconds=1))
        todays_reviews = self._repository.list_review_details(
            start_at=start_utc,
            end_at=end_utc,
        )
        return compute_dashboard_summary(
            active_tasks=active_tasks,
            due_tasks=due_tasks,
            todays_reviews=todays_reviews,
            now=now,
        )

    def get_weekly_analytics(self, *, now: datetime | None = None) -> WeeklyAnalytics:
        _, end_utc, _ = _local_day_bounds(now)
        start_utc = end_utc - timedelta(days=7)
        reviews = self._repository.list_review_details(start_at=start_utc, end_at=end_utc)
        return compute_weekly_analytics(reviews, now=now)
