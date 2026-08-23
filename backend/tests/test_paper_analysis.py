from __future__ import annotations

from backend.analytics import AnalysisEngine
from backend.exports import ExportService
from backend.paper import ANALYSIS_VERSION, PaperAnalysis


def test_final_outcomes_separate_conditions_from_attempts(db, manifest):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H0", "H1"]})
    experiment_id = experiment["experiment_id"]
    db.lock_experiment(experiment_id, {"pricing_snapshot": {}})
    original = db.list_runs(experiment_id)
    db.update_run(original[0]["run_id"], "COMPLETED", final_answer="yes", score=1)
    db.update_run(
        original[1]["run_id"], "FAILED", failure_type="infrastructure",
        error_code="RATE_LIMITED",
    )
    db.set_experiment_status(experiment_id, "COMPLETED")
    db.create_retry_runs(experiment_id)
    retry = next(row for row in db.list_runs(experiment_id) if row.get("parent_run_id"))
    db.update_run(retry["run_id"], "COMPLETED", final_answer="no", score=0)

    outcomes = PaperAnalysis(db).final_outcomes(experiment_id)
    assert len(db.list_runs(experiment_id)) == 3
    assert len(outcomes) == 2
    recovered = next(row for row in outcomes if row["had_retry"])
    assert recovered["final_status"] == "RECOVERED_INFRASTRUCTURE"
    assert recovered["retry_count"] == 1
    assert recovered["score"] == 0


def test_infrastructure_missing_is_null_and_rankings_remain_available(db, manifest):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H0", "H1"]})
    experiment_id = experiment["experiment_id"]
    db.lock_experiment(experiment_id, {"pricing_snapshot": {}})
    runs = db.list_runs(experiment_id)
    db.update_run(runs[0]["run_id"], "COMPLETED", final_answer="yes", score=1)
    db.update_run(
        runs[1]["run_id"], "FAILED", failure_type="infrastructure",
        error_code="RATE_LIMITED",
    )
    result = PaperAnalysis(db).report(experiment_id)
    assert result["accounting"]["planned_conditions"] == 2
    assert result["accounting"]["analyzed_conditions"] == 1
    assert result["accounting"]["missing_conditions"] == 1
    assert result["missing_conditions"][0]["score"] is None
    assert result["rankings"]
    assert result["analysis_version"] == ANALYSIS_VERSION


def test_holm_adjustment_and_sensitivity_are_deterministic():
    from backend.paper import holm

    assert holm([0.01, 0.04, 0.03]) == [0.03, 0.06, 0.06]


def test_all_paper_tables_and_figures_export(db, manifest, tmp_path):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H0"]})
    experiment_id = experiment["experiment_id"]
    db.lock_experiment(experiment_id, {"pricing_snapshot": {}})
    run = db.list_runs(experiment_id)[0]
    db.update_run(run["run_id"], "COMPLETED", final_answer="yes", score=1)
    service = ExportService(db, AnalysisEngine(db), tmp_path)
    for table_name in service.paper_tables(experiment_id):
        for format_name in ("csv", "json", "markdown", "latex"):
            assert isinstance(service.table(experiment_id, format_name, table_name)[0], bytes)
    figures = (
        "model-harness-heatmap", "harness-delta", "ranking-by-harness",
        "cost-vs-performance", "tool-usage", "execution-latency",
        "failure-tool-behavior", "repetition-stability",
    )
    for figure_name in figures:
        assert isinstance(service.figure_data(experiment_id, figure_name), list)
        assert service.figure(experiment_id, "svg", 150, figure_name)[0].startswith(b"<?xml")
    assert service.figure(experiment_id, "png", 300)[0].startswith(b"\x89PNG")
    assert service.figure(experiment_id, "pdf", 150)[0].startswith(b"%PDF")
