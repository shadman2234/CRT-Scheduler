"""Pure TSV parsing and validation for bulk task copy-paste import.

Keep this module free of PySide6, SQLite, and FSRS imports.
"""

from __future__ import annotations

from dataclasses import dataclass

from crt.models import TaskType

EXPECTED_COLUMNS: tuple[str, ...] = (
    "domain",
    "topic",
    "concept",
    "task_type",
    "title",
    "prompt",
    "expected_minutes",
    "success_criteria",
)
EXPECTED_COLUMN_COUNT = len(EXPECTED_COLUMNS)

REQUIRED_TEXT_FIELDS: tuple[tuple[str, int], ...] = (
    ("domain", 0),
    ("topic", 1),
    ("concept", 2),
    ("title", 4),
    ("prompt", 5),
    ("success_criteria", 7),
)


@dataclass(frozen=True, slots=True)
class BulkImportRow:
    """Validated task import row parsed from one TSV line."""

    row_number: int
    domain: str
    topic: str
    concept: str
    task_type: TaskType
    title: str
    prompt: str
    expected_minutes: int
    success_criteria: str

    def dedupe_key(self) -> tuple[str, str, str, str, str, str, int, str]:
        return (
            self.domain.casefold(),
            self.topic.casefold(),
            self.concept.casefold(),
            self.task_type.value,
            self.title.casefold(),
            self.prompt.casefold(),
            self.expected_minutes,
            self.success_criteria.casefold(),
        )


@dataclass(frozen=True, slots=True)
class BulkImportError:
    """Row-numbered validation error for bulk import."""

    row_number: int
    message: str

    def format_message(self) -> str:
        if self.row_number > 0:
            return f"Row {self.row_number}: {self.message}"
        return self.message


@dataclass(frozen=True, slots=True)
class BulkImportValidationResult:
    """Outcome of validating a pasted TSV batch (never writes to SQLite)."""

    rows: tuple[BulkImportRow, ...]
    errors: tuple[BulkImportError, ...]
    has_header: bool

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0 and len(self.rows) > 0


def _is_header_row(fields: list[str]) -> bool:
    if len(fields) != EXPECTED_COLUMN_COUNT:
        return False
    normalized = tuple(field.strip().casefold() for field in fields)
    return normalized == EXPECTED_COLUMNS


def _parse_positive_minutes(raw: str) -> int | None:
    if not raw.isascii() or not raw.isdigit():
        return None
    value = int(raw)
    return value if value > 0 else None


def parse_and_validate_tsv(raw_text: str) -> BulkImportValidationResult:
    """Parse and validate tab-separated task rows with CRLF/LF support.

    Rules:
    - Delimiter must be tab (`\\t`).
    - Optional matching header row is accepted and skipped.
    - Every data row must have exactly 8 fields.
    - Required text fields must be non-empty.
    - `task_type` must be strictly `SRC` or `ACR`.
    - `expected_minutes` must be a positive integer.
    - Duplicate rows within the batch are rejected with row numbers.
    """
    if not isinstance(raw_text, str):
        return BulkImportValidationResult(
            rows=(),
            errors=(BulkImportError(0, "Input text must be a string."),),
            has_header=False,
        )

    normalized_text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized_text.split("\n")

    non_empty_lines = [
        (idx + 1, line) for idx, line in enumerate(lines) if line.strip() != ""
    ]
    if not non_empty_lines:
        return BulkImportValidationResult(
            rows=(),
            errors=(BulkImportError(0, "No rows found. Paste tab-separated task rows."),),
            has_header=False,
        )

    has_header = False
    start_idx = 0
    first_fields = non_empty_lines[0][1].split("\t")
    if _is_header_row(first_fields):
        has_header = True
        start_idx = 1

    data_lines = non_empty_lines[start_idx:]
    if not data_lines:
        return BulkImportValidationResult(
            rows=(),
            errors=(BulkImportError(0, "Header found, but no task rows follow it."),),
            has_header=has_header,
        )

    parsed_rows: list[BulkImportRow] = []
    errors: list[BulkImportError] = []
    seen_keys: dict[tuple[str, str, str, str, str, str, int, str], int] = {}

    for row_number, line in data_lines:
        raw_fields = line.split("\t")
        if len(raw_fields) != EXPECTED_COLUMN_COUNT:
            errors.append(
                BulkImportError(
                    row_number,
                    f"Expected {EXPECTED_COLUMN_COUNT} tab-separated columns, "
                    f"found {len(raw_fields)}.",
                )
            )
            continue

        fields = [field.strip() for field in raw_fields]
        row_errors: list[str] = []

        for field_name, col_idx in REQUIRED_TEXT_FIELDS:
            if not fields[col_idx]:
                row_errors.append(f"'{field_name}' must not be empty.")

        raw_type = fields[3]
        task_type: TaskType | None = None
        if raw_type in (TaskType.SRC.value, TaskType.ACR.value):
            task_type = TaskType(raw_type)
        else:
            row_errors.append(
                f"Invalid task_type '{raw_type}'; expected 'SRC' or 'ACR'."
            )

        raw_minutes = fields[6]
        expected_minutes = _parse_positive_minutes(raw_minutes)
        if expected_minutes is None:
            row_errors.append(
                f"Invalid expected_minutes '{raw_minutes}'; expected a positive integer."
            )

        if row_errors:
            errors.append(BulkImportError(row_number, " ".join(row_errors)))
            continue

        assert task_type is not None
        assert expected_minutes is not None

        row = BulkImportRow(
            row_number=row_number,
            domain=fields[0],
            topic=fields[1],
            concept=fields[2],
            task_type=task_type,
            title=fields[4],
            prompt=fields[5],
            expected_minutes=expected_minutes,
            success_criteria=fields[7],
        )

        key = row.dedupe_key()
        if key in seen_keys:
            errors.append(
                BulkImportError(
                    row_number,
                    f"Duplicate of row {seen_keys[key]}.",
                )
            )
            continue

        seen_keys[key] = row_number
        parsed_rows.append(row)

    return BulkImportValidationResult(
        rows=tuple(parsed_rows),
        errors=tuple(errors),
        has_header=has_header,
    )
