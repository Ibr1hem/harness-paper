PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS models (
    model_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    display_name TEXT NOT NULL,
    family TEXT NOT NULL,
    generation TEXT NOT NULL,
    input_price_per_1m REAL,
    output_price_per_1m REAL,
    tool_support INTEGER NOT NULL,
    context_limit INTEGER,
    enabled INTEGER NOT NULL DEFAULT 1,
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    task_version TEXT NOT NULL,
    benchmark_version TEXT NOT NULL,
    validity TEXT NOT NULL CHECK (validity IN ('fixture','pilot','release_candidate','frozen')),
    task_type TEXT NOT NULL,
    difficulty TEXT NOT NULL,
    tool_requirement TEXT NOT NULL,
    allowed_tools_json TEXT NOT NULL,
    prompt TEXT NOT NULL,
    expected_output_type TEXT NOT NULL,
    grader_type TEXT NOT NULL,
    ground_truth_json TEXT NOT NULL,
    constraints_json TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    source_snapshot_json TEXT
);

CREATE TABLE IF NOT EXISTS experiments (
    experiment_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    mode TEXT NOT NULL,
    status TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    benchmark_version TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    manifest_hash TEXT,
    locked_at TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    actual_cost_usd REAL NOT NULL DEFAULT 0,
    committed_cost_usd REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES experiments(experiment_id),
    model_id TEXT NOT NULL REFERENCES models(model_id),
    provider TEXT NOT NULL,
    harness_id TEXT NOT NULL,
    task_id TEXT NOT NULL REFERENCES tasks(task_id),
    repetition INTEGER NOT NULL,
    execution_order INTEGER NOT NULL,
    status TEXT NOT NULL,
    failure_type TEXT,
    error_code TEXT,
    error_message TEXT,
    parent_run_id TEXT REFERENCES runs(run_id),
    retry_kind TEXT,
    attempt INTEGER NOT NULL DEFAULT 0,
    normalized_input_json TEXT NOT NULL,
    raw_request_json TEXT,
    raw_response_json TEXT,
    operational_plan_json TEXT,
    draft TEXT,
    verification_json TEXT,
    final_answer TEXT,
    grader_input_json TEXT,
    grader_output_json TEXT,
    provider_metadata_json TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    tool_failures INTEGER NOT NULL DEFAULT 0,
    score REAL,
    cost_usd REAL NOT NULL DEFAULT 0,
    queue_wait_ms REAL NOT NULL DEFAULT 0,
    provider_wait_ms REAL NOT NULL DEFAULT 0,
    execution_latency_ms REAL NOT NULL DEFAULT 0,
    tool_latency_ms REAL NOT NULL DEFAULT 0,
    grading_latency_ms REAL NOT NULL DEFAULT 0,
    total_wall_time_ms REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id TEXT NOT NULL REFERENCES experiments(experiment_id),
    run_id TEXT REFERENCES runs(run_id),
    timestamp TEXT NOT NULL,
    event_type TEXT NOT NULL,
    stage TEXT,
    status TEXT,
    metadata_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tool_observations (
    observation_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES experiments(experiment_id),
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    tool_id TEXT NOT NULL,
    input_json TEXT NOT NULL,
    output_json TEXT,
    error_json TEXT,
    success INTEGER NOT NULL,
    latency_ms REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS preflights (
    preflight_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES experiments(experiment_id),
    manifest_hash TEXT NOT NULL,
    ready INTEGER NOT NULL,
    checks_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decision_log (
    entry_id TEXT PRIMARY KEY,
    experiment_id TEXT REFERENCES experiments(experiment_id),
    author TEXT NOT NULL,
    category TEXT NOT NULL,
    text TEXT NOT NULL,
    revision_of TEXT REFERENCES decision_log(entry_id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS export_records (
    export_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES experiments(experiment_id),
    kind TEXT NOT NULL,
    filters_json TEXT NOT NULL,
    manifest_hash TEXT NOT NULL,
    artifact_path TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_runs_experiment_status ON runs(experiment_id, status);
CREATE INDEX IF NOT EXISTS idx_runs_matrix ON runs(experiment_id, model_id, harness_id, task_id);
CREATE INDEX IF NOT EXISTS idx_runs_failure ON runs(experiment_id, failure_type);
CREATE INDEX IF NOT EXISTS idx_events_experiment_id ON events(experiment_id, event_id);
CREATE INDEX IF NOT EXISTS idx_events_run_id ON events(run_id, event_id);

CREATE TRIGGER IF NOT EXISTS immutable_locked_manifest
BEFORE UPDATE OF manifest_json ON experiments
WHEN OLD.locked_at IS NOT NULL
BEGIN
  SELECT RAISE(ABORT, 'locked experiment manifests are immutable');
END;

CREATE TRIGGER IF NOT EXISTS append_only_events_update
BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS append_only_events_delete
BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS append_only_tools_update
BEFORE UPDATE ON tool_observations BEGIN SELECT RAISE(ABORT, 'tool evidence is append-only'); END;
CREATE TRIGGER IF NOT EXISTS append_only_tools_delete
BEFORE DELETE ON tool_observations BEGIN SELECT RAISE(ABORT, 'tool evidence is append-only'); END;
CREATE TRIGGER IF NOT EXISTS append_only_decisions_update
BEFORE UPDATE ON decision_log BEGIN SELECT RAISE(ABORT, 'decision log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS append_only_decisions_delete
BEFORE DELETE ON decision_log BEGIN SELECT RAISE(ABORT, 'decision log is append-only'); END;

