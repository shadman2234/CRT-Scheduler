# CRT Scheduler

A local-first Windows desktop application for cold-recall practice across DSA, software engineering, systems, and ML foundations. Built with Python 3.12+, PySide6, SQLite, FSRS, and Matplotlib.

## What It Does

CRT Scheduler helps you practice substantial 10–15 minute active-recall tasks and schedule reviews with spaced repetition so knowledge stays durable over time.

### Core Features

- **Dashboard:** Live overview of total active tasks, `SRC` vs `ACR` task counts, tasks due today, overdue tasks, reviews completed today, and estimated remaining review time. Refreshes automatically after completed reviews.
- **Task Manager & Concept Organization:**
  - Create and browse concepts organized by **Domain**, **Topic**, and **Name**.
  - Create, edit, archive, search, and filter tasks by domain, topic, task type, and active/archived status.
  - Supports two recall formats:
    - **SRC** (*Small Recall Chunk*): focused conceptual or derivation recall.
    - **ACR** (*Adversarial Cold Recall*): reconstruction, failure modes, and implementation from memory.
  - Atomic task creation ensures every task receives its initial FSRS scheduling card in the same database transaction.
  - Archiving hides tasks from active/due queues while preserving scheduling state and review history.
- **Bulk Task Import (TSV):** Copy-paste tab-separated batches (`domain`, `topic`, `concept`, `task_type`, `title`, `prompt`, `expected_minutes`, `success_criteria`) with optional header detection, CRLF/LF support, full row-numbered validation, preview table, concept reuse, and atomic all-or-nothing import.
- **Timed Review Session:**
  - Pulls due and overdue active tasks one at a time.
  - Guided workflow: **Ready → In Progress → Grading → Completed**.
  - Countdown timer (`QTimer`) initialized from `expected_minutes` with Pause/Resume and Finish Early; tracks actual active elapsed time excluding paused time and never auto-submits at `00:00`.
  - Success criteria stay hidden until grading.
  - Records FSRS ratings (**Again**, **Hard**, **Good**, **Easy**) and optional notes atomically in SQLite, then displays the next scheduled review date in local time.
- **Weekly Analytics:**
  - Computes 7-day metrics from real persisted review logs (no fabricated sample data).
  - Embedded Matplotlib charts for daily review activity, `SRC` vs `ACR` distribution, and FSRS rating distribution.
  - Summary cards plus tables for daily counts and domain/topic breakdown with time spent.

## Architecture

Layered local-first design with strict boundaries:

- `src/crt/models.py` — Pure domain models and UTC timestamp helpers.
- `src/crt/repositories/` — SQLite schema (`schema.sql`), non-destructive initialization, foreign-key enforcement, and parameterized queries (`SQLiteRepository`). Data is stored in `%LOCALAPPDATA%\CRT Scheduler\crt_scheduler.db`.
- `src/crt/scheduling/` — `FSRSScheduler` adapter wrapping the public Python `fsrs` package API.
- `src/crt/services/` — `TaskService`, `ReviewService`, and TSV `bulk_import` validation coordinating repositories and scheduling atomically.
- `src/crt/analytics/` — Dashboard and 7-day weekly analytics computations (`AnalyticsService`).
- `src/crt/ui/` — PySide6 desktop interface (`MainWindow`, `DashboardPage`, `TaskManagerPage`, `BulkImportDialog`, `ReviewPage`, `AnalyticsPage`).

## Setup & Usage

### Requirements

- Windows, Python 3.12+
- [uv](https://docs.astral.sh/uv/)

### Install Dependencies

```powershell
uv sync
```

### Run the App

```powershell
uv run crt-scheduler
# or
uv run python -m crt.main
```

### Run Tests

```powershell
uv run pytest -v
```

UI tests run headless via Qt's `offscreen` platform.
