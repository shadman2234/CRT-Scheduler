"""Focused unit tests for `crt.services.mutator` (mocked `google-genai` client)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import errors as genai_errors

from crt.services.mutator import (
    API_KEY_ENV_VAR,
    DEFAULT_MODEL,
    DEFAULT_TEMPERATURE,
    MODEL_ENV_VAR,
    BaseTaskSpec,
    MutatedTask,
    _GeminiMutationSchema,
    mutate_task,
)


def _sample_base_task() -> BaseTaskSpec:
    return BaseTaskSpec(
        domain="DSA",
        topic="Trees",
        concept="BST Invariants",
        task_type="SRC",
        title="Check BST Validity & Ancestor Bounds",
        prompt=(
            "Given a 6-node binary tree with values placed at root 50, verify whether "
            "it satisfies strict BST ordering by tracking valid (L, R) ancestor bounds at every node."
        ),
        expected_minutes=5,
        success_criteria=(
            "Correct (L, R) interval at each node and accurate identification of the "
            "first violating node (if any)."
        ),
    )


class _FakeModels:
    def __init__(self, outcomes: list[Any]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []

    def generate_content(
        self, *, model: str, contents: str, config: Any
    ) -> SimpleNamespace:
        self.calls.append({"model": model, "contents": contents, "config": config})
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(text=outcome)


class _FakeClient:
    def __init__(self, outcomes: list[Any]) -> None:
        self.models = _FakeModels(outcomes)


def test_config_schema_wiring_and_locked_fields_preserved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(MODEL_ENV_VAR, "gemini-3.8-flash-custom")
    payload = json.dumps(
        {
            "title": "BST Bounds Trace (Root 40)",
            "prompt": (
                "root=40; 40->L:25, R:60; 25->L:10, R:35; 60->L:55. "
                "Using preorder traversal, check strict BST ordering with (L, R) bounds."
            ),
            "mutation_axis": "topology",
        }
    )
    fake_client = _FakeClient([payload])
    base = _sample_base_task()

    result = mutate_task(
        base,
        recent_variants=["root=50"],
        mutation_hint="use a right-skewed tree",
        client=fake_client,
    )

    assert len(fake_client.models.calls) == 1
    call = fake_client.models.calls[0]
    assert call["model"] == "gemini-3.8-flash-custom"
    config = call["config"]
    assert config.response_mime_type == "application/json"
    assert config.response_schema is _GeminiMutationSchema
    assert config.temperature == DEFAULT_TEMPERATURE
    assert "Contract Lock" in config.system_instruction
    assert "No Spoilers" in config.system_instruction
    assert "root=50" in call["contents"]
    assert "user_mutation_hint" in call["contents"]
    assert "use a right-skewed tree" in call["contents"]

    assert isinstance(result, MutatedTask)
    assert result.title == "BST Bounds Trace (Root 40)"
    assert result.mutation_axis == "topology"
    # Locked fields always come verbatim from BaseTaskSpec.
    assert result.domain == base.domain
    assert result.topic == base.topic
    assert result.concept == base.concept
    assert result.task_type == base.task_type
    assert result.expected_minutes == base.expected_minutes
    assert result.success_criteria == base.success_criteria


def test_validation_failure_retries_and_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(MODEL_ENV_VAR, raising=False)
    # Attempt 1 sneaks in locked `success_criteria` -> rejected by extra="forbid".
    bad_json = json.dumps(
        {
            "title": "Bad",
            "prompt": "Bad prompt",
            "mutation_axis": "topology",
            "success_criteria": "Sneaky rewrite",
        }
    )
    good_json = json.dumps(
        {
            "title": "Valid",
            "prompt": "root=30; 30->L:15, R:45. Trace preorder (L, R) bounds.",
            "mutation_axis": "input_values",
        }
    )
    fake_client = _FakeClient([bad_json, good_json])
    base = _sample_base_task()

    result = mutate_task(base, max_attempts=2, client=fake_client)

    assert len(fake_client.models.calls) == 2
    assert fake_client.models.calls[0]["model"] == DEFAULT_MODEL
    assert result is not None
    assert result.title == "Valid"
    assert result.success_criteria == base.success_criteria


def test_returns_none_after_exhausted_validation_retries() -> None:
    fake_client = _FakeClient(["{not json", json.dumps({"title": "Missing keys"})])

    assert mutate_task(_sample_base_task(), max_attempts=2, client=fake_client) is None
    assert len(fake_client.models.calls) == 2


def test_returns_none_immediately_on_429_without_retrying() -> None:
    rate_limit_error = genai_errors.APIError(
        code=429,
        response_json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "quota"}},
    )
    fake_client = _FakeClient([rate_limit_error, "{}"])

    assert mutate_task(_sample_base_task(), max_attempts=2, client=fake_client) is None
    assert len(fake_client.models.calls) == 1


def test_returns_none_immediately_on_missing_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(API_KEY_ENV_VAR, raising=False)
    assert mutate_task(_sample_base_task()) is None


def test_returns_none_immediately_on_connection_error() -> None:
    fake_client = _FakeClient([ConnectionError("network unreachable"), "{}"])

    assert mutate_task(_sample_base_task(), max_attempts=2, client=fake_client) is None
    assert len(fake_client.models.calls) == 1
