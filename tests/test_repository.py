"""Integration tests for Phase 2 SQLite initialization and SQLiteRepository.

Uses isolated temporary SQLite database files via pytest's `tmp_path` fixture so real
file creation, non-destructive re-initialization, foreign keys, transactions, and
close/reopen persistence are exercised end-to-end.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from crt.models import Concept, DueTask, Task, TaskType, format_utc_iso
from crt.repositories import (
    IntegrityConstraintError,
    NotFoundError,
    RepositoryError,
    SQLiteRepository,
    ValidationError,
    default_database_path,
    initialize_database,
    open_connection,
)

BASE_TIME = datetime(2026, 12, 22, 9, 0, 0, tzinfo=UTC)


@pytest.fixture
def db_file(tmp_path: Path) -> Path:
    return tmp_path / "data" / "crt_test.db"


@pytest.fixture
def repo(db_file: Path) -> Iterator[SQLiteRepository]:
    repository = SQLiteRepository(db_file)
    yield repository
    repository.close()


def _seed_fsrs_card(
    db_file: Path,
    *,
    task_id: int,
    due_at: datetime,
    last_reviewed_at: datetime | None = None,
    state: int = 1,
) -> str:
    """Insert an existing scheduling row directly for testing get_due_tasks()."""
    due_iso = format_utc_iso(due_at)
    last_iso = format_utc_iso(last_reviewed_at) if last_reviewed_at is not None else None
    payload = json.dumps({"card_id": task_id, "state": state, "due": due_iso})

    conn = open_connection(db_file)
    try:
        conn.execute("BEGIN IMMEDIATE;")
        conn.execute(
            """
            INSERT INTO fsrs_cards (task_id, fsrs_data, due_at, last_reviewed_at)
            VALUES (?, ?, ?, ?)
            """,
            (task_id, payload, due_iso, last_iso),
        )
        conn.execute("COMMIT;")
    finally:
        conn.close()
    return payload


# ------------------------------------------------ Initialization & app-data path


def test_default_database_path_uses_localappdata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_appdata))

    path = default_database_path()
    assert path == fake_appdata / "CRT Scheduler" / "crt_scheduler.db"
    # Must reside outside the project source tree
    project_root = Path(__file__).resolve().parents[1]
    assert not path.is_relative_to(project_root)


def test_initialize_database_creates_schema_and_sets_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData"))
    created_path = initialize_database()

    assert created_path.is_file()
    conn = open_connection(created_path)
    try:
        assert conn.execute("PRAGMA foreign_keys;").fetchone()[0] == 1
        assert conn.execute("PRAGMA user_version;").fetchone()[0] == 2
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert tables == {"concepts", "tasks", "fsrs_cards", "review_logs", "mutated_tasks"}
    finally:
        conn.close()


def test_initialize_database_preserves_existing_user_data(db_file: Path) -> None:
    with SQLiteRepository(db_file) as first_repo:
        concept = first_repo.create_concept(domain="DSA", topic="Graphs", name="Dijkstra")
        task = first_repo.create_task(
            concept_id=concept.id,
            task_type=TaskType.SRC,
            title="Derive Dijkstra",
            prompt="Write Dijkstra with a min-heap and prove greedy invariant.",
            expected_minutes=15,
            success_criteria="Correct relaxation and complexity analysis.",
        )

    # Re-run initialize_database multiple times against the populated file.
    initialize_database(db_file)
    initialize_database(db_file)

    with SQLiteRepository(db_file) as second_repo:
        assert second_repo.get_concept(concept.id) == concept
        assert second_repo.get_task(task.id) == task


def test_initialize_database_rejects_newer_schema_version(db_file: Path) -> None:
    initialize_database(db_file)
    conn = open_connection(db_file)
    try:
        conn.execute("PRAGMA user_version = 99;")
    finally:
        conn.close()

    with pytest.raises(RepositoryError, match="newer than supported"):
        initialize_database(db_file)


def test_open_connection_enables_foreign_keys_every_time(db_file: Path) -> None:
    initialize_database(db_file)
    for _ in range(3):
        conn = open_connection(db_file)
        try:
            assert conn.execute("PRAGMA foreign_keys;").fetchone()[0] == 1
        finally:
            conn.close()


def test_repository_module_does_not_import_pyside6() -> None:
    import ast

    import crt.models as models_mod
    import crt.repositories.sqlite_repository as repo_mod

    forbidden_roots = {"PySide6", "fsrs"}
    for mod in (models_mod, repo_mod):
        tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
        imported_roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".")[0])
        assert imported_roots.isdisjoint(forbidden_roots)
    assert "crt.repositories.sqlite_repository" in sys.modules


# ------------------------------------------------ Concept creation & retrieval


def test_create_and_get_concept(repo: SQLiteRepository) -> None:
    tz_plus_six = timezone(timedelta(hours=6))
    local_ts = datetime(2026, 12, 22, 15, 0, 0, tzinfo=tz_plus_six)

    concept = repo.create_concept(
        domain="  Systems  ",
        topic=" Concurrency ",
        name=" Lock-Free Queues ",
        created_at=local_ts,
    )

    assert isinstance(concept, Concept)
    assert concept.id == 1
    assert concept.domain == "Systems"
    assert concept.topic == "Concurrency"
    assert concept.name == "Lock-Free Queues"
    assert concept.created_at == datetime(2026, 12, 22, 9, 0, 0, tzinfo=UTC)

    fetched = repo.get_concept(concept.id)
    assert fetched == concept
    assert repo.get_concept(9999) is None


def test_list_concepts_ordering_and_filtering(repo: SQLiteRepository) -> None:
    c1 = repo.create_concept(domain="Systems", topic="VM", name="Page Tables")
    c2 = repo.create_concept(domain="DSA", topic="Trees", name="AVL Rotations")
    c3 = repo.create_concept(domain="DSA", topic="Graphs", name="Topological Sort")
    c4 = repo.create_concept(domain="DSA", topic="Graphs", name="BFS")

    assert [c.id for c in repo.list_concepts()] == [c4.id, c3.id, c2.id, c1.id]
    assert [c.id for c in repo.list_concepts(domain="DSA")] == [c4.id, c3.id, c2.id]
    assert [c.id for c in repo.list_concepts(domain="DSA", topic="Graphs")] == [c4.id, c3.id]
    assert repo.list_concepts(domain="ML") == []


# ------------------------------------------------ SRC and ACR task creation


@pytest.mark.parametrize("task_type_input", [TaskType.SRC, TaskType.ACR, "SRC", "ACR"])
def test_create_and_get_src_and_acr_tasks(
    repo: SQLiteRepository, task_type_input: TaskType | str
) -> None:
    concept = repo.create_concept(domain="ML", topic="Optimization", name="Backpropagation")

    task = repo.create_task(
        concept_id=concept.id,
        task_type=task_type_input,
        title="  Derive matrix backprop  ",
        prompt="Derive gradients for a 2-layer MLP with cross-entropy loss.",
        expected_minutes=12,
        success_criteria="Shapes check out and Jacobians match.",
        created_at=BASE_TIME,
    )

    assert isinstance(task, Task)
    assert task.concept_id == concept.id
    assert task.task_type == TaskType(task_type_input)
    assert task.title == "Derive matrix backprop"
    assert task.expected_minutes == 12
    assert task.is_active is True
    assert task.created_at == BASE_TIME

    assert repo.get_task(task.id) == task
    assert repo.get_task(9999) is None


def test_create_task_does_not_fabricate_fsrs_card(
    repo: SQLiteRepository, db_file: Path
) -> None:
    concept = repo.create_concept(domain="SWE", topic="Testing", name="Property Testing")
    repo.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="Explain shrinking",
        prompt="Describe how counterexample shrinking works.",
        expected_minutes=10,
        success_criteria="Covers search tree and minimal failing input.",
    )

    assert repo.get_due_tasks() == []
    conn = open_connection(db_file)
    try:
        card_count = conn.execute("SELECT COUNT(*) FROM fsrs_cards;").fetchone()[0]
        assert card_count == 0
    finally:
        conn.close()


# ------------------------------------------------ Task filtering


def test_list_tasks_filters_by_concept_domain_topic_type_active_and_search(
    repo: SQLiteRepository,
) -> None:
    dsa_graphs = repo.create_concept(domain="DSA", topic="Graphs", name="Tarjan SCC")
    dsa_dp = repo.create_concept(domain="DSA", topic="DP", name="Knapsack")
    ml_opt = repo.create_concept(domain="ML", topic="Optimization", name="AdamW")

    t1 = repo.create_task(
        concept_id=dsa_graphs.id,
        task_type=TaskType.ACR,
        title="Implement Tarjan SCC",
        prompt="Code Tarjan's strongly connected components algorithm.",
        expected_minutes=15,
        success_criteria="Single DFS pass with lowlink values.",
    )
    t2 = repo.create_task(
        concept_id=dsa_dp.id,
        task_type=TaskType.SRC,
        title="0/1 Knapsack Recurrence",
        prompt="State recurrence, base cases, and 1D space optimization.",
        expected_minutes=10,
        success_criteria="Reverse weight iteration explained.",
    )
    t3 = repo.create_task(
        concept_id=ml_opt.id,
        task_type=TaskType.SRC,
        title="Decoupled Weight Decay (100% cold)",
        prompt="Contrast L2 regularization with decoupled weight decay_update.",
        expected_minutes=12,
        success_criteria="Writes exact parameter update equations.",
    )
    t4 = repo.create_task(
        concept_id=ml_opt.id,
        task_type=TaskType.ACR,
        title="Archived Adam step",
        prompt="Implement bias-corrected Adam step.",
        expected_minutes=10,
        success_criteria="Correct beta^t powers.",
    )
    repo.archive_task(t4.id)

    # Default lists active tasks only
    assert [t.id for t in repo.list_tasks()] == [t1.id, t2.id, t3.id]
    # Including archived
    assert [t.id for t in repo.list_tasks(active_only=False)] == [t1.id, t2.id, t3.id, t4.id]
    # Archived only
    assert [t.id for t in repo.list_tasks(is_active=False)] == [t4.id]
    # Filter by concept, domain, topic, and task_type
    assert [t.id for t in repo.list_tasks(concept_id=dsa_graphs.id)] == [t1.id]
    assert [t.id for t in repo.list_tasks(domain="DSA")] == [t1.id, t2.id]
    assert [t.id for t in repo.list_tasks(domain="DSA", topic="DP")] == [t2.id]
    assert [t.id for t in repo.list_tasks(task_type=TaskType.ACR)] == [t1.id]
    assert [t.id for t in repo.list_tasks(task_type="SRC")] == [t2.id, t3.id]
    # Search across title, prompt, concept name, and literal SQLite LIKE wildcards (% and _)
    assert [t.id for t in repo.list_tasks(search="Tarjan")] == [t1.id]
    assert [t.id for t in repo.list_tasks(search="AdamW")] == [t3.id]
    assert [t.id for t in repo.list_tasks(search="100%")] == [t3.id]
    assert [t.id for t in repo.list_tasks(search="decay_update")] == [t3.id]


# ------------------------------------------------ Task updates & archiving


def test_update_task_modifies_selected_fields_only(repo: SQLiteRepository) -> None:
    c1 = repo.create_concept(domain="Systems", topic="Networking", name="TCP Congestion")
    c2 = repo.create_concept(domain="Systems", topic="Networking", name="QUIC")
    original = repo.create_task(
        concept_id=c1.id,
        task_type=TaskType.SRC,
        title="Original Title",
        prompt="Original Prompt",
        expected_minutes=10,
        success_criteria="Original Criteria",
        created_at=BASE_TIME,
    )

    # Partial update
    updated = repo.update_task(
        original.id,
        title="  Updated Title ",
        expected_minutes=15,
        task_type=TaskType.ACR,
        concept_id=c2.id,
    )
    assert updated.id == original.id
    assert updated.concept_id == c2.id
    assert updated.task_type == TaskType.ACR
    assert updated.title == "Updated Title"
    assert updated.prompt == "Original Prompt"
    assert updated.expected_minutes == 15
    assert updated.success_criteria == "Original Criteria"
    assert updated.is_active is True
    assert updated.created_at == BASE_TIME

    # No-op update returns existing state unchanged
    noop = repo.update_task(original.id)
    assert noop == updated


def test_update_missing_task_raises_not_found(repo: SQLiteRepository) -> None:
    with pytest.raises(NotFoundError):
        repo.update_task(404, title="Missing")


def test_archive_task_hides_from_active_and_due_but_preserves_records(
    repo: SQLiteRepository, db_file: Path
) -> None:
    concept = repo.create_concept(domain="DSA", topic="Heaps", name="Binary Heap")
    task = repo.create_task(
        concept_id=concept.id,
        task_type=TaskType.ACR,
        title="Build-Heap O(n)",
        prompt="Implement bottom-up heapify and prove linear time.",
        expected_minutes=15,
        success_criteria="Summation proof complete.",
    )
    _seed_fsrs_card(db_file, task_id=task.id, due_at=BASE_TIME - timedelta(hours=1))

    archived = repo.archive_task(task.id)
    assert archived.is_active is False
    assert repo.get_task(task.id) == archived
    assert repo.list_tasks() == []
    assert repo.get_due_tasks(as_of=BASE_TIME) == []

    # Underlying fsrs_cards record is preserved (never silently discarded)
    conn = open_connection(db_file)
    try:
        assert conn.execute("SELECT COUNT(*) FROM fsrs_cards WHERE task_id = ?", (task.id,)).fetchone()[0] == 1
    finally:
        conn.close()


def test_archive_missing_task_raises_not_found(repo: SQLiteRepository) -> None:
    with pytest.raises(NotFoundError):
        repo.archive_task(999)


# ------------------------------------------------ Due tasks retrieval


def test_get_due_tasks_returns_due_and_overdue_active_tasks_in_due_order(
    repo: SQLiteRepository, db_file: Path
) -> None:
    concept = repo.create_concept(domain="Systems", topic="Storage", name="LSM Trees")

    overdue_task = repo.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="Overdue LSM Compaction",
        prompt="Compare size-tiered vs leveled compaction.",
        expected_minutes=12,
        success_criteria="Write/read/space amplification tradeoffs.",
    )
    due_now_task = repo.create_task(
        concept_id=concept.id,
        task_type=TaskType.ACR,
        title="Due Exactly Now",
        prompt="Sketch memtable flush + WAL recovery.",
        expected_minutes=15,
        success_criteria="Crash-safe ordering.",
    )
    future_task = repo.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="Future Bloom Filter",
        prompt="Derive optimal hash count k for Bloom filter.",
        expected_minutes=10,
        success_criteria="k = (m/n) ln 2.",
    )
    unscheduled_task = repo.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="Unscheduled Task",
        prompt="No fsrs_cards row yet.",
        expected_minutes=10,
        success_criteria="Should not appear.",
    )

    overdue_due = BASE_TIME - timedelta(days=1)
    last_rev = BASE_TIME - timedelta(days=4)
    overdue_json = _seed_fsrs_card(
        db_file, task_id=overdue_task.id, due_at=overdue_due, last_reviewed_at=last_rev
    )
    due_now_json = _seed_fsrs_card(db_file, task_id=due_now_task.id, due_at=BASE_TIME)
    _seed_fsrs_card(db_file, task_id=future_task.id, due_at=BASE_TIME + timedelta(minutes=5))

    due_list = repo.get_due_tasks(as_of=BASE_TIME)

    assert [item.task.id for item in due_list] == [overdue_task.id, due_now_task.id]
    assert unscheduled_task.id not in [item.task.id for item in due_list]

    first, second = due_list
    assert isinstance(first, DueTask)
    assert first.concept == concept
    assert first.due_at == overdue_due
    assert first.last_reviewed_at == last_rev
    assert first.fsrs_data == overdue_json

    assert second.due_at == BASE_TIME
    assert second.last_reviewed_at is None
    assert second.fsrs_data == due_now_json


# ------------------------------------------------ Foreign-key enforcement


def test_foreign_key_enforced_on_create_and_update_task(repo: SQLiteRepository) -> None:
    with pytest.raises(IntegrityConstraintError):
        repo.create_task(
            concept_id=999,
            task_type=TaskType.SRC,
            title="Orphan task",
            prompt="Prompt",
            expected_minutes=10,
            success_criteria="Criteria",
        )

    concept = repo.create_concept(domain="DSA", topic="Arrays", name="Two Pointers")
    task = repo.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="Valid task",
        prompt="Prompt",
        expected_minutes=10,
        success_criteria="Criteria",
    )

    with pytest.raises(IntegrityConstraintError):
        repo.update_task(task.id, concept_id=999)

    # Transaction rolled back cleanly; original task still references valid concept
    assert repo.get_task(task.id) == task


def test_foreign_key_restricts_deleting_referenced_concept_and_task(
    repo: SQLiteRepository, db_file: Path
) -> None:
    concept = repo.create_concept(domain="SWE", topic="Architecture", name="Hexagonal")
    task = repo.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="Ports and Adapters",
        prompt="Draw dependency arrows in Ports & Adapters.",
        expected_minutes=10,
        success_criteria="Domain has zero outward dependencies.",
    )
    _seed_fsrs_card(db_file, task_id=task.id, due_at=BASE_TIME)

    conn = open_connection(db_file)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM concepts WHERE id = ?", (concept.id,))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM tasks WHERE id = ?", (task.id,))
    finally:
        conn.close()


# ------------------------------------------------ Persistence across close & reopen


def test_persistence_across_close_and_reopen(db_file: Path) -> None:
    repo1 = SQLiteRepository(db_file)
    concept = repo1.create_concept(
        domain="ML", topic="Transformers", name="Scaled Dot-Product Attention", created_at=BASE_TIME
    )
    src_task = repo1.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="Why scale by sqrt(d_k)?",
        prompt="Derive variance of q dot k for unit-variance inputs.",
        expected_minutes=10,
        success_criteria="Prevents softmax saturation.",
        created_at=BASE_TIME,
    )
    acr_task = repo1.create_task(
        concept_id=concept.id,
        task_type=TaskType.ACR,
        title="Code causal attention",
        prompt="Write PyTorch causal masked attention from scratch.",
        expected_minutes=15,
        success_criteria="Mask applied before softmax with -inf.",
        created_at=BASE_TIME,
    )
    repo1.update_task(acr_task.id, expected_minutes=14)
    repo1.archive_task(src_task.id)
    repo1.close()

    _seed_fsrs_card(db_file, task_id=acr_task.id, due_at=BASE_TIME)

    # Simulate application restart with a brand-new repository instance
    repo2 = SQLiteRepository(db_file)
    try:
        assert repo2.get_concept(concept.id) == concept
        reloaded_src = repo2.get_task(src_task.id)
        reloaded_acr = repo2.get_task(acr_task.id)
        assert reloaded_src is not None and reloaded_src.is_active is False
        assert reloaded_acr is not None and reloaded_acr.expected_minutes == 14
        due = repo2.get_due_tasks(as_of=BASE_TIME)
        assert [d.task.id for d in due] == [acr_task.id]
    finally:
        repo2.close()


# ------------------------------------------------ Invalid input handling


@pytest.mark.parametrize("bad_text", ["", "   ", "\t\r\n", 123, None])
@pytest.mark.parametrize("field", ["domain", "topic", "name"])
def test_create_concept_rejects_invalid_text(
    repo: SQLiteRepository, field: str, bad_text: Any
) -> None:
    kwargs: dict[str, Any] = {"domain": "DSA", "topic": "Graphs", "name": "BFS"}
    kwargs[field] = bad_text
    with pytest.raises(ValidationError):
        repo.create_concept(**kwargs)


@pytest.mark.parametrize("bad_type", ["", "src", "acr", "FLASHCARD", 1, None])
def test_create_task_rejects_invalid_task_type(repo: SQLiteRepository, bad_type: Any) -> None:
    concept = repo.create_concept(domain="DSA", topic="Graphs", name="DFS")
    with pytest.raises(ValidationError):
        repo.create_task(
            concept_id=concept.id,
            task_type=bad_type,
            title="Title",
            prompt="Prompt",
            expected_minutes=10,
            success_criteria="Criteria",
        )


@pytest.mark.parametrize("bad_minutes", [0, -5, 12.5, "10", True, False])
def test_create_and_update_task_reject_invalid_expected_minutes(
    repo: SQLiteRepository, bad_minutes: Any
) -> None:
    concept = repo.create_concept(domain="DSA", topic="Graphs", name="DFS")
    with pytest.raises(ValidationError):
        repo.create_task(
            concept_id=concept.id,
            task_type=TaskType.SRC,
            title="Title",
            prompt="Prompt",
            expected_minutes=bad_minutes,
            success_criteria="Criteria",
        )

    valid_task = repo.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="Title",
        prompt="Prompt",
        expected_minutes=10,
        success_criteria="Criteria",
    )
    with pytest.raises(ValidationError):
        repo.update_task(valid_task.id, expected_minutes=bad_minutes)


def test_create_task_rejects_none_expected_minutes(repo: SQLiteRepository) -> None:
    concept = repo.create_concept(domain="DSA", topic="Graphs", name="DFS")
    with pytest.raises(ValidationError):
        repo.create_task(
            concept_id=concept.id,
            task_type=TaskType.SRC,
            title="Title",
            prompt="Prompt",
            expected_minutes=None,  # type: ignore[arg-type]
            success_criteria="Criteria",
        )


@pytest.mark.parametrize("bad_id", [0, -1, "1", True, None])
def test_methods_reject_invalid_identifiers(repo: SQLiteRepository, bad_id: Any) -> None:
    with pytest.raises(ValidationError):
        repo.get_concept(bad_id)
    with pytest.raises(ValidationError):
        repo.get_task(bad_id)
    with pytest.raises(ValidationError):
        repo.archive_task(bad_id)
    with pytest.raises(ValidationError):
        repo.update_task(bad_id, title="New")


def test_naive_timestamps_are_rejected(repo: SQLiteRepository) -> None:
    naive_dt = datetime(2026, 12, 22, 9, 0, 0)
    with pytest.raises(ValueError, match="timezone-aware"):
        repo.create_concept(domain="DSA", topic="Graphs", name="BFS", created_at=naive_dt)
    with pytest.raises(ValueError, match="timezone-aware"):
        repo.get_due_tasks(as_of=naive_dt)


def test_memory_path_rejected_by_repository() -> None:
    with pytest.raises(ValidationError):
        SQLiteRepository(":memory:")


def test_get_health_metrics_counts_active_due_oldest_and_orphans(
    repo: SQLiteRepository, db_file: Path
) -> None:
    concept = repo.create_concept(domain="DSA", topic="Graphs", name="BFS")
    t_reviewed = repo.create_task(
        concept_id=concept.id,
        task_type=TaskType.SRC,
        title="Reviewed Task",
        prompt="Prompt",
        expected_minutes=5,
        success_criteria="Criteria",
        created_at=BASE_TIME - timedelta(days=10),
    )
    t_orphan = repo.create_task(
        concept_id=concept.id,
        task_type=TaskType.ACR,
        title="Orphan Task",
        prompt="Prompt",
        expected_minutes=10,
        success_criteria="Criteria",
        created_at=BASE_TIME,
    )
    _seed_fsrs_card(
        db_file,
        task_id=t_reviewed.id,
        due_at=BASE_TIME - timedelta(hours=1),
        last_reviewed_at=BASE_TIME - timedelta(days=4),
    )

    active, due_today, oldest_days, orphans = repo.get_health_metrics(now=BASE_TIME)
    assert active == 2
    assert due_today == 1
    assert oldest_days == 4
    assert orphans == 1
    assert t_orphan.id != t_reviewed.id
