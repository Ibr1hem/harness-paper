ALTER TABLE tasks ADD COLUMN pilot TEXT;
ALTER TABLE tasks ADD COLUMN validation_status TEXT NOT NULL DEFAULT 'VALID';
ALTER TABLE tasks ADD COLUMN validation_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE tasks ADD COLUMN source_task_id TEXT;
ALTER TABLE tasks ADD COLUMN selection_metadata_json TEXT;

ALTER TABLE experiments ADD COLUMN stage TEXT;

ALTER TABLE runs ADD COLUMN stage TEXT;
ALTER TABLE runs ADD COLUMN task_type TEXT;
ALTER TABLE runs ADD COLUMN difficulty TEXT;
ALTER TABLE runs ADD COLUMN tool_requirement TEXT;

CREATE TABLE benchmark_versions (
    benchmark_version TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('DRAFT','FROZEN')),
    target_task_count INTEGER NOT NULL,
    manifest_hash TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    frozen_at TEXT
);

CREATE TABLE benchmark_members (
    benchmark_version TEXT NOT NULL REFERENCES benchmark_versions(benchmark_version),
    task_id TEXT NOT NULL REFERENCES tasks(task_id),
    position INTEGER NOT NULL,
    selection_metadata_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (benchmark_version, task_id)
);

CREATE TABLE stage_actions (
    action_id TEXT PRIMARY KEY,
    stage_id TEXT NOT NULL,
    action TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TRIGGER immutable_frozen_benchmark_task_update
BEFORE UPDATE ON tasks
WHEN EXISTS (
    SELECT 1 FROM benchmark_members bm JOIN benchmark_versions bv
    ON bv.benchmark_version=bm.benchmark_version
    WHERE bm.task_id=OLD.task_id AND bv.status='FROZEN'
)
BEGIN SELECT RAISE(ABORT, 'tasks in a frozen benchmark are immutable; create a new version'); END;

CREATE TRIGGER immutable_frozen_benchmark_task_delete
BEFORE DELETE ON tasks
WHEN EXISTS (
    SELECT 1 FROM benchmark_members bm JOIN benchmark_versions bv
    ON bv.benchmark_version=bm.benchmark_version
    WHERE bm.task_id=OLD.task_id AND bv.status='FROZEN'
)
BEGIN SELECT RAISE(ABORT, 'tasks in a frozen benchmark are immutable; create a new version'); END;

CREATE TRIGGER immutable_frozen_benchmark_members_update
BEFORE UPDATE ON benchmark_members
WHEN (SELECT status FROM benchmark_versions WHERE benchmark_version=OLD.benchmark_version)='FROZEN'
BEGIN SELECT RAISE(ABORT, 'frozen benchmark membership is immutable'); END;

CREATE TRIGGER immutable_frozen_benchmark_members_delete
BEFORE DELETE ON benchmark_members
WHEN (SELECT status FROM benchmark_versions WHERE benchmark_version=OLD.benchmark_version)='FROZEN'
BEGIN SELECT RAISE(ABORT, 'frozen benchmark membership is immutable'); END;

UPDATE experiments SET stage='PILOT_0' WHERE mode='engineering_smoke' AND stage IS NULL;
