"""Local LLM prompt mutation via Ollama's native `/api/chat` endpoint.

Uses only the Python standard library (`urllib.request`, `json`) so no extra
dependencies are required. Safe to import from any backend/service module.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

OLLAMA_CHAT_URL = "http://localhost:11434/api/chat"
DEFAULT_MODEL = "qwen3:14b"
REQUEST_TIMEOUT_SECONDS = 30

_SYSTEM_PROMPT = """\
You mutate cold-recall study prompts for a spaced-repetition app.

Rules:
- Always mutate directly from `base_prompt`.
- Never degrade difficulty or drop any part of `success_criteria`.
- Avoid repeating any scenario, numbers, or structures listed in `recent_variants`.
- If `task_type` is "SRC" (mental-model tracing, ~5 min): mutate the input values,
  graph/tree topology, or collision sequence while keeping trace size compact.
- If `task_type` is "ACR" (from-scratch implementation, ~10-15 min): mutate a
  constraint, edge case, or interface requirement without changing the core data
  structure or algorithm.
- Respond with strict JSON only, containing exactly these two string keys:
  - "mutated_prompt": the new task prompt string
  - "mutation_axis": a short string explaining what changed
"""


def _build_user_message(
    base_prompt: str,
    success_criteria: str,
    task_type: str,
    recent_variants: list[str] | None,
) -> str:
    payload: dict[str, object] = {
        "base_prompt": base_prompt,
        "success_criteria": success_criteria,
        "task_type": task_type,
        "recent_variants": list(recent_variants) if recent_variants else [],
    }
    return json.dumps(payload, ensure_ascii=False)


def mutate_task(
    base_prompt: str,
    success_criteria: str,
    task_type: str,
    recent_variants: list[str] | None = None,
) -> dict[str, str] | None:
    """Ask local Ollama (`qwen3:14b`) to generate a mutated prompt variant.

    Returns a dict with `"mutated_prompt"` and `"mutation_axis"`, or `None` on
    connection failure, timeout, HTTP error, or invalid JSON/schema so callers
    can safely fall back to `base_prompt`.
    """
    request_body = {
        "model": DEFAULT_MODEL,
        "stream": False,
        "format": "json",
        "options": {
            "num_ctx": 4096,
            "temperature": 0.4,
        },
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": _build_user_message(
                    base_prompt,
                    success_criteria,
                    task_type,
                    recent_variants,
                ),
            },
        ],
    }

    encoded_body = json.dumps(request_body).encode("utf-8")
    request = urllib.request.Request(
        OLLAMA_CHAT_URL,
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
        content = envelope["message"]["content"]
        if not isinstance(content, str):
            return None
        parsed = json.loads(content)
    except (json.JSONDecodeError, KeyError, TypeError):
        return None

    if not isinstance(parsed, dict):
        return None

    mutated_prompt = parsed.get("mutated_prompt")
    mutation_axis = parsed.get("mutation_axis")
    if (
        not isinstance(mutated_prompt, str)
        or not mutated_prompt.strip()
        or not isinstance(mutation_axis, str)
        or not mutation_axis.strip()
    ):
        return None

    return {
        "mutated_prompt": mutated_prompt.strip(),
        "mutation_axis": mutation_axis.strip(),
    }


if __name__ == "__main__":
    sample_prompt = (
        "Given a hash table of size 7 using linear probing with h(k) = k mod 7, "
        "insert the keys [10, 17, 24, 3, 12] in order. Trace each index checked, "
        "show the final table slots, and report the total number of probes."
    )
    sample_criteria = (
        "Correctly computes h(k), resolves every collision via linear probing "
        "with wrap-around mod 7, shows final slot layout, and counts total probes."
    )
    result = mutate_task(
        base_prompt=sample_prompt,
        success_criteria=sample_criteria,
        task_type="SRC",
        recent_variants=[
            "Table size 7, keys [14, 21, 7, 1, 8] with linear probing mod 7."
        ],
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
