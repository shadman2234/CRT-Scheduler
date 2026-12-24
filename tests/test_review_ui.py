"""Focused PySide6 GUI tests for the Review Session page (`crt.ui.review`)."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

import crt.ui.review as review_module
from crt.models import ReviewRating, TaskType
from crt.repositories import SQLiteRepository, open_connection
from crt.scheduling import FSRSScheduler
from crt.services import ReviewService
from crt.ui.review import ReviewPage, ReviewState, format_local_datetime

T0 = datetime(2026, 12, 22, 9, 0, 0, tzinfo=UTC)


@pytest.fixture
def db_file(tmp_path: Path) -> Path:
    return tmp_path / "review_ui.db"


@pytest.fixture
def review_env(
    qapp, db_file: Path
) -> Iterator[tuple[SQLiteRepository, ReviewService, dict[str, datetime]]]:
    repo = SQLiteRepository(db_file)
    scheduler = FSRSScheduler(enable_fuzzing=False)
    service = ReviewService(repo, scheduler)
    clock = {"now": T0 + timedelta(minutes=30)}
    yield repo, service, clock
    repo.close()


def _make_page(
    service: ReviewService, clock: dict[str, datetime]
) -> ReviewPage:
    return ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        enable_mutation=False,
    )


def _tick(page: ReviewPage, seconds: int) -> None:
    for _ in range(seconds):
        page._on_timer_tick()


# ------------------------------------------------ Architecture boundaries


def test_review_ui_does_not_import_sqlite_or_fsrs() -> None:
    tree = ast.parse(Path(review_module.__file__).read_text(encoding="utf-8"))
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
    assert "fsrs" not in imported_roots
    assert not any(m.startswith("crt.scheduling") for m in imported_modules)
    assert not any(
        m.startswith("crt.services")
        and not any(allowed in m for allowed in ("review_service", "mutator"))
        for m in imported_modules
    )


# ------------------------------------------------ Empty due-task queue


def test_empty_due_queue_disables_session_controls(review_env) -> None:
    _repo, service, clock = review_env
    page = _make_page(service, clock)
    try:
        assert page.state == ReviewState.EMPTY
        assert page.queue_label.text() == "0 due tasks"
        assert page.timer_label.text() == "00:00"
        assert not page.start_button.isEnabled()
        assert not page.pause_resume_button.isEnabled()
        assert not page.finish_button.isEnabled()
        assert not page.next_task_button.isEnabled()
        assert all(not btn.isEnabled() for btn in page.rating_buttons.values())
    finally:
        page.close()
        page.deleteLater()


# ------------------------------------------------ State transitions & no auto-submit


def test_review_state_transitions_and_timer_zero_does_not_auto_submit(review_env) -> None:
    repo, service, clock = review_env
    concept = repo.create_concept(domain="DSA", topic="Graphs", name="BFS", created_at=T0)
    task = service.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="BFS shortest path",
        prompt="Explain why BFS finds unweighted shortest paths.",
        expected_minutes=1,
        success_criteria="Queue monotonicity invariant.",
        created_at=T0,
    )

    page = _make_page(service, clock)
    try:
        # READY
        assert page.state == ReviewState.READY
        assert "[SRC]" in page.task_type_label.text()
        assert page.task_title_label.text() == "BFS shortest path"
        assert page.timer_label.text() == "01:00"
        assert not page.criteria_view.isVisibleTo(page)
        assert page.start_button.isEnabled()
        assert not page.finish_button.isEnabled()
        assert all(not btn.isEnabled() for btn in page.rating_buttons.values())

        # IN_PROGRESS
        page.start_button.click()
        assert page.state == ReviewState.IN_PROGRESS
        assert not page.start_button.isEnabled()
        assert page.pause_resume_button.isEnabled()
        assert page.finish_button.isEnabled()

        # Countdown reaching zero must NOT auto-submit or leave IN_PROGRESS
        _tick(page, 60)
        assert page.remaining_seconds == 0
        assert page.elapsed_seconds == 60
        assert page.timer_label.text() == "00:00"
        assert page.state == ReviewState.IN_PROGRESS
        assert service.get_review_history(task.id) == []

        # GRADING
        page.finish_button.click()
        assert page.state == ReviewState.GRADING
        assert page.criteria_view.isVisibleTo(page)
        assert page.criteria_view.toPlainText() == "Queue monotonicity invariant."
        assert all(btn.isEnabled() for btn in page.rating_buttons.values())
        assert not page.next_task_button.isEnabled()

        # COMPLETED
        page.good_button.click()
        assert page.state == ReviewState.COMPLETED
        assert all(not btn.isEnabled() for btn in page.rating_buttons.values())
        assert page.next_task_button.isEnabled()
        assert "Next review:" in page.next_review_label.text()
    finally:
        page.close()
        page.deleteLater()


# ------------------------------------------------ Timer pause / resume


def test_timer_pause_resume_excludes_paused_time_from_elapsed_duration(review_env) -> None:
    repo, service, clock = review_env
    concept = repo.create_concept(domain="Systems", topic="OS", name="Locks", created_at=T0)
    task = service.create_task(
        concept_id=concept.id,
        task_type=TaskType.ACR,
        title="Spinlock with TAS",
        prompt="Implement test-and-set spinlock.",
        expected_minutes=10,
        success_criteria="Uses atomic exchange and backoff.",
        created_at=T0,
    )

    page = _make_page(service, clock)
    try:
        page.start_button.click()
        _tick(page, 5)
        assert page.elapsed_seconds == 5
        assert page.remaining_seconds == 595

        # Pause: timer stops and ticks while paused do not advance elapsed or countdown
        page.pause_resume_button.click()
        assert page.is_paused is True
        assert page.pause_resume_button.text() == "Resume"
        assert not page._timer.isActive()
        _tick(page, 10)
        assert page.elapsed_seconds == 5
        assert page.remaining_seconds == 595

        # Resume: active ticks resume counting
        page.pause_resume_button.click()
        assert page.is_paused is False
        assert page.pause_resume_button.text() == "Pause"
        assert page._timer.isActive()
        _tick(page, 3)
        assert page.elapsed_seconds == 8
        assert page.remaining_seconds == 592

        page.finish_button.click()
        page.easy_button.click()

        logs = service.get_review_history(task.id)
        assert len(logs) == 1
        assert logs[0].duration_seconds == 8
        assert logs[0].rating == ReviewRating.EASY
    finally:
        page.close()
        page.deleteLater()


# ------------------------------------------------ Review submission & advancing queue


def test_review_submission_displays_next_date_and_advances_through_due_queue(review_env) -> None:
    repo, service, clock = review_env
    concept = repo.create_concept(domain="ML", topic="Optimization", name="Adam", created_at=T0)
    t1 = service.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="Adam bias correction",
        prompt="Explain why bias correction is needed early.",
        expected_minutes=10,
        success_criteria="1 / (1 - beta^t).",
        created_at=T0,
    )
    t2 = service.create_task(
        concept_id=concept.id,
        task_type=TaskType.ACR,
        title="Code Adam update",
        prompt="Write Adam parameter update.",
        expected_minutes=12,
        success_criteria="Updates m, v, and theta.",
        created_at=T0 + timedelta(minutes=1),
    )

    page = _make_page(service, clock)
    try:
        assert page.current_due_task is not None
        assert page.current_due_task.task.id == t1.id

        page.start_button.click()
        _tick(page, 4)
        page.finish_button.click()
        page.feedback_input.setText("Recalled cleanly")
        page.hard_button.click()

        assert page.state == ReviewState.COMPLETED
        t1_card = service.get_task_card(t1.id)
        assert t1_card is not None
        assert format_local_datetime(t1_card.due_at) in page.next_review_label.text()

        # Advance to second due task
        page.next_task_button.click()
        assert page.state == ReviewState.READY
        assert page.current_due_task is not None
        assert page.current_due_task.task.id == t2.id
        assert "[ACR]" in page.task_type_label.text()

        page.start_button.click()
        page.finish_button.click()
        page.again_button.click()
        assert page.state == ReviewState.COMPLETED

        # Exhausting queue transitions cleanly to EMPTY
        page.next_task_button.click()
        assert page.state == ReviewState.EMPTY
    finally:
        page.close()
        page.deleteLater()


# ------------------------------------------------ Duplicate submission prevention


def test_duplicate_submission_prevented_after_completion_and_during_submit(
    review_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, service, clock = review_env
    concept = repo.create_concept(domain="DSA", topic="Trees", name="AVL", created_at=T0)
    task = service.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="AVL rotations",
        prompt="Explain LL and LR rotations.",
        expected_minutes=10,
        success_criteria="Maintains balance factor in [-1, 1].",
        created_at=T0,
    )

    page = _make_page(service, clock)
    try:
        page.start_button.click()
        page.finish_button.click()

        # Re-entrant call while submission is in flight is ignored
        calls = 0
        original_record = service.record_review

        def guarded_record(*args: Any, **kwargs: Any):
            nonlocal calls
            calls += 1
            # Simulate second click while first is still running
            page._on_submit_rating(ReviewRating.EASY)
            return original_record(*args, **kwargs)

        monkeypatch.setattr(service, "record_review", guarded_record)
        page.good_button.click()

        assert calls == 1
        assert page.state == ReviewState.COMPLETED

        # Subsequent direct calls in COMPLETED state are also ignored
        page._on_submit_rating(ReviewRating.AGAIN)
        logs = service.get_review_history(task.id)
        assert len(logs) == 1
        assert logs[0].rating == ReviewRating.GOOD
    finally:
        page.close()
        page.deleteLater()


# ------------------------------------------------ Failed review persistence


def test_failed_review_persistence_shows_error_and_allows_retry(
    review_env, db_file: Path
) -> None:
    repo, service, clock = review_env
    concept = repo.create_concept(domain="SWE", topic="SQLite", name="WAL", created_at=T0)
    task = service.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="SQLite WAL mode",
        prompt="Explain WAL checkpointing.",
        expected_minutes=10,
        success_criteria="Covers readers vs single writer.",
        created_at=T0,
    )

    page = _make_page(service, clock)
    try:
        page.start_button.click()
        _tick(page, 2)
        page.finish_button.click()

        # Force a database-level failure on review_logs insert
        conn = open_connection(db_file)
        try:
            conn.execute(
                """
                CREATE TRIGGER fail_ui_review_insert
                BEFORE INSERT ON review_logs
                BEGIN
                    SELECT RAISE(ABORT, 'disk write blocked');
                END;
                """
            )
        finally:
            conn.close()

        page.good_button.click()

        # Remains in GRADING with error message and re-enabled rating buttons
        assert page.state == ReviewState.GRADING
        assert "could not save review" in page.status_label.text().lower()
        assert "Traceback" not in page.status_label.text()
        assert all(btn.isEnabled() for btn in page.rating_buttons.values())
        assert service.get_review_history(task.id) == []

        # Remove trigger and retry submission successfully
        conn = open_connection(db_file)
        try:
            conn.execute("DROP TRIGGER fail_ui_review_insert;")
        finally:
            conn.close()

        page.good_button.click()
        assert page.state == ReviewState.COMPLETED
        assert len(service.get_review_history(task.id)) == 1
    finally:
        page.close()
        page.deleteLater()


# ------------------------------------------------ Completed task removal from queue


def test_completed_task_removed_on_refresh_if_idle_until_due_date(review_env) -> None:
    repo, service, clock = review_env
    concept = repo.create_concept(domain="DSA", topic="Graphs", name="DFS", created_at=T0)
    t1 = service.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="DFS Cycle Detection",
        prompt="Explain 3-color DFS cycle detection.",
        expected_minutes=10,
        success_criteria="Back-edge to GRAY node.",
        created_at=T0,
    )
    t2 = service.create_task(
        concept_id=concept.id,
        task_type=TaskType.ACR,
        title="Topological Sort",
        prompt="Write Kahn's algorithm.",
        expected_minutes=12,
        success_criteria="Tracks in-degrees cleanly.",
        created_at=T0 + timedelta(minutes=1),
    )

    page = _make_page(service, clock)
    try:
        assert page.current_due_task is not None
        assert page.current_due_task.task.id == t1.id

        # Complete t1 -> scheduled into the future.
        page.start_button.click()
        page.finish_button.click()
        page.good_button.click()
        assert page.state == ReviewState.COMPLETED

        t1_card = service.get_task_card(t1.id)
        assert t1_card is not None
        assert t1_card.due_at > clock["now"]

        # Returning to Review tab (refresh_if_idle) removes completed t1 and loads t2.
        page.refresh_if_idle()
        assert page.state == ReviewState.READY
        assert page.current_due_task is not None
        assert page.current_due_task.task.id == t2.id
        assert t1.id not in [item.task.id for item in page._due_tasks]

        # Complete t2 as well -> refresh_if_idle transitions to EMPTY before either is due.
        page.start_button.click()
        page.finish_button.click()
        page.easy_button.click()
        assert page.state == ReviewState.COMPLETED

        clock["now"] = t1_card.due_at - timedelta(seconds=1)
        page.refresh_if_idle()
        assert page.state == ReviewState.EMPTY

        # Once t1's assigned due date arrives, it reappears in the review queue.
        clock["now"] = t1_card.due_at
        page.refresh_if_idle()
        assert page.state == ReviewState.READY
        assert page.current_due_task is not None
        assert page.current_due_task.task.id == t1.id
    finally:
        page.close()
        page.deleteLater()


def test_close_while_timer_running_restores_paused_with_resume_button(review_env, tmp_path: Path) -> None:
    repo, service, clock = review_env
    concept = repo.create_concept(domain="DSA", topic="Trees", name="AVL", created_at=T0)
    task = service.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="AVL rotations",
        prompt="Trace LL and LR rotations.",
        expected_minutes=10,
        success_criteria="Height balance restored.",
        created_at=T0,
    )
    state_file = tmp_path / "review_timer_state.json"

    page1 = ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        enable_mutation=False,
        timer_state_path=state_file,
    )
    try:
        page1.start_button.click()
        _tick(page1, 12)
        assert page1.state == ReviewState.IN_PROGRESS
        assert page1.elapsed_seconds == 12
        assert page1.remaining_seconds == 588
        page1.save_paused_timer_state()
        assert page1.is_paused is True
        assert not page1._timer.isActive()
        assert state_file.is_file()
    finally:
        page1.close()
        page1.deleteLater()

    # Reopen a fresh ReviewPage against the same state file.
    page2 = ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        enable_mutation=False,
        timer_state_path=state_file,
    )
    try:
        assert page2.state == ReviewState.IN_PROGRESS
        assert page2.is_paused is True
        assert not page2._timer.isActive()
        assert page2.current_due_task is not None
        assert page2.current_due_task.task.id == task.id
        assert page2.elapsed_seconds == 12
        assert page2.remaining_seconds == 588
        assert page2.timer_label.text() == "09:48"
        assert page2.start_button.text() == "Resume"
        assert page2.start_button.isEnabled()
        assert not page2.pause_resume_button.isEnabled()

        # Clicking Resume in the Start button slot resumes the timer and clears the file.
        page2.start_button.click()
        assert page2.is_paused is False
        assert page2._timer.isActive()
        assert page2.start_button.text() == "Start Timer"
        assert not page2.start_button.isEnabled()
        assert page2.pause_resume_button.isEnabled()
        assert not state_file.exists()

        _tick(page2, 3)
        assert page2.elapsed_seconds == 15
        assert page2.remaining_seconds == 585
    finally:
        page2.close()
        page2.deleteLater()


def test_main_window_opens_review_only_when_paused(review_env, tmp_path: Path) -> None:
    from crt.ui.main_window import MainWindow

    repo, service, _clock = review_env
    concept = repo.create_concept(domain="DSA", topic="Trees", name="AVL", created_at=T0)
    service.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="AVL rotations",
        prompt="Trace LL and LR rotations.",
        expected_minutes=10,
        success_criteria="Height balance restored.",
        created_at=T0,
    )
    state_file = tmp_path / "review_timer_state.json"

    # Without paused state, MainWindow opens on Dashboard.
    win1 = MainWindow(review_service=service, timer_state_path=state_file)
    try:
        assert win1.current_page() is win1.dashboard_page
        win1.navigate_to("Review")
        win1.review_page.start_button.click()
        _tick(win1.review_page, 5)
        win1.close()
    finally:
        win1.deleteLater()

    # Reopening with paused state lands directly on Review with Resume button.
    win2 = MainWindow(review_service=service, timer_state_path=state_file)
    try:
        assert win2.current_page() is win2.review_page
        assert win2.review_page.is_paused is True
        assert win2.review_page.start_button.text() == "Resume"
    finally:
        win2.close()
        win2.deleteLater()
