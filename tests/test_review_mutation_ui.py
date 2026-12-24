"""Offline PySide6 and unit tests for mutation eligibility gate & async mutation in `ReviewPage`."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication

from crt.models import ReviewRating, TaskType
from crt.repositories import SQLiteRepository
from crt.scheduling import FSRSScheduler
from crt.services.mutator import BaseTaskSpec, MutatedTask
from crt.services.review_service import ReviewService, is_eligible_for_mutation
from crt.ui.review import ReviewPage, ReviewState

T0 = datetime(2026, 12, 22, 9, 0, 0, tzinfo=UTC)


@pytest.fixture
def env(
    qapp, tmp_path: Path
) -> Iterator[tuple[SQLiteRepository, ReviewService, dict[str, datetime]]]:
    repo = SQLiteRepository(tmp_path / "review_mutation.db")
    service = ReviewService(repo, FSRSScheduler(enable_fuzzing=False))
    clock = {"now": T0 + timedelta(days=30)}
    yield repo, service, clock
    repo.close()


def _wait_until(predicate, timeout_ticks: int = 200) -> None:
    for _ in range(timeout_ticks):
        QCoreApplication.processEvents()
        if predicate():
            return
        threading.Event().wait(0.01)
    assert predicate(), "Timed out waiting for async mutation signal"


def _create_and_review(
    repo: SQLiteRepository,
    service: ReviewService,
    *,
    task_type: TaskType,
    title: str,
    prompt: str,
    criteria: str,
    ratings: list[ReviewRating],
    expected_minutes: int = 5,
):
    concept = repo.create_concept(
        domain="DSA", topic="Trees", name=f"Concept {title}", created_at=T0
    )
    task = service.create_task(
        concept_id=concept.id,
        task_type=task_type,
        title=title,
        prompt=prompt,
        expected_minutes=expected_minutes,
        success_criteria=criteria,
        created_at=T0,
    )
    for idx, rating in enumerate(ratings):
        service.record_review(
            task.id,
            rating,
            duration_seconds=300,
            reviewed_at=T0 + timedelta(minutes=10 * (idx + 1)),
        )
    return task


def _make_mutated(spec: BaseTaskSpec, *, title: str = "Mutated Title") -> MutatedTask:
    return MutatedTask(
        domain=spec.domain,
        topic=spec.topic,
        concept=spec.concept,
        task_type=spec.task_type,
        title=title,
        prompt="root=45; 45->L:22, R:70. Trace preorder bounds.",
        expected_minutes=spec.expected_minutes,
        success_criteria=spec.success_criteria,
        mutation_axis="topology",
    )


# ------------------------------------------------ Eligibility gate boundaries


def test_acr_task_with_three_good_reviews_is_never_mutated(env) -> None:
    repo, service, clock = env
    task = _create_and_review(
        repo,
        service,
        task_type=TaskType.ACR,
        title="Original ACR",
        prompt="Original ACR prompt",
        criteria="ACR criteria",
        ratings=[ReviewRating.GOOD, ReviewRating.GOOD, ReviewRating.GOOD],
        expected_minutes=10,
    )
    assert not is_eligible_for_mutation(task, service.get_review_history(task.id))

    calls = 0

    def fake_mutator(spec: BaseTaskSpec) -> MutatedTask:
        nonlocal calls
        calls += 1
        return _make_mutated(spec)

    page = ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        mutator_fn=fake_mutator,
        confirm_mutation=lambda _count: True,
    )
    try:
        assert calls == 0
        assert page.variant_badge_label.text() == "Original"
        assert page.task_title_label.text() == "Original ACR"
        assert page.start_button.isEnabled()
        assert not page.use_original_button.isVisibleTo(page)
    finally:
        page.close()
        page.deleteLater()


@pytest.mark.parametrize("ratings", [[], [ReviewRating.GOOD]])
def test_src_task_with_fewer_than_two_reviews_is_not_mutated(
    env, ratings: list[ReviewRating]
) -> None:
    repo, service, clock = env
    task = _create_and_review(
        repo,
        service,
        task_type=TaskType.SRC,
        title="New SRC",
        prompt="Original SRC prompt",
        criteria="SRC criteria",
        ratings=ratings,
    )
    assert not is_eligible_for_mutation(task, service.get_review_history(task.id))

    calls = 0

    def fake_mutator(spec: BaseTaskSpec) -> MutatedTask:
        nonlocal calls
        calls += 1
        return _make_mutated(spec)

    page = ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        mutator_fn=fake_mutator,
        confirm_mutation=lambda _count: True,
    )
    try:
        assert calls == 0
        assert page.variant_badge_label.text() == "Original"
        assert page.task_title_label.text() == "New SRC"
        assert page.start_button.isEnabled()
    finally:
        page.close()
        page.deleteLater()


@pytest.mark.parametrize("latest_rating", [ReviewRating.AGAIN, ReviewRating.HARD])
def test_src_task_whose_latest_rating_is_not_good_is_not_mutated(
    env, latest_rating: ReviewRating
) -> None:
    repo, service, clock = env
    task = _create_and_review(
        repo,
        service,
        task_type=TaskType.SRC,
        title="Unconsolidated SRC",
        prompt="Original SRC prompt",
        criteria="SRC criteria",
        ratings=[ReviewRating.GOOD, latest_rating],
    )
    assert not is_eligible_for_mutation(task, service.get_review_history(task.id))

    calls = 0

    def fake_mutator(spec: BaseTaskSpec) -> MutatedTask:
        nonlocal calls
        calls += 1
        return _make_mutated(spec)

    page = ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        mutator_fn=fake_mutator,
        confirm_mutation=lambda _count: True,
    )
    try:
        assert calls == 0
        assert page.variant_badge_label.text() == "Original"
        assert page.task_title_label.text() == "Unconsolidated SRC"
        assert page.start_button.isEnabled()
    finally:
        page.close()
        page.deleteLater()


def test_eligible_src_declined_in_dialog_skips_mutation(env) -> None:
    repo, service, clock = env
    task = _create_and_review(
        repo,
        service,
        task_type=TaskType.SRC,
        title="Eligible SRC",
        prompt="Original prompt",
        criteria="Locked criteria",
        ratings=[ReviewRating.HARD, ReviewRating.GOOD],
    )
    assert is_eligible_for_mutation(task, service.get_review_history(task.id))

    calls = 0
    prompted_counts: list[int] = []

    def fake_mutator(spec: BaseTaskSpec) -> MutatedTask:
        nonlocal calls
        calls += 1
        return _make_mutated(spec)

    def decline(review_count: int) -> bool:
        prompted_counts.append(review_count)
        return False

    page = ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        mutator_fn=fake_mutator,
        confirm_mutation=decline,
    )
    try:
        assert prompted_counts == [2]
        assert calls == 0
        assert page.variant_badge_label.text() == "Original"
        assert page.task_title_label.text() == "Eligible SRC"
        assert page.start_button.isEnabled()
    finally:
        page.close()
        page.deleteLater()


# ------------------------------------------------ Async mutation flows


def test_async_mutation_happy_path_shows_mutated_badge_and_locks_criteria(env) -> None:
    repo, service, clock = env
    task = _create_and_review(
        repo,
        service,
        task_type=TaskType.SRC,
        title="Original BST Title",
        prompt="Original BST Prompt",
        criteria="Locked BST Criteria",
        ratings=[ReviewRating.HARD, ReviewRating.GOOD],
    )

    gate = threading.Event()
    prompted_counts: list[int] = []

    def fake_mutator(spec: BaseTaskSpec) -> MutatedTask:
        gate.wait(timeout=2.0)
        return _make_mutated(spec, title="Mutated BST Title")

    def accept(review_count: int) -> bool:
        prompted_counts.append(review_count)
        return True

    page = ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        mutator_fn=fake_mutator,
        confirm_mutation=accept,
    )
    try:
        assert prompted_counts == [2]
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
    _create_and_review(
        repo,
        service,
        task_type=TaskType.SRC,
        title="Original BFS",
        prompt="Original BFS prompt.",
        criteria="Original BFS criteria.",
        ratings=[ReviewRating.GOOD, ReviewRating.GOOD],
    )

    page = ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        mutator_fn=lambda _spec: None,
        confirm_mutation=lambda _count: True,
    )
    try:
        _wait_until(lambda: page.variant_badge_label.text() == "Original")

        assert page.task_title_label.text() == "Original BFS"
        assert "Start timer to see the task." in page.prompt_view.toPlainText()
        assert page.criteria_view.toPlainText() == "Original BFS criteria."
        assert page.start_button.isEnabled()
        page.start_button.click()
        assert page.prompt_view.toPlainText() == "Original BFS prompt."
    finally:
        page.close()
        page.deleteLater()


def test_use_original_bypass_and_stale_callback_ignored(env) -> None:
    repo, service, clock = env
    _create_and_review(
        repo,
        service,
        task_type=TaskType.SRC,
        title="Original Heap",
        prompt="Original Heap prompt.",
        criteria="Original Heap criteria.",
        ratings=[ReviewRating.GOOD, ReviewRating.GOOD],
    )

    release_worker = threading.Event()
    worker_done = threading.Event()

    def slow_mutator(spec: BaseTaskSpec) -> MutatedTask:
        release_worker.wait(timeout=2.0)
        worker_done.set()
        return _make_mutated(spec, title="STALE MUTATED TITLE")

    page = ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        mutator_fn=slow_mutator,
        confirm_mutation=lambda _count: True,
    )
    try:
        stale_request_id = page._active_mutation_request_id
        assert page.variant_badge_label.text() == "Mutating..."

        page.use_original_button.click()
        assert page._active_mutation_request_id > stale_request_id
        assert page.variant_badge_label.text() == "Original"
        assert page.task_title_label.text() == "Original Heap"
        assert "Start timer to see the task." in page.prompt_view.toPlainText()
        assert page.start_button.isEnabled()

        release_worker.set()
        worker_done.wait(timeout=2.0)
        QCoreApplication.processEvents()

        assert page.variant_badge_label.text() == "Original"
        assert page.task_title_label.text() == "Original Heap"
        assert "Start timer to see the task." in page.prompt_view.toPlainText()
        page.start_button.click()
        assert page.prompt_view.toPlainText() == "Original Heap prompt."
    finally:
        release_worker.set()
        page.close()
        page.deleteLater()


def test_optional_mutation_hint_is_forwarded_to_mutator(env) -> None:
    repo, service, clock = env
    _create_and_review(
        repo,
        service,
        task_type=TaskType.SRC,
        title="Original BST",
        prompt="Original BST prompt.",
        criteria="BST criteria.",
        ratings=[ReviewRating.GOOD, ReviewRating.GOOD],
    )

    received_hints: list[str | None] = []

    def capturing_mutator(
        spec: BaseTaskSpec, *, mutation_hint: str | None = None
    ) -> MutatedTask:
        received_hints.append(mutation_hint)
        return _make_mutated(spec, title="Hinted BST")

    page = ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        mutator_fn=capturing_mutator,
        confirm_mutation=lambda _count: (True, "make the violation in the right subtree"),
    )
    try:
        _wait_until(lambda: page.variant_badge_label.text() == "Mutated · topology")
        assert received_hints == ["make the violation in the right subtree"]
        assert page.task_title_label.text() == "Hinted BST"
    finally:
        page.close()
        page.deleteLater()
