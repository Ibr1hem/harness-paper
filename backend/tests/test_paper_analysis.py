from __future__ import annotations

import io
import math
import zipfile
from pathlib import Path

import pytest

from backend.analytics import AnalysisEngine
from backend.db import Database, sha256_json
from backend.exports import ExportService
from backend.paper import (
    ANALYSIS_VERSION,
    PRIMARY_MODEL_FORMULA,
    AnalysisIntegrityError,
    PaperAnalysis,
)

FULL_EXPERIMENT_DB = Path(__file__).resolve().parents[1] / "data" / "v3.sqlite3"
FULL_EXPERIMENT_ID = "EXP-20260822-91B803AF"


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


def test_metadata_enrichment_uses_frozen_task_as_authority_without_changing_outcomes(db, manifest):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H0"]})
    experiment_id = experiment["experiment_id"]
    db.lock_experiment(experiment_id, {"pricing_snapshot": {}})
    run = db.list_runs(experiment_id)[0]
    db.update_run(run["run_id"], "COMPLETED", final_answer="yes", score=1)
    with db.transaction() as connection:
        connection.execute(
            "UPDATE runs SET task_type=?,difficulty=?,tool_requirement=? WHERE run_id=?",
            ("classification", None, "required", run["run_id"]),
        )
    paper = PaperAnalysis(db)
    selected = paper._selected_outcomes(experiment_id)
    enriched = paper.final_outcomes(experiment_id)
    assert [(row["condition_id"], row["score"]) for row in enriched] == [
        (row["condition_id"], row["score"]) for row in selected
    ]
    assert enriched[0]["task_type"] == "closed_book_factual"
    assert enriched[0]["difficulty"] == "easy"
    assert enriched[0]["tool_requirement"] == "none"
    assert enriched[0]["task_metadata_source"] == "frozen_benchmark"
    report = paper.report(experiment_id)
    assert report["metadata_integrity"]["warnings"][0]["warning"] == (
        "derived_metadata_disagrees_with_frozen_benchmark"
    )


def test_metadata_enrichment_rejects_missing_and_ambiguous_mappings():
    outcome = {"condition_id": "COND-1", "task_id": "TASK-1", "score": 1}
    task = {
        "task_id": "TASK-1", "task_version": "1.0", "task_type": "classification",
        "difficulty": "easy", "tool_requirement": "none",
    }
    with pytest.raises(AnalysisIntegrityError, match="do not resolve"):
        PaperAnalysis._enrich_task_metadata([outcome], [])
    with pytest.raises(AnalysisIntegrityError, match="Ambiguous"):
        PaperAnalysis._enrich_task_metadata([outcome], [task, task])
    with pytest.raises(AnalysisIntegrityError, match="version mismatch"):
        PaperAnalysis._enrich_task_metadata([outcome], [task], {"TASK-1": "2.0"})


def test_joint_wald_uses_only_model_harness_interactions():
    outcomes = []
    for task_number in range(40):
        for repetition in (1, 2):
            for model_number, model in enumerate(("model-a", "model-b")):
                for harness_number, harness in enumerate(("H0", "H1")):
                    threshold = ((2, 3), (3, 1))[model_number][harness_number]
                    success = int((task_number + repetition + model_number) % 5 < threshold)
                    outcomes.append({
                        "success": bool(success), "score": float(success), "model_id": model,
                        "harness_id": harness, "task_id": f"TASK-{task_number:02d}",
                        "repetition_index": repetition, "task_type": "classification",
                        "difficulty": "easy", "tool_requirement": "none",
                    })
    result = PaperAnalysis._gee(outcomes)
    assert result["status"] == "complete"
    assert result["formula"] == PRIMARY_MODEL_FORMULA
    omnibus = result["omnibus_interaction"]
    assert omnibus["df"] == len(omnibus["coefficient_terms"]) == 1
    assert all(":" in term for term in omnibus["coefficient_terms"])
    assert all("C(model)" in term and "C(harness)" in term for term in omnibus["coefficient_terms"])
    assert math.isfinite(omnibus["chi_square"])
    assert math.isfinite(omnibus["p_value"])
    assert 0 <= omnibus["p_value"] <= 1
    assert omnibus["n"] == 320
    assert omnibus["clusters"] == 40


@pytest.mark.skipif(not FULL_EXPERIMENT_DB.exists(), reason="finalized local paper dataset absent")
def test_v323_full_experiment_regression_and_exports(tmp_path):
    db = Database(FULL_EXPERIMENT_DB)
    paper = PaperAnalysis(db)
    report = paper.report(FULL_EXPERIMENT_ID)
    outcomes = report["final_outcomes"]
    analyzed = [row for row in outcomes if row["score"] is not None]
    assert report["accounting"]["planned_conditions"] == 8640
    assert report["accounting"]["analyzed_conditions"] == 8637
    assert report["accounting"]["missing_conditions"] == 3
    assert report["accounting"]["attempts"] == 8652
    assert report["paper_readiness"] == "PAPER_READY_WITH_DECLARED_MISSINGNESS"
    assert all(row[field] is not None for row in analyzed for field in (
        "task_type", "difficulty", "tool_requirement",
    ))
    assert report["metadata_integrity"]["coverage"] == {
        "task_type": 8637, "difficulty": 8637, "tool_requirement": 8637,
    }
    assert report["subgroup_reconciliation"] == {
        "task_type": 8637, "difficulty": 8637, "tool_requirement": 8637,
    }
    assert sha256_json([{
        "condition_id": row["condition_id"], "final_attempt_id": row["final_attempt_id"],
        "score": row["score"], "success": row["success"],
    } for row in outcomes]) == "c7a601141b98058f3de7b90a9fd9aed1d45e7ffabe057362131e2ea08a502991"
    omnibus = report["primary_interaction_test"]
    assert omnibus["df"] == len(omnibus["coefficient_terms"]) == 27
    assert omnibus["n"] == 8637
    assert omnibus["clusters"] == 72
    assert report["inferential_model"]["formula"] == PRIMARY_MODEL_FORMULA
    assert math.isfinite(omnibus["chi_square"])
    assert 0 <= omnibus["p_value"] <= 1
    service = ExportService(db, AnalysisEngine(db), tmp_path)
    tables = service.paper_tables(FULL_EXPERIMENT_ID)
    rows = tables["inferential-model"]
    assert rows[0]["record_type"] == "omnibus"
    for table_name in (
        "inferential-model", "task-type-analysis", "difficulty-analysis",
        "tool-requirement-analysis",
    ):
        for format_name in ("csv", "json", "markdown", "latex"):
            assert service.table(
                FULL_EXPERIMENT_ID, format_name, table_name,
            )[0]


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
    package = service.package(experiment_id)
    with zipfile.ZipFile(io.BytesIO(package.read_bytes())) as archive:
        names = set(archive.namelist())
        assert "paper/analysis_revision.json" in names
        assert "paper/analysis_summary.json" in names
        assert "paper/analysis_summary.md" in names
        assert "paper/omnibus_interaction.json" in names
        assert "paper/task_metadata_integrity.json" in names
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

    bundle = service.paper_bundle(experiment_id, {"final_dataset", "qc"}, "svg")
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        names = set(archive.namelist())
        assert "data/final_outcomes.jsonl" in names
        assert "analysis/qc.json" in names
        assert not any(name.startswith("raw/") for name in names)
        assert not any(name.startswith("figures/") for name in names)

    overview = service.paper_overview_png(experiment_id, 72)
    assert overview.startswith(b"\x89PNG\r\n\x1a\n")
