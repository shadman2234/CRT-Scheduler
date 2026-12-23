-- CRT Scheduler SQLite schema, version 2
-- Store timestamps as UTC ISO-8601 strings, e.g. 2026-12-22T08:00:00.000000+00:00.
-- Each connection must execute PRAGMA foreign_keys = ON.
-- Tables are not STRICT, so integer columns also check typeof() to reject text/real values,
-- and required text is trimmed of spaces, tabs, CR and LF before the emptiness check.
PRAGMA foreign_keys = ON;

BEGIN TRANSACTION;

CREATE TABLE IF NOT EXISTS concepts (
    id INTEGER PRIMARY KEY,
    domain TEXT NOT NULL CHECK (length(trim(domain, ' ' || char(9, 10, 13))) > 0),
    topic TEXT NOT NULL CHECK (length(trim(topic, ' ' || char(9, 10, 13))) > 0),
    name TEXT NOT NULL CHECK (length(trim(name, ' ' || char(9, 10, 13))) > 0),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    task_code TEXT NOT NULL UNIQUE CHECK (length(trim(task_code, ' ' || char(9, 10, 13))) > 0),
    concept_id INTEGER NOT NULL REFERENCES concepts(id) ON DELETE RESTRICT,
    task_type TEXT NOT NULL CHECK (task_type IN ('SRC', 'ACR')),
    title TEXT NOT NULL CHECK (length(trim(title, ' ' || char(9, 10, 13))) > 0),
    prompt TEXT NOT NULL CHECK (length(trim(prompt, ' ' || char(9, 10, 13))) > 0),
    expected_minutes INTEGER NOT NULL
        CHECK (typeof(expected_minutes) = 'integer' AND expected_minutes > 0),
    success_criteria TEXT NOT NULL
        CHECK (length(trim(success_criteria, ' ' || char(9, 10, 13))) > 0),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL
);

-- fsrs_data contains a serialized card using the installed fsrs package's supported API.
-- Keep due_at synchronized with the serialized card in the same transaction.
CREATE TABLE IF NOT EXISTS fsrs_cards (
    task_id INTEGER PRIMARY KEY REFERENCES tasks(id) ON DELETE RESTRICT,
    fsrs_data TEXT NOT NULL
        -- CASE guarantees json_type() never sees malformed JSON (which would raise, not fail).
        CHECK (CASE WHEN json_valid(fsrs_data) THEN json_type(fsrs_data) = 'object' ELSE 0 END),
    due_at TEXT NOT NULL,
    last_reviewed_at TEXT
);

-- Review history is append-only at the application layer.
CREATE TABLE IF NOT EXISTS review_logs (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    rating INTEGER NOT NULL CHECK (typeof(rating) = 'integer' AND rating BETWEEN 1 AND 4),
    reviewed_at TEXT NOT NULL,
    duration_seconds INTEGER NOT NULL
        CHECK (typeof(duration_seconds) = 'integer' AND duration_seconds >= 0),
    feedback TEXT
);

CREATE TABLE IF NOT EXISTS mutated_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_code TEXT NOT NULL REFERENCES tasks(task_code) ON UPDATE CASCADE ON DELETE CASCADE,
    title TEXT NOT NULL CHECK (length(trim(title, ' ' || char(9, 10, 13))) > 0),
    prompt TEXT NOT NULL CHECK (length(trim(prompt, ' ' || char(9, 10, 13))) > 0),
    mutation_axis TEXT NOT NULL CHECK (length(trim(mutation_axis, ' ' || char(9, 10, 13))) > 0),
    model_name TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_concepts_domain_topic ON concepts(domain, topic);
CREATE INDEX IF NOT EXISTS idx_tasks_concept ON tasks(concept_id);
CREATE INDEX IF NOT EXISTS idx_tasks_type_active ON tasks(task_type, is_active);
CREATE INDEX IF NOT EXISTS idx_fsrs_due ON fsrs_cards(due_at);
CREATE INDEX IF NOT EXISTS idx_reviews_task_date ON review_logs(task_id, reviewed_at);
CREATE INDEX IF NOT EXISTS idx_reviews_date ON review_logs(reviewed_at);
CREATE INDEX IF NOT EXISTS idx_mutated_tasks_code ON mutated_tasks(task_code);

PRAGMA user_version = 2;
COMMIT;
