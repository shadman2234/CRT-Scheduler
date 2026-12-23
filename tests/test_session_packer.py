"""Focused pytest tests for the read-only 60-min session packer."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from crt.models import Concept, DueTask, Task, TaskType
from crt.scheduling import FSRSScheduler
from crt.services.review_service import pack_review_session

NOW = datetime(2026, 12, 22, 15, 0, 0, tzinfo=UTC)


def _make_due_item(
    scheduler: FSRSScheduler,
    task_id: int,
    *,
    expected_minutes: int,
    due_at: datetime,
    last_reviewed_at: datetime | None = None,
    fsrs_data: str | None = None,
) -> DueTask:
    if fsrs_data is None:
        state = scheduler.create_initial_card(card_id=task_id, created_at=due_at)
        fsrs_data = state.fsrs_data
    concept = Concept(
        id=1,
        domain="DSA",
        topic="Graphs",
        name=f"Concept {task_id}",
        created_at=NOW,
    )
    task = Task(
        id=task_id,
        concept_id=1,
        task_type=TaskType.SRC,
        title=f"Task {task_id}",
        prompt=f"Prompt {task_id}",
        expected_minutes=expected_minutes,
        success_criteria="Criteria",
        is_active=True,
        created_at=NOW,
    )
    return DueTask(
        task=task,
        concept=concept,
        due_at=due_at,
        last_reviewed_at=last_reviewed_at,
        fsrs_data=fsrs_data,
    )


def test_empty_due_queue_returns_empty_plan() -> None:
    plan = pack_review_session([], budget_minutes=60, allow_overflow_minutes=5, as_of=NOW)
    assert plan.session_items == ()
    assert plan.session_minutes == 0
    assert plan.session_count == 0
    assert plan.total_backlog_minutes == 0
    assert plan.total_backlog_count == 0


def test_tier_ordering_prioritizes_reviewed_by_retrievability_then_new_by_due_and_id() -> None:
    scheduler = FSRSScheduler(enable_fuzzing=False)

    # New (Tier 2) items: oldest due_at first, tie-break by task.id.
    new_later = _make_due_item(
        scheduler, 10, expected_minutes=10, due_at=NOW - timedelta(hours=1)
    )
    new_earlier_high_id = _make_due_item(
        scheduler, 5, expected_minutes=10, due_at=NOW - timedelta(hours=3)
    )
    new_earlier_low_id = _make_due_item(
        scheduler, 2, expected_minutes=10, due_at=NOW - timedelta(hours=3)
    )

    # Reviewed (Tier 1) items: craft one reviewed long ago (lower retrievability)
    # and one reviewed recently (higher retrievability).
    init_old = scheduler.create_initial_card(card_id=1, created_at=NOW - timedelta(days=30))
    reviewed_old_state = scheduler.schedule_review(
        init_old.fsrs_data, 1, reviewed_at=NOW - timedelta(days=20), duration_seconds=300
    )
    tier1_low_r = _make_due_item(
        scheduler,
        1,
        expected_minutes=10,
        due_at=reviewed_old_state.due_at,
        last_reviewed_at=reviewed_old_state.last_reviewed_at,
        fsrs_data=reviewed_old_state.fsrs_data,
    )

    init_recent = scheduler.create_initial_card(card_id=20, created_at=NOW - timedelta(hours=2))
    reviewed_recent_state = scheduler.schedule_review(
        init_recent.fsrs_data, 4, reviewed_at=NOW - timedelta(hours=1), duration_seconds=300
    )
    tier1_high_r = _make_due_item(
        scheduler,
        20,
        expected_minutes=10,
        due_at=reviewed_recent_state.due_at,
        last_reviewed_at=reviewed_recent_state.last_reviewed_at,
        fsrs_data=reviewed_recent_state.fsrs_data,
    )

    plan = pack_review_session(
        [new_later, tier1_high_r, new_earlier_high_id, tier1_low_r, new_earlier_low_id],
        budget_minutes=60,
        allow_overflow_minutes=5,
        scheduler=scheduler,
        as_of=NOW,
    )

    assert [item.task.id for item in plan.session_items] == [1, 20, 2, 5, 10]
    assert plan.session_count == 5
    assert plan.session_minutes == 50
    assert plan.total_backlog_count == 5
    assert plan.total_backlog_minutes == 50


def test_budget_packing_allows_single_overflow_and_tracks_backlog() -> None:
    scheduler = FSRSScheduler(enable_fuzzing=False)
    items = [
        _make_due_item(scheduler, 1, expected_minutes=30, due_at=NOW - timedelta(hours=4)),
        _make_due_item(scheduler, 2, expected_minutes=20, due_at=NOW - timedelta(hours=3)),
        _make_due_item(scheduler, 3, expected_minutes=14, due_at=NOW - timedelta(hours=2)),
        _make_due_item(scheduler, 4, expected_minutes=10, due_at=NOW - timedelta(hours=1)),
    ]

    plan = pack_review_session(
        items, budget_minutes=60, allow_overflow_minutes=5, scheduler=scheduler, as_of=NOW
    )

    # 30 + 20 = 50 <= 60; +14 = 64 <= 65 (single overflow allowed); stops before 4.
    assert [item.task.id for item in plan.session_items] == [1, 2, 3]
    assert plan.session_minutes == 64
    assert plan.session_count == 3
    assert plan.total_backlog_minutes == 74
    assert plan.total_backlog_count == 4


def test_first_item_exceeding_budget_is_still_included() -> None:
    scheduler = FSRSScheduler(enable_fuzzing=False)
    items = [
        _make_due_item(scheduler, 1, expected_minutes=90, due_at=NOW - timedelta(hours=2)),
        _make_due_item(scheduler, 2, expected_minutes=10, due_at=NOW - timedelta(hours=1)),
    ]

    plan = pack_review_session(
        items, budget_minutes=60, allow_overflow_minutes=5, scheduler=scheduler, as_of=NOW
    )

    assert [item.task.id for item in plan.session_items] == [1]
    assert plan.session_minutes == 90
    assert plan.session_count == 1
    assert plan.total_backlog_minutes == 100
    assert plan.total_backlog_count == 2
