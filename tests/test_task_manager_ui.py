"""Headless PySide6 GUI tests for Phase 4A Task Manager and application wiring."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fsrs import Card

import crt.ui.main_window as main_window_module
import crt.ui.task_manager as task_manager_module
from crt.main import build_application_window
from crt.models import CardState, ReviewRating, TaskType
from crt.repositories import SQLiteRepository
from crt.scheduling import FSRSScheduler
from crt.services import ReviewService, TaskService
from crt.ui.task_manager import (
    STATUS_ACTIVE,
    STATUS_ALL,
    STATUS_ARCHIVED,
    TASK_TYPE_LABELS,
    TaskManagerPage,
)

T0 = datetime(2026, 12, 22, 9, 0, 0, tzinfo=UTC)


@pytest.fixture
def db_file(tmp_path: Path) -> Path:
    return tmp_path / "task_manager_ui.db"


@pytest.fixture
def app_bundle(
    qapp, db_file: Path
) -> Iterator[tuple[TaskManagerPage, SQLiteRepository, ReviewService, TaskService]]:
    repo = SQLiteRepository(db_file)
    scheduler = FSRSScheduler(enable_fuzzing=False)
    review_service = ReviewService(repo, scheduler)
    task_service = TaskService(repo, review_service)
    page = TaskManagerPage(task_service=task_service)
    yield page, repo, review_service, task_service
    page.close()
    page.deleteLater()
    repo.close()


def _add_concept_via_ui(
    page: TaskManagerPage, *, domain: str, topic: str, name: str
) -> None:
    page.concept_domain_input.setText(domain)
    page.concept_topic_input.setText(topic)
    page.concept_name_input.setText(name)
    page.create_concept_button.click()


def _create_task_via_ui(
    page: TaskManagerPage,
    *,
    task_type: TaskType,
    title: str,
    minutes: int,
    prompt: str,
    criteria: str,
    concept_index: int | None = None,
) -> None:
    if concept_index is not None:
        page.task_concept_combo.setCurrentIndex(concept_index)
    type_idx = page.task_type_combo.findData(task_type)
    assert type_idx >= 0
    page.task_type_combo.setCurrentIndex(type_idx)
    page.task_title_input.setText(title)
    page.task_minutes_input.setValue(minutes)
    page.task_prompt_input.setPlainText(prompt)
    page.task_criteria_input.setPlainText(criteria)
    page.save_task_button.click()


# ------------------------------------------------ Architecture boundaries


def test_ui_modules_do_not_import_sqlite_or_fsrs() -> None:
    forbidden_roots = {"sqlite3", "fsrs"}
    for mod in (task_manager_module, main_window_module):
        tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
        imported_modules: set[str] = set()
        imported_roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_modules.add(alias.name)
                    imported_roots.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module)
                imported_roots.add(node.module.split(".")[0])

        assert imported_roots.isdisjoint(forbidden_roots)
        assert not any(m.startswith("crt.repositories") for m in imported_modules)
        assert not any(m.startswith("crt.scheduling") for m in imported_modules)


# ------------------------------------------------ Concept management


def test_create_concept_valid_and_invalid_inputs(app_bundle) -> None:
    page, repo, _review_service, _task_service = app_bundle

    # Empty / whitespace inputs are rejected
    _add_concept_via_ui(page, domain="   ", topic="Graphs", name="BFS")
    assert page.concepts_table.rowCount() == 0
    assert repo.list_concepts() == []
    assert "required" in page.status_label.text().lower()

    _add_concept_via_ui(page, domain="DSA", topic="", name="BFS")
    assert page.concepts_table.rowCount() == 0

    # Valid concept creation populates table and dropdown
    _add_concept_via_ui(page, domain="DSA", topic="Graphs", name="Dijkstra")
    assert page.concepts_table.rowCount() == 1
    assert page.concepts_table.item(0, 1).text() == "DSA"
    assert page.concepts_table.item(0, 2).text() == "Graphs"
    assert page.concepts_table.item(0, 3).text() == "Dijkstra"
    assert page.task_concept_combo.count() == 1
    assert "Dijkstra" in page.task_concept_combo.currentText()
    assert page.concept_domain_input.text() == ""


# ------------------------------------------------ Task creation (SRC & ACR) & FSRS cards


def test_task_type_combo_exposes_src_and_acr_labels(app_bundle) -> None:
    page, _repo, _review_service, _task_service = app_bundle
    labels = [page.task_type_combo.itemText(i) for i in range(page.task_type_combo.count())]
    data = [page.task_type_combo.itemData(i) for i in range(page.task_type_combo.count())]
    assert labels == [TASK_TYPE_LABELS[TaskType.SRC], TASK_TYPE_LABELS[TaskType.ACR]]
    assert data == [TaskType.SRC, TaskType.ACR]


def test_create_src_and_acr_tasks_initializes_valid_fsrs_cards(app_bundle) -> None:
    page, repo, review_service, _task_service = app_bundle
    _add_concept_via_ui(page, domain="Systems", topic="Storage", name="WAL")

    _create_task_via_ui(
        page,
        task_type=TaskType.SRC,
        title="Explain WAL redo logging",
        minutes=10,
        prompt="Explain why log records flush before dirty data pages.",
        criteria="Covers write-ahead rule and crash recovery.",
    )
    _create_task_via_ui(
        page,
        task_type=TaskType.ACR,
        title="Reconstruct WAL recovery pass",
        minutes=15,
        prompt="Write pseudocode for analysis, redo, and undo phases under failure.",
        criteria="Handles partial commits and idempotent replay.",
    )

    assert page.tasks_table.rowCount() == 2
    tasks = repo.list_tasks(active_only=False)
    assert [t.task_type for t in tasks] == [TaskType.SRC, TaskType.ACR]

    # Every newly created task has a valid deserializable FSRS card and is eligible for review.
    for task in tasks:
        card = review_service.get_task_card(task.id)
        assert card is not None
        deserialized = Card.from_json(card.fsrs_data)
        assert deserialized.card_id == task.id
        assert deserialized.due == card.due_at
        assert card.last_reviewed_at is None

    due_ids = {due.task.id for due in review_service.get_due_tasks()}
    assert due_ids == {t.id for t in tasks}


def test_invalid_task_creation_rejected_and_atomic_on_card_failure(
    app_bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    page, repo, review_service, _task_service = app_bundle

    # No concept created yet -> rejected
    _create_task_via_ui(
        page,
        task_type=TaskType.SRC,
        title="Orphan",
        minutes=10,
        prompt="Prompt",
        criteria="Criteria",
    )
    assert repo.list_tasks(active_only=False) == []
    assert "concept" in page.status_label.text().lower()

    _add_concept_via_ui(page, domain="ML", topic="Optimization", name="SGD")

    # Missing required text -> rejected
    _create_task_via_ui(
        page,
        task_type=TaskType.SRC,
        title="   ",
        minutes=12,
        prompt="Prompt",
        criteria="Criteria",
    )
    assert repo.list_tasks(active_only=False) == []
    assert "required" in page.status_label.text().lower()

    # Simulated card creation failure rolls back task row cleanly
    monkeypatch.setattr(
        review_service.scheduler,
        "create_initial_card",
        lambda **_kw: CardState(fsrs_data="not-valid-json", due_at=T0, last_reviewed_at=None),
    )
    _create_task_via_ui(
        page,
        task_type=TaskType.ACR,
        title="Should Roll Back",
        minutes=15,
        prompt="Prompt",
        criteria="Criteria",
    )
    assert repo.list_tasks(active_only=False) == []
    assert page.tasks_table.rowCount() == 0
    assert "could not create task" in page.status_label.text().lower()


# ------------------------------------------------ Search and filtering


def test_search_and_filter_by_domain_topic_type_and_status(app_bundle) -> None:
    page, _repo, _review_service, _task_service = app_bundle

    _add_concept_via_ui(page, domain="DSA", topic="Graphs", name="Tarjan")
    _add_concept_via_ui(page, domain="DSA", topic="DP", name="Knapsack")
    _add_concept_via_ui(page, domain="ML", topic="Attention", name="Softmax")

    # Find combo indices deterministically by text
    def find_concept_index(substr: str) -> int:
        for i in range(page.task_concept_combo.count()):
            if substr in page.task_concept_combo.itemText(i):
                return i
        raise AssertionError(f"Concept {substr!r} not found")

    _create_task_via_ui(
        page,
        concept_index=find_concept_index("Tarjan"),
        task_type=TaskType.ACR,
        title="Code Tarjan SCC",
        minutes=15,
        prompt="Implement strongly connected components.",
        criteria="Single DFS pass.",
    )
    _create_task_via_ui(
        page,
        concept_index=find_concept_index("Knapsack"),
        task_type=TaskType.SRC,
        title="Knapsack state transition",
        minutes=10,
        prompt="Write 1D DP recurrence.",
        criteria="Reverse iteration.",
    )
    _create_task_via_ui(
        page,
        concept_index=find_concept_index("Softmax"),
        task_type=TaskType.SRC,
        title="Numerical stability of Softmax",
        minutes=10,
        prompt="Explain max-subtraction trick.",
        criteria="Avoids exp overflow.",
    )

    assert page.tasks_table.rowCount() == 3

    # Filter by domain
    page.domain_filter.setCurrentIndex(page.domain_filter.findData("DSA"))
    assert page.tasks_table.rowCount() == 2

    # Filter by topic within domain
    page.topic_filter.setCurrentIndex(page.topic_filter.findData("DP"))
    assert page.tasks_table.rowCount() == 1
    assert page.tasks_table.item(0, 1).text() == "DP"
    assert page.tasks_table.item(0, 2).text() == "SRC"
    assert page.tasks_table.item(0, 3).text() == "Write 1D DP recurrence."

    # Reset domain/topic, filter by type
    page.domain_filter.setCurrentIndex(page.domain_filter.findData(None))
    page.type_filter.setCurrentIndex(page.type_filter.findData(TaskType.ACR))
    assert page.tasks_table.rowCount() == 1
    assert page.tasks_table.item(0, 2).text() == "ACR"

    # Reset type, search by keyword
    page.type_filter.setCurrentIndex(page.type_filter.findData(None))
    page.search_input.setText("Softmax")
    assert page.tasks_table.rowCount() == 1
    assert page.tasks_table.item(0, 3).text() == "Explain max-subtraction trick."


# ------------------------------------------------ Editing & Archiving (preserving history)


def test_edit_and_archive_task_preserve_scheduling_and_review_history(app_bundle) -> None:
    page, repo, review_service, _task_service = app_bundle
    _add_concept_via_ui(page, domain="SWE", topic="Databases", name="MVCC")

    _create_task_via_ui(
        page,
        task_type=TaskType.SRC,
        title="Initial MVCC Title",
        minutes=10,
        prompt="Explain snapshot isolation.",
        criteria="Covers read views and write skew.",
    )
    task_id = repo.list_tasks()[0].id

    # Record a real FSRS review so there is non-trivial scheduling & history to preserve.
    review_outcome = review_service.record_review(
        task_id,
        ReviewRating.GOOD,
        duration_seconds=600,
        reviewed_at=T0 + timedelta(minutes=15),
        feedback="Solid recall",
    )

    # Select row and edit via UI
    page.tasks_table.selectRow(0)
    assert page.edit_task_button.isEnabled()
    assert page.archive_task_button.isEnabled()
    page.edit_task_button.click()

    assert page.save_task_button.text() == "Save Changes"
    acr_idx = page.task_type_combo.findData(TaskType.ACR)
    page.task_type_combo.setCurrentIndex(acr_idx)
    page.task_title_input.setText("Updated MVCC Title")
    page.task_minutes_input.setValue(14)
    page.task_prompt_input.setPlainText("Construct a write-skew anomaly schedule.")
    page.save_task_button.click()

    updated = repo.get_task(task_id)
    assert updated is not None
    assert updated.title == "Updated MVCC Title"
    assert updated.task_type == TaskType.ACR
    assert updated.expected_minutes == 14
    assert page.tasks_table.item(0, 2).text() == "ACR"
    assert page.tasks_table.item(0, 3).text() == "Construct a write-skew anomaly schedule."
    assert page.tasks_table.item(0, 3).font().italic() is False

    # Editing must preserve FSRS card and review logs
    assert review_service.get_task_card(task_id) == review_outcome.card
    assert review_service.get_review_history(task_id) == [review_outcome.review_log]

    # Archive via UI
    page.tasks_table.selectRow(0)
    page.archive_task_button.click()

    archived = repo.get_task(task_id)
    assert archived is not None and archived.is_active is False
    assert page.tasks_table.item(0, 3).font().italic() is True
    assert not page.archive_task_button.isEnabled()

    # Status filter distinguishes active vs archived clearly
    page.status_filter.setCurrentIndex(page.status_filter.findData(STATUS_ACTIVE))
    assert page.tasks_table.rowCount() == 0
    page.status_filter.setCurrentIndex(page.status_filter.findData(STATUS_ARCHIVED))
    assert page.tasks_table.rowCount() == 1
    page.status_filter.setCurrentIndex(page.status_filter.findData(STATUS_ALL))
    assert page.tasks_table.rowCount() == 1

    # Archiving must preserve FSRS card and review logs
    assert review_service.get_task_card(task_id) == review_outcome.card
    assert review_service.get_review_history(task_id) == [review_outcome.review_log]


# ------------------------------------------------ Application restart persistence


def test_tasks_and_fsrs_cards_persist_across_application_restart(qapp, db_file: Path) -> None:
    # Session 1: launch full wired MainWindow, create concept & SRC/ACR tasks, archive one.
    win1, repo1 = build_application_window(db_file)
    try:
        win1.navigate_to("Tasks")
        page1 = win1.task_manager_page
        _add_concept_via_ui(page1, domain="Systems", topic="OS", name="Virtual Memory")
        _create_task_via_ui(
            page1,
            task_type=TaskType.SRC,
            title="Multi-level page table walk",
            minutes=12,
            prompt="Trace 4-level x86-64 address translation.",
            criteria="Includes TLB hit/miss path.",
        )
        _create_task_via_ui(
            page1,
            task_type=TaskType.ACR,
            title="Page fault handler flow",
            minutes=15,
            prompt="Reconstruct major vs minor page fault handling under pressure.",
            criteria="Handles swap-in and PTE update.",
        )
        page1.tasks_table.selectRow(1)
        page1.archive_task_button.click()
    finally:
        win1.close()
        win1.deleteLater()
        repo1.close()

    # Session 2: restart application against same SQLite file.
    win2, repo2 = build_application_window(db_file)
    try:
        win2.navigate_to("Tasks")
        page2 = win2.task_manager_page

        assert page2.concepts_table.rowCount() == 1
        assert page2.concepts_table.item(0, 3).text() == "Virtual Memory"
        assert page2.tasks_table.rowCount() == 2

        rows = [
            (
                page2.tasks_table.item(r, 0).text(),
                page2.tasks_table.item(r, 1).text(),
                page2.tasks_table.item(r, 2).text(),
                page2.tasks_table.item(r, 3).text(),
                page2.tasks_table.item(r, 3).font().italic(),
            )
            for r in range(page2.tasks_table.rowCount())
        ]
        assert rows == [
            ("Systems", "OS", "SRC", "Trace 4-level x86-64 address translation.", False),
            (
                "Systems",
                "OS",
                "ACR",
                "Reconstruct major vs minor page fault handling under pressure.",
                True,
            ),
        ]

        # Both tasks still have valid persisted FSRS cards after restart.
        for task in repo2.list_tasks(active_only=False):
            card = repo2.get_fsrs_card(task.id)
            assert card is not None
            assert Card.from_json(card.fsrs_data).card_id == task.id
    finally:
        win2.close()
        win2.deleteLater()
        repo2.close()
