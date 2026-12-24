"""Integration tests for Phase 3 `ReviewService`, `FSRSScheduler`, and `SQLiteRepository`.

Uses isolated temporary SQLite database files, deterministic UTC timestamps, and the
installed `fsrs` package's public API as the scheduling oracle (no hard-coded intervals).
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fsrs import Card, Rating, Scheduler

import crt.services.review_service as service_module
from crt.models import CardState, Concept, ReviewRating, Task, TaskType
from crt.repositories import (
    IntegrityConstraintError,
    NotFoundError,
    SQLiteRepository,
    open_connection,
)
from crt.scheduling import FSRSScheduler
from crt.scheduling.fsrs_scheduler import (
    DEFAULT_LEARNING_STEPS,
    DEFAULT_MIN_INTERVAL_DAYS,
    DEFAULT_RELEARNING_STEPS,
)


def _make_ref_scheduler() -> Scheduler:
    return Scheduler(
        enable_fuzzing=False,
        learning_steps=DEFAULT_LEARNING_STEPS,
        relearning_steps=DEFAULT_RELEARNING_STEPS,
    )


def _apply_floor(due_at: datetime, reviewed_at: datetime, rating: ReviewRating) -> datetime:
    floor_due = reviewed_at + timedelta(days=DEFAULT_MIN_INTERVAL_DAYS[rating])
    return max(due_at, floor_due)
from crt.services import ReviewService, ReviewValidationError

T0 = datetime(2026, 12, 22, 9, 0, 0, tzinfo=UTC)
RATING_PAIRS: list[tuple[ReviewRating, Rating]] = [
    (ReviewRating.AGAIN, Rating.Again),
    (ReviewRating.HARD, Rating.Hard),
    (ReviewRating.GOOD, Rating.Good),
    (ReviewRating.EASY, Rating.Easy),
]


@pytest.fixture
def db_file(tmp_path: Path) -> Path:
    return tmp_path / "crt_phase3.db"


@pytest.fixture
def repo(db_file: Path) -> Iterator[SQLiteRepository]:
    repository = SQLiteRepository(db_file)
    yield repository
    repository.close()


@pytest.fixture
def scheduler() -> FSRSScheduler:
    return FSRSScheduler(enable_fuzzing=False)


@pytest.fixture
def service(repo: SQLiteRepository, scheduler: FSRSScheduler) -> ReviewService:
    return ReviewService(repo, scheduler)


@pytest.fixture
def concept(repo: SQLiteRepository) -> Concept:
    return repo.create_concept(
        domain="DSA",
        topic="Shortest Paths",
        name="Bellman-Ford",
        created_at=T0,
    )


def _create_scheduled_task(
    service: ReviewService,
    concept_id: int,
    *,
    task_type: TaskType = TaskType.SRC,
    title: str = "Bellman-Ford Negative Cycle Detection",
    created_at: datetime = T0,
) -> Task:
    return service.create_task(
        concept_id=concept_id,
        task_type=task_type,
        title=title,
        prompt="Explain V-1 relaxations and V-th pass negative cycle check.",
        expected_minutes=12,
        success_criteria="Proves optimal substructure and cycle witness recovery.",
        created_at=created_at,
    )


# ------------------------------------------------ Architecture boundaries


def test_review_service_does_not_import_pyside6_or_sqlite3() -> None:
    tree = ast.parse(Path(service_module.__file__).read_text(encoding="utf-8"))
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".")[0])

    assert "PySide6" not in imported_roots
    assert "sqlite3" not in imported_roots
    assert "fsrs" not in imported_roots


# ------------------------------------------------ Initial card setup & due tasks


@pytest.mark.parametrize("task_type", [TaskType.SRC, TaskType.ACR])
def test_create_task_initializes_fsrs_card_and_makes_task_immediately_due(
    service: ReviewService,
    concept: Concept,
    task_type: TaskType,
) -> None:
    task = _create_scheduled_task(
        service, concept.id, task_type=task_type, title=f"{task_type.value} Recall"
    )
    card = service.get_task_card(task.id)

    assert card is not None
    assert card.task_id == task.id
    assert card.due_at == T0
    assert card.last_reviewed_at is None
    assert Card.from_json(card.fsrs_data).to_dict() == Card(card_id=task.id, due=T0).to_dict()

    # Eligible for initial review at creation time, not before.
    assert service.get_due_tasks(as_of=T0 - timedelta(seconds=1)) == []
    due_now = service.get_due_tasks(as_of=T0)
    assert [d.task.id for d in due_now] == [task.id]
    assert due_now[0].fsrs_data == card.fsrs_data


def test_initialize_task_card_for_existing_repository_task_and_reject_duplicates(
    repo: SQLiteRepository,
    service: ReviewService,
    concept: Concept,
) -> None:
    raw_task = repo.create_task(
        concept_id=concept.id,
        task_type=TaskType.ACR,
        title="Code Bellman-Ford",
        prompt="Implement Bellman-Ford with early termination.",
        expected_minutes=15,
        success_criteria="Returns distances or negative cycle.",
        created_at=T0,
    )
    assert service.get_task_card(raw_task.id) is None

    initialized = service.initialize_task_card(raw_task.id)
    assert initialized.task_id == raw_task.id
    assert initialized.due_at == T0
    assert initialized.last_reviewed_at is None
    assert [d.task.id for d in service.get_due_tasks(as_of=T0)] == [raw_task.id]

    # Reject accidental re-initialization of an existing card.
    with pytest.raises(ReviewValidationError, match="already has an initialized"):
        service.initialize_task_card(raw_task.id)

    with pytest.raises(NotFoundError):
        service.initialize_task_card(9999)


def test_create_task_rolls_back_task_row_if_initial_card_fails(
    repo: SQLiteRepository,
    concept: Concept,
) -> None:
    def broken_card_builder(_task: Task) -> CardState:
        return CardState(fsrs_data="not-valid-json", due_at=T0, last_reviewed_at=None)

    with pytest.raises(IntegrityConstraintError):
        repo.create_task_with_card(
            concept_id=concept.id,
            task_type=TaskType.SRC,
            title="Should Roll Back",
            prompt="Prompt",
            expected_minutes=10,
            success_criteria="Criteria",
            card_builder=broken_card_builder,
            created_at=T0,
        )

    assert repo.list_tasks(active_only=False) == []


# ------------------------------------------------ All four ratings & state updates


@pytest.mark.parametrize(("domain_rating", "fsrs_rating"), RATING_PAIRS)
def test_record_review_supports_all_four_ratings_and_matches_fsrs_api(
    service: ReviewService,
    concept: Concept,
    domain_rating: ReviewRating,
    fsrs_rating: Rating,
) -> None:
    task = _create_scheduled_task(
        service, concept.id, title=f"Task rated {domain_rating.name}"
    )
    review_time = T0 + timedelta(minutes=15)
    duration_sec = 840

    outcome = service.record_review(
        task.id,
        domain_rating,
        duration_seconds=duration_sec,
        reviewed_at=review_time,
        feedback=f"Rated {domain_rating.name}",
    )

    ref_scheduler = _make_ref_scheduler()
    expected_card, _ = ref_scheduler.review_card(
        Card(card_id=task.id, due=T0),
        fsrs_rating,
        review_datetime=review_time,
        review_duration=duration_sec * 1000,
    )
    expected_card.due = _apply_floor(expected_card.due, review_time, domain_rating)

    assert outcome.task == task
    assert outcome.card.due_at == expected_card.due
    assert outcome.card.last_reviewed_at == review_time
    assert Card.from_json(outcome.card.fsrs_data).to_dict() == expected_card.to_dict()

    assert outcome.review_log.task_id == task.id
    assert outcome.review_log.rating == domain_rating
    assert outcome.review_log.reviewed_at == review_time
    assert outcome.review_log.duration_seconds == duration_sec
    assert outcome.review_log.feedback == f"Rated {domain_rating.name}"

    persisted_card = service.get_task_card(task.id)
    assert persisted_card == outcome.card
    assert service.get_review_history(task.id) == [outcome.review_log]


# ------------------------------------------------ Independent SRC and ACR scheduling


def test_src_and_acr_tasks_maintain_independent_cards_and_review_histories(
    service: ReviewService,
    concept: Concept,
) -> None:
    src_task = _create_scheduled_task(
        service,
        concept.id,
        task_type=TaskType.SRC,
        title="SRC: Bellman-Ford Proof",
        created_at=T0,
    )
    acr_task = _create_scheduled_task(
        service,
        concept.id,
        task_type=TaskType.ACR,
        title="ACR: Bellman-Ford Implementation",
        created_at=T0,
    )

    ref_scheduler = _make_ref_scheduler()
    ref_src_card = Card(card_id=src_task.id, due=T0)
    ref_acr_card = Card(card_id=acr_task.id, due=T0)

    # Review SRC with AGAIN at T0+10m, and ACR with EASY at T0+25m.
    t_src_1 = T0 + timedelta(minutes=10)
    t_acr_1 = T0 + timedelta(minutes=25)

    src_res_1 = service.record_review(
        src_task.id, ReviewRating.AGAIN, duration_seconds=900, reviewed_at=t_src_1
    )
    ref_src_card, _ = ref_scheduler.review_card(
        ref_src_card, Rating.Again, review_datetime=t_src_1, review_duration=900 * 1000
    )
    ref_src_card.due = _apply_floor(ref_src_card.due, t_src_1, ReviewRating.AGAIN)

    # ACR must still be untouched and due at T0 before its own review.
    acr_before = service.get_task_card(acr_task.id)
    assert acr_before is not None and acr_before.last_reviewed_at is None
    assert service.get_review_history(acr_task.id) == []

    acr_res_1 = service.record_review(
        acr_task.id, ReviewRating.EASY, duration_seconds=660, reviewed_at=t_acr_1
    )
    ref_acr_card, _ = ref_scheduler.review_card(
        ref_acr_card, Rating.Easy, review_datetime=t_acr_1, review_duration=660 * 1000
    )
    ref_acr_card.due = _apply_floor(ref_acr_card.due, t_acr_1, ReviewRating.EASY)

    # Second review on SRC only when SRC comes due again.
    t_src_2 = src_res_1.card.due_at
    src_res_2 = service.record_review(
        src_task.id, ReviewRating.GOOD, duration_seconds=700, reviewed_at=t_src_2
    )
    ref_src_card, _ = ref_scheduler.review_card(
        ref_src_card, Rating.Good, review_datetime=t_src_2, review_duration=700 * 1000
    )
    ref_src_card.due = _apply_floor(ref_src_card.due, t_src_2, ReviewRating.GOOD)

    # Verify independent scheduling states match FSRS public API for each card.
    final_src_card = service.get_task_card(src_task.id)
    final_acr_card = service.get_task_card(acr_task.id)
    assert final_src_card is not None and final_acr_card is not None

    assert Card.from_json(final_src_card.fsrs_data).to_dict() == ref_src_card.to_dict()
    assert Card.from_json(final_acr_card.fsrs_data).to_dict() == ref_acr_card.to_dict()
    assert final_src_card.due_at == src_res_2.card.due_at
    assert final_acr_card.due_at == acr_res_1.card.due_at
    assert final_src_card.due_at != final_acr_card.due_at

    # Verify independent review histories.
    src_logs = service.get_review_history(src_task.id)
    acr_logs = service.get_review_history(acr_task.id)
    assert [log.rating for log in src_logs] == [ReviewRating.AGAIN, ReviewRating.GOOD]
    assert [log.rating for log in acr_logs] == [ReviewRating.EASY]


# ------------------------------------------------ Due-task retrieval & overdue tasks


def test_due_task_retrieval_transitions_through_scheduled_due_and_overdue_states(
    service: ReviewService,
    concept: Concept,
) -> None:
    task = _create_scheduled_task(service, concept.id, created_at=T0)

    # Due initially at T0.
    assert [d.task.id for d in service.get_due_tasks(as_of=T0)] == [task.id]

    # Complete first review; card moves into the future and leaves due queue at T0.
    outcome_1 = service.record_review(
        task.id, ReviewRating.GOOD, duration_seconds=720, reviewed_at=T0
    )
    next_due = outcome_1.card.due_at
    assert next_due > T0
    assert service.get_due_tasks(as_of=T0) == []
    assert service.get_due_tasks(as_of=next_due - timedelta(microseconds=1)) == []

    # Exactly at next_due, task is due again.
    due_on_time = service.get_due_tasks(as_of=next_due)
    assert [d.task.id for d in due_on_time] == [task.id]
    assert due_on_time[0].due_at == next_due
    assert due_on_time[0].last_reviewed_at == T0

    # Two days past next_due, task is overdue and still returned; reviewing overdue updates FSRS state.
    overdue_time = next_due + timedelta(days=2)
    due_overdue = service.get_due_tasks(as_of=overdue_time)
    assert [d.task.id for d in due_overdue] == [task.id]

    outcome_2 = service.record_review(
        task.id, ReviewRating.HARD, duration_seconds=800, reviewed_at=overdue_time
    )
    assert outcome_2.card.due_at > overdue_time
    assert service.get_due_tasks(as_of=overdue_time) == []


# ------------------------------------------------ Persistence across DB restarts


def test_scheduling_state_and_review_history_persist_across_database_restart(
    db_file: Path,
) -> None:
    ref_scheduler = Scheduler(enable_fuzzing=False)

    # Session 1: create SRC & ACR tasks, review both, then close DB connection.
    repo_1 = SQLiteRepository(db_file)
    service_1 = ReviewService(repo_1, FSRSScheduler(enable_fuzzing=False))
    concept = repo_1.create_concept(
        domain="Systems", topic="Consensus", name="Raft Leader Election", created_at=T0
    )
    src_task = _create_scheduled_task(
        service_1, concept.id, task_type=TaskType.SRC, title="Raft Safety Invariants"
    )
    acr_task = _create_scheduled_task(
        service_1, concept.id, task_type=TaskType.ACR, title="Raft RequestVote RPC"
    )

    t1 = T0 + timedelta(minutes=12)
    src_first = service_1.record_review(
        src_task.id, ReviewRating.GOOD, duration_seconds=700, reviewed_at=t1, feedback="Clean"
    )
    acr_first = service_1.record_review(
        acr_task.id, ReviewRating.HARD, duration_seconds=900, reviewed_at=t1
    )
    repo_1.close()

    ref_src = Card(card_id=src_task.id, due=T0)
    ref_src, _ = ref_scheduler.review_card(
        ref_src, Rating.Good, review_datetime=t1, review_duration=700 * 1000
    )

    # Session 2: reopen database from disk and resume scheduling seamlessly.
    repo_2 = SQLiteRepository(db_file)
    try:
        service_2 = ReviewService(repo_2, FSRSScheduler(enable_fuzzing=False))

        reloaded_src_card = service_2.get_task_card(src_task.id)
        reloaded_acr_card = service_2.get_task_card(acr_task.id)
        assert reloaded_src_card == src_first.card
        assert reloaded_acr_card == acr_first.card
        assert len(service_2.get_review_history(src_task.id)) == 1
        assert len(service_2.get_review_history(acr_task.id)) == 1

        # Perform a second review on the reloaded SRC card and compare with continuous fsrs session.
        t2 = reloaded_src_card.due_at + timedelta(hours=1)
        src_second = service_2.record_review(
            src_task.id, ReviewRating.EASY, duration_seconds=600, reviewed_at=t2
        )
        ref_src, _ = ref_scheduler.review_card(
            ref_src, Rating.Easy, review_datetime=t2, review_duration=600 * 1000
        )

        assert src_second.card.due_at == ref_src.due
        assert src_second.card.last_reviewed_at == t2
        assert Card.from_json(src_second.card.fsrs_data).to_dict() == ref_src.to_dict()
        assert [r.rating for r in service_2.get_review_history(src_task.id)] == [
            ReviewRating.GOOD,
            ReviewRating.EASY,
        ]
    finally:
        repo_2.close()


# ------------------------------------------------ Transaction rollback on failure


def test_transaction_rolls_back_card_update_when_sqlite_review_log_insert_fails(
    db_file: Path,
    repo: SQLiteRepository,
    service: ReviewService,
    concept: Concept,
) -> None:
    task = _create_scheduled_task(service, concept.id, created_at=T0)
    card_before = service.get_task_card(task.id)
    assert card_before is not None

    # Install a real SQLite BEFORE INSERT trigger on review_logs so UPDATE fsrs_cards
    # executes first inside the transaction, and INSERT INTO review_logs aborts.
    trigger_conn = open_connection(db_file)
    try:
        trigger_conn.execute(
            """
            CREATE TRIGGER fail_review_log_insert
            BEFORE INSERT ON review_logs
            BEGIN
                SELECT RAISE(ABORT, 'simulated review_logs write failure');
            END;
            """
        )
    finally:
        trigger_conn.close()

    with pytest.raises(IntegrityConstraintError, match="simulated review_logs write failure"):
        service.record_review(
            task.id,
            ReviewRating.EASY,
            duration_seconds=600,
            reviewed_at=T0 + timedelta(minutes=15),
        )

    # Both tables must reflect complete rollback: card state unchanged, zero review logs.
    card_after = service.get_task_card(task.id)
    assert card_after == card_before
    assert service.get_review_history(task.id) == []
    assert [d.task.id for d in service.get_due_tasks(as_of=T0)] == [task.id]


def test_transaction_rolls_back_card_update_when_python_exception_occurs_during_logging(
    repo: SQLiteRepository,
    service: ReviewService,
    concept: Concept,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = _create_scheduled_task(service, concept.id, created_at=T0)
    # Complete one valid review first so we verify rollback preserves non-trivial prior state.
    first_outcome = service.record_review(
        task.id,
        ReviewRating.GOOD,
        duration_seconds=600,
        reviewed_at=T0 + timedelta(minutes=10),
    )

    def boom_during_log(*_args: Any, **_kwargs: Any) -> int:
        raise RuntimeError("unexpected failure appending review log")

    monkeypatch.setattr(repo, "_insert_review_log", boom_during_log)

    with pytest.raises(RuntimeError, match="unexpected failure appending review log"):
        service.record_review(
            task.id,
            ReviewRating.EASY,
            duration_seconds=500,
            reviewed_at=first_outcome.card.due_at,
        )

    # Card remains at first_outcome state and review history still has only 1 entry.
    assert service.get_task_card(task.id) == first_outcome.card
    assert service.get_review_history(task.id) == [first_outcome.review_log]


# ------------------------------------------------ Invalid inputs & edge cases


@pytest.mark.parametrize(
    "bad_rating",
    [0, 5, -1, 100, 2.5, True, False, None, "", "Good", "EASY"],
)
def test_record_review_rejects_invalid_ratings_without_modifying_state(
    service: ReviewService,
    concept: Concept,
    bad_rating: Any,
) -> None:
    task = _create_scheduled_task(service, concept.id, created_at=T0)
    card_before = service.get_task_card(task.id)

    with pytest.raises(ReviewValidationError):
        service.record_review(
            task.id,
            bad_rating,
            duration_seconds=600,
            reviewed_at=T0 + timedelta(minutes=10),
        )

    assert service.get_task_card(task.id) == card_before
    assert service.get_review_history(task.id) == []


@pytest.mark.parametrize("bad_duration", [-1, -100, 1.5, "600", True, False, None])
def test_record_review_rejects_invalid_durations(
    service: ReviewService,
    concept: Concept,
    bad_duration: Any,
) -> None:
    task = _create_scheduled_task(service, concept.id, created_at=T0)
    with pytest.raises(ReviewValidationError):
        service.record_review(
            task.id,
            ReviewRating.GOOD,
            duration_seconds=bad_duration,
            reviewed_at=T0,
        )


def test_record_review_rejects_missing_archived_or_uninitialized_tasks(
    repo: SQLiteRepository,
    service: ReviewService,
    concept: Concept,
) -> None:
    # Missing task
    with pytest.raises(NotFoundError):
        service.record_review(9999, ReviewRating.GOOD, duration_seconds=600, reviewed_at=T0)

    # Task without initialized FSRS card
    unscheduled = repo.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="Unscheduled",
        prompt="Prompt",
        expected_minutes=10,
        success_criteria="Criteria",
        created_at=T0,
    )
    with pytest.raises(NotFoundError, match="initialized FSRS card"):
        service.record_review(
            unscheduled.id, ReviewRating.GOOD, duration_seconds=600, reviewed_at=T0
        )

    # Archived task
    archived = _create_scheduled_task(service, concept.id, title="To Archive")
    repo.archive_task(archived.id)
    with pytest.raises(ReviewValidationError, match="archived"):
        service.record_review(
            archived.id, ReviewRating.GOOD, duration_seconds=600, reviewed_at=T0
        )
