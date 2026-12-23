"""Offline PySide6 tests for asynchronous prompt mutation in `ReviewPage`."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication

from crt.models import TaskType
from crt.repositories import SQLiteRepository
from crt.scheduling import FSRSScheduler
from crt.services.mutator import BaseTaskSpec, MutatedTask
from crt.services.review_service import ReviewService
from crt.ui.review import ReviewPage, ReviewState

T0 = datetime(2026, 12, 22, 9, 0, 0, tzinfo=UTC)


@pytest.fixture
def env(
    qapp, tmp_path: Path
) -> Iterator[tuple[SQLiteRepository, ReviewService, dict[str, datetime]]]:
    repo = SQLiteRepository(tmp_path / "review_mutation.db")
    service = ReviewService(repo, FSRSScheduler(enable_fuzzing=False))
    clock = {"now": T0 + timedelta(minutes=30)}
    yield repo, service, clock
    repo.close()


def _wait_until(predicate, timeout_ticks: int = 200) -> None:
    for _ in range(timeout_ticks):
        QCoreApplication.processEvents()
        if predicate():
            return
        threading.Event().wait(0.01)
    assert predicate(), "Timed out waiting for async mutation signal"


def test_async_mutation_happy_path_shows_mutated_badge_and_locks_criteria(env) -> None:
    repo, service, clock = env
    concept = repo.create_concept(domain="DSA", topic="Trees", name="BST", created_at=T0)
    task = service.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="Original BST Title",
        prompt="Original BST Prompt",
        expected_minutes=5,
        success_criteria="Locked BST Criteria",
        created_at=T0,
    )

    gate = threading.Event()

    def fake_mutator(spec: BaseTaskSpec) -> MutatedTask:
        gate.wait(timeout=2.0)
        return MutatedTask(
            domain=spec.domain,
            topic=spec.topic,
            concept=spec.concept,
            task_type=spec.task_type,
            title="Mutated BST Title",
            prompt="root=45; 45->L:22, R:70. Trace preorder bounds.",
            expected_minutes=spec.expected_minutes,
            success_criteria=spec.success_criteria,
            mutation_axis="topology",
        )

    page = ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        mutator_fn=fake_mutator,
    )
    try:
        # Loading state hides original prompt and enables Use Original bypass.
        assert page.state == ReviewState.READY
        assert page.prompt_view.toPlainText() == "Mutating task..."
        assert page.variant_badge_label.text() == "Mutating..."
        assert page.use_original_button.isEnabled()
        assert not page.start_button.isEnabled()

        gate.set()
        _wait_until(lambda: page.variant_badge_label.text() == "Mutated · topology")

        assert page.task_title_label.text() == "Mutated BST Title"
        assert "root=45" in page.prompt_view.toPlainText()
        assert page.criteria_view.toPlainText() == "Locked BST Criteria"
        assert page.start_button.isEnabled()
        assert not page.use_original_button.isVisibleTo(page)

        # Base task in SQLite must remain untouched.
        persisted = repo.get_task(task.id)
        assert persisted is not None
        assert persisted.title == "Original BST Title"
        assert persisted.prompt == "Original BST Prompt"
    finally:
        gate.set()
        page.close()
        page.deleteLater()


def test_async_mutation_fallback_shows_original_badge_when_mutator_returns_none(env) -> None:
    repo, service, clock = env
    concept = repo.create_concept(domain="DSA", topic="Graphs", name="BFS", created_at=T0)
    service.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="Original BFS",
        prompt="Original BFS prompt.",
        expected_minutes=5,
        success_criteria="Original BFS criteria.",
        created_at=T0,
    )

    page = ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        mutator_fn=lambda _spec: None,
    )
    try:
        _wait_until(lambda: page.variant_badge_label.text() == "Original")

        assert page.task_title_label.text() == "Original BFS"
        assert page.prompt_view.toPlainText() == "Original BFS prompt."
        assert page.criteria_view.toPlainText() == "Original BFS criteria."
        assert page.start_button.isEnabled()
    finally:
        page.close()
        page.deleteLater()


def test_use_original_bypass_and_stale_callback_ignored(env) -> None:
    repo, service, clock = env
    concept = repo.create_concept(domain="DSA", topic="Heaps", name="Max-Heap", created_at=T0)
    service.create_task(
        concept_id=concept.id,
        task_type=TaskType.ACR,
        title="Original Heap",
        prompt="Original Heap prompt.",
        expected_minutes=10,
        success_criteria="Original Heap criteria.",
        created_at=T0,
    )

    release_worker = threading.Event()
    worker_done = threading.Event()

    def slow_mutator(spec: BaseTaskSpec) -> MutatedTask:
        release_worker.wait(timeout=2.0)
        worker_done.set()
        return MutatedTask(
            domain=spec.domain,
            topic=spec.topic,
            concept=spec.concept,
            task_type=spec.task_type,
            title="STALE MUTATED TITLE",
            prompt="STALE MUTATED PROMPT",
            expected_minutes=spec.expected_minutes,
            success_criteria=spec.success_criteria,
            mutation_axis="input_values",
        )

    page = ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        mutator_fn=slow_mutator,
    )
    try:
        stale_request_id = page._active_mutation_request_id
        assert page.variant_badge_label.text() == "Mutating..."

        # User bypasses slow call immediately with "Use Original".
        page.use_original_button.click()
        assert page._active_mutation_request_id > stale_request_id
        assert page.variant_badge_label.text() == "Original"
        assert page.task_title_label.text() == "Original Heap"
        assert page.prompt_view.toPlainText() == "Original Heap prompt."
        assert page.start_button.isEnabled()

        # Late-arriving worker result for the older request_id must be ignored.
        release_worker.set()
        worker_done.wait(timeout=2.0)
        QCoreApplication.processEvents()

        assert page.variant_badge_label.text() == "Original"
        assert page.task_title_label.text() == "Original Heap"
        assert page.prompt_view.toPlainText() == "Original Heap prompt."
    finally:
        release_worker.set()
        page.close()
        page.deleteLater()
