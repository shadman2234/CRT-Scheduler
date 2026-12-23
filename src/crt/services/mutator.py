"""Local LLM prompt mutation via Ollama's native `/api/generate` endpoint.

Enforces in Python (via Pydantic) that `qwen3:14b` may only mutate `title` and
`prompt`; `domain`, `topic`, `concept`, `task_type`, `expected_minutes`, and
`success_criteria` are always locked from the base task.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"
DEFAULT_MODEL = "qwen3:14b"
DEFAULT_KEEP_ALIVE = "15m"
DEFAULT_NUM_CTX = 4096
DEFAULT_TEMPERATURE = 0.3
REQUEST_TIMEOUT_SECONDS = 30
DEFAULT_MAX_ATTEMPTS = 2

MutationAxis = Literal[
    "input_values",
    "topology",
    "starting_state",
    "collision_sequence",
    "scenario_framing",
    "constraint",
    "edge_case",
    "interface_requirement",
]

_SYSTEM_PROMPT = """\
You mutate cold-recall study prompts for a spaced-repetition app.

Strict Rules:
- Always mutate directly from the base task's `title` and `prompt`.
- Only reframe the scenario and/or input values.
- NEVER modify, rewrite, or output `domain`, `topic`, `concept`, `task_type`,
  `expected_minutes`, or `success_criteria` — those fields are locked.
- NEVER add new objectives or scope beyond the base task (for example, do NOT
  ask for shortest-path reconstruction when the base task is BFS traversal).
- NEVER degrade difficulty or drop any requirement implied by `success_criteria`.
- Always specify unambiguous constraints (for example: directed vs. undirected,
  neighbor tie-breaking order, 0-based vs. 1-based indexing, or wrap-around rules).
- Avoid repeating any scenario, numbers, or structures listed in `recent_variants`.
- If `task_type` is "SRC" (mental-model tracing, ~5 min): mutate the input values,
  graph/tree topology, or collision sequence while keeping trace size compact.
- If `task_type` is "ACR" (from-scratch implementation, ~10-15 min): mutate a
  constraint, edge case, or interface requirement without changing the core data
  structure or algorithm.
- Respond with strict JSON only, containing EXACTLY these three string keys:
  - "title": updated concise title string
  - "prompt": updated task prompt string
  - "mutation_axis": EXACTLY ONE of these canonical strings:
    "input_values", "topology", "starting_state", "collision_sequence",
    "scenario_framing", "constraint", "edge_case", "interface_requirement"
"""


class BaseTaskSpec(BaseModel):
    """Immutable base task whose metadata and rubric must remain locked."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    domain: str = Field(min_length=1)
    topic: str = Field(min_length=1)
    concept: str = Field(min_length=1)
    task_type: Literal["SRC", "ACR"]
    title: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    expected_minutes: int = Field(gt=0)
    success_criteria: str = Field(min_length=1)


class MutationOutput(BaseModel):
    """Strict schema for what `qwen3:14b` is allowed to return."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    mutation_axis: MutationAxis


class MutatedTask(BaseModel):
    """Merged task guaranteed to retain all locked fields from `BaseTaskSpec`."""

    model_config = ConfigDict(extra="forbid")

    domain: str
    topic: str
    concept: str
    task_type: Literal["SRC", "ACR"]
    title: str
    prompt: str
    expected_minutes: int
    success_criteria: str
    mutation_axis: MutationAxis


def _build_prompt(
    base_task: BaseTaskSpec,
    recent_variants: list[str] | None,
) -> str:
    payload: dict[str, object] = {
        "domain": base_task.domain,
        "topic": base_task.topic,
        "concept": base_task.concept,
        "task_type": base_task.task_type,
        "title": base_task.title,
        "prompt": base_task.prompt,
        "expected_minutes": base_task.expected_minutes,
        "success_criteria": base_task.success_criteria,
        "recent_variants": list(recent_variants) if recent_variants else [],
    }
    return f"/no_think\nMutate this base task:\n{json.dumps(payload, ensure_ascii=False)}"


def _build_request_payload(
    base_task: BaseTaskSpec,
    recent_variants: list[str] | None,
) -> dict[str, object]:
    return {
        "model": DEFAULT_MODEL,
        "system": _SYSTEM_PROMPT,
        "prompt": _build_prompt(base_task, recent_variants),
        "stream": False,
        "think": False,
        "format": MutationOutput.model_json_schema(),
        "keep_alive": DEFAULT_KEEP_ALIVE,
        "options": {
            "num_ctx": DEFAULT_NUM_CTX,
            "temperature": DEFAULT_TEMPERATURE,
        },
    }


def _merge_with_locked_fields(
    base_task: BaseTaskSpec,
    mutation: MutationOutput,
) -> MutatedTask:
    return MutatedTask(
        domain=base_task.domain,
        topic=base_task.topic,
        concept=base_task.concept,
        task_type=base_task.task_type,
        title=mutation.title,
        prompt=mutation.prompt,
        expected_minutes=base_task.expected_minutes,
        success_criteria=base_task.success_criteria,
        mutation_axis=mutation.mutation_axis,
    )


def mutate_task(
    base_task: BaseTaskSpec,
    recent_variants: list[str] | None = None,
    *,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    endpoint_url: str = OLLAMA_GENERATE_URL,
) -> MutatedTask | None:
    """Ask local Ollama (`qwen3:14b`) to mutate only `title` and `prompt`.

    Validates the LLM JSON strictly with Pydantic (`MutationOutput`) and retries
    on malformed JSON or schema violations. Returns `None` on connection errors,
    timeouts, or if all retry attempts fail validation so callers can safely
    fall back to `base_task`.
    """
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1.")

    request_body = _build_request_payload(base_task, recent_variants)
    encoded_body = json.dumps(request_body).encode("utf-8")

    for _attempt in range(max_attempts):
        request = urllib.request.Request(
            endpoint_url,
            data=encoded_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                raw_response = response.read().decode("utf-8")
        except (urllib.error.URLError, TimeoutError, OSError):
            return None

        try:
            envelope = json.loads(raw_response)
            content = envelope["response"]
            if not isinstance(content, str):
                continue
            mutation = MutationOutput.model_validate_json(content)
        except (json.JSONDecodeError, KeyError, TypeError, ValidationError):
            continue

        return _merge_with_locked_fields(base_task, mutation)

    return None


if __name__ == "__main__":
    sample_task = BaseTaskSpec(
        domain="DSA",
        topic="Hash Tables",
        concept="Linear Probing",
        task_type="SRC",
        title="Linear Probing Probe Trace (Size 7)",
        prompt=(
            "Given a 0-indexed hash table of size 7 using linear probing with "
            "h(k) = k mod 7, insert the keys [10, 17, 24, 3, 12] in order. "
            "Trace each index checked, show the final table slots, and report "
            "the total number of probes."
        ),
        expected_minutes=5,
        success_criteria=(
            "Correctly computes h(k), resolves every collision via linear probing "
            "with wrap-around mod 7, shows final slot layout, and counts total probes."
        ),
    )
    result = mutate_task(
        base_task=sample_task,
        recent_variants=[
            "Table size 7, keys [14, 21, 7, 1, 8] with linear probing mod 7."
        ],
    )
    print(result.model_dump_json(indent=2) if result is not None else "null")
