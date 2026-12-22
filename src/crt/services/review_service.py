"""Review service coordinating SQLite persistence and FSRS scheduling.

This layer owns task-card initialization, review input validation, and atomic
review completion across `SQLiteRepository` and `FSRSScheduler`.
"""

from __future__ import annotations

from datetime import datetime

from crt.models import (
    DueTask,
    ReviewRating,
    ReviewRecord,
    ReviewResult,
    Task,
    TaskCard,
    TaskType,
    ensure_utc,
    utc_now,
)
from crt.repositories.sqlite_repository import (
    NotFoundError,
    RepositoryError,
    SQLiteRepository,
    ValidationError,
)
from crt.scheduling.fsrs_scheduler import (
    FSRSScheduler,
    SchedulingError,
    coerce_review_rating,
    validate_duration_seconds,
)


class ReviewServiceError(Exception):
    """Base error raised by `ReviewService`."""


class ReviewValidationError(ReviewServiceError, ValueError):
    """Raised when review or card-initialization inputs violate business rules."""


def _validate_positive_id(value: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ReviewValidationError(f"{field_name} must be a positive integer.")
    return value


class ReviewService:
    """Application service coordinating task card setup and completed reviews."""

    def __init__(
        self,
        repository: SQLiteRepository,
        scheduler: FSRSScheduler | None = None,
    ) -> None:
        if not isinstance(repository, SQLiteRepository):
            raise TypeError("repository must be a SQLiteRepository instance.")
        if scheduler is not None and not isinstance(scheduler, FSRSScheduler):
            raise TypeError("scheduler must be an FSRSScheduler instance.")
        self._repository = repository
        self._scheduler = scheduler if scheduler is not None else FSRSScheduler()

    @property
    def repository(self) -> SQLiteRepository:
        return self._repository

    @property
    def scheduler(self) -> FSRSScheduler:
        return self._scheduler

    def create_task(
        self,
        *,
        concept_id: int,
        task_type: TaskType | str,
        title: str,
        prompt: str,
        expected_minutes: int,
        success_criteria: str,
        created_at: datetime | None = None,
    ) -> Task:
        """Create a task (SRC or ACR) and initialize its FSRS card in one transaction."""
        try:
            task, _ = self._repository.create_task_with_card(
                concept_id=concept_id,
                task_type=task_type,
                title=title,
                prompt=prompt,
                expected_minutes=expected_minutes,
                success_criteria=success_criteria,
                created_at=created_at,
                card_builder=lambda created_task: self._scheduler.create_initial_card(
                    card_id=created_task.id,
                    created_at=created_task.created_at,
                ),
            )
        except (ValidationError, SchedulingError) as exc:
            raise ReviewValidationError(str(exc)) from exc
        return task

    def initialize_task_card(
        self,
        task_id: int,
        *,
        created_at: datetime | None = None,
    ) -> TaskCard:
        """Initialize and persist an FSRS card for an existing task without one."""
        clean_task_id = _validate_positive_id(task_id, "task_id")

        task = self._repository.get_task(clean_task_id)
        if task is None:
            raise NotFoundError(f"Task {clean_task_id} does not exist.")

        existing_card = self._repository.get_fsrs_card(clean_task_id)
        if existing_card is not None:
            raise ReviewValidationError(
                f"Task {clean_task_id} already has an initialized FSRS card."
            )

        try:
            due_dt = task.created_at if created_at is None else ensure_utc(created_at)
            initial_state = self._scheduler.create_initial_card(
                card_id=task.id,
                created_at=due_dt,
            )
        except (TypeError, ValueError, SchedulingError) as exc:
            raise ReviewValidationError(str(exc)) from exc

        return self._repository.create_fsrs_card(
            task.id,
            fsrs_data=initial_state.fsrs_data,
            due_at=initial_state.due_at,
            last_reviewed_at=initial_state.last_reviewed_at,
        )

    def record_review(
        self,
        task_id: int,
        rating: ReviewRating | int,
        *,
        duration_seconds: int,
        reviewed_at: datetime | None = None,
        feedback: str | None = None,
    ) -> ReviewResult:
        """Validate a completed review, compute next FSRS state, and persist atomically."""
        clean_task_id = _validate_positive_id(task_id, "task_id")

        try:
            clean_rating = coerce_review_rating(rating)
        except SchedulingError as exc:
            raise ReviewValidationError(str(exc)) from exc

        if duration_seconds is None:
            raise ReviewValidationError("duration_seconds is required and must be >= 0.")
        try:
            clean_duration = validate_duration_seconds(duration_seconds)
        except SchedulingError as exc:
            raise ReviewValidationError(str(exc)) from exc
        assert clean_duration is not None

        try:
            reviewed_utc = utc_now() if reviewed_at is None else ensure_utc(reviewed_at)
        except (TypeError, ValueError) as exc:
            raise ReviewValidationError(str(exc)) from exc

        if feedback is not None and not isinstance(feedback, str):
            raise ReviewValidationError("feedback must be a string or None.")

        task = self._repository.get_task(clean_task_id)
        if task is None:
            raise NotFoundError(f"Task {clean_task_id} does not exist.")
        if not task.is_active:
            raise ReviewValidationError(
                f"Task {clean_task_id} is archived and cannot be reviewed."
            )

        existing_card = self._repository.get_fsrs_card(clean_task_id)
        if existing_card is None:
            raise NotFoundError(
                f"Task {clean_task_id} does not have an initialized FSRS card."
            )

        try:
            next_state = self._scheduler.schedule_review(
                existing_card.fsrs_data,
                clean_rating,
                reviewed_at=reviewed_utc,
                duration_seconds=clean_duration,
            )
        except SchedulingError as exc:
            raise ReviewValidationError(str(exc)) from exc

        try:
            updated_card, review_log = self._repository.record_review(
                task_id=task.id,
                fsrs_data=next_state.fsrs_data,
                due_at=next_state.due_at,
                last_reviewed_at=next_state.last_reviewed_at,
                rating=clean_rating,
                reviewed_at=reviewed_utc,
                duration_seconds=clean_duration,
                feedback=feedback,
            )
        except ValidationError as exc:
            raise ReviewValidationError(str(exc)) from exc
        except RepositoryError:
            raise

        return ReviewResult(task=task, card=updated_card, review_log=review_log)

    def get_due_tasks(self, as_of: datetime | None = None) -> list[DueTask]:
        """Return due and overdue active tasks as of `as_of` (UTC)."""
        try:
            return self._repository.get_due_tasks(as_of=as_of)
        except (TypeError, ValueError) as exc:
            raise ReviewValidationError(str(exc)) from exc

    def get_task_card(self, task_id: int) -> TaskCard | None:
        """Return the persisted `TaskCard` for `task_id`, or `None` if unscheduled."""
        clean_task_id = _validate_positive_id(task_id, "task_id")
        return self._repository.get_fsrs_card(clean_task_id)

    def get_review_history(self, task_id: int) -> list[ReviewRecord]:
        """Return chronological review history for an existing task."""
        clean_task_id = _validate_positive_id(task_id, "task_id")
        if self._repository.get_task(clean_task_id) is None:
            raise NotFoundError(f"Task {clean_task_id} does not exist.")
        return self._repository.list_review_logs(task_id=clean_task_id)
