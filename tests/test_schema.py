"""Validation tests for the real SQLite schema in src/crt/repositories/schema.sql.

Every test gets a fresh in-memory database built by executing the actual schema file,
so these tests exercise the shipped DDL rather than a copy of it.
"""

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import crt.repositories

SCHEMA_PATH = Path(crt.repositories.__file__).parent / "schema.sql"
TS = "2026-12-22T08:00:00.000000+00:00"
EXPECTED_TABLES = {"concepts", "tasks", "fsrs_cards", "review_logs", "mutated_tasks"}
BLANK_VALUES = ["", "   ", "\t", "\n", " \t\r\n "]


# --------------------------------------------------------------------------- fixtures


def open_connection() -> sqlite3.Connection:
    """Open an isolated in-memory DB with foreign keys on and the real schema applied."""
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    connection = open_connection()
    yield connection
    connection.close()


def insert_concept(conn: sqlite3.Connection, **overrides: Any) -> int:
    values = {"domain": "DSA", "topic": "Graphs", "name": "BFS", "created_at": TS}
    values.update(overrides)
    cur = conn.execute(
        "INSERT INTO concepts (domain, topic, name, created_at) "
        "VALUES (:domain, :topic, :name, :created_at)",
        values,
    )
    return cur.lastrowid


def insert_task(conn: sqlite3.Connection, concept_id: int, **overrides: Any) -> int:
    next_id = conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM tasks").fetchone()[0]
    values = {
        "task_code": f"DSA-GRAPHS-{next_id:03d}",
        "concept_id": concept_id,
        "task_type": "SRC",
        "title": "Implement BFS",
        "prompt": "Write BFS on an adjacency list from memory.",
        "expected_minutes": 12,
        "success_criteria": "Correct traversal order; O(V+E).",
        "created_at": TS,
    }
    values.update(overrides)
    cur = conn.execute(
        "INSERT INTO tasks (task_code, concept_id, task_type, title, prompt, expected_minutes, "
        "success_criteria, created_at) VALUES (:task_code, :concept_id, :task_type, :title, "
        ":prompt, :expected_minutes, :success_criteria, :created_at)",
        values,
    )
    return cur.lastrowid


def insert_card(conn: sqlite3.Connection, task_id: int, fsrs_data: Any = None) -> None:
    if fsrs_data is None:
        fsrs_data = json.dumps({"card_id": task_id, "state": 1, "due": TS})
    conn.execute(
        "INSERT INTO fsrs_cards (task_id, fsrs_data, due_at, last_reviewed_at) "
        "VALUES (?, ?, ?, NULL)",
        (task_id, fsrs_data, TS),
    )


def insert_review(
    conn: sqlite3.Connection, task_id: int, rating: Any = 3, duration_seconds: Any = 600
) -> int:
    cur = conn.execute(
        "INSERT INTO review_logs (task_id, rating, reviewed_at, duration_seconds, feedback) "
        "VALUES (?, ?, ?, ?, NULL)",
        (task_id, rating, TS, duration_seconds),
    )
    return cur.lastrowid


@pytest.fixture
def concept_id(conn: sqlite3.Connection) -> int:
    return insert_concept(conn)


@pytest.fixture
def task_id(conn: sqlite3.Connection, concept_id: int) -> int:
    return insert_task(conn, concept_id)


# ------------------------------------------------------------------ setup / metadata


def test_schema_file_exists() -> None:
    assert SCHEMA_PATH.is_file()


def test_user_version_is_2(conn: sqlite3.Connection) -> None:
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2


def test_foreign_keys_enabled_on_every_connection() -> None:
    connections = [open_connection() for _ in range(2)]
    try:
        for c in connections:
            assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        for c in connections:
            c.close()


def test_schema_leaves_no_open_transaction(conn: sqlite3.Connection) -> None:
    assert not conn.in_transaction


def test_in_memory_databases_are_isolated() -> None:
    first, second = open_connection(), open_connection()
    try:
        insert_concept(first)
        first.commit()
        assert second.execute("SELECT COUNT(*) FROM concepts").fetchone()[0] == 0
    finally:
        first.close()
        second.close()


def test_schema_is_idempotent(conn: sqlite3.Connection, task_id: int) -> None:
    conn.commit()
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2


def test_foreign_key_check_passes_on_valid_data(conn: sqlite3.Connection, task_id: int) -> None:
    insert_card(conn, task_id)
    insert_review(conn, task_id)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


# --------------------------------------------------------------------------- tables


def test_all_four_tables_exist(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    assert {name for (name,) in rows} == EXPECTED_TABLES


@pytest.mark.parametrize(
    ("table", "columns"),
    [
        ("concepts", ["id", "domain", "topic", "name", "created_at"]),
        (
            "tasks",
            [
                "id", "task_code", "concept_id", "task_type", "title", "prompt",
                "expected_minutes", "success_criteria", "is_active", "created_at",
            ],
        ),
        (
            "mutated_tasks",
            ["id", "task_code", "title", "prompt", "mutation_axis", "model_name", "created_at"],
        ),
        ("fsrs_cards", ["task_id", "fsrs_data", "due_at", "last_reviewed_at"]),
        (
            "review_logs",
            ["id", "task_id", "rating", "reviewed_at", "duration_seconds", "feedback"],
        ),
    ],
)
def test_table_columns(conn: sqlite3.Connection, table: str, columns: list[str]) -> None:
    actual = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
    assert actual == columns


@pytest.mark.parametrize(
    ("table", "nullable"),
    [
        ("concepts", set()),
        ("tasks", set()),
        ("fsrs_cards", {"last_reviewed_at"}),
        ("review_logs", {"feedback"}),
    ],
)
def test_not_null_columns(conn: sqlite3.Connection, table: str, nullable: set[str]) -> None:
    info = conn.execute(f"PRAGMA table_info({table})").fetchall()
    # Primary-key columns report notnull=0 for INTEGER PRIMARY KEY but can never be NULL.
    actually_nullable = {row[1] for row in info if row[3] == 0 and row[5] == 0}
    assert actually_nullable == nullable


# ---------------------------------------------------------------------- primary keys


@pytest.mark.parametrize(
    ("table", "pk_column"),
    [("concepts", "id"), ("tasks", "id"), ("fsrs_cards", "task_id"), ("review_logs", "id")],
)
def test_primary_keys(conn: sqlite3.Connection, table: str, pk_column: str) -> None:
    info = conn.execute(f"PRAGMA table_info({table})").fetchall()
    pk_columns = [row[1] for row in sorted(info, key=lambda r: r[5]) if row[5] > 0]
    assert pk_columns == [pk_column]
    pk_type = next(row[2] for row in info if row[1] == pk_column)
    assert pk_type == "INTEGER"  # rowid alias: stable, auto-assigned identifiers


def test_ids_are_auto_assigned(conn: sqlite3.Connection) -> None:
    first = insert_concept(conn, name="BFS")
    second = insert_concept(conn, name="DFS")
    assert first is not None and second == first + 1


def test_duplicate_concept_id_rejected(conn: sqlite3.Connection, concept_id: int) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        conn.execute(
            "INSERT INTO concepts (id, domain, topic, name, created_at) VALUES (?, 'a', 'b', 'c', ?)",
            (concept_id, TS),
        )


def test_one_fsrs_card_per_task(conn: sqlite3.Connection, task_id: int) -> None:
    insert_card(conn, task_id)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        insert_card(conn, task_id)


# ---------------------------------------------------------------------- foreign keys


@pytest.mark.parametrize(
    ("table", "expected"),
    [
        ("concepts", []),
        ("tasks", [("concept_id", "concepts", "id", "RESTRICT")]),
        ("fsrs_cards", [("task_id", "tasks", "id", "RESTRICT")]),
        ("review_logs", [("task_id", "tasks", "id", "RESTRICT")]),
    ],
)
def test_foreign_key_definitions(
    conn: sqlite3.Connection, table: str, expected: list[tuple[str, str, str, str]]
) -> None:
    # foreign_key_list columns: id, seq, table, from, to, on_update, on_delete, match
    rows = conn.execute(f"PRAGMA foreign_key_list({table})").fetchall()
    assert [(r[3], r[2], r[4], r[6]) for r in rows] == expected


def test_task_requires_existing_concept(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        insert_task(conn, concept_id=999)


def test_fsrs_card_requires_existing_task(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        insert_card(conn, task_id=999)


def test_review_requires_existing_task(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        insert_review(conn, task_id=999)


# ---------------------------------------------------------------- delete restrictions


def test_delete_task_with_fsrs_card_restricted(conn: sqlite3.Connection, task_id: int) -> None:
    insert_card(conn, task_id)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1


def test_delete_task_with_review_history_restricted(
    conn: sqlite3.Connection, task_id: int
) -> None:
    insert_review(conn, task_id)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    assert conn.execute("SELECT COUNT(*) FROM review_logs").fetchone()[0] == 1


def test_delete_concept_with_tasks_restricted(
    conn: sqlite3.Connection, concept_id: int, task_id: int
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        conn.execute("DELETE FROM concepts WHERE id = ?", (concept_id,))


def test_changing_referenced_task_id_rejected(conn: sqlite3.Connection, task_id: int) -> None:
    insert_review(conn, task_id)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        conn.execute("UPDATE tasks SET id = 500 WHERE id = ?", (task_id,))


def test_unreferenced_task_can_be_deleted(conn: sqlite3.Connection, task_id: int) -> None:
    conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0


# ------------------------------------------------------------------- task insertion


@pytest.mark.parametrize("task_type", ["SRC", "ACR"])
def test_valid_task_insertion(conn: sqlite3.Connection, concept_id: int, task_type: str) -> None:
    new_id = insert_task(conn, concept_id, task_type=task_type, expected_minutes=15)
    row = conn.execute(
        "SELECT concept_id, task_type, expected_minutes, is_active, created_at "
        "FROM tasks WHERE id = ?",
        (new_id,),
    ).fetchone()
    assert row == (concept_id, task_type, 15, 1, TS)


def test_is_active_defaults_to_1_and_accepts_0(conn: sqlite3.Connection, task_id: int) -> None:
    assert conn.execute("SELECT is_active FROM tasks").fetchone()[0] == 1
    conn.execute("UPDATE tasks SET is_active = 0 WHERE id = ?", (task_id,))
    assert conn.execute("SELECT is_active FROM tasks").fetchone()[0] == 0


@pytest.mark.parametrize("task_type", ["src", "acr", "XYZ", "", " SRC", "SRC ", "SRC,ACR"])
def test_invalid_task_type_rejected(
    conn: sqlite3.Connection, concept_id: int, task_type: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_task(conn, concept_id, task_type=task_type)


@pytest.mark.parametrize("field", ["title", "prompt", "success_criteria"])
@pytest.mark.parametrize("blank", BLANK_VALUES)
def test_blank_required_task_text_rejected(
    conn: sqlite3.Connection, concept_id: int, field: str, blank: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_task(conn, concept_id, **{field: blank})


@pytest.mark.parametrize(
    "field",
    ["concept_id", "task_type", "title", "prompt", "expected_minutes", "success_criteria",
     "created_at"],
)
def test_null_required_task_field_rejected(
    conn: sqlite3.Connection, concept_id: int, field: str
) -> None:
    values: dict[str, Any] = {"concept_id": concept_id, field: None}
    with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
        insert_task(conn, **values)


@pytest.mark.parametrize("minutes", [0, -1, -15, 12.5, "abc", "", b"\x01"])
def test_invalid_expected_minutes_rejected(
    conn: sqlite3.Connection, concept_id: int, minutes: Any
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_task(conn, concept_id, expected_minutes=minutes)


def test_numeric_text_minutes_coerced_to_integer(
    conn: sqlite3.Connection, concept_id: int
) -> None:
    """INTEGER affinity converts '15' to 15 before CHECK runs; document that behavior."""
    new_id = insert_task(conn, concept_id, expected_minutes="15")
    row = conn.execute(
        "SELECT expected_minutes, typeof(expected_minutes) FROM tasks WHERE id = ?", (new_id,)
    ).fetchone()
    assert row == (15, "integer")


@pytest.mark.parametrize("value", [2, -1, "yes", None])
def test_invalid_is_active_rejected(conn: sqlite3.Connection, task_id: int, value: Any) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE tasks SET is_active = ? WHERE id = ?", (value, task_id))


# ---------------------------------------------------------------- concept validation


def test_valid_concept_insertion(conn: sqlite3.Connection) -> None:
    new_id = insert_concept(conn, domain="ML", topic="Optimization", name="Adam")
    row = conn.execute("SELECT domain, topic, name FROM concepts WHERE id = ?", (new_id,))
    assert row.fetchone() == ("ML", "Optimization", "Adam")


@pytest.mark.parametrize("field", ["domain", "topic", "name"])
@pytest.mark.parametrize("blank", BLANK_VALUES)
def test_blank_concept_fields_rejected(conn: sqlite3.Connection, field: str, blank: str) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_concept(conn, **{field: blank})


@pytest.mark.parametrize("field", ["domain", "topic", "name", "created_at"])
def test_null_concept_fields_rejected(conn: sqlite3.Connection, field: str) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
        insert_concept(conn, **{field: None})


# ------------------------------------------------------------------------ review logs


@pytest.mark.parametrize("rating", [1, 2, 3, 4])
def test_valid_review_ratings(conn: sqlite3.Connection, task_id: int, rating: int) -> None:
    review_id = insert_review(conn, task_id, rating=rating)
    stored = conn.execute("SELECT rating FROM review_logs WHERE id = ?", (review_id,))
    assert stored.fetchone()[0] == rating


@pytest.mark.parametrize("rating", [0, 5, -1, 100, 2.5, 1.5, "abc", "", "Good"])
def test_invalid_review_rating_rejected(
    conn: sqlite3.Connection, task_id: int, rating: Any
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_review(conn, task_id, rating=rating)


def test_null_review_rating_rejected(conn: sqlite3.Connection, task_id: int) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
        insert_review(conn, task_id, rating=None)


@pytest.mark.parametrize("duration", [0, 1, 900])
def test_valid_review_duration(conn: sqlite3.Connection, task_id: int, duration: int) -> None:
    insert_review(conn, task_id, duration_seconds=duration)


@pytest.mark.parametrize("duration", [-1, -600, 1.5, "abc", ""])
def test_invalid_review_duration_rejected(
    conn: sqlite3.Connection, task_id: int, duration: Any
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_review(conn, task_id, duration_seconds=duration)


def test_null_review_duration_rejected(conn: sqlite3.Connection, task_id: int) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
        insert_review(conn, task_id, duration_seconds=None)


def test_multiple_reviews_per_task_allowed(conn: sqlite3.Connection, task_id: int) -> None:
    for rating in (1, 2, 3, 4):
        insert_review(conn, task_id, rating=rating)
    count = conn.execute("SELECT COUNT(*) FROM review_logs WHERE task_id = ?", (task_id,))
    assert count.fetchone()[0] == 4


# ------------------------------------------------------------------------ FSRS cards


def test_valid_fsrs_json_object_accepted(conn: sqlite3.Connection, task_id: int) -> None:
    payload = {"card_id": task_id, "state": 1, "step": 0, "stability": None, "due": TS}
    insert_card(conn, task_id, json.dumps(payload))
    stored = conn.execute("SELECT fsrs_data FROM fsrs_cards WHERE task_id = ?", (task_id,))
    assert json.loads(stored.fetchone()[0]) == payload


@pytest.mark.parametrize(
    "fsrs_data",
    ["", "not json", "{", "{'single': 'quotes'}", "{\"a\": }", "42", "[]", "[1, 2]",
     "\"text\"", "null", "true"],
)
def test_invalid_fsrs_json_rejected(
    conn: sqlite3.Connection, task_id: int, fsrs_data: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        insert_card(conn, task_id, fsrs_data)


def test_null_fsrs_data_rejected(conn: sqlite3.Connection, task_id: int) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
        conn.execute(
            "INSERT INTO fsrs_cards (task_id, fsrs_data, due_at) VALUES (?, NULL, ?)",
            (task_id, TS),
        )


def test_null_due_at_rejected(conn: sqlite3.Connection, task_id: int) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
        conn.execute(
            "INSERT INTO fsrs_cards (task_id, fsrs_data, due_at) VALUES (?, '{}', NULL)",
            (task_id,),
        )


def test_invalid_json_update_rejected(conn: sqlite3.Connection, task_id: int) -> None:
    insert_card(conn, task_id)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute("UPDATE fsrs_cards SET fsrs_data = '{bad' WHERE task_id = ?", (task_id,))


def test_failed_review_insert_can_roll_back_card_update(
    conn: sqlite3.Connection, task_id: int
) -> None:
    """The schema supports atomic card-update + review-append transactions."""
    insert_card(conn, task_id)
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        with conn:  # commits on success, rolls back on exception
            conn.execute(
                "UPDATE fsrs_cards SET due_at = '2027-01-01T00:00:00+00:00' WHERE task_id = ?",
                (task_id,),
            )
            insert_review(conn, task_id, rating=9)
    assert conn.execute("SELECT due_at FROM fsrs_cards").fetchone()[0] == TS
    assert conn.execute("SELECT COUNT(*) FROM review_logs").fetchone()[0] == 0


# --------------------------------------------------------------------------- indexes


@pytest.mark.parametrize(
    ("table", "index_name", "columns"),
    [
        ("concepts", "idx_concepts_domain_topic", ["domain", "topic"]),
        ("tasks", "idx_tasks_concept", ["concept_id"]),
        ("tasks", "idx_tasks_type_active", ["task_type", "is_active"]),
        ("fsrs_cards", "idx_fsrs_due", ["due_at"]),
        ("review_logs", "idx_reviews_task_date", ["task_id", "reviewed_at"]),
        ("review_logs", "idx_reviews_date", ["reviewed_at"]),
    ],
)
def test_index_exists_with_columns(
    conn: sqlite3.Connection, table: str, index_name: str, columns: list[str]
) -> None:
    index_names = {row[1] for row in conn.execute(f"PRAGMA index_list({table})")}
    assert index_name in index_names
    indexed = [row[2] for row in conn.execute(f"PRAGMA index_info({index_name})")]
    assert indexed == columns


def query_plan(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...]) -> str:
    return " | ".join(row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}", params))


def test_due_query_uses_due_index(conn: sqlite3.Connection) -> None:
    plan = query_plan(
        conn, "SELECT task_id FROM fsrs_cards WHERE due_at <= ? ORDER BY due_at", (TS,)
    )
    assert "idx_fsrs_due" in plan


def test_task_review_history_query_uses_index(conn: sqlite3.Connection) -> None:
    plan = query_plan(
        conn,
        "SELECT rating FROM review_logs WHERE task_id = ? ORDER BY reviewed_at",
        (1,),
    )
    assert "idx_reviews_task_date" in plan


def test_weekly_review_range_query_uses_date_index(conn: sqlite3.Connection) -> None:
    plan = query_plan(
        conn,
        "SELECT COUNT(*) FROM review_logs WHERE reviewed_at >= ? AND reviewed_at < ?",
        (TS, TS),
    )
    assert "idx_reviews_date" in plan
