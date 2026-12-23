# CRT Scheduler: Agent Instructions

## Project purpose
Build a local-first Windows desktop application for cold-recall practice across DSA, software engineering, systems, and ML foundations. Users create substantial 10–15 minute recall tasks, review due tasks, rate performance, and track progress over time.

## Environment and stack
- Target OS: Windows; develop and run using Google Antigravity's integrated terminal.
- Python: 3.12 or later, with a project-local Windows `.venv` managed by `uv`.
- Desktop UI: PySide6 (Qt for Python).
- Persistence: SQLite, stored locally.
- Scheduling: Python `fsrs` package; use its public API rather than implementing FSRS from scratch.
- Analytics: Matplotlib when charts are needed.
- Tests: pytest.
- Prefer standard-library facilities where sufficient. Do not introduce a web server, cloud services, or WSL dependencies without approval.

## Product scope
### Initial release
1. Create, edit, archive, search, and filter recall tasks by category and topic.
2. Show tasks due today and overdue tasks.
3. Run a review session with an optional 10–15 minute timer.
4. Record one of four FSRS ratings: Again, Hard, Good, Easy.
5. Persist scheduling state and review history across application restarts.
6. Show weekly review counts, time spent, and performance by topic.

### Out of scope unless requested
- Authentication, accounts, cloud sync, mobile/web versions, notifications/email, AI task generation, and packaging into an installer.

## Architecture boundaries
Use a simple layered structure, expanding only when justified:
- `ui/`: PySide6 widgets, navigation, and presentation state.
- `services/`: application use cases and validation.
- `repositories/`: SQLite queries and persistence mapping.
- `scheduling/`: adapter around the `fsrs` library.
- `analytics/`: computations and reports.
- `models.py`: domain models and shared types.

Rules:
- UI widgets must not execute SQL or call FSRS directly.
- Scheduling logic must not import PySide6 or know about SQLite.
- Repository code must not contain GUI logic.
- Services coordinate repositories and scheduling through explicit dependencies.
- Avoid speculative abstractions, generic frameworks, and unnecessary design patterns.
- Keep the GUI responsive; do not block the event loop with lengthy operations.

## Data and scheduling correctness
- Use stable task identifiers and explicit timestamps; store timestamps in UTC and convert to local time for display.
- Preserve the FSRS state needed to resume scheduling after restarting the app. Follow the installed library's serialization and review APIs.
- A new task must be eligible for its initial review.
- Each completed review must update task scheduling state and append a review-history record as one atomic database transaction.
- Do not silently discard review history. Archive tasks rather than deleting history by default.
- Validate task text, ratings, durations, and date inputs. Handle empty databases and malformed input gracefully.
- Never fabricate analytics; compute metrics from persisted reviews and label them accurately.
- Use parameterized SQL queries. Include a migration strategy before changing an existing database schema.

## Coding standards
- Use clear names, Python type hints, and short focused functions.
- Keep dependencies minimal and declared in `pyproject.toml`.
- Use `pathlib` for filesystem paths and avoid hard-coded machine-specific paths.
- Store mutable app data outside the source tree in an appropriate user-writable Windows location.
- Provide helpful user-facing errors without exposing raw tracebacks in the GUI.
- Do not log sensitive local task contents unnecessarily.

## Testing and verification
- Use pytest for service, repository, scheduling-adapter, and analytics logic.
- Include tests for first review, repeated reviews, Again/Hard/Good/Easy ratings, overdue tasks, and persistence after restart.
- Include SQLite integration tests using isolated temporary databases.
- Mock external boundaries where useful, but test the real FSRS adapter separately.
- Verify the desktop app launches on Windows and basic navigation works after UI changes.
- Do not claim a test passed unless it was actually run. Report what was tested and what remains unverified.

## Agent workflow
1. Inspect the existing project structure and relevant code before editing.
2. Implement only the requested feature; prefer the smallest complete, testable increment.
3. Before substantial changes, briefly state the affected modules and the reason for the change.
4. Do not rewrite unrelated code, change public interfaces casually, or add dependencies without justification.
5. Add or update tests for behavior changes and run the relevant tests when possible.
6. Summarize changed files, verification results, and any remaining risks.
7. Explain meaningful SWE decisions concisely, especially dependency direction, tradeoffs, and testability.
8. If requirements are ambiguous, choose a reversible low-risk default and state the assumption; ask before destructive changes.

## Local LLM environment (Ollama)
- Already set up and verified locally — do not re-check, re-pull, or hard-code `D:\Ollama\models` in source files.
- Model: `qwen3:14b` (9.3 GB on disk, ~9.6 GB in VRAM, 100% GPU on RTX 4070 Super 12 GB)
- Endpoint: `http://localhost:11434/api/generate`
- Models path: `D:\Ollama\models` (via `OLLAMA_MODELS`)
- Pass `"think": false` in the Ollama JSON payload, do not rely on `/no_think` alone.
- Default request settings: `stream: false`, `format: "json"`, `keep_alive: "15m"`, `options: { "num_ctx": 4096, "temperature": 0.3 }`
- Prefix generation prompts with `/no_think` unless reasoning is explicitly needed.

## Suggested delivery sequence
1. Minimal PySide6 application shell and navigation.
2. Domain models and SQLite schema/repository.
3. Task creation and management UI.
4. FSRS adapter and review service with tests.
5. Due-task dashboard and review workflow.
6. Weekly analytics.
7. Optional distribution and automation features.

## Definition of done
A feature is complete when its behavior works in the desktop app, persistent state is correct where applicable, relevant tests pass, and the implementation respects the architecture boundaries above.
