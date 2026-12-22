# CRT Scheduler

Local-first Windows desktop app for cold-recall practice (DSA, software engineering,
systems, ML foundations), built with PySide6.

**Status:** Phase 1 — application shell with sidebar navigation (Dashboard, Tasks,
Review, Analytics). Pages are placeholders; no persistence or scheduling yet.

## Requirements

- Windows, Python 3.12+
- [uv](https://docs.astral.sh/uv/)

## Setup

```powershell
uv sync
```

This creates a project-local `.venv` and installs PySide6 plus dev tools (pytest).

## Run

```powershell
uv run crt-scheduler
# or
uv run python -m crt.main
```

## Test

```powershell
uv run pytest
```

UI tests run headless via Qt's `offscreen` platform.
