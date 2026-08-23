CREATE TABLE IF NOT EXISTS analysis_amendments (
    amendment_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES experiments(experiment_id),
    manifest_hash TEXT NOT NULL,
    experiment_runtime_version TEXT NOT NULL,
    analysis_version TEXT NOT NULL,
    selection_rule_version TEXT NOT NULL,
    amendment_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(experiment_id, analysis_version)
);

CREATE TABLE IF NOT EXISTS experiment_completion_metadata (
    experiment_id TEXT PRIMARY KEY REFERENCES experiments(experiment_id),
    execution_completed_at TEXT,
    outcome_set_finalized_at TEXT,
    analysis_finalized_at TEXT,
    derivation_rule TEXT NOT NULL
);

INSERT OR IGNORE INTO experiment_completion_metadata(
    experiment_id,execution_completed_at,outcome_set_finalized_at,analysis_finalized_at,derivation_rule
)
SELECT e.experiment_id, MIN(ev.timestamp), MAX(ev.timestamp), NULL,
       'execution=min(experiment_completed events); outcome_set=max(experiment_completed events)'
FROM experiments e
JOIN events ev ON ev.experiment_id=e.experiment_id AND ev.event_type='experiment_completed'
WHERE e.status='COMPLETED'
GROUP BY e.experiment_id;

UPDATE experiments
SET completed_at=(
    SELECT outcome_set_finalized_at FROM experiment_completion_metadata m
    WHERE m.experiment_id=experiments.experiment_id
)
WHERE status='COMPLETED' AND completed_at IS NULL;

CREATE TRIGGER IF NOT EXISTS append_only_analysis_amendments_update
BEFORE UPDATE ON analysis_amendments BEGIN
  SELECT RAISE(ABORT, 'analysis amendments are append-only');
END;
CREATE TRIGGER IF NOT EXISTS append_only_analysis_amendments_delete
BEFORE DELETE ON analysis_amendments BEGIN
  SELECT RAISE(ABORT, 'analysis amendments are append-only');
END;
