"""Prompt mutation via the Gemini API (`google-genai` SDK).

No fallback provider is configured. Reads the API key exclusively from
`GEMINI_API_KEY` (never hard-coded or logged) and enforces in Python (via
Pydantic) that the model may only mutate `title` and `prompt`.
"""

from __future__ import annotations

import json
import os
from typing import Literal

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, ConfigDict, Field, ValidationError

DEFAULT_MODEL = "gemini-3.5-flash-lite"
MODEL_ENV_VAR = "CRT_GEMINI_MODEL"
API_KEY_ENV_VAR = "GEMINI_API_KEY"
DEFAULT_TEMPERATURE = 0.3
REQUEST_TIMEOUT_MS = 30_000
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

Strict Contract Lock:
- Mutate directly from the base task's `title` and `prompt`.
- Only reframe the scenario and/or supply new concrete input values.
- NEVER modify, rewrite, contradict, or output `domain`, `topic`, `concept`,
  `task_type`, `expected_minutes`, or `success_criteria` — those fields are locked.
- NEVER flip polarity or core operations (e.g., do NOT turn max-heap into min-heap,
  do NOT turn sift-down into sift-up, do NOT turn binary Bayes into multiple hypotheses).
- NEVER add new objectives or scope beyond the base task (e.g., do NOT ask for
  shortest-path reconstruction when the base task is BFS traversal).
- NEVER degrade difficulty or drop any requirement implied by `success_criteria`.

No Spoilers:
- NEVER reveal whether an invariant holds or fails.
- NEVER name or hint at the violating node, index, element, or final answer.

100% Self-Contained Concrete Inputs:
- Trees / Graphs: Explicitly list every node and exact edges (e.g.,
  `root=35; 35->L:20, R:50; 20->L:10, R:40`). Whenever asking for the "first
  violating node", explicitly state the traversal order (e.g., preorder). For
  graphs, state directed vs. undirected and neighbor tie-breaking order.
- Heaps / Arrays: Supply the full valid 0-indexed array using distinct integers
  (unless duplicates are explicitly requested in the base task). State the
  tie-breaking rule if ties are possible.
- Probability / Math: Supply clean numbers suitable for mental/paper calculation
  and define every event label clearly (e.g., `A = ...`, `B = ...`).
- Avoid repeating any scenario, numbers, or structures listed in `recent_variants`.
- If `user_mutation_hint` is provided and non-empty, follow the user's suggested
  mutation direction while still strictly obeying the contract lock, no-spoilers,
  and concrete-input rules.

Task-Type Scope:
- If `task_type` is "SRC" (mental-model tracing, ~5 min): mutate concrete input
  values, topology, starting state, or collision sequence while keeping trace size compact.
- If `task_type` is "ACR" (from-scratch implementation/trace, ~10-15 min): mutate
  concrete input values, a constraint, an edge case, or an interface requirement
  without changing the core data structure or algorithm.

Output Format:
- Respond with strict JSON only, containing EXACTLY these three keys:
  - "title": updated concise title string
  - "prompt": fully self-contained mutated task prompt string
  - "mutation_axis": EXACTLY ONE of:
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


class _GeminiMutationSchema(BaseModel):
    """Wire schema sent to Gemini (omits `extra='forbid'` because Gemini rejects
    `additional_properties` in `response_schema`)."""

    title: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    mutation_axis: MutationAxis


class MutationOutput(BaseModel):
    """Strict local schema for what the Gemini model is allowed to return."""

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


def _resolve_model(model: str | None) -> str:
    if model and model.strip():
        return model.strip()
    env_model = os.environ.get(MODEL_ENV_VAR, "").strip()
    return env_model if env_model else DEFAULT_MODEL


def _build_user_prompt(
    base_task: BaseTaskSpec,
    recent_variants: list[str] | None,
    mutation_hint: str | None = None,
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
    cleaned_hint = mutation_hint.strip() if isinstance(mutation_hint, str) else ""
    if cleaned_hint:
        payload["user_mutation_hint"] = cleaned_hint
    return f"Mutate this base task:\n{json.dumps(payload, ensure_ascii=False)}"


def _build_config() -> types.GenerateContentConfig:
    return types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=_GeminiMutationSchema,
        temperature=DEFAULT_TEMPERATURE,
        system_instruction=_SYSTEM_PROMPT,
    )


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


def _is_rate_limit_error(exc: genai_errors.APIError) -> bool:
    code = getattr(exc, "code", None)
    status = getattr(exc, "status", None)
    if code == 429:
        return True
    if isinstance(status, str) and status.upper() == "RESOURCE_EXHAUSTED":
        return True
    return "429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc).upper()


def mutate_task(
    base_task: BaseTaskSpec,
    recent_variants: list[str] | None = None,
    *,
    mutation_hint: str | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    model: str | None = None,
    client: genai.Client | None = None,
) -> MutatedTask | None:
    """Mutate only `title` and `prompt` via the Gemini API (`google-genai`).

    Returns `None` immediately on missing `GEMINI_API_KEY`, HTTP 429
    (`RESOURCE_EXHAUSTED` — never retried to protect free-tier RPM), network/timeout
    errors, or API failures. Retries up to `max_attempts` ONLY on JSON parsing or
    Pydantic validation failures.
    """
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1.")

    active_client = client
    if active_client is None:
        if not os.environ.get(API_KEY_ENV_VAR, "").strip():
            return None
        try:
            active_client = genai.Client(
                http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS),
            )
        except Exception:
            return None

    target_model = _resolve_model(model)
    user_prompt = _build_user_prompt(base_task, recent_variants, mutation_hint)
    config = _build_config()

    for _attempt in range(max_attempts):
        try:
            response = active_client.models.generate_content(
                model=target_model,
                contents=user_prompt,
                config=config,
            )
        except genai_errors.APIError as exc:
            if _is_rate_limit_error(exc):
                return None
            return None
        except (TimeoutError, OSError):
            return None
        except Exception:
            return None

        raw_text = getattr(response, "text", None)
        if not isinstance(raw_text, str) or not raw_text.strip():
            continue

        try:
            mutation = MutationOutput.model_validate_json(raw_text)
        except (ValidationError, ValueError):
            continue

        return _merge_with_locked_fields(base_task, mutation)

    return None


if __name__ == "__main__":
    sample_task = BaseTaskSpec(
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
    result = mutate_task(sample_task)
    print(result.model_dump_json(indent=2) if result is not None else "null")
