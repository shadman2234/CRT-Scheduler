"""SQLite persistence layer for CRT Scheduler.

All SQL lives here. This module depends only on the standard library and `crt.models`
(no PySide6, no FSRS calculations).
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from crt.models import (
    CardState,
    Concept,
    DueTask,
    MutatedTaskRecord,
    ReviewDetail,
    ReviewRating,
    ReviewRecord,
    Task,
    TaskCard,
    TaskType,
    ensure_utc,
    format_task_code,
    format_utc_iso,
    normalize_code_token,
    parse_utc_iso,
    utc_now,
)

APP_DIR_NAME = "CRT Scheduler"
DEFAULT_DB_FILENAME = "crt_scheduler.db"
SCHEMA_VERSION = 2
SCHEMA_PATH = Path(__file__).with_name("schema.sql")


class RepositoryError(Exception):
    """Base error raised by the persistence layer."""


class ValidationError(RepositoryError, ValueError):
    """Raised when repository inputs violate domain or persistence rules."""


class NotFoundError(RepositoryError, LookupError):
    """Raised when an entity referenced by ID does not exist."""


class IntegrityConstraintError(RepositoryError):
    """Raised when a foreign-key or database integrity constraint fails."""


def default_database_path() -> Path:
    """Return the user-writable Windows application data path for the SQLite database.

    Uses `%LOCALAPPDATA%\\CRT Scheduler\\crt_scheduler.db` on Windows, falling back to
    `~/AppData/Local` or `~/.local/share` if `LOCALAPPDATA` is unset.
    """
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        base_dir = Path(local_app_data)
    elif os.name == "nt":
        base_dir = Path.home() / "AppData" / "Local"
    else:
        base_dir = Path.home() / ".local" / "share"
    return base_dir / APP_DIR_NAME / DEFAULT_DB_FILENAME


def open_connection(db_path: Path | str) -> sqlite3.Connection:
    """Open a SQLite connection with manual transaction control and foreign keys enabled."""
    path_str = str(db_path)
    # autocommit=False (Python 3.12+) or isolation_level=None lets us manage
    # BEGIN / COMMIT / ROLLBACK explicitly without implicit driver magic.
    conn = sqlite3.connect(path_str, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    fk_enabled = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
    if fk_enabled != 1:
        conn.close()
        raise RepositoryError("Failed to enable SQLite foreign key enforcement.")
    return conn


def _migrate_v1_to_v2(conn: sqlite3.Connection) -> None:
    """Idempotently add and backfill `tasks.task_code` for existing v1 databases."""
    table_row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'tasks'"
    ).fetchone()
    if table_row is None:
        return

    columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks);")}
    if "task_code" not in columns:
        conn.execute("ALTER TABLE tasks ADD COLUMN task_code TEXT;")

    rows = conn.execute(
        """
        SELECT t.id, c.domain, c.topic, t.task_code
        FROM tasks AS t
        JOIN concepts AS c ON c.id = t.concept_id
        ORDER BY t.id ASC
        """
    ).fetchall()

    max_serials: dict[tuple[str, str], int] = {}
    for row in rows:
        key = (normalize_code_token(str(row["domain"])), normalize_code_token(str(row["topic"])))
        existing_code = row["task_code"]
        if existing_code:
            try:
                serial = int(str(existing_code).rsplit("-", 1)[-1])
                max_serials[key] = max(max_serials.get(key, 0), serial)
            except ValueError:
                pass
            continue

        next_serial = max_serials.get(key, 0) + 1
        max_serials[key] = next_serial
        code = format_task_code(str(row["domain"]), str(row["topic"]), next_serial)
        conn.execute(
            "UPDATE tasks SET task_code = ? WHERE id = ?",
            (code, int(row["id"])),
        )

    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_task_code ON tasks(task_code);")


def initialize_database(db_path: Path | str | None = None) -> Path:
    """Initialize the SQLite database at `db_path` (or the default Windows app-data path).

    - Creates parent directories if missing.
    - Never deletes, truncates, or overwrites existing user data.
    - Runs idempotent v1 -> v2 migration (`task_code` backfill) when upgrading existing DBs.
    - Executes `schema.sql` (`CREATE TABLE/INDEX IF NOT EXISTS`).
    - Rejects databases created by a newer incompatible schema version.
    """
    resolved_path = Path(db_path) if db_path is not None else default_database_path()
    if str(resolved_path) != ":memory:":
        resolved_path.parent.mkdir(parents=True, exist_ok=True)

    conn = open_connection(resolved_path)
    try:
        current_version = conn.execute("PRAGMA user_version;").fetchone()[0]
        if current_version > SCHEMA_VERSION:
            raise RepositoryError(
                f"Database schema version {current_version} is newer than supported "
                f"version {SCHEMA_VERSION}."
            )
        if current_version < 2:
            _migrate_v1_to_v2(conn)
        schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
        conn.executescript(schema_sql)
        # Re-assert foreign_keys after executescript for safety.
        conn.execute("PRAGMA foreign_keys = ON;")
    finally:
        conn.close()

    return resolved_path


def _validate_non_empty_text(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field_name} must be a string.")
    cleaned = value.strip()
    if not cleaned:
        raise ValidationError(f"{field_name} must not be empty or whitespace.")
    return cleaned


def _validate_positive_int(value: int, field_name: str) -> int:
    # bool is a subclass of int in Python; reject booleans explicitly.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field_name} must be an integer.")
    if value <= 0:
        raise ValidationError(f"{field_name} must be greater than 0.")
    return value


def _validate_non_negative_int(value: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field_name} must be an integer.")
    if value < 0:
        raise ValidationError(f"{field_name} must be greater than or equal to 0.")
    return value


def _validate_rating(rating: ReviewRating | int) -> ReviewRating:
    if isinstance(rating, bool) or not isinstance(rating, int):
        raise ValidationError("rating must be an integer between 1 and 4.")
    try:
        return ReviewRating(int(rating))
    except ValueError as exc:
        raise ValidationError(f"rating must be between 1 and 4, got {rating!r}.") from exc


def _validate_optional_feedback(feedback: str | None) -> str | None:
    if feedback is None:
        return None
    if not isinstance(feedback, str):
        raise ValidationError("feedback must be a string or None.")
    return feedback


def _validate_id(value: int, field_name: str) -> int:
    return _validate_positive_int(value, field_name)


def _validate_task_type(task_type: TaskType | str) -> TaskType:
    if isinstance(task_type, TaskType):
        return task_type
    if isinstance(task_type, str):
        try:
            return TaskType(task_type)
        except ValueError:
            pass
    raise ValidationError(f"task_type must be 'SRC' or 'ACR', got {task_type!r}.")


def _validate_bool(value: bool, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field_name} must be a boolean.")
    return value


def _resolve_timestamp(timestamp: datetime | None) -> str:
    dt = utc_now() if timestamp is None else ensure_utc(timestamp)
    return format_utc_iso(dt)


def _escape_like(term: str) -> str:
    """Escape SQLite LIKE wildcards so user search strings match literally."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class SQLiteRepository:
    """Repository encapsulating all SQLite persistence operations."""

    def __init__(self, db_path: Path | str | None = None, *, initialize: bool = True) -> None:
        if db_path is None:
            self._db_path = default_database_path()
        else:
            self._db_path = Path(db_path)

        if str(self._db_path) == ":memory:":
            raise ValidationError(
                "SQLiteRepository opens per-operation connections and requires a file path "
                "(use a temporary file path in tests)."
            )

        if initialize:
            initialize_database(self._db_path)
        self._conn: sqlite3.Connection | None = None
        self._in_transaction: bool = False

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _get_connection(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = open_connection(self._db_path)
        else:
            self._conn.execute("PRAGMA foreign_keys = ON;")
        return self._conn

    def close(self) -> None:
        """Close the underlying SQLite connection if open."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> SQLiteRepository:
        self._get_connection()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    @contextmanager
    def atomic(self) -> Iterator[None]:
        """Run multiple repository calls inside one atomic IMMEDIATE transaction."""
        with self._transaction():
            yield

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute a block inside an explicit IMMEDIATE SQLite transaction.

        If called while already inside an outer `atomic()` transaction, reuses the
        active transaction so errors roll back the entire batch atomically.
        """
        conn = self._get_connection()
        if self._in_transaction:
            yield conn
            return

        conn.execute("BEGIN IMMEDIATE;")
        self._in_transaction = True
        try:
            yield conn
            conn.execute("COMMIT;")
        except sqlite3.IntegrityError as exc:
            conn.execute("ROLLBACK;")
            raise IntegrityConstraintError(str(exc)) from exc
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            self._in_transaction = False

    @contextmanager
    def _read_transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute a read query inside an explicit DEFERRED transaction."""
        conn = self._get_connection()
        if self._in_transaction:
            yield conn
            return

        conn.execute("BEGIN;")
        try:
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise

    # ------------------------------------------------------------------ Row mapping

    @staticmethod
    def _row_to_concept(row: sqlite3.Row) -> Concept:
        return Concept(
            id=int(row["id"]),
            domain=str(row["domain"]),
            topic=str(row["topic"]),
            name=str(row["name"]),
            created_at=parse_utc_iso(str(row["created_at"])),
        )

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> Task:
        return Task(
            id=int(row["id"]),
            concept_id=int(row["concept_id"]),
            task_type=TaskType(str(row["task_type"])),
            title=str(row["title"]),
            prompt=str(row["prompt"]),
            expected_minutes=int(row["expected_minutes"]),
            success_criteria=str(row["success_criteria"]),
            is_active=bool(row["is_active"]),
            created_at=parse_utc_iso(str(row["created_at"])),
            task_code=str(row["task_code"]),
        )

    @staticmethod
    def _row_to_mutated_task(row: sqlite3.Row) -> MutatedTaskRecord:
        model_raw = row["model_name"]
        return MutatedTaskRecord(
            id=int(row["id"]),
            task_code=str(row["task_code"]),
            title=str(row["title"]),
            prompt=str(row["prompt"]),
            mutation_axis=str(row["mutation_axis"]),
            model_name=str(model_raw) if model_raw is not None else None,
            created_at=parse_utc_iso(str(row["created_at"])),
        )

    @staticmethod
    def _next_task_code(conn: sqlite3.Connection, concept_id: int) -> str:
        concept_row = conn.execute(
            "SELECT domain, topic FROM concepts WHERE id = ?",
            (concept_id,),
        ).fetchone()
        if concept_row is None:
            raise IntegrityConstraintError(f"Concept {concept_id} does not exist.")
        domain = str(concept_row["domain"])
        topic = str(concept_row["topic"])
        prefix = f"{normalize_code_token(domain)}-{normalize_code_token(topic)}-"
        existing = conn.execute(
            "SELECT task_code FROM tasks WHERE task_code LIKE ? ESCAPE '\\'",
            (f"{_escape_like(prefix)}%",),
        ).fetchall()
        max_serial = 0
        for row in existing:
            code = str(row["task_code"])
            suffix = code.rsplit("-", 1)[-1]
            if suffix.isdigit():
                max_serial = max(max_serial, int(suffix))
        return format_task_code(domain, topic, max_serial + 1)

    @staticmethod
    def _row_to_task_card(row: sqlite3.Row) -> TaskCard:
        last_raw = row["last_reviewed_at"]
        return TaskCard(
            task_id=int(row["task_id"]),
            fsrs_data=str(row["fsrs_data"]),
            due_at=parse_utc_iso(str(row["due_at"])),
            last_reviewed_at=parse_utc_iso(str(last_raw)) if last_raw is not None else None,
        )

    @staticmethod
    def _row_to_review_record(row: sqlite3.Row) -> ReviewRecord:
        feedback_raw = row["feedback"]
        return ReviewRecord(
            id=int(row["id"]),
            task_id=int(row["task_id"]),
            rating=ReviewRating(int(row["rating"])),
            reviewed_at=parse_utc_iso(str(row["reviewed_at"])),
            duration_seconds=int(row["duration_seconds"]),
            feedback=str(feedback_raw) if feedback_raw is not None else None,
        )

    # ------------------------------------------------------------------ Concepts

    def create_concept(
        self,
        *,
        domain: str,
        topic: str,
        name: str,
        created_at: datetime | None = None,
    ) -> Concept:
        clean_domain = _validate_non_empty_text(domain, "domain")
        clean_topic = _validate_non_empty_text(topic, "topic")
        clean_name = _validate_non_empty_text(name, "name")
        created_iso = _resolve_timestamp(created_at)

        with self._transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO concepts (domain, topic, name, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (clean_domain, clean_topic, clean_name, created_iso),
            )
            concept_id = int(cursor.lastrowid)
            row = conn.execute(
                "SELECT id, domain, topic, name, created_at FROM concepts WHERE id = ?",
                (concept_id,),
            ).fetchone()

        return self._row_to_concept(row)

    def get_concept(self, concept_id: int) -> Concept | None:
        clean_id = _validate_id(concept_id, "concept_id")
        with self._read_transaction() as conn:
            row = conn.execute(
                "SELECT id, domain, topic, name, created_at FROM concepts WHERE id = ?",
                (clean_id,),
            ).fetchone()
        return self._row_to_concept(row) if row is not None else None

    def list_concepts(
        self,
        *,
        domain: str | None = None,
        topic: str | None = None,
    ) -> list[Concept]:
        clauses: list[str] = []
        params: list[object] = []

        if domain is not None:
            clauses.append("domain = ?")
            params.append(_validate_non_empty_text(domain, "domain"))
        if topic is not None:
            clauses.append("topic = ?")
            params.append(_validate_non_empty_text(topic, "topic"))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"""
            SELECT id, domain, topic, name, created_at
            FROM concepts
            {where_sql}
            ORDER BY domain ASC, topic ASC, name ASC, id ASC
        """
        with self._read_transaction() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._row_to_concept(row) for row in rows]

    # ------------------------------------------------------------------ Tasks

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
        clean_concept_id = _validate_id(concept_id, "concept_id")
        clean_type = _validate_task_type(task_type)
        clean_title = _validate_non_empty_text(title, "title")
        clean_prompt = _validate_non_empty_text(prompt, "prompt")
        clean_minutes = _validate_positive_int(expected_minutes, "expected_minutes")
        clean_criteria = _validate_non_empty_text(success_criteria, "success_criteria")
        created_iso = _resolve_timestamp(created_at)

        with self._transaction() as conn:
            task_code = self._next_task_code(conn, clean_concept_id)
            cursor = conn.execute(
                """
                INSERT INTO tasks (
                    task_code, concept_id, task_type, title, prompt,
                    expected_minutes, success_criteria, is_active, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    task_code,
                    clean_concept_id,
                    clean_type.value,
                    clean_title,
                    clean_prompt,
                    clean_minutes,
                    clean_criteria,
                    created_iso,
                ),
            )
            task_id = int(cursor.lastrowid)
            row = conn.execute(
                """
                SELECT id, task_code, concept_id, task_type, title, prompt,
                       expected_minutes, success_criteria, is_active, created_at
                FROM tasks
                WHERE id = ?
                """,
                (task_id,),
            ).fetchone()

        return self._row_to_task(row)

    def get_task(self, task_id: int) -> Task | None:
        clean_id = _validate_id(task_id, "task_id")
        with self._read_transaction() as conn:
            row = conn.execute(
                """
                SELECT id, task_code, concept_id, task_type, title, prompt,
                       expected_minutes, success_criteria, is_active, created_at
                FROM tasks
                WHERE id = ?
                """,
                (clean_id,),
            ).fetchone()
        return self._row_to_task(row) if row is not None else None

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
        """List tasks matching optional filters.

        - By default (`active_only=True`, `is_active=None`), only active tasks are returned.
        - Pass `active_only=False` to include archived tasks as well.
        - Pass `is_active=True` or `is_active=False` to filter explicitly by active state.
        """
        _validate_bool(active_only, "active_only")
        clauses: list[str] = []
        params: list[object] = []

        if concept_id is not None:
            clauses.append("t.concept_id = ?")
            params.append(_validate_id(concept_id, "concept_id"))
        if domain is not None:
            clauses.append("c.domain = ?")
            params.append(_validate_non_empty_text(domain, "domain"))
        if topic is not None:
            clauses.append("c.topic = ?")
            params.append(_validate_non_empty_text(topic, "topic"))
        if task_type is not None:
            clauses.append("t.task_type = ?")
            params.append(_validate_task_type(task_type).value)

        if is_active is not None:
            _validate_bool(is_active, "is_active")
            clauses.append("t.is_active = ?")
            params.append(1 if is_active else 0)
        elif active_only:
            clauses.append("t.is_active = 1")

        if search is not None:
            if not isinstance(search, str):
                raise ValidationError("search must be a string.")
            cleaned_search = search.strip()
            if cleaned_search:
                pattern = f"%{_escape_like(cleaned_search)}%"
                clauses.append(
                    "(t.title LIKE ? ESCAPE '\\' OR t.prompt LIKE ? ESCAPE '\\' "
                    "OR c.name LIKE ? ESCAPE '\\')"
                )
                params.extend([pattern, pattern, pattern])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"""
            SELECT t.id, t.task_code, t.concept_id, t.task_type, t.title, t.prompt,
                   t.expected_minutes, t.success_criteria, t.is_active, t.created_at
            FROM tasks AS t
            JOIN concepts AS c ON c.id = t.concept_id
            {where_sql}
            ORDER BY t.id ASC
        """
        with self._read_transaction() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._row_to_task(row) for row in rows]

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
        clean_task_id = _validate_id(task_id, "task_id")

        assignments: list[str] = []
        params: list[object] = []

        if concept_id is not None:
            assignments.append("concept_id = ?")
            params.append(_validate_id(concept_id, "concept_id"))
        if task_type is not None:
            assignments.append("task_type = ?")
            params.append(_validate_task_type(task_type).value)
        if title is not None:
            assignments.append("title = ?")
            params.append(_validate_non_empty_text(title, "title"))
        if prompt is not None:
            assignments.append("prompt = ?")
            params.append(_validate_non_empty_text(prompt, "prompt"))
        if expected_minutes is not None:
            assignments.append("expected_minutes = ?")
            params.append(_validate_positive_int(expected_minutes, "expected_minutes"))
        if success_criteria is not None:
            assignments.append("success_criteria = ?")
            params.append(_validate_non_empty_text(success_criteria, "success_criteria"))

        with self._transaction() as conn:
            existing = conn.execute(
                """
                SELECT id, task_code, concept_id, task_type, title, prompt,
                       expected_minutes, success_criteria, is_active, created_at
                FROM tasks
                WHERE id = ?
                """,
                (clean_task_id,),
            ).fetchone()
            if existing is None:
                raise NotFoundError(f"Task {clean_task_id} does not exist.")

            if not assignments:
                return self._row_to_task(existing)

            params.append(clean_task_id)
            conn.execute(
                f"UPDATE tasks SET {', '.join(assignments)} WHERE id = ?",
                params,
            )
            updated = conn.execute(
                """
                SELECT id, task_code, concept_id, task_type, title, prompt,
                       expected_minutes, success_criteria, is_active, created_at
                FROM tasks
                WHERE id = ?
                """,
                (clean_task_id,),
            ).fetchone()

        return self._row_to_task(updated)

    def archive_task(self, task_id: int) -> Task:
        """Mark an existing task inactive without deleting its scheduling or review history."""
        clean_task_id = _validate_id(task_id, "task_id")

        with self._transaction() as conn:
            cursor = conn.execute(
                "UPDATE tasks SET is_active = 0 WHERE id = ?",
                (clean_task_id,),
            )
            if cursor.rowcount == 0:
                raise NotFoundError(f"Task {clean_task_id} does not exist.")

            row = conn.execute(
                """
                SELECT id, task_code, concept_id, task_type, title, prompt,
                       expected_minutes, success_criteria, is_active, created_at
                FROM tasks
                WHERE id = ?
                """,
                (clean_task_id,),
            ).fetchone()

        return self._row_to_task(row)

    def delete_task(self, task_id: int) -> None:
        """Permanently delete a task along with its FSRS card and review history."""
        clean_task_id = _validate_id(task_id, "task_id")

        with self._transaction() as conn:
            existing = conn.execute(
                "SELECT id FROM tasks WHERE id = ?",
                (clean_task_id,),
            ).fetchone()
            if existing is None:
                raise NotFoundError(f"Task {clean_task_id} does not exist.")

            # Delete dependent rows first to satisfy ON DELETE RESTRICT constraints.
            conn.execute("DELETE FROM review_logs WHERE task_id = ?", (clean_task_id,))
            conn.execute("DELETE FROM fsrs_cards WHERE task_id = ?", (clean_task_id,))
            conn.execute("DELETE FROM tasks WHERE id = ?", (clean_task_id,))

    # ------------------------------------------------------------------ Due tasks

    def get_due_tasks(self, as_of: datetime | None = None) -> list[DueTask]:
        """Return active tasks that have an existing `fsrs_cards` record with `due_at <= as_of`.

        Does not fabricate scheduling records for tasks without an `fsrs_cards` row.
        """
        cutoff_dt = utc_now() if as_of is None else ensure_utc(as_of)
        cutoff_iso = format_utc_iso(cutoff_dt)

        query = """
            SELECT
                t.id AS task_id,
                t.task_code AS task_code,
                t.concept_id AS task_concept_id,
                t.task_type AS task_type,
                t.title AS task_title,
                t.prompt AS task_prompt,
                t.expected_minutes AS task_expected_minutes,
                t.success_criteria AS task_success_criteria,
                t.is_active AS task_is_active,
                t.created_at AS task_created_at,
                c.id AS concept_id,
                c.domain AS concept_domain,
                c.topic AS concept_topic,
                c.name AS concept_name,
                c.created_at AS concept_created_at,
                fc.fsrs_data AS card_fsrs_data,
                fc.due_at AS card_due_at,
                fc.last_reviewed_at AS card_last_reviewed_at
            FROM fsrs_cards AS fc
            JOIN tasks AS t ON t.id = fc.task_id
            JOIN concepts AS c ON c.id = t.concept_id
            WHERE t.is_active = 1
              AND fc.due_at <= ?
            ORDER BY fc.due_at ASC, t.id ASC
        """
        with self._read_transaction() as conn:
            rows = conn.execute(query, (cutoff_iso,)).fetchall()

        results: list[DueTask] = []
        for row in rows:
            # Parse and compare aware datetimes defensively in case stored ISO offsets vary.
            due_dt = parse_utc_iso(str(row["card_due_at"]))
            if due_dt > cutoff_dt:
                continue
            last_raw = row["card_last_reviewed_at"]
            last_dt = parse_utc_iso(str(last_raw)) if last_raw is not None else None

            task = Task(
                id=int(row["task_id"]),
                concept_id=int(row["task_concept_id"]),
                task_type=TaskType(str(row["task_type"])),
                title=str(row["task_title"]),
                prompt=str(row["task_prompt"]),
                expected_minutes=int(row["task_expected_minutes"]),
                success_criteria=str(row["task_success_criteria"]),
                is_active=bool(row["task_is_active"]),
                created_at=parse_utc_iso(str(row["task_created_at"])),
                task_code=str(row["task_code"]),
            )
            concept = Concept(
                id=int(row["concept_id"]),
                domain=str(row["concept_domain"]),
                topic=str(row["concept_topic"]),
                name=str(row["concept_name"]),
                created_at=parse_utc_iso(str(row["concept_created_at"])),
            )
            results.append(
                DueTask(
                    task=task,
                    concept=concept,
                    due_at=due_dt,
                    last_reviewed_at=last_dt,
                    fsrs_data=str(row["card_fsrs_data"]),
                )
            )

        results.sort(key=lambda item: (item.due_at, item.task.id))
        return results

    # ------------------------------------------------------------------ FSRS cards & reviews

    def create_task_with_card(
        self,
        *,
        concept_id: int,
        task_type: TaskType | str,
        title: str,
        prompt: str,
        expected_minutes: int,
        success_criteria: str,
        card_builder: Callable[[Task], CardState],
        created_at: datetime | None = None,
    ) -> tuple[Task, TaskCard]:
        """Atomically insert a new task and its initial FSRS card in one transaction."""
        clean_concept_id = _validate_id(concept_id, "concept_id")
        clean_type = _validate_task_type(task_type)
        clean_title = _validate_non_empty_text(title, "title")
        clean_prompt = _validate_non_empty_text(prompt, "prompt")
        clean_minutes = _validate_positive_int(expected_minutes, "expected_minutes")
        clean_criteria = _validate_non_empty_text(success_criteria, "success_criteria")
        created_iso = _resolve_timestamp(created_at)

        with self._transaction() as conn:
            task_code = self._next_task_code(conn, clean_concept_id)
            cursor = conn.execute(
                """
                INSERT INTO tasks (
                    task_code, concept_id, task_type, title, prompt,
                    expected_minutes, success_criteria, is_active, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    task_code,
                    clean_concept_id,
                    clean_type.value,
                    clean_title,
                    clean_prompt,
                    clean_minutes,
                    clean_criteria,
                    created_iso,
                ),
            )
            task_id = int(cursor.lastrowid)
            task_row = conn.execute(
                """
                SELECT id, task_code, concept_id, task_type, title, prompt,
                       expected_minutes, success_criteria, is_active, created_at
                FROM tasks
                WHERE id = ?
                """,
                (task_id,),
            ).fetchone()
            task = self._row_to_task(task_row)

            card_state = card_builder(task)
            clean_fsrs = _validate_non_empty_text(card_state.fsrs_data, "fsrs_data")
            due_iso = format_utc_iso(ensure_utc(card_state.due_at))
            last_iso = (
                format_utc_iso(ensure_utc(card_state.last_reviewed_at))
                if card_state.last_reviewed_at is not None
                else None
            )
            conn.execute(
                """
                INSERT INTO fsrs_cards (task_id, fsrs_data, due_at, last_reviewed_at)
                VALUES (?, ?, ?, ?)
                """,
                (task.id, clean_fsrs, due_iso, last_iso),
            )
            card_row = conn.execute(
                "SELECT task_id, fsrs_data, due_at, last_reviewed_at FROM fsrs_cards WHERE task_id = ?",
                (task.id,),
            ).fetchone()

        return task, self._row_to_task_card(card_row)

    def create_fsrs_card(
        self,
        task_id: int,
        *,
        fsrs_data: str,
        due_at: datetime,
        last_reviewed_at: datetime | None = None,
    ) -> TaskCard:
        """Insert an initial FSRS card row for an existing task; fails if one already exists."""
        clean_task_id = _validate_id(task_id, "task_id")
        clean_fsrs = _validate_non_empty_text(fsrs_data, "fsrs_data")
        due_iso = format_utc_iso(ensure_utc(due_at))
        last_iso = (
            format_utc_iso(ensure_utc(last_reviewed_at))
            if last_reviewed_at is not None
            else None
        )

        with self._transaction() as conn:
            conn.execute(
                """
                INSERT INTO fsrs_cards (task_id, fsrs_data, due_at, last_reviewed_at)
                VALUES (?, ?, ?, ?)
                """,
                (clean_task_id, clean_fsrs, due_iso, last_iso),
            )
            row = conn.execute(
                "SELECT task_id, fsrs_data, due_at, last_reviewed_at FROM fsrs_cards WHERE task_id = ?",
                (clean_task_id,),
            ).fetchone()

        return self._row_to_task_card(row)

    def save_fsrs_card(
        self,
        task_id: int,
        *,
        fsrs_data: str,
        due_at: datetime,
        last_reviewed_at: datetime | None = None,
    ) -> TaskCard:
        """Insert or update the serialized FSRS card state for `task_id`."""
        clean_task_id = _validate_id(task_id, "task_id")
        clean_fsrs = _validate_non_empty_text(fsrs_data, "fsrs_data")
        due_iso = format_utc_iso(ensure_utc(due_at))
        last_iso = (
            format_utc_iso(ensure_utc(last_reviewed_at))
            if last_reviewed_at is not None
            else None
        )

        with self._transaction() as conn:
            conn.execute(
                """
                INSERT INTO fsrs_cards (task_id, fsrs_data, due_at, last_reviewed_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    fsrs_data = excluded.fsrs_data,
                    due_at = excluded.due_at,
                    last_reviewed_at = excluded.last_reviewed_at
                """,
                (clean_task_id, clean_fsrs, due_iso, last_iso),
            )
            row = conn.execute(
                "SELECT task_id, fsrs_data, due_at, last_reviewed_at FROM fsrs_cards WHERE task_id = ?",
                (clean_task_id,),
            ).fetchone()

        return self._row_to_task_card(row)

    def get_fsrs_card(self, task_id: int) -> TaskCard | None:
        """Retrieve the persisted FSRS card record for `task_id`, or `None` if unscheduled."""
        clean_task_id = _validate_id(task_id, "task_id")
        with self._read_transaction() as conn:
            row = conn.execute(
                "SELECT task_id, fsrs_data, due_at, last_reviewed_at FROM fsrs_cards WHERE task_id = ?",
                (clean_task_id,),
            ).fetchone()
        return self._row_to_task_card(row) if row is not None else None

    def _insert_review_log(
        self,
        conn: sqlite3.Connection,
        *,
        task_id: int,
        rating: int,
        reviewed_iso: str,
        duration_seconds: int,
        feedback: str | None,
    ) -> int:
        cursor = conn.execute(
            """
            INSERT INTO review_logs (task_id, rating, reviewed_at, duration_seconds, feedback)
            VALUES (?, ?, ?, ?, ?)
            """,
            (task_id, rating, reviewed_iso, duration_seconds, feedback),
        )
        return int(cursor.lastrowid)

    def record_review(
        self,
        *,
        task_id: int,
        fsrs_data: str,
        due_at: datetime,
        last_reviewed_at: datetime | None,
        rating: ReviewRating | int,
        reviewed_at: datetime,
        duration_seconds: int,
        feedback: str | None = None,
    ) -> tuple[TaskCard, ReviewRecord]:
        """Atomically update `fsrs_cards` and append to `review_logs` in one transaction."""
        clean_task_id = _validate_id(task_id, "task_id")
        clean_fsrs = _validate_non_empty_text(fsrs_data, "fsrs_data")
        due_iso = format_utc_iso(ensure_utc(due_at))
        last_iso = (
            format_utc_iso(ensure_utc(last_reviewed_at))
            if last_reviewed_at is not None
            else None
        )
        clean_rating = _validate_rating(rating)
        reviewed_iso = format_utc_iso(ensure_utc(reviewed_at))
        clean_duration = _validate_non_negative_int(duration_seconds, "duration_seconds")
        clean_feedback = _validate_optional_feedback(feedback)

        with self._transaction() as conn:
            update_cursor = conn.execute(
                """
                UPDATE fsrs_cards
                SET fsrs_data = ?, due_at = ?, last_reviewed_at = ?
                WHERE task_id = ?
                """,
                (clean_fsrs, due_iso, last_iso, clean_task_id),
            )
            if update_cursor.rowcount == 0:
                raise NotFoundError(f"FSRS card for task {clean_task_id} does not exist.")

            review_id = self._insert_review_log(
                conn,
                task_id=clean_task_id,
                rating=int(clean_rating),
                reviewed_iso=reviewed_iso,
                duration_seconds=clean_duration,
                feedback=clean_feedback,
            )

            card_row = conn.execute(
                "SELECT task_id, fsrs_data, due_at, last_reviewed_at FROM fsrs_cards WHERE task_id = ?",
                (clean_task_id,),
            ).fetchone()
            review_row = conn.execute(
                """
                SELECT id, task_id, rating, reviewed_at, duration_seconds, feedback
                FROM review_logs
                WHERE id = ?
                """,
                (review_id,),
            ).fetchone()

        return self._row_to_task_card(card_row), self._row_to_review_record(review_row)

    def list_review_logs(self, *, task_id: int | None = None) -> list[ReviewRecord]:
        """List persisted review history entries ordered chronologically."""
        clauses: list[str] = []
        params: list[object] = []

        if task_id is not None:
            clauses.append("task_id = ?")
            params.append(_validate_id(task_id, "task_id"))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"""
            SELECT id, task_id, rating, reviewed_at, duration_seconds, feedback
            FROM review_logs
            {where_sql}
            ORDER BY reviewed_at ASC, id ASC
        """
        with self._read_transaction() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._row_to_review_record(row) for row in rows]

    def update_latest_review_feedback(
        self, task_id: int, feedback: str | None
    ) -> ReviewRecord:
        """Update `feedback` on the most recent review log entry for `task_id`."""
        clean_task_id = _validate_id(task_id, "task_id")
        clean_feedback = _validate_optional_feedback(feedback)

        with self._transaction() as conn:
            row = conn.execute(
                """
                SELECT id FROM review_logs
                WHERE task_id = ?
                ORDER BY reviewed_at DESC, id DESC
                LIMIT 1
                """,
                (clean_task_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Task {clean_task_id} has no review logs yet.")
            review_id = int(row["id"])
            conn.execute(
                "UPDATE review_logs SET feedback = ? WHERE id = ?",
                (clean_feedback, review_id),
            )
            updated = conn.execute(
                """
                SELECT id, task_id, rating, reviewed_at, duration_seconds, feedback
                FROM review_logs
                WHERE id = ?
                """,
                (review_id,),
            ).fetchone()

        return self._row_to_review_record(updated)

    def list_review_details(
        self,
        *,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> list[ReviewDetail]:
        """List persisted reviews joined with task type and concept domain/topic.

        `start_at` is inclusive and `end_at` is exclusive when provided.
        """
        clauses: list[str] = []
        params: list[object] = []

        if start_at is not None:
            clauses.append("rl.reviewed_at >= ?")
            params.append(format_utc_iso(ensure_utc(start_at)))
        if end_at is not None:
            clauses.append("rl.reviewed_at < ?")
            params.append(format_utc_iso(ensure_utc(end_at)))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"""
            SELECT
                rl.id AS review_id,
                rl.task_id AS task_id,
                t.task_type AS task_type,
                c.domain AS domain,
                c.topic AS topic,
                rl.rating AS rating,
                rl.reviewed_at AS reviewed_at,
                rl.duration_seconds AS duration_seconds
            FROM review_logs AS rl
            JOIN tasks AS t ON t.id = rl.task_id
            JOIN concepts AS c ON c.id = t.concept_id
            {where_sql}
            ORDER BY rl.reviewed_at ASC, rl.id ASC
        """
        with self._read_transaction() as conn:
            rows = conn.execute(query, params).fetchall()

        return [
            ReviewDetail(
                id=int(row["review_id"]),
                task_id=int(row["task_id"]),
                task_type=TaskType(str(row["task_type"])),
                domain=str(row["domain"]),
                topic=str(row["topic"]),
                rating=ReviewRating(int(row["rating"])),
                reviewed_at=parse_utc_iso(str(row["reviewed_at"])),
                duration_seconds=int(row["duration_seconds"]),
            )
            for row in rows
        ]

    # ------------------------------------------------------------------ Mutated tasks

    def save_mutated_task(
        self,
        *,
        task_code: str,
        title: str,
        prompt: str,
        mutation_axis: str,
        model_name: str | None = None,
        created_at: datetime | None = None,
    ) -> MutatedTaskRecord:
        """Persist a mutated prompt variant linked to a parent task by `task_code`."""
        clean_code = _validate_non_empty_text(task_code, "task_code")
        clean_title = _validate_non_empty_text(title, "title")
        clean_prompt = _validate_non_empty_text(prompt, "prompt")
        clean_axis = _validate_non_empty_text(mutation_axis, "mutation_axis")
        clean_model = model_name.strip() if isinstance(model_name, str) and model_name.strip() else None
        created_iso = _resolve_timestamp(created_at)

        with self._transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO mutated_tasks (
                    task_code, title, prompt, mutation_axis, model_name, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (clean_code, clean_title, clean_prompt, clean_axis, clean_model, created_iso),
            )
            mutated_id = int(cursor.lastrowid)
            row = conn.execute(
                """
                SELECT id, task_code, title, prompt, mutation_axis, model_name, created_at
                FROM mutated_tasks
                WHERE id = ?
                """,
                (mutated_id,),
            ).fetchone()

        return self._row_to_mutated_task(row)

    def list_mutated_tasks(self, *, task_code: str | None = None) -> list[MutatedTaskRecord]:
        """List persisted mutated prompt variants ordered chronologically."""
        clauses: list[str] = []
        params: list[object] = []

        if task_code is not None:
            clauses.append("task_code = ?")
            params.append(_validate_non_empty_text(task_code, "task_code"))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"""
            SELECT id, task_code, title, prompt, mutation_axis, model_name, created_at
            FROM mutated_tasks
            {where_sql}
            ORDER BY created_at ASC, id ASC
        """
        with self._read_transaction() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._row_to_mutated_task(row) for row in rows]

    def get_health_metrics(
        self, *, now: datetime | None = None
    ) -> tuple[int, int, int | None, int]:
        """Return `(active_count, due_today_count, oldest_untouched_days, orphan_count)`."""
        now_utc = utc_now() if now is None else ensure_utc(now)
        local_now = now_utc.astimezone() if now is None else now
        from datetime import timedelta

        end_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        end_utc_iso = format_utc_iso(end_local.astimezone(now_utc.tzinfo))

        with self._read_transaction() as conn:
            active_count = int(
                conn.execute("SELECT COUNT(*) FROM tasks WHERE is_active = 1").fetchone()[0]
            )
            due_today_count = int(
                conn.execute(
                    """
                    SELECT COUNT(*)
                    FROM tasks AS t
                    JOIN fsrs_cards AS fc ON fc.task_id = t.id
                    WHERE t.is_active = 1
                      AND fc.due_at < ?
                    """,
                    (end_utc_iso,),
                ).fetchone()[0]
            )
            orphan_count = int(
                conn.execute(
                    """
                    SELECT COUNT(*)
                    FROM tasks AS t
                    LEFT JOIN fsrs_cards AS fc ON fc.task_id = t.id
                    WHERE t.is_active = 1
                      AND fc.due_at IS NULL
                    """
                ).fetchone()[0]
            )
            oldest_row = conn.execute(
                """
                SELECT MIN(fc.last_reviewed_at)
                FROM tasks AS t
                JOIN fsrs_cards AS fc ON fc.task_id = t.id
                WHERE t.is_active = 1
                  AND fc.last_reviewed_at IS NOT NULL
                """
            ).fetchone()

        oldest_days: int | None = None
        if oldest_row is not None and oldest_row[0] is not None:
            oldest_dt = parse_utc_iso(str(oldest_row[0]))
            oldest_days = max(0, (now_utc - oldest_dt).days)

        return active_count, due_today_count, oldest_days, orphan_count
