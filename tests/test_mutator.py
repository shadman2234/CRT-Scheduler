"""Focused unit tests for `crt.services.mutator` (mocked Ollama HTTP boundary)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

import pytest

from crt.services.mutator import (
    DEFAULT_KEEP_ALIVE,
    DEFAULT_MODEL,
    DEFAULT_NUM_CTX,
    DEFAULT_TEMPERATURE,
    OLLAMA_GENERATE_URL,
    BaseTaskSpec,
    MutatedTask,
    MutationOutput,
    mutate_task,
)


def _sample_base_task() -> BaseTaskSpec:
    return BaseTaskSpec(
        domain="DSA",
        topic="Graphs",
        concept="BFS Traversal",
        task_type="SRC",
        title="BFS Order Trace",
        prompt=(
            "Given an undirected graph with vertices A-E and edges "
            "(A,B), (A,C), (B,D), (C,E), trace BFS starting at A with "
            "alphabetical neighbor tie-breaking."
        ),
        expected_minutes=5,
        success_criteria="Correct queue transitions and visitation order.",
    )


class _FakeHTTPResponse:
    def __init__(self, body: dict[str, Any]) -> None:
        self._data = json.dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None


def test_request_payload_matches_ollama_settings_and_locks_base_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_urlopen(req: urllib.request.Request, timeout: int = 0) -> _FakeHTTPResponse:
        captured["url"] = req.full_url
        captured["timeout"] = timeout
        captured["payload"] = json.loads(req.data.decode("utf-8"))
        return _FakeHTTPResponse(
            {
                "response": json.dumps(
                    {
                        "title": "BFS Trace on P-Q-R-S-T",
                        "prompt": (
                            "Given an undirected graph with vertices P-T and edges "
                            "(P,Q), (P,R), (Q,S), (R,T), trace BFS starting at P with "
                            "alphabetical neighbor tie-breaking."
                        ),
                        "mutation_axis": "topology",
                    }
                )
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    base = _sample_base_task()

    result = mutate_task(base, recent_variants=["A-B-C-D-E tree"])

    assert captured["url"] == OLLAMA_GENERATE_URL
    assert captured["timeout"] == 30
    payload = captured["payload"]
    assert payload["model"] == DEFAULT_MODEL
    assert payload["stream"] is False
    assert payload["think"] is False
    assert payload["format"] == MutationOutput.model_json_schema()
    assert payload["keep_alive"] == DEFAULT_KEEP_ALIVE
    assert payload["options"] == {
        "num_ctx": DEFAULT_NUM_CTX,
        "temperature": DEFAULT_TEMPERATURE,
    }
    assert payload["prompt"].startswith("/no_think\n")
    assert "do NOT" in payload["system"] or "NEVER add new objectives" in payload["system"]

    assert isinstance(result, MutatedTask)
    assert result.title == "BFS Trace on P-Q-R-S-T"
    assert result.mutation_axis == "topology"
    # Locked fields must match base task verbatim.
    assert result.domain == base.domain
    assert result.topic == base.topic
    assert result.concept == base.concept
    assert result.task_type == base.task_type
    assert result.expected_minutes == base.expected_minutes
    assert result.success_criteria == base.success_criteria


def test_rejects_extra_locked_fields_and_retries_until_valid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = [
        # Attempt 1: LLM tries to sneak in locked `success_criteria` -> rejected by Pydantic.
        _FakeHTTPResponse(
            {
                "response": json.dumps(
                    {
                        "title": "Bad Mutation",
                        "prompt": "Rewritten prompt",
                        "mutation_axis": "input_values",
                        "success_criteria": "Sneaky new rubric",
                    }
                )
            }
        ),
        # Attempt 2: valid strict JSON.
        _FakeHTTPResponse(
            {
                "response": json.dumps(
                    {
                        "title": "Valid Mutation",
                        "prompt": "Undirected graph X-Y-Z with alphabetical order.",
                        "mutation_axis": "starting_state",
                    }
                )
            }
        ),
    ]
    calls = 0

    def fake_urlopen(_req: urllib.request.Request, timeout: int = 0) -> _FakeHTTPResponse:
        nonlocal calls
        resp = responses[calls]
        calls += 1
        return resp

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    base = _sample_base_task()

    result = mutate_task(base, max_attempts=2)

    assert calls == 2
    assert result is not None
    assert result.title == "Valid Mutation"
    assert result.success_criteria == base.success_criteria


def test_returns_none_after_malformed_json_or_missing_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad_responses = [
        _FakeHTTPResponse({"response": "{not valid json"}),
        _FakeHTTPResponse({"response": json.dumps({"title": "Missing keys"})}),
    ]
    calls = 0

    def fake_urlopen(_req: urllib.request.Request, timeout: int = 0) -> _FakeHTTPResponse:
        nonlocal calls
        resp = bad_responses[calls]
        calls += 1
        return resp

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    assert mutate_task(_sample_base_task(), max_attempts=2) is None
    assert calls == 2


def test_returns_none_on_connection_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(_req: urllib.request.Request, timeout: int = 0) -> _FakeHTTPResponse:
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    assert mutate_task(_sample_base_task()) is None
