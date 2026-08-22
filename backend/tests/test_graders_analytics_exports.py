from __future__ import annotations

import zipfile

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

