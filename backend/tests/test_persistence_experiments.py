from __future__ import annotations

import json
import sqlite3

import pytest


def test_matrix_lock_is_seeded_and_manifest_is_immutable(db, manifest):
    experiment = db.create_experiment(manifest)
    locked = db.lock_experiment(experiment["experiment_id"], {"code_version": "test"})
    runs = db.list_runs(experiment["experiment_id"])
    assert locked["manifest_hash"]
    assert len(runs) == 4
    assert {run["harness_id"] for run in runs} == {"H0", "H1", "H2", "H3"}
    with db.transaction() as connection, pytest.raises(sqlite3.IntegrityError):
        connection.execute("UPDATE experiments SET manifest_json=? WHERE experiment_id=?", (json.dumps({}), experiment["experiment_id"]))


def test_retry_creates_lineage_without_overwrite(db, manifest):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H0"]})
    db.lock_experiment(experiment["experiment_id"], {})
    original = db.list_runs(experiment["experiment_id"])[0]
    db.update_run(original["run_id"], "FAILED", error_code="TEST")
    db.set_experiment_status(experiment["experiment_id"], "COMPLETED")
    prepared = db.create_retry_runs(experiment["experiment_id"])
    assert prepared == {"created": 1, "queued": 1, "deduplicated": 0}
    rows = db.list_runs(experiment["experiment_id"])
    assert rows[0]["status"] == "FAILED"
    assert rows[1]["parent_run_id"] == rows[0]["run_id"]
    assert rows[1]["attempt"] == 1


def test_retry_queue_is_idempotent_and_deduplicates_legacy_rows(db, manifest):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H0"]})
    db.lock_experiment(experiment["experiment_id"], {})
    original = db.list_runs(experiment["experiment_id"])[0]
    db.update_run(original["run_id"], "FAILED", error_code="TEST")
    db.set_experiment_status(experiment["experiment_id"], "COMPLETED")
    db.create_retry_runs(experiment["experiment_id"])
    retry = db.list_runs(experiment["experiment_id"])[1]
    with db.transaction() as connection:
        connection.execute(
            """INSERT INTO runs(run_id,experiment_id,model_id,provider,harness_id,task_id,
            repetition,execution_order,status,parent_run_id,retry_kind,attempt,normalized_input_json,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("duplicate-retry", retry["experiment_id"], retry["model_id"], retry["provider"],
             retry["harness_id"], retry["task_id"], retry["repetition"], retry["execution_order"] + 1,
             "QUEUED", retry["parent_run_id"], retry["retry_kind"], retry["attempt"],
             json.dumps(retry["normalized_input"]), retry["created_at"]),
        )
    prepared = db.create_retry_runs(experiment["experiment_id"])
    assert prepared == {"created": 0, "queued": 1, "deduplicated": 1}
    summary = db.retry_summary(experiment["experiment_id"])
    assert summary["queued"] == 1
    assert summary["counts"]["CANCELLED"] == 1


def test_budget_reservation_prevents_overspend(db, manifest):
    experiment = db.create_experiment(manifest)
    db.lock_experiment(experiment["experiment_id"], {})
    first = db.list_runs(experiment["experiment_id"])[0]
    assert db.reserve_budget(experiment["experiment_id"], first["run_id"], "openai", 0.8, 1, 1)
    assert not db.reserve_budget(experiment["experiment_id"], first["run_id"], "openai", 0.3, 1, 1)
    db.settle_budget(experiment["experiment_id"], first["run_id"], 0.8, 0.6)
    assert db.reserve_budget(experiment["experiment_id"], first["run_id"], "openai", 0.3, 1, 1)
