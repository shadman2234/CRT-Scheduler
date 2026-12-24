"""Focused offline tests for progressive hints parsed from task review notes."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from crt.models import ReviewRating, TaskType
from crt.repositories import SQLiteRepository
from crt.scheduling import FSRSScheduler
from crt.services.review_service import ReviewService
from crt.ui.review import ReviewPage, ReviewState, parse_numbered_hints

T0 = datetime(2026, 12, 24, 9, 0, 0, tzinfo=UTC)


@pytest.fixture
def env(
    qapp, tmp_path: Path
) -> Iterator[tuple[SQLiteRepository, ReviewService, dict[str, datetime]]]:
    repo = SQLiteRepository(tmp_path / "hints.db")
    service = ReviewService(repo, FSRSScheduler(enable_fuzzing=False))
    clock = {"now": T0 + timedelta(days=30)}
    yield repo, service, clock
    repo.close()


def _make_page(service: ReviewService, clock: dict[str, datetime]) -> ReviewPage:
    return ReviewPage(
        review_service=service,
        now_provider=lambda: clock["now"],
        enable_mutation=False,
    )


def _create_task(
    repo: SQLiteRepository,
    service: ReviewService,
    *,
    title: str,
    created_at: datetime = T0,
):
    concept = repo.create_concept(
        domain="DSA", topic="Recursion", name=f"Concept {title}", created_at=created_at
    )
    return service.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title=title,
        prompt=f"Prompt for {title}",
        expected_minutes=5,
        success_criteria=f"Criteria for {title}",
        created_at=created_at,
    )


# ------------------------------------------------ Parsing numbered notes


def test_parse_numbered_hints_supports_multiline_and_inline() -> None:
    multiline = "1. forgot base case\n2. track remaining depth\n3. return early"
    assert parse_numbered_hints(multiline) == [
        "forgot base case",
        "track remaining depth",
        "return early",
    ]

    inline = (
        "1 .forgot base case  2.  information required for recursive calls: "
        "progression so far, state"
    )
    assert parse_numbered_hints(inline) == [
        "forgot base case",
        "information required for recursive calls: progression so far, state",
    ]

    assert parse_numbered_hints("plain note without numbering") == []
    assert parse_numbered_hints("") == []
    assert parse_numbered_hints(None) == []


# ------------------------------------------------ Persistence & button visibility


def test_saving_notes_during_task_loads_hints_on_next_appearance(env) -> None:
    repo, service, clock = env
    task = _create_task(repo, service, title="Subset Tree")

    page = _make_page(service, clock)
    try:
        # Initially no notes -> Show Hint hidden.
        assert not page.show_hint_button.isVisibleTo(page)

        # Save numbered notes during the task.
        page.start_button.click()
        assert page.feedback_input.isEnabled()
        page.feedback_input.setText("1. forgot base case  2. track state parameter")
        page.finish_button.click()
        page.again_button.click()
        assert page.state == ReviewState.COMPLETED

        # Advance clock past next due date and reload queue -> hints appear.
        card = service.get_task_card(task.id)
        assert card is not None
        clock["now"] = card.due_at + timedelta(minutes=1)
        page.refresh()

        assert page.show_hint_button.isVisibleTo(page)
        assert page.show_hint_button.text() == "Show Hint"
    finally:
        page.close()
        page.deleteLater()


def test_show_hint_hidden_when_no_numbered_hints_exist(env) -> None:
    repo, service, clock = env
    task = _create_task(repo, service, title="No Hints Task")
    service.record_review(
        task.id,
        ReviewRating.GOOD,
        duration_seconds=120,
        reviewed_at=T0 + timedelta(minutes=5),
        feedback="remembered most of it",
    )

    page = _make_page(service, clock)
    try:
        assert not page.show_hint_button.isVisibleTo(page)
        assert not page.hints_label.isVisibleTo(page)
    finally:
        page.close()
        page.deleteLater()


# ------------------------------------------------ Progressive clicks & rating rules


def test_first_and_second_hint_clicks_and_reset_on_next_card(env) -> None:
    repo, service, clock = env
    t1 = _create_task(repo, service, title="Card One", created_at=T0)
    t2 = _create_task(
        repo, service, title="Card Two", created_at=T0 + timedelta(minutes=1)
    )
    service.record_review(
        t1.id,
        ReviewRating.AGAIN,
        duration_seconds=100,
        reviewed_at=T0 + timedelta(minutes=2),
        feedback="1. check base case\n2. pass index forward",
    )

    page = _make_page(service, clock)
    try:
        assert page.current_due_task is not None
        assert page.current_due_task.task.id == t1.id
        assert page.show_hint_button.isVisibleTo(page)
        assert page.show_hint_button.text() == "Show Hint"

        # 1st click: reveals hint #1, renames button to "More Hint", disables Easy.
        page.show_hint_button.click()
        assert page.hints_label.isVisibleTo(page)
        assert "1. check base case" in page.hints_label.text()
        assert "pass index forward" not in page.hints_label.text()
        assert page.show_hint_button.text() == "More Hint"
        assert page.show_hint_button.isVisibleTo(page)

        page.start_button.click()
        page.finish_button.click()
        assert not page.easy_button.isEnabled()
        assert page.good_button.isEnabled()
        assert page.hard_button.isEnabled()

        # 2nd click: reveals hint #2 and auto-rates the card as Hard.
        page.show_hint_button.click()
        assert "2. pass index forward" in page.hints_label.text()
        assert not page.show_hint_button.isVisibleTo(page)
        assert page.state == ReviewState.COMPLETED

        history_t1 = service.get_review_history(t1.id)
        assert len(history_t1) == 2
        assert history_t1[-1].rating == ReviewRating.HARD

        # Next card resets hint state and re-enables Easy during grading.
        page.next_task_button.click()
        assert page.current_due_task is not None
        assert page.current_due_task.task.id == t2.id
        assert not page.show_hint_button.isVisibleTo(page)
        assert not page.hints_label.isVisibleTo(page)

        page.start_button.click()
        page.finish_button.click()
        assert page.easy_button.isEnabled()
    finally:
        page.close()
        page.deleteLater()
