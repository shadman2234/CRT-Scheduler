"""Unit tests for the Phase 3 FSRS scheduling adapter (`crt.scheduling.fsrs_scheduler`).

All tests use deterministic UTC timestamps and verify scheduling calculations
against the installed `fsrs` package's public API rather than hard-coded intervals.
"""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fsrs import Card, Rating, Scheduler

import crt.scheduling.fsrs_scheduler as adapter_module
from crt.models import CardState, ReviewRating
from crt.scheduling import (
    CardSerializationError,
    FSRSScheduler,
    SchedulingValidationError,
)
from crt.scheduling.fsrs_scheduler import (
    DEFAULT_LEARNING_STEPS,
    DEFAULT_MIN_INTERVAL_DAYS,
    DEFAULT_RELEARNING_STEPS,
)

T0 = datetime(2026, 12, 22, 9, 0, 0, tzinfo=UTC)
RATING_PAIRS: list[tuple[ReviewRating, Rating]] = [
    (ReviewRating.AGAIN, Rating.Again),
    (ReviewRating.HARD, Rating.Hard),
    (ReviewRating.GOOD, Rating.Good),
    (ReviewRating.EASY, Rating.Easy),
]


@pytest.fixture
def adapter() -> FSRSScheduler:
    return FSRSScheduler(enable_fuzzing=False)


@pytest.fixture
def reference_scheduler() -> Scheduler:
    return Scheduler(
        enable_fuzzing=False,
        learning_steps=DEFAULT_LEARNING_STEPS,
        relearning_steps=DEFAULT_RELEARNING_STEPS,
    )


def _apply_floor(due_at: datetime, reviewed_at: datetime, rating: ReviewRating) -> datetime:
    floor_due = reviewed_at + timedelta(days=DEFAULT_MIN_INTERVAL_DAYS[rating])
    return max(due_at, floor_due)


# ------------------------------------------------ Architecture boundaries


def test_scheduler_module_is_independent_of_sqlite_and_pyside6() -> None:
    tree = ast.parse(Path(adapter_module.__file__).read_text(encoding="utf-8"))
    imported_roots: set[str] = set()
    imported_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_modules.add(alias.name)
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.add(node.module)
            imported_roots.add(node.module.split(".")[0])

    assert "sqlite3" not in imported_roots
    assert "PySide6" not in imported_roots
    assert not any(mod.startswith("crt.repositories") for mod in imported_modules)
    assert not any(mod.startswith("crt.ui") for mod in imported_modules)


# ------------------------------------------------ Initial card creation


def test_create_initial_card_matches_fsrs_library_and_is_immediately_due(
    adapter: FSRSScheduler,
) -> None:
    state = adapter.create_initial_card(card_id=101, created_at=T0)
    ref_card = Card(card_id=101, due=T0)

    assert isinstance(state, CardState)
    assert state.due_at == T0
    assert state.due_at.tzinfo == UTC
    assert state.last_reviewed_at is None

    restored = adapter.deserialize_card(state.fsrs_data)
    assert restored.to_dict() == ref_card.to_dict()


def test_create_initial_card_normalizes_non_utc_timezone_to_utc(
    adapter: FSRSScheduler,
) -> None:
    plus_six = timezone(timedelta(hours=6))
    local_created = datetime(2026, 12, 22, 15, 0, 0, tzinfo=plus_six)

    state = adapter.create_initial_card(card_id=7, created_at=local_created)
    assert state.due_at == T0
    assert state.due_at.utcoffset() == timedelta(0)

    restored = adapter.deserialize_card(state.fsrs_data)
    assert restored.due == T0
    assert restored.due.utcoffset() == timedelta(0)


@pytest.mark.parametrize("bad_card_id", [0, -5, True, False, "1", 1.5])
def test_create_initial_card_rejects_invalid_card_id(
    adapter: FSRSScheduler, bad_card_id: Any
) -> None:
    with pytest.raises(SchedulingValidationError):
        adapter.create_initial_card(card_id=bad_card_id, created_at=T0)


def test_create_initial_card_rejects_naive_datetime(adapter: FSRSScheduler) -> None:
    naive = datetime(2026, 12, 22, 9, 0, 0)
    with pytest.raises(SchedulingValidationError, match="timezone-aware"):
        adapter.create_initial_card(card_id=1, created_at=naive)


# ------------------------------------------------ Serialization round trips


def test_serialize_and_deserialize_round_trip_unreviewed_and_reviewed_cards(
    adapter: FSRSScheduler,
) -> None:
    initial = adapter.create_initial_card(card_id=55, created_at=T0)
    unreviewed_card = adapter.deserialize_card(initial.fsrs_data)
    assert adapter.serialize_card(unreviewed_card) == initial.fsrs_data
    assert adapter.deserialize_card(adapter.serialize_card(unreviewed_card)).to_dict() == (
        unreviewed_card.to_dict()
    )

    reviewed = adapter.schedule_review(
        initial.fsrs_data,
        ReviewRating.GOOD,
        reviewed_at=T0,
        duration_seconds=720,
    )
    reviewed_card = adapter.deserialize_card(reviewed.fsrs_data)
    re_serialized = adapter.serialize_card(reviewed_card)
    round_tripped = adapter.deserialize_card(re_serialized)

    assert round_tripped.to_dict() == reviewed_card.to_dict()
    assert round_tripped.due == reviewed.due_at
    assert round_tripped.last_review == reviewed.last_reviewed_at


@pytest.mark.parametrize(
    "bad_payload",
    [
        "",
        "   ",
        "not json",
        "{",
        "42",
        "[]",
        "null",
        '"string"',
        "{}",
        '{"card_id": 1}',
        None,
        123,
    ],
)
def test_deserialize_card_rejects_malformed_inputs(
    adapter: FSRSScheduler, bad_payload: Any
) -> None:
    with pytest.raises(CardSerializationError):
        adapter.deserialize_card(bad_payload)


def test_serialize_card_rejects_non_card_object(adapter: FSRSScheduler) -> None:
    with pytest.raises(CardSerializationError):
        adapter.serialize_card({"card_id": 1})  # type: ignore[arg-type]


# ------------------------------------------------ All four ratings & FSRS parity


@pytest.mark.parametrize(("domain_rating", "fsrs_rating"), RATING_PAIRS)
def test_all_four_ratings_match_installed_fsrs_public_api(
    adapter: FSRSScheduler,
    reference_scheduler: Scheduler,
    domain_rating: ReviewRating,
    fsrs_rating: Rating,
) -> None:
    initial = adapter.create_initial_card(card_id=12, created_at=T0)
    review_time = T0 + timedelta(minutes=5)
    duration_sec = 750

    result_enum = adapter.schedule_review(
        initial.fsrs_data,
        domain_rating,
        reviewed_at=review_time,
        duration_seconds=duration_sec,
    )
    result_int = adapter.schedule_review(
        initial.fsrs_data,
        int(domain_rating),
        reviewed_at=review_time,
        duration_seconds=duration_sec,
    )

    ref_initial = Card(card_id=12, due=T0)
    expected_card, _ = reference_scheduler.review_card(
        ref_initial,
        fsrs_rating,
        review_datetime=review_time,
        review_duration=duration_sec * 1000,
    )
    expected_card.due = _apply_floor(expected_card.due, review_time, domain_rating)

    assert result_enum == result_int
    assert result_enum.due_at == expected_card.due
    assert result_enum.last_reviewed_at == expected_card.last_review == review_time
    assert result_enum.due_at > review_time

    deserialized = adapter.deserialize_card(result_enum.fsrs_data)
    assert deserialized.to_dict() == expected_card.to_dict()
    assert deserialized.stability is not None
    assert deserialized.difficulty is not None


def test_four_ratings_produce_non_decreasing_due_dates(adapter: FSRSScheduler) -> None:
    initial = adapter.create_initial_card(card_id=1, created_at=T0)
    due_by_rating = {
        rating: adapter.schedule_review(
            initial.fsrs_data, rating, reviewed_at=T0, duration_seconds=600
        ).due_at
        for rating in (
            ReviewRating.AGAIN,
            ReviewRating.HARD,
            ReviewRating.GOOD,
            ReviewRating.EASY,
        )
    }

    assert T0 < due_by_rating[ReviewRating.AGAIN]
    assert due_by_rating[ReviewRating.AGAIN] <= due_by_rating[ReviewRating.HARD]
    assert due_by_rating[ReviewRating.HARD] <= due_by_rating[ReviewRating.GOOD]
    assert due_by_rating[ReviewRating.GOOD] <= due_by_rating[ReviewRating.EASY]
    assert due_by_rating[ReviewRating.AGAIN] < due_by_rating[ReviewRating.EASY]


def test_multi_step_review_sequence_matches_installed_fsrs_scheduler(
    adapter: FSRSScheduler,
    reference_scheduler: Scheduler,
) -> None:
    state = adapter.create_initial_card(card_id=99, created_at=T0)
    ref_card = Card(card_id=99, due=T0)

    sequence = [
        (ReviewRating.GOOD, Rating.Good, 600),
        (ReviewRating.GOOD, Rating.Good, 720),
        (ReviewRating.AGAIN, Rating.Again, 900),
        (ReviewRating.HARD, Rating.Hard, 810),
        (ReviewRating.EASY, Rating.Easy, 540),
    ]

    for domain_rating, fsrs_rating, duration_sec in sequence:
        # Review right when the card becomes due (plus an overdue offset on one step).
        review_dt = state.due_at + (
            timedelta(hours=6) if domain_rating == ReviewRating.AGAIN else timedelta(0)
        )
        state = adapter.schedule_review(
            state.fsrs_data,
            domain_rating,
            reviewed_at=review_dt,
            duration_seconds=duration_sec,
        )
        ref_card, _ = reference_scheduler.review_card(
            ref_card,
            fsrs_rating,
            review_datetime=review_dt,
            review_duration=duration_sec * 1000,
        )
        ref_card.due = _apply_floor(ref_card.due, review_dt, domain_rating)

        assert state.due_at == ref_card.due
        assert state.last_reviewed_at == ref_card.last_review == review_dt
        assert adapter.deserialize_card(state.fsrs_data).to_dict() == ref_card.to_dict()


def test_schedule_review_converts_non_utc_review_timestamp_to_utc(
    adapter: FSRSScheduler,
    reference_scheduler: Scheduler,
) -> None:
    initial = adapter.create_initial_card(card_id=3, created_at=T0)
    tz_minus_five = timezone(timedelta(hours=-5))
    local_review = datetime(2026, 12, 22, 5, 0, 0, tzinfo=tz_minus_five)  # 10:00 UTC

    updated = adapter.schedule_review(
        initial.fsrs_data,
        ReviewRating.GOOD,
        reviewed_at=local_review,
        duration_seconds=600,
    )
    expected_card, _ = reference_scheduler.review_card(
        Card(card_id=3, due=T0),
        Rating.Good,
        review_datetime=local_review.astimezone(UTC),
        review_duration=600 * 1000,
    )
    expected_card.due = _apply_floor(
        expected_card.due, local_review.astimezone(UTC), ReviewRating.GOOD
    )

    assert updated.due_at == expected_card.due
    assert updated.due_at.utcoffset() == timedelta(0)
    assert updated.last_reviewed_at == datetime(2026, 12, 22, 10, 0, 0, tzinfo=UTC)


# ------------------------------------------------ Invalid inputs


@pytest.mark.parametrize(
    "bad_rating",
    [0, 5, -1, 99, 2.5, True, False, None, "", "Good", "AGAIN", [3]],
)
def test_schedule_review_rejects_invalid_ratings(
    adapter: FSRSScheduler, bad_rating: Any
) -> None:
    initial = adapter.create_initial_card(card_id=1, created_at=T0)
    with pytest.raises(SchedulingValidationError):
        adapter.schedule_review(initial.fsrs_data, bad_rating, reviewed_at=T0)


@pytest.mark.parametrize("bad_duration", [-1, -600, 1.5, "600", True, False])
def test_schedule_review_rejects_invalid_durations(
    adapter: FSRSScheduler, bad_duration: Any
) -> None:
    initial = adapter.create_initial_card(card_id=1, created_at=T0)
    with pytest.raises(SchedulingValidationError):
        adapter.schedule_review(
            initial.fsrs_data,
            ReviewRating.GOOD,
            reviewed_at=T0,
            duration_seconds=bad_duration,
        )


def test_schedule_review_rejects_naive_review_timestamp(adapter: FSRSScheduler) -> None:
    initial = adapter.create_initial_card(card_id=1, created_at=T0)
    naive = datetime(2026, 12, 22, 10, 0, 0)
    with pytest.raises(SchedulingValidationError, match="timezone-aware"):
        adapter.schedule_review(
            initial.fsrs_data,
            ReviewRating.GOOD,
            reviewed_at=naive,
            duration_seconds=600,
        )
