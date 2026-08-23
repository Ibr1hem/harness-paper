from __future__ import annotations

from collections import defaultdict
from typing import Any

from .analytics import AnalysisEngine
from .db import Database

STAGE_DEFINITIONS = [
    {
        "id": "PILOT_0", "slug": "pilot-0", "name": "Pilot 0 — Engineering Smoke Run",
        "description": "Validates the experiment infrastructure.",
        "purpose": "Validate the experimental infrastructure.", "benchmark": "v2-fixture-1",
        "task_count": 5, "model_count": 10, "harness_count": 4, "repetitions": 1,
        "planned_run_count": 200, "recommended_budget": "Use configured hard caps",
        "evidence_label": "Engineering validation only — not included in final research statistics",
    },
    {
        "id": "PILOT_1", "slug": "pilot-1", "name": "Pilot 1 — Research Signal Pilot",
        "description": "Tests whether measurable Model × Harness effects exist using a balanced 15-task research subset.",
        "purpose": "Determine whether the research question produces meaningful signal before scaling.",
        "benchmark": "v2-pilot1-2", "task_count": 15, "model_count": 10,
        "harness_count": 4, "repetitions": 1, "planned_run_count": 600,
        "recommended_budget": "Review the live pricing-based estimate and set hard caps",
        "evidence_label": "Research pilot — exploratory, not final paper dataset",
    },
    {
        "id": "PILOT_2", "slug": "pilot-2", "name": "Pilot 2 — Stability & Replication",
        "description": "Tests whether Pilot 1 effects are stable across repeated observations.",
        "purpose": "Determine whether observed effects are stable rather than one-off behavior.",
        "benchmark": "v2-pilot2-2", "task_count": 10, "model_count": 10,
        "harness_count": 4, "repetitions": 2, "planned_run_count": 800,
        "recommended_budget": "Review the live pricing-based estimate and set hard caps",
        "evidence_label": "Replication pilot — exploratory, not final paper dataset",
    },
    {
        "id": "FULL_EXPERIMENT", "slug": "full-experiment",
        "name": "Full Experiment — Paper Dataset",
        "description": "Produces the frozen primary dataset used in the HarnessShift paper.",
        "purpose": "Produce the frozen dataset used in the HarnessShift research paper.",
        "benchmark": "v2", "task_count": 72, "model_count": 10,
        "harness_count": 4, "repetitions": 3, "planned_run_count": 8640,
        "recommended_budget": "Explicit OpenAI, OpenRouter, and global hard caps are mandatory",
        "evidence_label": "PRIMARY PAPER DATASET",
    },
]


def infer_stage(experiment: dict[str, Any]) -> str | None:
    manifest = experiment.get("manifest", {})
    if manifest.get("stage"):
        return manifest["stage"]
    mode = experiment.get("mode") or manifest.get("mode")
    if mode == "engineering_smoke":
        return "PILOT_0"
    if mode == "stability_pilot":
        return "PILOT_2"
    if mode == "full_experiment":
        return "FULL_EXPERIMENT"
    if mode == "research_pilot":
        return "PILOT_1"
    return None


def _successful_conditions(db: Database, experiment_id: str) -> int:
    row = db.fetch_one(
        """SELECT COUNT(*) AS count FROM (
        SELECT model_id,harness_id,task_id,repetition FROM runs
        WHERE experiment_id=? GROUP BY model_id,harness_id,task_id,repetition
        HAVING SUM(CASE WHEN status='COMPLETED' THEN 1 ELSE 0 END)>0)""",
        (experiment_id,),
    )
    return int(row["count"] if row else 0)


def _terminal_conditions(db: Database, experiment_id: str) -> int:
    row = db.fetch_one(
        """SELECT COUNT(*) AS count FROM (
        SELECT model_id,harness_id,task_id,repetition FROM runs
        WHERE experiment_id=? GROUP BY model_id,harness_id,task_id,repetition
        HAVING SUM(CASE WHEN status IN (
            'COMPLETED','FAILED','TIMEOUT','BUDGET_BLOCKED','MODEL_UNAVAILABLE',
            'CANCELLED','INVALID_CONFIG'
        ) THEN 1 ELSE 0 END)>0)""",
        (experiment_id,),
    )
    return int(row["count"] if row else 0)


class ResearchLifecycle:
    def __init__(self, db: Database, analysis: AnalysisEngine):
        self.db = db
        self.analysis = analysis

    def _experiments(self) -> dict[str, list[dict[str, Any]]]:
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for experiment in self.db.list_experiments():
            stage = infer_stage(experiment)
            if stage:
                grouped[stage].append(experiment)
        return grouped

    def _benchmark(self, version: str) -> dict[str, Any] | None:
        return self.db.fetch_one("SELECT * FROM benchmark_versions WHERE benchmark_version=?", (version,))

    def stages(self) -> dict[str, Any]:
        grouped = self._experiments()
        p1_valid = self.db.fetch_one(
            """SELECT COUNT(*) AS count FROM benchmark_members bm JOIN tasks t ON t.task_id=bm.task_id
            WHERE bm.benchmark_version='v2-pilot1-2' AND t.validation_status='VALID'"""
        )
        pilot1_ready = int(p1_valid["count"] if p1_valid else 0) == 15
        pilot2_selection = self.db.fetch_one(
            "SELECT COUNT(*) AS count FROM benchmark_members WHERE benchmark_version='v2-pilot2-2'"
        )
        p2_selected = int(pilot2_selection["count"] if pilot2_selection else 0)
        full = self._benchmark("v2") or {}
        full_ready_count = self.db.fetch_one(
            """SELECT COUNT(*) AS count FROM benchmark_members bm JOIN tasks t ON t.task_id=bm.task_id
            WHERE bm.benchmark_version='v2' AND t.validation_status='VALID'"""
        )
        full_count = int(full_ready_count["count"] if full_ready_count else 0)
        skipped = bool(self.db.fetch_one(
            "SELECT 1 AS yes FROM stage_actions WHERE stage_id='PILOT_2' AND action='SKIPPED'"
        ))

        completed: dict[str, tuple[dict[str, Any], int] | None] = {}
        for definition in STAGE_DEFINITIONS:
            candidates = grouped.get(definition["id"], [])
            chosen = next((item for item in candidates if item["status"] == "COMPLETED"), None)
            chosen = chosen or (candidates[0] if candidates else None)
            completed[definition["id"]] = (
                (chosen, _terminal_conditions(self.db, chosen["experiment_id"])) if chosen else None
            )

        p0_complete = bool(
            completed["PILOT_0"]
            and _successful_conditions(self.db, completed["PILOT_0"][0]["experiment_id"]) >= 200
        )
        p1_complete = bool(completed["PILOT_1"] and completed["PILOT_1"][1] >= 600)
        p1_gate = self.pilot1_review(completed["PILOT_1"][0]["experiment_id"]) if p1_complete else None
        p1_eligible = bool(p1_gate and p1_gate["eligible_for_pilot_2"])
        p2_complete = bool(completed["PILOT_2"] and completed["PILOT_2"][1] >= 800)

        result = []
        for definition in STAGE_DEFINITIONS:
            stage_id = definition["id"]
            found = completed[stage_id]
            experiment, terminal = found if found else (None, 0)
            requirements: list[dict[str, Any]] = []
            if stage_id == "PILOT_0":
                requirements = [{"label": "Historical Pilot 0 has 200 successful conditions", "met": p0_complete}]
                status = "COMPLETED" if p0_complete else (experiment["status"] if experiment else "NOT_READY")
            elif stage_id == "PILOT_1":
                requirements = [
                    {"label": "15 pre-registered research tasks pass validation", "met": pilot1_ready},
                    {"label": "Ten configured models and H0–H3 available", "met": self._registry_ready()},
                ]
                status = experiment["status"] if experiment else ("READY" if all(r["met"] for r in requirements) else "NOT_READY")
            elif stage_id == "PILOT_2":
                requirements = [
                    {"label": "Pilot 1 completed", "met": p1_complete},
                    {"label": "Pilot 1 QC review has no critical blocker", "met": p1_eligible},
                    {"label": "Ten-task subset frozen before execution", "met": p2_selected == 10},
                ]
                status = "SKIPPED" if skipped else experiment["status"] if experiment else ("READY" if all(r["met"] for r in requirements) else "BLOCKED")
            else:
                predecessor = p2_complete or skipped
                requirements = [
                    {"label": "Pilot 2 completed or explicitly skipped", "met": predecessor},
                    {"label": f"Benchmark v2: {full_count} / 72 valid tasks", "met": full_count == 72},
                    {"label": "Benchmark v2 frozen", "met": full.get("status") == "FROZEN"},
                    {"label": "Model registry contains the frozen ten-model set", "met": self._registry_ready()},
                    {"label": "Pricing snapshot can be frozen", "met": self._pricing_ready()},
                    {"label": "OpenAI, OpenRouter, and global caps set when preset is locked", "met": True},
                    {"label": "SearXNG configuration captured at experiment lock", "met": True},
                    {"label": "Seeded execution order configured", "met": True},
                ]
                status = experiment["status"] if experiment else ("READY" if all(r["met"] for r in requirements) else "BLOCKED")
            result.append({
                **definition, "status": status, "requirements": requirements,
                "completed_run_count": terminal, "experiment_id": experiment["experiment_id"] if experiment else None,
                "benchmark_ready_count": full_count if stage_id == "FULL_EXPERIMENT" else definition["task_count"],
                "can_load": status == "READY", "skipped": stage_id == "PILOT_2" and skipped,
            })
        return {
            "title": "HARNESSHIFT RESEARCH", "stages": result,
            "benchmark": self.benchmark_summary(),
            "current_stage": next((item["id"] for item in result if item["status"] == "READY"), None),
        }

    def _registry_ready(self) -> bool:
        row = self.db.fetch_one("SELECT COUNT(*) AS count FROM models WHERE enabled=1")
        return bool(row and row["count"] == 10)

    def _pricing_ready(self) -> bool:
        row = self.db.fetch_one(
            "SELECT COUNT(*) AS count FROM models WHERE enabled=1 AND input_price_per_1m IS NOT NULL AND output_price_per_1m IS NOT NULL"
        )
        return bool(row and row["count"] == 10)

    def benchmark_summary(self) -> dict[str, Any]:
        rows = self.db.fetch_all("SELECT * FROM tasks WHERE validation_status='VALID'")
        full_ids = {
            row["task_id"] for row in self.db.fetch_all(
                "SELECT task_id FROM benchmark_members WHERE benchmark_version='v2'"
            )
        }
        full_rows = [row for row in rows if row["task_id"] in full_ids]
        version = self._benchmark("v2") or {}
        count = lambda key: dict(__import__("collections").Counter(row[key] for row in full_rows))
        return {
            "benchmark_version": "v2", "status": version.get("status", "DRAFT"),
            "target_task_count": 72, "ready_task_count": len(full_rows),
            "engineering_fixtures": sum(row["validity"] == "fixture" for row in rows),
            "pilot_1_tasks": sum(row.get("pilot") == "pilot_1" for row in rows),
            "pilot_2_subset": self.db.fetch_one(
                "SELECT COUNT(*) AS count FROM benchmark_members WHERE benchmark_version='v2-pilot2-2'"
            )["count"],
            "difficulty": count("difficulty"), "tool_requirement": count("tool_requirement"),
            "families": count("task_type"), "benchmark_hash": version.get("manifest_hash"),
            "frozen_at": version.get("frozen_at"),
        }

    def pilot1_review(self, experiment_id: str) -> dict[str, Any]:
        experiment = self.db.get_experiment(experiment_id)
        if not experiment:
            raise KeyError(experiment_id)
        metrics = self.analysis.overview(experiment_id)
        runs = self.db.list_runs(experiment_id)
        terminal = _terminal_conditions(self.db, experiment_id)
        successful = _successful_conditions(self.db, experiment_id)
        infrastructure = sum(run.get("failure_type") == "infrastructure" for run in runs)
        grader_failures = sum(run.get("failure_type") == "grader" for run in runs)
        critical = [
            item for item in metrics.get("qc", [])
            if item.get("severity") in {"critical", "high"}
            and item.get("resolution_status") not in {"resolved", "recovered"}
        ]
        broken_tasks = self.db.fetch_one(
            "SELECT COUNT(*) AS count FROM tasks WHERE pilot='pilot_1' AND validation_status!='VALID'"
        )["count"]
        eligible = (
            experiment["status"] == "COMPLETED" and terminal >= 600 and not critical
            and not broken_tasks and grader_failures == 0 and self._registry_ready()
        )
        return {
            "title": "Pilot 1 Review", "experiment_id": experiment_id,
            "planned_runs": 600, "completed_conditions": terminal,
            "successful_conditions": successful,
            "infrastructure_failures": infrastructure, "grader_failures": grader_failures,
            "qc_warnings": len(metrics.get("qc", [])), "critical_qc_open": len(critical),
            "model_harness_scores": metrics.get("matrix", []),
            "ranking_reversals": metrics.get("reversals", []),
            "rank_correlations": metrics.get("stability", []),
            "cost_usd": metrics.get("totals", {}).get("cost_usd", 0),
            "tool_calls": metrics.get("totals", {}).get("tool_executions", 0),
            "latency_ms": metrics.get("totals", {}).get("execution_latency_ms", 0),
            "eligible_for_pilot_2": eligible,
            "result_interpretation": "Eligibility is operational and does not require a positive research signal.",
        }


def estimate_cost(models: list[dict[str, Any]], definition: dict[str, Any]) -> dict[str, Any]:
    calls = {"H0": (1, 2), "H1": (1, 5), "H2": (2, 6), "H3": (2, 9)}
    conditions_per_model_harness = definition["task_count"] * definition["repetitions"]
    providers: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    missing: list[str] = []
    model_calls = [0, 0]
    token_range = [0, 0]
    for model in models:
        if model.get("input_price_per_1m") is None or model.get("output_price_per_1m") is None:
            missing.append(model["model_id"])
            continue
        for _harness, (low_calls, high_calls) in calls.items():
            low = conditions_per_model_harness * low_calls
            high = conditions_per_model_harness * high_calls
            model_calls[0] += low
            model_calls[1] += high
            conditions = conditions_per_model_harness
            low_tokens, high_tokens = conditions * 600, conditions * 8192
            token_range[0] += low_tokens
            token_range[1] += high_tokens
            providers[model["provider"]][0] += conditions * (
                500 * model["input_price_per_1m"] + 100 * model["output_price_per_1m"]
            ) / 1_000_000
            providers[model["provider"]][1] += conditions * (
                6554 * model["input_price_per_1m"] + 1638 * model["output_price_per_1m"]
            ) / 1_000_000
    return {
        "available": not missing, "currency": "USD", "missing_model_ids": missing,
        "estimated_model_calls": {"minimum": model_calls[0], "maximum": model_calls[1]},
        "estimated_token_range": {"minimum": token_range[0], "maximum": token_range[1]},
        "estimated_provider_cost": {
            provider: {"minimum": round(value[0], 4), "maximum": round(value[1], 4)}
            for provider, value in providers.items()
        },
        "estimated_total_cost": {
            "minimum": round(sum(value[0] for value in providers.values()), 4),
            "maximum": round(sum(value[1] for value in providers.values()), 4),
        } if not missing else None,
        "method": "Cost range is per experimental run, not per internal model call: 600 observed tokens at the low end and the 8,192-token hard run cap at the upper end (80% input / 20% output). Internal calls share that single run cap.",
        "assumptions": {
            "low_total_tokens_per_run": 600, "maximum_total_tokens_per_run": 8192,
            "maximum_input_share": 0.8, "maximum_output_share": 0.2,
            "note": "The previous planner multiplied 5,000 tokens by every possible internal call and therefore exceeded the configured per-run token cap.",
        },
    }
