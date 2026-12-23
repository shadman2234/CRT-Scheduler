"""Domain models and shared types for CRT Scheduler.

Keep this module free of PySide6, SQLite, and FSRS imports so every layer can depend on it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import IntEnum, StrEnum
import re


class TaskType(StrEnum):
    """Supported cold-recall task formats."""

    SRC = "SRC"  # Structured Recall Card
    ACR = "ACR"  # Active Code / Concept Reconstruction


class ReviewRating(IntEnum):
    """Four FSRS review ratings persisted in review_logs."""

    AGAIN = 1
    HARD = 2
    GOOD = 3
    EASY = 4


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def ensure_utc(timestamp: datetime) -> datetime:
    """Convert an aware datetime to UTC; reject naive datetimes."""
    if not isinstance(timestamp, datetime):
        raise TypeError(f"Expected datetime, got {type(timestamp).__name__}")
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Timestamps must be timezone-aware (use UTC).")
    return timestamp.astimezone(UTC)


def format_utc_iso(timestamp: datetime) -> str:
    """Serialize a timezone-aware datetime as canonical fixed-width UTC ISO-8601 text.

    Using fixed 6-digit microseconds (`YYYY-MM-DDTHH:MM:SS.ffffff+00:00`) makes
    lexicographical SQLite string comparisons (`due_at <= ?`) match chronological order.
    """
    utc_dt = ensure_utc(timestamp)
    return utc_dt.isoformat(timespec="microseconds")


def parse_utc_iso(raw: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Timestamp string must be non-empty.")
    parsed = datetime.fromisoformat(raw)
    return ensure_utc(parsed)


def normalize_code_token(value: str) -> str:
    """Normalize a domain or topic into an uppercase token using `_` separators.

    Hyphens (`-`) are strictly reserved as the 3-part delimiter in `task_code`.
    """
    if not isinstance(value, str):
        raise ValueError("Code token must be a string.")
    collapsed = re.sub(r"[^A-Za-z0-9]+", "_", value.strip()).strip("_").upper()
    if not collapsed:
        raise ValueError(f"Cannot normalize empty code token from {value!r}.")
    return collapsed


def format_task_code(domain: str, topic: str, serial: int) -> str:
    """Format a human-readable unique code: `<DOMAIN>-<TOPIC>-<NNN>`."""
    if isinstance(serial, bool) or not isinstance(serial, int) or serial <= 0:
        raise ValueError(f"Task serial must be a positive integer, got {serial!r}.")
    return f"{normalize_code_token(domain)}-{normalize_code_token(topic)}-{serial:03d}"


@dataclass(frozen=True, slots=True)
class Concept:
    """A knowledge concept grouped under a domain and topic."""

    id: int
    domain: str
    topic: str
    name: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Task:
    """A recall task linked to a concept."""

    id: int
    concept_id: int
    task_type: TaskType
    title: str
    prompt: str
    expected_minutes: int
    success_criteria: str
    is_active: bool
    created_at: datetime
    task_code: str = ""


@dataclass(frozen=True, slots=True)
class MutatedTaskRecord:
    """Persisted mutated prompt variant linked to a parent task via `task_code`."""

    id: int
    task_code: str
    title: str
    prompt: str
    mutation_axis: str
    model_name: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class CardState:
    """Serialized FSRS scheduling state independent of persistence identifiers."""

    fsrs_data: str
    due_at: datetime
    last_reviewed_at: datetime | None


@dataclass(frozen=True, slots=True)
class TaskCard:
    """Persisted FSRS scheduling record associated with a task."""

    task_id: int
    fsrs_data: str
    due_at: datetime
    last_reviewed_at: datetime | None


@dataclass(frozen=True, slots=True)
class ReviewRecord:
    """Persisted review-history log entry for a completed task review."""

    id: int
    task_id: int
    rating: ReviewRating
    reviewed_at: datetime
    duration_seconds: int
    feedback: str | None


@dataclass(frozen=True, slots=True)
class ReviewResult:
    """Outcome of recording a completed review atomically."""

    task: Task
    card: TaskCard
    review_log: ReviewRecord


@dataclass(frozen=True, slots=True)
class DueTask:
    """An active task paired with its persisted scheduling metadata."""

    task: Task
    concept: Concept
    due_at: datetime
    last_reviewed_at: datetime | None
    fsrs_data: str


@dataclass(frozen=True, slots=True)
class ReviewDetail:
    """A persisted review log joined with its task type and concept domain/topic."""

    id: int
    task_id: int
    task_type: TaskType
    domain: str
    topic: str
    rating: ReviewRating
    reviewed_at: datetime
    duration_seconds: int


@dataclass(frozen=True, slots=True)
class DashboardSummary:
    """Snapshot of active tasks, due/overdue workload, and today's completed reviews."""

    total_active_tasks: int
    src_active_count: int
    acr_active_count: int
    due_today_count: int
    overdue_count: int
    reviews_completed_today: int
    estimated_remaining_minutes: int


@dataclass(frozen=True, slots=True)
class DailyReviewCount:
    """Completed review count for one local calendar day."""

    day: date
    count: int


@dataclass(frozen=True, slots=True)
class TopicReviewCount:
    """Completed review count and duration grouped by domain and topic."""

    domain: str
    topic: str
    count: int
    total_seconds: int


@dataclass(frozen=True, slots=True)
class WeeklyAnalytics:
    """Seven-day review analytics computed from persisted review logs."""

    start_date: date
    end_date: date
    daily_counts: tuple[DailyReviewCount, ...]
    total_reviews: int
    total_duration_seconds: int
    src_reviews: int
    acr_reviews: int
    rating_counts: dict[ReviewRating, int]
    topic_breakdown: tuple[TopicReviewCount, ...]
