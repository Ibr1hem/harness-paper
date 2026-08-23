from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.analytics import AnalysisEngine
from backend.app import _runtime_compatibility, create_app
from backend.benchmark import validate_document
from backend.config import Settings
from backend.db import Database
from backend.stages import ResearchLifecycle, _successful_conditions, _terminal_conditions

ROOT = Path(__file__).resolve().parents[2]


def initialized_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "research.sqlite3")
    db.migrate()
    db.import_benchmark(ROOT / "benchmark" / "v2_fixture.json")
    db.initialize_research_benchmarks(ROOT)
    return db


def test_pilot1_benchmark_is_complete_valid_and_balanced(tmp_path: Path):
    document = json.loads((ROOT / "benchmark" / "pilot1" / "pilot1_v1.json").read_text(encoding="utf-8"))
    validation = validate_document(document)

    assert validation["valid"]
    assert validation["task_count"] == validation["valid_task_count"] == 20
    assert validation["distributions"]["difficulty"] == {"easy": 7, "medium": 7, "hard": 6}
    assert validation["distributions"]["tool_requirement"] == {"none": 6, "optional": 6, "required": 8}

    db = initialized_db(tmp_path)
    assert db.fetch_one("SELECT COUNT(*) AS count FROM tasks WHERE pilot='pilot_1'")["count"] == 20
    assert db.fetch_one("SELECT status FROM benchmark_versions WHERE benchmark_version='v2-pilot1-1'")["status"] == "FROZEN"
    assert db.fetch_one("SELECT COUNT(*) AS count FROM benchmark_members WHERE benchmark_version='v2-pilot2-1'")["count"] == 10
    assert db.fetch_one("SELECT COUNT(*) AS count FROM benchmark_members WHERE benchmark_version='v2-pilot1-2'")["count"] == 15
    assert db.fetch_one("SELECT COUNT(*) AS count FROM benchmark_members WHERE benchmark_version='v2-pilot2-2'")["count"] == 10


def test_full_benchmark_completion_is_valid_balanced_and_idempotent(tmp_path: Path):
    completion_path = ROOT / "benchmark" / "v2_completion.json"
    document = json.loads(completion_path.read_text(encoding="utf-8"))
    validation = validate_document(document)
    assert validation["valid"] and validation["task_count"] == 52
    assert validation["distributions"]["difficulty"] == {"easy": 17, "medium": 17, "hard": 18}
    assert validation["distributions"]["tool_requirement"] == {"none": 18, "optional": 18, "required": 16}

    db = initialized_db(tmp_path)
    members = db.fetch_all(
        "SELECT task_id,position FROM benchmark_members WHERE benchmark_version='v2' ORDER BY position"
    )
    assert len(members) == 72
    assert [item["position"] for item in members] == list(range(72))
    assert ResearchLifecycle(db, AnalysisEngine(db)).benchmark_summary()["ready_task_count"] == 72

    db.import_benchmark(completion_path)
    repeated = db.fetch_all(
        "SELECT task_id,position FROM benchmark_members WHERE benchmark_version='v2' ORDER BY position"
    )
    assert repeated == members


def test_frozen_benchmark_tasks_are_immutable_and_new_version_is_available(tmp_path: Path):
    db = initialized_db(tmp_path)
    with db.connect() as connection, pytest.raises(sqlite3.IntegrityError, match="new version"):
        connection.execute("UPDATE tasks SET prompt='changed' WHERE task_id='P1-001'")
    with db.transaction() as connection:
        connection.execute(
            """INSERT INTO benchmark_versions(benchmark_version,name,status,target_task_count,metadata_json,created_at)
            VALUES ('v2.1','Benchmark v2.1','DRAFT',72,'{}','2026-08-22T00:00:00Z')"""
        )
    assert db.fetch_one("SELECT status FROM benchmark_versions WHERE benchmark_version='v2.1'")["status"] == "DRAFT"


def test_stage_progress_and_exact_preset_run_counts(tmp_path: Path):
    app = create_app(Settings(tmp_path / "api.sqlite3", "mock", (), tmp_path / "exports"))
    with TestClient(app) as client:
        stages = client.get("/api/research/stages").json()["stages"]
        assert {stage["id"]: stage["status"] for stage in stages} == {
            "PILOT_0": "NOT_READY", "PILOT_1": "READY", "PILOT_2": "BLOCKED", "FULL_EXPERIMENT": "BLOCKED"
        }
        pilot1 = client.get("/api/presets/pilot-1").json()
        pilot2 = client.get("/api/presets/pilot-2").json()
        assert pilot1["planned_runs"] == 600 and len(pilot1["selected_task_ids"]) == 15
        assert pilot2["planned_runs"] == 800 and pilot2["repetitions"] == 2
        full = client.get("/api/presets/full-experiment").json()
        assert full["target_planned_runs"] == 8640
        assert full["planned_runs"] == 8640
        assert not full["can_load"]


def test_terminal_research_failures_count_without_becoming_successes(tmp_path: Path):
    db = initialized_db(tmp_path)
    experiment = db.create_experiment({
        "name": "terminal", "mode": "research_pilot", "stage": "PILOT_1",
        "benchmark_version": "v2-pilot1-1", "selected_model_ids": ["gpt-5.6-luna"],
        "selected_harnesses": ["H1"], "selected_task_ids": ["P1-001"], "repetitions": 1,
        "temperature": 0, "seed": 1, "randomize_order": True, "limits": {},
        "global_concurrency": 1, "provider_limits": {},
        "budget": {"global_cap_usd": 1, "provider_caps_usd": {"openai": 1}},
    })
    db.lock_experiment(experiment["experiment_id"], {"pricing_snapshot": {}})
    run = db.list_runs(experiment["experiment_id"])[0]
    db.update_run(run["run_id"], "FAILED", failure_type="experimental", error_code="TOOL_LIMIT_EXCEEDED")
    assert _terminal_conditions(db, experiment["experiment_id"]) == 1
    assert _successful_conditions(db, experiment["experiment_id"]) == 0


def test_locked_v3_runtime_cannot_be_retried_under_v31():
    compatibility = _runtime_compatibility({
        "selected_harnesses": ["H1"],
        "reproducibility": {"harness_versions": {"H1": "harnesses-v3.0"}},
    })
    assert not compatibility["compatible"]
    assert "fresh versioned experiment" in compatibility["message"]


def test_incompatible_completed_pilot1_can_create_one_versioned_replacement(tmp_path: Path):
    app = create_app(Settings(tmp_path / "supersede.sqlite3", "mock", (), tmp_path / "exports"))
    with TestClient(app) as client:
        preset = client.get("/api/presets/pilot-1").json()
        omitted = {
            "planned_runs", "target_planned_runs", "cost_plan", "evidence_label",
            "stage_status", "requirements", "can_load",
        }
        payload = {key: value for key, value in preset.items() if key not in omitted}
        original = client.post("/api/experiments", json=payload).json()
        app.state.db.lock_experiment(original["experiment_id"], {
            "pricing_snapshot": {},
            "harness_versions": {harness: "harnesses-v3.0" for harness in ("H0", "H1", "H2", "H3")},
        })
        with app.state.db.transaction() as connection:
            connection.execute(
                "UPDATE runs SET status='COMPLETED',score=1,final_answer='ok' WHERE experiment_id=?",
                (original["experiment_id"],),
            )
            connection.execute(
                "UPDATE experiments SET status='COMPLETED' WHERE experiment_id=?",
                (original["experiment_id"],),
            )

        assert client.post("/api/experiments", json=payload).status_code == 409
        replacement_response = client.post("/api/experiments", json={
            **payload, "supersedes_experiment_id": original["experiment_id"],
        })
        assert replacement_response.status_code == 201
        replacement = replacement_response.json()
        assert replacement["status"] == "DRAFT"
        assert replacement["manifest"]["supersedes_experiment_id"] == original["experiment_id"]

        repeated = client.post("/api/experiments", json={
            **payload, "supersedes_experiment_id": original["experiment_id"],
            "cost_plan": {"estimated_total_cost": {"minimum": 0.1, "maximum": 1.0}},
        }).json()
        assert repeated["experiment_id"] == replacement["experiment_id"]
        assert repeated["manifest"]["cost_plan"]["estimated_total_cost"]["maximum"] == 1.0
        notes = client.get(f"/api/decision-log?experiment_id={replacement['experiment_id']}").json()
        assert any("fresh versioned Pilot 1 replacement" in note["text"] for note in notes)


def test_repetition_indices_delta_and_stability_are_preserved(tmp_path: Path):
    db = initialized_db(tmp_path)
    manifest = {
        "name": "replication", "mode": "stability_pilot", "stage": "PILOT_2",
        "benchmark_version": "v2-pilot1-1", "selected_model_ids": ["gpt-5.6-luna"],
        "selected_harnesses": ["H0", "H1"], "selected_task_ids": ["P1-002"],
        "repetitions": 3, "temperature": 0, "seed": 22, "randomize_order": True,
        "limits": {}, "global_concurrency": 1, "provider_limits": {},
        "budget": {"global_cap_usd": 1, "provider_caps_usd": {"openai": 1}},
    }
    experiment = db.create_experiment(manifest)
    db.lock_experiment(experiment["experiment_id"], {"pricing_snapshot": {}})
    runs = db.list_runs(experiment["experiment_id"])
    assert {run["repetition"] for run in runs} == {1, 2, 3}
    for run in runs:
        score = 0.0 if run["harness_id"] == "H0" else run["repetition"] / 3
        db.update_run(run["run_id"], "COMPLETED", final_answer="128", score=score)
    result = AnalysisEngine(db).overview(experiment["experiment_id"])
    assert result["delta_over_h0"][0]["delta_score"] > 0
    assert result["replication"]["observations"][0]["repetitions"] == [1, 2, 3]
    assert result["replication"]["observations"][0]["standard_deviation"] is not None
    comparison = AnalysisEngine(db).compare_rankings(
        experiment["experiment_id"], experiment["experiment_id"], {"P1-002"}
    )
    assert {item["harness_id"] for item in comparison["comparisons"]} == {"H0", "H1"}


def test_skip_pilot2_requires_explicit_confirmation_and_logs_decision(tmp_path: Path):
    app = create_app(Settings(tmp_path / "skip.sqlite3", "mock", (), tmp_path / "exports"))
    with TestClient(app) as client:
        preset = client.get("/api/presets/pilot-1").json()
        payload = {key: value for key, value in preset.items() if key not in {"planned_runs", "target_planned_runs", "cost_plan", "evidence_label", "stage_status", "requirements", "can_load"}}
        experiment = client.post("/api/experiments", json=payload).json()
        app.state.db.lock_experiment(experiment["experiment_id"], {"pricing_snapshot": {}})
        with app.state.db.transaction() as connection:
            connection.execute("UPDATE runs SET status='COMPLETED',score=1,final_answer='ok' WHERE experiment_id=?", (experiment["experiment_id"],))
            connection.execute("UPDATE experiments SET status='COMPLETED' WHERE experiment_id=?", (experiment["experiment_id"],))
        assert client.post("/api/research/pilot-2/skip", json={"confirmation": "no", "reason": "Replication will be included later."}).status_code == 422
        response = client.post("/api/research/pilot-2/skip", json={"confirmation": "SKIP PILOT 2", "reason": "Replication will be incorporated into the preregistered full experiment."})
        assert response.status_code == 201
        assert response.json()["status"] == "SKIPPED"
        assert any("Pilot 2 skipped" in item["text"] for item in client.get("/api/decision-log").json())


def test_pilot_exports_are_labeled_non_primary(tmp_path: Path):
    db = initialized_db(tmp_path)
    experiment = db.create_experiment({
        "name": "pilot", "mode": "research_pilot", "stage": "PILOT_1",
        "benchmark_version": "v2-pilot1-1", "selected_model_ids": ["gpt-5.6-luna"],
        "selected_harnesses": ["H0"], "selected_task_ids": ["P1-001"], "repetitions": 1,
        "temperature": 0, "seed": 1, "randomize_order": True, "limits": {},
        "global_concurrency": 1, "provider_limits": {},
        "budget": {"global_cap_usd": 1, "provider_caps_usd": {"openai": 1}},
    })
    from backend.exports import ExportService

    metadata = ExportService(db, AnalysisEngine(db), tmp_path / "exports").source_metadata(experiment)
    assert not metadata["primary_paper_dataset"]
    assert metadata["result_label"] == "PILOT / EXPLORATORY — NOT PRIMARY PAPER RESULT"
