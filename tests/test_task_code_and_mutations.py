"""Unit and SQLite integration tests for `task_code`, v1->v2 migration, and `mutated_tasks`."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from crt.models import TaskType, format_task_code, normalize_code_token
from crt.repositories import (
    IntegrityConstraintError,
    SQLiteRepository,
    initialize_database,
    open_connection,
)
from crt.scheduling import FSRSScheduler
from crt.services import ReviewService

T0 = datetime(2026, 12, 23, 12, 0, 0, tzinfo=UTC)


# ------------------------------------------------ Normalization & formatting


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("DSA", "DSA"),
        ("Binary Heap", "BINARY_HEAP"),
        ("  bayes' theorem!  ", "BAYES_THEOREM"),
        ("foo-bar / baz", "FOO_BAR_BAZ"),
    ],
)
def test_normalize_code_token(raw: str, expected: str) -> None:
    assert normalize_code_token(raw) == expected


def test_format_task_code() -> None:
    assert format_task_code("DSA", "Binary Heap", 1) == "DSA-BINARY_HEAP-001"
    assert format_task_code("Probability", "Bayes' Theorem", 12) == (
        "PROBABILITY-BAYES_THEOREM-012"
    )


def test_normalize_code_token_rejects_empty() -> None:
    with pytest.raises(ValueError):
        normalize_code_token("   --- !!!   ")


# ------------------------------------------------ Per-(domain, topic) serials


def test_task_code_increments_per_normalized_domain_topic(tmp_path: Path) -> None:
    db_file = tmp_path / "codes.db"
    repo = SQLiteRepository(db_file)
    try:
        c_heap = repo.create_concept(domain="DSA", topic="Binary Heap", name="Extract-Max")
        c_heap_alt = repo.create_concept(domain="dsa", topic="binary-heap", name="Insert")
        c_bayes = repo.create_concept(
            domain="Probability", topic="Bayes Theorem", name="Posterior"
        )

        t1 = repo.create_task(
            concept_id=c_heap.id,
            task_type=TaskType.SRC,
            title="Heap 1",
            prompt="Prompt 1",
            expected_minutes=5,
            success_criteria="Criteria 1",
        )
        t2 = repo.create_task(
            concept_id=c_heap_alt.id,
            task_type=TaskType.ACR,
            title="Heap 2",
            prompt="Prompt 2",
            expected_minutes=10,
            success_criteria="Criteria 2",
        )
        t3 = repo.create_task(
            concept_id=c_bayes.id,
            task_type=TaskType.SRC,
            title="Bayes 1",
            prompt="Prompt 3",
            expected_minutes=5,
            success_criteria="Criteria 3",
        )

        assert t1.task_code == "DSA-BINARY_HEAP-001"
        assert t2.task_code == "DSA-BINARY_HEAP-002"
        assert t3.task_code == "PROBABILITY-BAYES_THEOREM-001"
    finally:
        repo.close()


# ------------------------------------------------ v1 -> v2 backfill migration


def test_v1_to_v2_migration_backfills_task_code_idempotently(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_v1.db"
    conn = open_connection(db_file)
    try:
        conn.executescript(
            """
            CREATE TABLE concepts (
                id INTEGER PRIMARY KEY,
                domain TEXT NOT NULL,
                topic TEXT NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE tasks (
                id INTEGER PRIMARY KEY,
                concept_id INTEGER NOT NULL REFERENCES concepts(id) ON DELETE RESTRICT,
                task_type TEXT NOT NULL,
                title TEXT NOT NULL,
                prompt TEXT NOT NULL,
                expected_minutes INTEGER NOT NULL,
                success_criteria TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            INSERT INTO concepts (id, domain, topic, name, created_at) VALUES
                (1, 'DSA', 'Binary Heap', 'Heap', '2026-12-01T00:00:00+00:00'),
                (2, 'Probability', 'Bayes Theorem', 'Bayes', '2026-12-01T00:00:00+00:00');
            INSERT INTO tasks (id, concept_id, task_type, title, prompt, expected_minutes, success_criteria, is_active, created_at) VALUES
                (10, 1, 'SRC', 'T1', 'P1', 5, 'S1', 1, '2026-12-01T00:00:00+00:00'),
                (11, 2, 'SRC', 'T2', 'P2', 5, 'S2', 1, '2026-12-01T00:00:00+00:00'),
                (12, 1, 'ACR', 'T3', 'P3', 10, 'S3', 1, '2026-12-01T00:00:00+00:00');
            PRAGMA user_version = 1;
            """
        )
    finally:
        conn.close()

    # Run migration twice to confirm idempotency.
    initialize_database(db_file)
    initialize_database(db_file)

    repo = SQLiteRepository(db_file)
    try:
        assert repo.get_task(10).task_code == "DSA-BINARY_HEAP-001"
        assert repo.get_task(11).task_code == "PROBABILITY-BAYES_THEOREM-001"
        assert repo.get_task(12).task_code == "DSA-BINARY_HEAP-002"
    finally:
        repo.close()


# ------------------------------------------------ mutated_tasks FK & cascade


def test_mutated_tasks_foreign_key_enforcement_and_cascade(tmp_path: Path) -> None:
    db_file = tmp_path / "mutations.db"
    repo = SQLiteRepository(db_file)
    service = ReviewService(repo, FSRSScheduler(enable_fuzzing=False))
    try:
        concept = repo.create_concept(domain="DSA", topic="Trees", name="BST")
        task = service.create_task(
            concept_id=concept.id,
            task_type=TaskType.SRC,
            title="Original BST",
            prompt="Original BST prompt",
            expected_minutes=5,
            success_criteria="BST criteria",
            created_at=T0,
        )

        # Direct SQLite FK check: nonexistent task_code raises IntegrityError.
        raw_conn = open_connection(db_file)
        try:
            with pytest.raises(sqlite3.IntegrityError):
                raw_conn.execute(
                    """
                    INSERT INTO mutated_tasks (task_code, title, prompt, mutation_axis, model_name, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    ("NOPE-CODE-999", "Bad", "Bad prompt", "topology", None, T0.isoformat()),
                )
        finally:
            raw_conn.close()

        # Repository rejects nonexistent task_code too.
        with pytest.raises(IntegrityConstraintError):
            repo.save_mutated_task(
                task_code="NOPE-CODE-999",
                title="Bad",
                prompt="Bad prompt",
                mutation_axis="topology",
            )

        # Saving a valid mutation stores parent task_code and leaves base task intact.
        saved = service.record_mutated_task(
            task_code=task.task_code,
            title="Mutated BST",
            prompt="root=45; 45->L:22, R:70.",
            mutation_axis="topology",
            model_name="gemini-3.5-flash-lite",
            created_at=T0,
        )
        assert saved.task_code == task.task_code
        assert saved.model_name == "gemini-3.5-flash-lite"

        reloaded_base = repo.get_task(task.id)
        assert reloaded_base is not None
        assert reloaded_base.title == "Original BST"
        assert reloaded_base.prompt == "Original BST prompt"

        assert len(service.list_mutated_tasks(task_code=task.task_code)) == 1

        # Deleting the parent task cascades cleanly to mutated_tasks.
        repo.delete_task(task.id)
        assert service.list_mutated_tasks(task_code=task.task_code) == []
    finally:
        repo.close()
