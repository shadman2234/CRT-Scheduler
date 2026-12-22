"""Application service for concept and task management.

Coordinates `SQLiteRepository` and `ReviewService` without duplicating SQL or FSRS logic.
"""

from __future__ import annotations

from datetime import datetime

from crt.models import Concept, Task, TaskType
from crt.repositories.sqlite_repository import (
    IntegrityConstraintError,
    NotFoundError,
    RepositoryError,
    SQLiteRepository,
    ValidationError,
)
from crt.services.review_service import (
    ReviewService,
    ReviewServiceError,
    ReviewValidationError,
)


class TaskServiceError(Exception):
    """Base error raised by `TaskService`."""


class TaskValidationError(TaskServiceError, ValueError):
    """Raised when concept or task inputs are invalid."""


class TaskService:
    """Use-case facade for managing concepts and recall tasks from the UI."""

    def __init__(
        self,
        repository: SQLiteRepository,
        review_service: ReviewService,
    ) -> None:
        if not isinstance(repository, SQLiteRepository):
            raise TypeError("repository must be a SQLiteRepository instance.")
        if not isinstance(review_service, ReviewService):
            raise TypeError("review_service must be a ReviewService instance.")
        self._repository = repository
        self._review_service = review_service

    def create_concept(
        self,
        *,
        domain: str,
        topic: str,
        name: str,
        created_at: datetime | None = None,
    ) -> Concept:
        try:
            return self._repository.create_concept(
                domain=domain,
                topic=topic,
                name=name,
                created_at=created_at,
            )
        except (ValidationError, ValueError, TypeError) as exc:
            raise TaskValidationError(str(exc)) from exc
        except RepositoryError as exc:
            raise TaskServiceError(str(exc)) from exc

    def get_concept(self, concept_id: int) -> Concept | None:
        try:
            return self._repository.get_concept(concept_id)
        except ValidationError as exc:
            raise TaskValidationError(str(exc)) from exc

    def list_concepts(
        self,
        *,
        domain: str | None = None,
        topic: str | None = None,
    ) -> list[Concept]:
        try:
            return self._repository.list_concepts(domain=domain, topic=topic)
        except ValidationError as exc:
            raise TaskValidationError(str(exc)) from exc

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
        """Create a task and atomically initialize its FSRS card via `ReviewService`."""
        try:
            return self._review_service.create_task(
                concept_id=concept_id,
                task_type=task_type,
                title=title,
                prompt=prompt,
                expected_minutes=expected_minutes,
                success_criteria=success_criteria,
                created_at=created_at,
            )
        except (ReviewValidationError, ValidationError, ValueError, TypeError) as exc:
            raise TaskValidationError(str(exc)) from exc
        except (IntegrityConstraintError, RepositoryError, ReviewServiceError) as exc:
            raise TaskServiceError(str(exc)) from exc

    def get_task(self, task_id: int) -> Task | None:
        try:
            return self._repository.get_task(task_id)
        except ValidationError as exc:
            raise TaskValidationError(str(exc)) from exc

    def list_tasks(
        self,
        *,
        concept_id: int | None = None,
        domain: str | None = None,
        topic: str | None = None,
        task_type: TaskType | str | None = None,
        active_only: bool = True,
        is_active: bool | None = None,
        search: str | None = None,
    ) -> list[Task]:
        try:
            return self._repository.list_tasks(
                concept_id=concept_id,
                domain=domain,
                topic=topic,
                task_type=task_type,
                active_only=active_only,
                is_active=is_active,
                search=search,
            )
        except ValidationError as exc:
            raise TaskValidationError(str(exc)) from exc

    def update_task(
        self,
        task_id: int,
        *,
        concept_id: int | None = None,
        task_type: TaskType | str | None = None,
        title: str | None = None,
        prompt: str | None = None,
        expected_minutes: int | None = None,
        success_criteria: str | None = None,
    ) -> Task:
        """Update task fields while preserving FSRS scheduling state and review history."""
        try:
            return self._repository.update_task(
                task_id,
                concept_id=concept_id,
                task_type=task_type,
                title=title,
                prompt=prompt,
                expected_minutes=expected_minutes,
                success_criteria=success_criteria,
            )
        except NotFoundError:
            raise
        except (ValidationError, ValueError, TypeError) as exc:
            raise TaskValidationError(str(exc)) from exc
        except (IntegrityConstraintError, RepositoryError) as exc:
            raise TaskServiceError(str(exc)) from exc

    def archive_task(self, task_id: int) -> Task:
        """Archive a task while preserving its FSRS card and review history."""
        try:
            return self._repository.archive_task(task_id)
        except NotFoundError:
            raise
        except ValidationError as exc:
            raise TaskValidationError(str(exc)) from exc
        except RepositoryError as exc:
            raise TaskServiceError(str(exc)) from exc
