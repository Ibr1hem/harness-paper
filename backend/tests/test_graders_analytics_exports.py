from __future__ import annotations

import zipfile

import pytest

from backend.analytics import AnalysisEngine, kendall, spearman
from backend.exports import ExportService
from backend.graders import grade


def test_deterministic_graders():
    assert grade("exact_match", "x", {"answer": "x"}, [])["passed"]
    assert grade("normalized_exact_match", "Hello!", {"answer": "hello"}, [])["passed"]
    assert grade("numeric_tolerance", "3.141", {"answer": 3.14, "tolerance": .01}, [])["passed"]
    assert grade("json_schema", '{"a":1}', {"required": ["a"]}, [])["passed"]
    assert grade("set_match", "a,b", {"items": ["b", "a"]}, [])["passed"]


def test_rank_correlations():
    a, b = {"a": 1, "b": 2, "c": 3}, {"a": 3, "b": 2, "c": 1}
    assert kendall(a, b) == -1
    assert spearman(a, b) == -1


def test_empty_analytics_are_truthful(db, tmp_path):
    analysis = AnalysisEngine(db)
    assert analysis.overview("missing")["message"] == "No experimental data yet."


def test_control_recovery_events_remain_visible_in_quality_control(db, manifest):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H2"]})
    db.lock_experiment(experiment["experiment_id"], {"pricing_snapshot": {}})
    run = db.list_runs(experiment["experiment_id"])[0]
    db.add_event(experiment["experiment_id"], run["run_id"], "plan_normalized", "PLANNING", {"warnings": ["safe fallback"]})
    db.add_event(experiment["experiment_id"], run["run_id"], "tool_call_rejected", "TOOL_EXECUTION", {"tool_id": "evaluate"})
    db.update_run(run["run_id"], "COMPLETED", final_answer="answer", score=1)

    warnings = AnalysisEngine(db).overview(experiment["experiment_id"])["qc"]
    assert {item["code"] for item in warnings} == {"PLAN_NORMALIZED", "DISALLOWED_TOOL_ATTEMPT"}
    assert {item["resolution_status"] for item in warnings} == {"recovered"}


def test_historical_instrumentation_failure_is_resolved_by_completed_descendant(db, manifest):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H3"]})
    db.lock_experiment(experiment["experiment_id"], {"pricing_snapshot": {}})
    original = db.list_runs(experiment["experiment_id"])[0]
    db.update_run(original["run_id"], "FAILED", error_code="ENGINE_ERROR", error_message="old bug")
    db.set_experiment_status(experiment["experiment_id"], "COMPLETED")
    db.create_retry_runs(experiment["experiment_id"])
    replacement = db.list_runs(experiment["experiment_id"])[1]
    db.update_run(replacement["run_id"], "COMPLETED", final_answer="answer", score=1)

    finding = next(
        item for item in AnalysisEngine(db).overview(experiment["experiment_id"])["qc"]
        if item["code"] == "INSTRUMENTATION_FAILURE"
    )
    assert finding["resolution_status"] == "resolved"
    assert finding["resolved_by_run_id"] == replacement["run_id"]


def test_experimental_failure_is_scored_as_condition_outcome(db, manifest):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H0", "H1"]})
    db.lock_experiment(experiment["experiment_id"], {"pricing_snapshot": {}})
    runs = db.list_runs(experiment["experiment_id"])
    for run in runs:
        if run["harness_id"] == "H0":
            db.update_run(run["run_id"], "COMPLETED", final_answer="answer", score=1, cost_usd=.1)
        else:
            db.update_run(
                run["run_id"], "FAILED", failure_type="experimental",
                error_code="TOOL_LIMIT_EXCEEDED", cost_usd=.2,
            )
    result = AnalysisEngine(db).overview(experiment["experiment_id"])
    h1 = next(row for row in result["matrix"] if row["harness_id"] == "H1")
    assert h1["condition_score"] == 0
    assert h1["score_given_completion"] is None
    assert h1["coverage"] == 1
    assert result["ranking_integrity"]
    assert result["totals"]["cost_usd"] == pytest.approx(.3)


def test_all_experimental_failures_are_data_not_an_empty_experiment(db, manifest):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H1"]})
    db.lock_experiment(experiment["experiment_id"], {"pricing_snapshot": {}})
    run = db.list_runs(experiment["experiment_id"])[0]
    db.update_run(
        run["run_id"], "FAILED", failure_type="experimental", error_code="TOKEN_LIMIT_EXCEEDED",
    )
    result = AnalysisEngine(db).overview(experiment["experiment_id"])
    assert not result["empty"]
    assert result["matrix"][0]["condition_score"] == 0


def test_configuration_failure_blocks_rankings_and_gets_high_qc(db, manifest):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H0", "H1"]})
    db.lock_experiment(experiment["experiment_id"], {"pricing_snapshot": {}})
    runs = db.list_runs(experiment["experiment_id"])
    for run in runs:
        if run["harness_id"] == "H0":
            db.update_run(run["run_id"], "COMPLETED", final_answer="answer", score=1)
        else:
            db.update_run(run["run_id"], "FAILED", failure_type="configuration", error_code="HTTP_400")
    result = AnalysisEngine(db).overview(experiment["experiment_id"])
    assert not result["ranking_integrity"]
    assert result["rankings"] == {}
    assert result["reversals"] == []
    finding = next(item for item in result["qc"] if item["code"] == "CONFIGURATION_FAILURE")
    assert finding["severity"] == "high" and finding["resolution_status"] == "open"


def test_tool_infrastructure_failure_is_high_qc_even_if_run_completes(db, manifest):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H1"]})
    db.lock_experiment(experiment["experiment_id"], {"pricing_snapshot": {}})
    run = db.list_runs(experiment["experiment_id"])[0]
    db.add_tool_observation(
        experiment["experiment_id"], run["run_id"], "web_search", {"query": "stable fact"}, None,
        {"code": "SEARXNG_UNAVAILABLE", "message": "offline", "infrastructure": True}, 1,
    )
    db.update_run(run["run_id"], "COMPLETED", final_answer="answer", score=1)
    finding = next(
        item for item in AnalysisEngine(db).overview(experiment["experiment_id"])["qc"]
        if item["code"] == "TOOL_INFRASTRUCTURE_FAILURE"
    )
    assert finding["severity"] == "high" and finding["resolution_status"] == "open"


def test_export_formats_and_package(db, manifest, tmp_path):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H0"]})
    db.lock_experiment(experiment["experiment_id"], {"pricing_snapshot": {}})
    service = ExportService(db, AnalysisEngine(db), tmp_path)
    assert b"run_id" in service.runs(experiment["experiment_id"], "csv")[0]
    assert service.runs(experiment["experiment_id"], "jsonl")[0].endswith(b"\n")
    assert b"No experimental data" in service.table(experiment["experiment_id"], "markdown")[0]
    package = service.package(experiment["experiment_id"])
    with zipfile.ZipFile(package) as archive:
        names = set(archive.namelist())
        assert {"manifest.json", "runs.csv", "runs.jsonl", "raw/events.jsonl", "metrics/overview.json", "README.md"}.issubset(names)
        assert "api_key" not in archive.read("manifest.json").decode().lower()
