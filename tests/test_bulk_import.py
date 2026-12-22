"""Focused pytest tests for TSV bulk task import (parser, service, rollback, and dialog)."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fsrs import Card

import crt.services.bulk_import as bulk_import_module
import crt.ui.bulk_import_dialog as dialog_module
from crt.models import TaskType
from crt.repositories import SQLiteRepository
from crt.scheduling import FSRSScheduler
from crt.services import ReviewService, ReviewServiceError, TaskService, TaskServiceError
from crt.services.bulk_import import EXPECTED_COLUMNS, parse_and_validate_tsv
from crt.ui.bulk_import_dialog import BulkImportDialog

HEADER = "\t".join(EXPECTED_COLUMNS)
ROW_SRC = "DSA\tGraphs\tBFS\tSRC\tBFS Shortest Path\tExplain unweighted BFS.\t12\tQueue invariant."
ROW_ACR = "Systems\tStorage\tWAL\tACR\tWAL Recovery\tSketch analysis/redo/undo.\t15\tIdempotent replay."


@pytest.fixture
def db_file(tmp_path: Path) -> Path:
    return tmp_path / "bulk_import.db"


@pytest.fixture
def bundle(
    db_file: Path,
) -> Iterator[tuple[SQLiteRepository, ReviewService, TaskService]]:
    repo = SQLiteRepository(db_file)
    scheduler = FSRSScheduler(enable_fuzzing=False)
    review_service = ReviewService(repo, scheduler)
    task_service = TaskService(repo, review_service)
    yield repo, review_service, task_service
    repo.close()


# ------------------------------------------------ Architecture boundaries


def test_bulk_import_modules_respect_layer_boundaries() -> None:
    def imports_for(mod: object) -> tuple[set[str], set[str]]:
        tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
        roots: set[str] = set()
        modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    modules.add(alias.name)
                    roots.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
                roots.add(node.module.split(".")[0])
        return roots, modules

    b_roots, _ = imports_for(bulk_import_module)
    assert {"PySide6", "sqlite3", "fsrs"}.isdisjoint(b_roots)

    d_roots, d_mods = imports_for(dialog_module)
    assert {"sqlite3", "fsrs"}.isdisjoint(d_roots)
    assert not any(m.startswith("crt.repositories") for m in d_mods)
    assert not any(m.startswith("crt.scheduling") for m in d_mods)


# ------------------------------------------------ TSV parsing & validation


def test_valid_src_and_acr_batch_with_crlf_and_lf() -> None:
    for sep in ("\n", "\r\n"):
        result = parse_and_validate_tsv(f"{ROW_SRC}{sep}{ROW_ACR}")
        assert result.is_valid
        assert result.has_header is False
        assert len(result.rows) == 2
        assert result.rows[0].task_type == TaskType.SRC
        assert result.rows[0].expected_minutes == 12
        assert result.rows[1].task_type == TaskType.ACR
        assert result.rows[1].expected_minutes == 15
        assert result.errors == ()


def test_optional_header_detection_and_header_only_rejected() -> None:
    with_header = parse_and_validate_tsv(f"{HEADER}\r\n{ROW_SRC}\r\n{ROW_ACR}")
    assert with_header.is_valid
    assert with_header.has_header is True
    assert len(with_header.rows) == 2
    assert with_header.rows[0].row_number == 2

    header_only = parse_and_validate_tsv(f"{HEADER}\n")
    assert not header_only.is_valid
    assert header_only.has_header is True
    assert len(header_only.errors) == 1


def test_invalid_column_counts_and_comma_delimiter_rejected() -> None:
    too_few = "DSA\tGraphs\tBFS\tSRC\tTitle"
    too_many = f"{ROW_SRC}\textra"
    comma_row = "DSA,Graphs,BFS,SRC,Title,Prompt,10,Criteria"

    result = parse_and_validate_tsv(f"{too_few}\n{too_many}\n{comma_row}")
    assert not result.is_valid
    assert [e.row_number for e in result.errors] == [1, 2, 3]
    assert all("8 tab-separated columns" in e.message for e in result.errors)


def test_empty_required_fields_rejected_with_row_numbers() -> None:
    bad_row = "DSA\t  \tBFS\tSRC\t\tPrompt\t10\tCriteria"
    result = parse_and_validate_tsv(f"{ROW_SRC}\n{bad_row}")
    assert not result.is_valid
    assert len(result.errors) == 1
    assert result.errors[0].row_number == 2
    assert "topic" in result.errors[0].message
    assert "title" in result.errors[0].message


@pytest.mark.parametrize("bad_type", ["src", "acr", "FLASHCARD", ""])
def test_invalid_task_types_rejected(bad_type: str) -> None:
    row = f"DSA\tGraphs\tBFS\t{bad_type}\tTitle\tPrompt\t10\tCriteria"
    result = parse_and_validate_tsv(row)
    assert not result.is_valid
    assert result.errors[0].row_number == 1
    assert "task_type" in result.errors[0].message


@pytest.mark.parametrize("bad_minutes", ["0", "-5", "12.5", "abc", ""])
def test_invalid_durations_rejected(bad_minutes: str) -> None:
    row = f"DSA\tGraphs\tBFS\tSRC\tTitle\tPrompt\t{bad_minutes}\tCriteria"
    result = parse_and_validate_tsv(row)
    assert not result.is_valid
    assert result.errors[0].row_number == 1
    assert "expected_minutes" in result.errors[0].message


def test_duplicate_rows_within_batch_rejected() -> None:
    result = parse_and_validate_tsv(f"{HEADER}\n{ROW_SRC}\n{ROW_ACR}\n{ROW_SRC}")
    assert not result.is_valid
    assert len(result.errors) == 1
    assert result.errors[0].row_number == 4
    assert "Duplicate of row 2" in result.errors[0].message


# ------------------------------------------------ Import, concept reuse, FSRS & rollback


def test_bulk_import_reuses_existing_concept_and_initializes_fsrs_cards(bundle) -> None:
    repo, review_service, task_service = bundle
    existing = repo.create_concept(domain="DSA", topic="Graphs", name="BFS")

    second_same_new = (
        "Systems\tStorage\tWAL\tSRC\tWAL Rule\tExplain write-ahead rule.\t10\tLog first."
    )
    validation = parse_and_validate_tsv(f"{ROW_SRC}\n{ROW_ACR}\n{second_same_new}")
    assert validation.is_valid

    imported = task_service.bulk_import_tasks(validation.rows)
    assert len(imported) == 3

    # Existing DSA/Graphs/BFS reused; Systems/Storage/WAL created once for both rows.
    concepts = repo.list_concepts()
    assert len(concepts) == 2
    assert imported[0].concept_id == existing.id
    assert imported[1].concept_id == imported[2].concept_id

    # Every imported task receives an independent valid FSRS card.
    for task in imported:
        card = review_service.get_task_card(task.id)
        assert card is not None
        assert Card.from_json(card.fsrs_data).card_id == task.id
        assert card.last_reviewed_at is None

    assert {d.task.id for d in review_service.get_due_tasks()} == {t.id for t in imported}


def test_bulk_import_rolls_back_entire_batch_on_failure(
    bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, review_service, task_service = bundle
    pre_concept = repo.create_concept(domain="ML", topic="Opt", name="SGD")
    pre_task = review_service.create_task(
        concept_id=pre_concept.id,
        task_type=TaskType.SRC,
        title="Existing SGD Task",
        prompt="Prompt",
        expected_minutes=10,
        success_criteria="Criteria",
    )

    validation = parse_and_validate_tsv(f"{ROW_SRC}\n{ROW_ACR}")
    assert validation.is_valid

    original_create_task = review_service.create_task
    calls = 0

    def fail_on_second_task(*args: Any, **kwargs: Any):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ReviewServiceError("simulated mid-batch failure")
        return original_create_task(*args, **kwargs)

    monkeypatch.setattr(review_service, "create_task", fail_on_second_task)

    with pytest.raises(TaskServiceError):
        task_service.bulk_import_tasks(validation.rows)

    # First row's new concept, task, and FSRS card must all be rolled back.
    assert [c.id for c in repo.list_concepts()] == [pre_concept.id]
    assert [t.id for t in repo.list_tasks(active_only=False)] == [pre_task.id]
    assert len(review_service.get_due_tasks()) == 1


# ------------------------------------------------ Dialog behavior


def test_bulk_import_dialog_validation_does_not_write_and_gates_import_button(
    qapp, bundle
) -> None:
    repo, _review_service, task_service = bundle
    dialog = BulkImportDialog(task_service)
    try:
        assert not dialog.import_button.isEnabled()

        # Invalid paste keeps Import All disabled and writes nothing to SQLite.
        dialog.paste_input.setPlainText("bad\trow")
        dialog.validate_button.click()
        assert not dialog.import_button.isEnabled()
        assert dialog.errors_view.isVisibleTo(dialog)
        assert repo.list_tasks(active_only=False) == []

        # Valid paste enables Import All and populates preview without writing yet.
        dialog.paste_input.setPlainText(f"{HEADER}\n{ROW_SRC}\n{ROW_ACR}")
        dialog.validate_button.click()
        assert dialog.import_button.isEnabled()
        assert dialog.preview_table.rowCount() == 2
        assert repo.list_tasks(active_only=False) == []

        # Editing text invalidates prior validation and disables Import All again.
        dialog.paste_input.setPlainText(f"{ROW_SRC}\n")
        assert not dialog.import_button.isEnabled()
    finally:
        dialog.close()
        dialog.deleteLater()
