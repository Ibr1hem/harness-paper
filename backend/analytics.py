from __future__ import annotations

import json
import math
import statistics
from collections import defaultdict
from itertools import combinations
from typing import Any

from .db import Database

TERMINAL_OUTCOME_STATES = {
    "COMPLETED", "FAILED", "TIMEOUT", "BUDGET_BLOCKED", "MODEL_UNAVAILABLE",
    "CANCELLED", "INVALID_CONFIG",
}


def _ranks(scores: dict[str, float], reverse: bool = True) -> dict[str, float]:
    ordered = sorted(scores.items(), key=lambda item: item[1], reverse=reverse)
    ranks: dict[str, float] = {}
    index = 0
    while index < len(ordered):
        end = index + 1
        while end < len(ordered) and ordered[end][1] == ordered[index][1]:
            end += 1
        rank = ((index + 1) + end) / 2
        for position in range(index, end):
            ranks[ordered[position][0]] = rank
        index = end
    return ranks


def spearman(a: dict[str, float], b: dict[str, float]) -> float | None:
    keys = sorted(set(a) & set(b))
    if len(keys) < 2:
        return None
    a_values, b_values = [a[key] for key in keys], [b[key] for key in keys]
    a_mean, b_mean = sum(a_values) / len(keys), sum(b_values) / len(keys)
    numerator = sum((x - a_mean) * (y - b_mean) for x, y in zip(a_values, b_values, strict=True))
    denominator = math.sqrt(sum((x - a_mean) ** 2 for x in a_values) * sum((y - b_mean) ** 2 for y in b_values))
    return numerator / denominator if denominator else None


def kendall(a: dict[str, float], b: dict[str, float]) -> float | None:
    keys = sorted(set(a) & set(b))
    pairs = list(combinations(keys, 2))
    if not pairs:
        return None
    concordant = discordant = 0
    for left, right in pairs:
        product = (a[left] - a[right]) * (b[left] - b[right])
        concordant += product > 0
        discordant += product < 0
    denominator = concordant + discordant
    return (concordant - discordant) / denominator if denominator else None


class AnalysisEngine:
    VERSION = "analysis-v3.2"

    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def condition_outcomes(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Select one latest immutable attempt per randomized matrix condition."""
        groups: dict[tuple[str, str, str, int], list[dict[str, Any]]] = defaultdict(list)
        for run in runs:
            groups[(run["model_id"], run["harness_id"], run["task_id"], run["repetition"])].append(run)
        return [
            max(values, key=lambda run: (
                int(run.get("attempt") or 0), run.get("status") != "CANCELLED", run.get("created_at") or "",
            ))
            for values in groups.values()
        ]

    def overview(self, experiment_id: str) -> dict[str, Any]:
        runs = self.db.list_runs(experiment_id)
        outcomes = [
            run for run in self.condition_outcomes(runs) if run["status"] in TERMINAL_OUTCOME_STATES
        ]
        qc = [
            *self.quality_control(runs), *self.tool_infrastructure_warnings(experiment_id),
            *self.control_event_warnings(experiment_id),
        ]
        counts: dict[str, int] = defaultdict(int)
        for run in runs:
            counts[run["status"]] += 1
        if not outcomes:
            return {
                "empty": True, "message": "No experimental data yet.", "run_counts": dict(counts),
                "matrix": [], "rankings": {}, "stability": [], "reversals": [], "qc": qc,
                "delta_over_h0": [], "research_signal": {}, "replication": {},
                "analysis_version": self.VERSION,
            }
        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for run in outcomes:
            groups[(run["model_id"], run["harness_id"])].append(run)
        matrix = []
        by_harness: dict[str, dict[str, float]] = defaultdict(dict)
        for (model, harness), values in sorted(groups.items()):
            scored = [value for value in values if value["status"] == "COMPLETED" and value.get("score") is not None]
            experimental = [value for value in values if value.get("failure_type") == "experimental"]
            invalid = [value for value in values if value["status"] != "COMPLETED" and value.get("failure_type") != "experimental"]
            analyzable_n = len(scored) + len(experimental)
            conditional_score = statistics.fmean(float(value["score"]) for value in scored) if scored else None
            condition_score = sum(float(value["score"]) for value in scored) / analyzable_n if analyzable_n else None
            coverage = analyzable_n / len(values)
            matrix.append({
                "model_id": model, "harness_id": harness,
                "score": condition_score, "condition_score": condition_score,
                "score_given_completion": conditional_score,
                "cost_usd": sum(value["cost_usd"] for value in values),
                "execution_latency_ms": statistics.fmean(value["execution_latency_ms"] for value in values),
                "tool_calls": statistics.fmean(value["tool_calls"] for value in values),
                "tokens": statistics.fmean(value["total_tokens"] for value in values),
                "failures": sum(value["status"] != "COMPLETED" for value in values),
                "experimental_failures": len(experimental), "invalid_failures": len(invalid),
                "n": len(scored), "condition_n": len(values), "analyzable_n": analyzable_n,
                "coverage": coverage, "completion_rate": len(scored) / analyzable_n if analyzable_n else 0,
            })
            if coverage == 1 and condition_score is not None:
                by_harness[harness][model] = condition_score
        experiment = self.db.get_experiment(experiment_id) or {}
        manifest = experiment.get("manifest", {})
        expected_condition_n = len(manifest.get("selected_task_ids", [])) * int(manifest.get("repetitions", 0))
        expected_cell_n = len(manifest.get("selected_model_ids", [])) * len(manifest.get("selected_harnesses", []))
        open_high_qc = any(
            finding.get("severity") in {"high", "critical"}
            and finding.get("resolution_status") not in {"resolved", "recovered"}
            for finding in qc
        )
        ranking_integrity = not open_high_qc and bool(matrix) and len(matrix) == expected_cell_n and all(
            row["coverage"] == 1 and row["condition_n"] == expected_condition_n for row in matrix
        )
        rankings = {harness: _ranks(scores) for harness, scores in by_harness.items()} if ranking_integrity else {}
        stability, reversals = [], []
        for left, right in combinations(sorted(rankings), 2):
            stability.append({"left": left, "right": right, "kendall_tau": kendall(rankings[left], rankings[right]), "spearman_rho": spearman(rankings[left], rankings[right])})
            common = sorted(set(rankings[left]) & set(rankings[right]))
            for model_a, model_b in combinations(common, 2):
                if (rankings[left][model_a] - rankings[left][model_b]) * (rankings[right][model_a] - rankings[right][model_b]) < 0:
                    reversals.append({"left_harness": left, "right_harness": right, "model_a": model_a, "model_b": model_b})
        h0 = {row["model_id"]: row for row in matrix if row["harness_id"] == "H0" and row["coverage"] == 1}
        delta_over_h0 = [
            {
                "model_id": row["model_id"], "harness_id": row["harness_id"],
                "delta_score": row["condition_score"] - h0[row["model_id"]]["condition_score"],
                "delta_cost_usd": row["cost_usd"] - h0[row["model_id"]]["cost_usd"],
                "delta_latency_ms": row["execution_latency_ms"] - h0[row["model_id"]]["execution_latency_ms"],
                "delta_tool_calls": row["tool_calls"] - h0[row["model_id"]]["tool_calls"],
                "delta_tokens": row["tokens"] - h0[row["model_id"]]["tokens"],
                "delta_failures": row["failures"] - h0[row["model_id"]]["failures"],
            }
            for row in matrix
            if row["harness_id"] != "H0" and row["model_id"] in h0
            and row["coverage"] == 1 and row["condition_score"] is not None
        ]
        family_groups: dict[tuple[str, str], list[float]] = defaultdict(list)
        for run in outcomes:
            if run["status"] == "COMPLETED" and run.get("score") is not None:
                family_groups[(run.get("task_type") or "unknown", run["harness_id"])].append(float(run["score"]))
            elif run.get("failure_type") == "experimental":
                family_groups[(run.get("task_type") or "unknown", run["harness_id"])].append(0.0)
        family_effects = []
        families = sorted({key[0] for key in family_groups})
        for family in families:
            baseline = family_groups.get((family, "H0"), [])
            if not baseline:
                continue
            h0_score = statistics.fmean(baseline)
            for harness in ("H1", "H2", "H3"):
                values = family_groups.get((family, harness), [])
                if values:
                    family_effects.append({
                        "task_family": family, "harness_id": harness,
                        "delta_score": statistics.fmean(values) - h0_score,
                    })
        sensitivities: dict[str, float] = defaultdict(float)
        for row in delta_over_h0:
            sensitivities[row["model_id"]] = max(sensitivities[row["model_id"]], abs(row["delta_score"]))
        research_signal = {
            "label": "Exploratory" if ranking_integrity else "QC blocked",
            "available": ranking_integrity, "delta_over_h0": delta_over_h0,
            "models_by_harness_sensitivity": [
                {"model_id": model, "maximum_absolute_delta": value}
                for model, value in sorted(sensitivities.items(), key=lambda item: item[1], reverse=True)
            ],
            "task_family_interactions": sorted(family_effects, key=lambda item: abs(item["delta_score"]), reverse=True),
            "ranking_reversal_count": len(reversals),
            "statistical_note": (
                "Pilot effects are exploratory; no automatic significance claim is made."
                if ranking_integrity
                else "Ranking and reversal claims are suppressed because one or more cells contain non-experimental missing outcomes."
            ),
        }
        replication = self.replication(outcomes)
        return {
            "empty": False, "run_counts": dict(counts), "matrix": matrix, "rankings": rankings,
            "stability": stability, "reversals": reversals, "qc": qc,
            "delta_over_h0": delta_over_h0, "research_signal": research_signal,
            "replication": replication,
            "totals": {
                "cost_usd": sum(run["cost_usd"] for run in runs),
                "completed_cost_usd": sum(run["cost_usd"] for run in runs if run["status"] == "COMPLETED"),
                "failed_cost_usd": sum(run["cost_usd"] for run in runs if run["status"] != "COMPLETED"),
                "tokens": sum(run["total_tokens"] for run in runs),
                "tool_calls": sum(run["tool_calls"] for run in runs),
                "tool_executions": self.db.fetch_one(
                    "SELECT COUNT(*) AS count FROM tool_observations WHERE experiment_id=?", (experiment_id,),
                )["count"],
                "execution_latency_ms": sum(run["execution_latency_ms"] for run in runs),
            },
            "ranking_integrity": ranking_integrity,
            "analysis_version": self.VERSION,
        }

    @staticmethod
    def replication(runs: list[dict[str, Any]]) -> dict[str, Any]:
        groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        for run in runs:
            groups[(run["model_id"], run["harness_id"], run["task_id"])].append(run)
        observations = []
        for (model, harness, task), values in sorted(groups.items()):
            scored = [value for value in values if value["status"] == "COMPLETED" and value.get("score") is not None]
            experimental = [value for value in values if value.get("failure_type") == "experimental"]
            scores = [float(value["score"]) for value in scored] + [0.0] * len(experimental)
            if not scores:
                continue
            mean = statistics.fmean(scores)
            stddev = statistics.stdev(scores) if len(scores) > 1 else None
            margin = 1.96 * stddev / math.sqrt(len(scores)) if stddev is not None else None
            observations.append({
                "model_id": model, "harness_id": harness, "task_id": task,
                "repetitions": sorted({value["repetition"] for value in values}),
                "success_consistency": len(scored) / len(scores), "coverage": len(scores) / len(values),
                "mean_score": mean,
                "standard_deviation": stddev, "minimum": min(scores), "maximum": max(scores),
                "score_confidence_interval_95": [mean - margin, mean + margin] if margin is not None else None,
                "average_cost_usd": statistics.fmean(value["cost_usd"] for value in values),
                "average_latency_ms": statistics.fmean(value["execution_latency_ms"] for value in values),
                "average_tool_calls": statistics.fmean(value["tool_calls"] for value in values),
            })
        by_rep_harness: dict[tuple[int, str], dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
        invalid_rep_harness: set[tuple[int, str]] = set()
        for run in runs:
            if run["status"] == "COMPLETED" and run.get("score") is not None:
                by_rep_harness[(run["repetition"], run["harness_id"])][run["model_id"]].append(float(run["score"]))
            elif run.get("failure_type") == "experimental":
                by_rep_harness[(run["repetition"], run["harness_id"])][run["model_id"]].append(0.0)
            else:
                invalid_rep_harness.add((run["repetition"], run["harness_id"]))
        repetition_rankings = {
            f"{repetition}:{harness}": _ranks({model: statistics.fmean(scores) for model, scores in models.items()})
            for (repetition, harness), models in sorted(by_rep_harness.items())
            if (repetition, harness) not in invalid_rep_harness
        }
        rank_consistency = []
        keys = sorted(repetition_rankings)
        for left, right in combinations(keys, 2):
            if left.split(":", 1)[1] != right.split(":", 1)[1]:
                continue
            rank_consistency.append({
                "left": left, "right": right,
                "kendall_tau": kendall(repetition_rankings[left], repetition_rankings[right]),
                "spearman_rho": spearman(repetition_rankings[left], repetition_rankings[right]),
            })
        return {
            "observations": observations, "repetition_rankings": repetition_rankings,
            "rank_consistency": rank_consistency,
            "statistical_note": "Confidence intervals are shown only for cells with at least two scored repetitions; they are descriptive, not significance tests.",
        }

    def compare_rankings(
        self, left_experiment_id: str, right_experiment_id: str, task_ids: set[str]
    ) -> dict[str, Any]:
        def rankings(experiment_id: str) -> dict[str, dict[str, float]]:
            values: dict[tuple[str, str], list[float]] = defaultdict(list)
            invalid = False
            for run in self.condition_outcomes(self.db.list_runs(experiment_id)):
                if run["task_id"] not in task_ids:
                    continue
                if run["status"] == "COMPLETED" and run["task_id"] in task_ids and run.get("score") is not None:
                    values[(run["harness_id"], run["model_id"])].append(float(run["score"]))
                elif run.get("failure_type") == "experimental":
                    values[(run["harness_id"], run["model_id"])].append(0.0)
                else:
                    invalid = True
            if invalid:
                return {}
            scores: dict[str, dict[str, float]] = defaultdict(dict)
            for (harness, model), items in values.items():
                scores[harness][model] = statistics.fmean(items)
            return {harness: _ranks(items) for harness, items in scores.items()}

        left, right = rankings(left_experiment_id), rankings(right_experiment_id)
        comparisons = []
        for harness in sorted(set(left) & set(right)):
            comparisons.append({
                "harness_id": harness, "kendall_tau": kendall(left[harness], right[harness]),
                "spearman_rho": spearman(left[harness], right[harness]),
            })
        return {
            "left_experiment_id": left_experiment_id, "right_experiment_id": right_experiment_id,
            "task_ids": sorted(task_ids), "comparisons": comparisons,
            "note": "Pilot 1 is restricted to the frozen Pilot 2 task subset for this comparison.",
        }

    @staticmethod
    def quality_control(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        warnings = []
        children: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for candidate in runs:
            if candidate.get("parent_run_id"):
                children[candidate["parent_run_id"]].append(candidate)

        def completed_descendant(run_id: str) -> dict[str, Any] | None:
            pending = list(children.get(run_id, []))
            while pending:
                candidate = pending.pop(0)
                if candidate["status"] == "COMPLETED":
                    return candidate
                pending.extend(children.get(candidate["run_id"], []))
            return None

        for run in runs:
            if run["status"] == "COMPLETED" and not run.get("final_answer"):
                warnings.append({"run_id": run["run_id"], "code": "EMPTY_FINAL", "severity": "high", "resolution_status": "open", "explanation": "A completed run has no stored final answer."})
            if run.get("tool_calls", 0) and run.get("tool_failures", 0) / run["tool_calls"] > 0.5:
                warnings.append({"run_id": run["run_id"], "code": "HIGH_TOOL_FAILURE_RATE", "severity": "medium", "resolution_status": "open", "explanation": "More than half of this run's attempted tool calls failed."})
            if run.get("total_tokens", 0) > 100_000:
                warnings.append({"run_id": run["run_id"], "code": "ABNORMAL_TOKEN_USAGE", "severity": "medium", "resolution_status": "open", "explanation": "The run used more than 100,000 tokens."})
            if run.get("execution_latency_ms", 0) > 300_000:
                warnings.append({"run_id": run["run_id"], "code": "HIGH_LATENCY", "severity": "medium", "resolution_status": "open", "explanation": "Execution latency exceeded five minutes."})
            if run.get("error_code") == "ENGINE_ERROR":
                replacement = completed_descendant(run["run_id"])
                warnings.append({
                    "run_id": run["run_id"], "code": "INSTRUMENTATION_FAILURE", "severity": "high",
                    "resolution_status": "resolved" if replacement else "open",
                    "resolved_by_run_id": replacement["run_id"] if replacement else None,
                    "explanation": (
                        "Historical engine failure; a later immutable retry completed successfully."
                        if replacement else "The engine failed before it could preserve complete observable evidence."
                    ),
                })
            if run.get("failure_type") == "configuration":
                replacement = completed_descendant(run["run_id"])
                warnings.append({
                    "run_id": run["run_id"], "code": "CONFIGURATION_FAILURE", "severity": "high",
                    "resolution_status": "resolved" if replacement else "open",
                    "resolved_by_run_id": replacement["run_id"] if replacement else None,
                    "explanation": (
                        "The configuration failure has an immutable completed replacement."
                        if replacement
                        else "A provider, runtime, budget, or protocol configuration failure left this condition without a valid outcome."
                    ),
                })
            if run.get("failure_type") == "grader":
                replacement = completed_descendant(run["run_id"])
                warnings.append({
                    "run_id": run["run_id"], "code": "GRADER_FAILURE", "severity": "critical",
                    "resolution_status": "resolved" if replacement else "open",
                    "resolved_by_run_id": replacement["run_id"] if replacement else None,
                    "explanation": "The deterministic grader failed; this condition is not analyzable.",
                })
        return warnings

    def control_event_warnings(self, experiment_id: str) -> list[dict[str, Any]]:
        warning_types = {
            "plan_normalized": ("PLAN_NORMALIZED", "medium"),
            "tool_call_rejected": ("DISALLOWED_TOOL_ATTEMPT", "medium"),
        }
        warnings, seen = [], set()
        run_statuses = {run["run_id"]: run["status"] for run in self.db.list_runs(experiment_id)}
        for event in self.db.events(experiment_id):
            if event["event_type"] not in warning_types or not event.get("run_id"):
                continue
            code, severity = warning_types[event["event_type"]]
            key = (event["run_id"], code)
            if key in seen:
                continue
            seen.add(key)
            warnings.append({
                "run_id": event["run_id"], "code": code, "severity": severity,
                "detail": event.get("metadata", {}),
                "resolution_status": "recovered" if run_statuses.get(event["run_id"]) == "COMPLETED" else "open",
                "explanation": (
                    "The provider returned a nonconforming public plan; safe defaults were recorded and the run completed."
                    if event["event_type"] == "plan_normalized" and run_statuses.get(event["run_id"]) == "COMPLETED"
                    else "A non-allow-listed tool was rejected without execution; the model corrected and the run completed."
                    if event["event_type"] == "tool_call_rejected" and run_statuses.get(event["run_id"]) == "COMPLETED"
                    else "This control-layer deviation remains attached to an incomplete run."
                ),
            })
        return warnings

    def tool_infrastructure_warnings(self, experiment_id: str) -> list[dict[str, Any]]:
        runs = self.db.list_runs(experiment_id)
        children: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for run in runs:
            if run.get("parent_run_id"):
                children[run["parent_run_id"]].append(run)

        def completed_descendant(run_id: str) -> dict[str, Any] | None:
            pending = list(children.get(run_id, []))
            while pending:
                candidate = pending.pop(0)
                if candidate["status"] == "COMPLETED":
                    return candidate
                pending.extend(children.get(candidate["run_id"], []))
            return None

        warnings, seen = [], set()
        for observation in self.db.fetch_all(
            "SELECT run_id,tool_id,error_json FROM tool_observations WHERE experiment_id=? AND success=0",
            (experiment_id,),
        ):
            error = json.loads(observation.get("error_json") or "{}")
            if not error.get("infrastructure") or observation["run_id"] in seen:
                continue
            seen.add(observation["run_id"])
            replacement = completed_descendant(observation["run_id"])
            warnings.append({
                "run_id": observation["run_id"], "code": "TOOL_INFRASTRUCTURE_FAILURE",
                "severity": "high", "resolution_status": "resolved" if replacement else "open",
                "resolved_by_run_id": replacement["run_id"] if replacement else None,
                "detail": {"tool_id": observation["tool_id"], "error_code": error.get("code")},
                "explanation": (
                    "The tool-infrastructure failure has an immutable completed replacement."
                    if replacement
                    else "A required read-only tool failed for infrastructure reasons; this condition is not comparable."
                ),
            })
        return warnings
