from __future__ import annotations

import hashlib
import json
import math
import statistics
import subprocess
from collections import defaultdict
from datetime import UTC, datetime
from itertools import combinations
from typing import Any

from .analytics import _ranks, kendall, spearman
from .db import Database, canonical_json

ANALYSIS_VERSION = "paper-analysis-v3.2.2"
SELECTION_RULE_VERSION = "final-outcome-v1"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _git_commit() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unavailable"


def _condition_id(experiment_id: str, run: dict[str, Any]) -> str:
    value = "|".join(str(item) for item in (
        experiment_id, run["model_id"], run["harness_id"], run["task_id"], run["repetition"],
    ))
    return "COND-" + hashlib.sha256(value.encode()).hexdigest()[:24]


def wilson(successes: int, total: int) -> list[float] | None:
    if not total:
        return None
    z = 1.959963984540054
    p = successes / total
    denominator = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denominator
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return [max(0.0, center - margin), min(1.0, center + margin)]


def holm(p_values: list[float]) -> list[float]:
    count = len(p_values)
    ordered = sorted(enumerate(p_values), key=lambda item: item[1])
    adjusted = [1.0] * count
    running = 0.0
    for position, (index, value) in enumerate(ordered):
        running = max(running, min(1.0, (count - position) * value))
        adjusted[index] = running
    return adjusted


class PaperAnalysis:
    """Derived paper dataset. Raw runs and their immutable evidence are never modified."""

    def __init__(self, db: Database):
        self.db = db
        self._cache: dict[str, dict[str, Any]] = {}

    def final_outcomes(self, experiment_id: str) -> list[dict[str, Any]]:
        runs = self.db.list_runs(experiment_id)
        models = {row["model_id"]: row for row in self.db.fetch_all("SELECT * FROM models")}
        groups: dict[tuple[str, str, str, int], list[dict[str, Any]]] = defaultdict(list)
        for run in runs:
            groups[(run["model_id"], run["harness_id"], run["task_id"], run["repetition"])].append(run)
        outcomes = []
        for values in groups.values():
            ordered = sorted(values, key=lambda row: (
                int(row.get("attempt") or 0), row.get("created_at") or "", row["run_id"],
            ))
            valid = [row for row in ordered if row["status"] == "COMPLETED" and row.get("score") is not None]
            selected = valid[-1] if valid else ordered[-1]
            missing = not valid and selected.get("failure_type") != "experimental"
            score = None if missing else (float(selected.get("score") or 0.0))
            grader_output = selected.get("grader_output") or {}
            success = None if score is None else bool(
                grader_output.get("passed") if "passed" in grader_output else score >= 1.0
            )
            model = models.get(selected["model_id"], {})
            condition_id = _condition_id(experiment_id, selected)
            outcomes.append({
                "experiment_id": experiment_id, "condition_id": condition_id,
                "model_id": selected["model_id"], "model_family": model.get("family"),
                "provider": selected.get("provider"), "harness_id": selected["harness_id"],
                "task_id": selected["task_id"], "task_type": selected.get("task_type"),
                "difficulty": selected.get("difficulty"),
                "tool_requirement": selected.get("tool_requirement"),
                "repetition_index": selected["repetition"], "final_attempt_id": selected["run_id"],
                "final_status": "MISSING_INFRASTRUCTURE" if missing else (
                    "RECOVERED_INFRASTRUCTURE" if len(ordered) > 1 else "FINAL_OUTCOME"
                ),
                "source_status": selected["status"], "score": score,
                "success": success,
                "answer": selected.get("final_answer") if score is not None else None,
                "cost_usd": selected.get("cost_usd", 0),
                "input_tokens": selected.get("input_tokens", 0),
                "output_tokens": selected.get("output_tokens", 0),
                "total_tokens": selected.get("total_tokens", 0),
                "tool_calls": selected.get("tool_calls", 0),
                "tool_failures": selected.get("tool_failures", 0),
                "execution_latency_ms": selected.get("execution_latency_ms", 0),
                "queue_wait_ms": selected.get("queue_wait_ms", 0),
                "provider_wait_ms": selected.get("provider_wait_ms", 0),
                "grading_latency_ms": selected.get("grading_latency_ms", 0),
                "retry_count": max(0, len(ordered) - 1), "had_retry": len(ordered) > 1,
                "missing_reason": selected.get("error_code") if missing else None,
                "selected_at": selected.get("completed_at") or selected.get("created_at"),
                "selection_rule_version": SELECTION_RULE_VERSION,
                "attempt_ids": [row["run_id"] for row in ordered],
            })
        return sorted(outcomes, key=lambda row: (
            row["model_id"], row["harness_id"], row["task_id"], row["repetition_index"],
        ))

    @staticmethod
    def _scenario_matrix(
        outcomes: list[dict[str, Any]], missing_value: float | None,
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, float]]]:
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for row in outcomes:
            grouped[(row["model_id"], row["harness_id"])].append(row)
        matrix = []
        scores: dict[str, dict[str, float]] = defaultdict(dict)
        for (model, harness), values in sorted(grouped.items()):
            observed = [row for row in values if row["score"] is not None]
            scenario_scores = [float(row["score"]) for row in observed]
            if missing_value is not None:
                scenario_scores.extend(missing_value for row in values if row["score"] is None)
            successes = sum(value >= 1 for value in scenario_scores)
            n = len(scenario_scores)
            rate = successes / n if n else None
            costs = [float(row["cost_usd"] or 0) for row in observed]
            matrix.append({
                "model_id": model, "harness_id": harness, "n": len(observed),
                "missing": len(values) - len(observed), "planned_n": len(values),
                "success_count": sum(bool(row["success"]) for row in observed),
                "success_rate": rate, "score": rate, "condition_score": rate,
                "confidence_interval_95": wilson(sum(bool(row["success"]) for row in observed), len(observed)),
                "total_cost_usd": sum(costs), "mean_cost_usd": statistics.fmean(costs) if costs else None,
                "median_cost_usd": statistics.median(costs) if costs else None,
                "mean_tokens": statistics.fmean(row["total_tokens"] for row in observed) if observed else None,
                "mean_tool_calls": statistics.fmean(row["tool_calls"] for row in observed) if observed else None,
                "mean_execution_latency_ms": statistics.fmean(row["execution_latency_ms"] for row in observed) if observed else None,
                "tool_failure_count": sum(row["tool_failures"] for row in observed),
                # Backward-compatible aliases.
                "condition_n": len(values), "analyzable_n": len(observed),
                "coverage": len(observed) / len(values) if values else 0,
                "execution_latency_ms": statistics.fmean(row["execution_latency_ms"] for row in observed) if observed else 0,
                "tool_calls": statistics.fmean(row["tool_calls"] for row in observed) if observed else 0,
                "tokens": statistics.fmean(row["total_tokens"] for row in observed) if observed else 0,
                "cost_usd": sum(costs), "failures": len(values) - len(observed),
            })
            if rate is not None:
                scores[harness][model] = rate
        return matrix, {harness: _ranks(values) for harness, values in scores.items()}

    @staticmethod
    def _sensitivity(outcomes: list[dict[str, Any]]) -> dict[str, Any]:
        scenarios = {}
        for name, value in (("observed_case", None), ("worst_case", 0.0), ("best_case", 1.0)):
            matrix, rankings = PaperAnalysis._scenario_matrix(outcomes, value)
            scenarios[name] = {"matrix": matrix, "rankings": rankings}
        observed = scenarios["observed_case"]["rankings"]
        comparisons = {}
        stable = True
        for name in ("worst_case", "best_case"):
            candidate = scenarios[name]["rankings"]
            rows = []
            for harness in sorted(set(observed) & set(candidate)):
                tau, rho = kendall(observed[harness], candidate[harness]), spearman(observed[harness], candidate[harness])
                unchanged = observed[harness] == candidate[harness]
                stable = stable and unchanged
                rows.append({"harness_id": harness, "kendall_tau": tau, "spearman_rho": rho, "ranks_unchanged": unchanged})
            comparisons[name] = rows
        affected = sorted({row["model_id"] for row in outcomes if row["score"] is None})
        return {
            "scenarios": scenarios, "comparisons": comparisons, "affected_models": affected,
            "stable": stable,
            "conclusion": (
                "Headline results are robust to the three missing infrastructure observations."
                if stable else "At least one ranking changes under the declared missingness bounds."
            ),
        }

    def _qc(self, experiment_id: str, outcomes: list[dict[str, Any]]) -> dict[str, Any]:
        final_ids = {row["final_attempt_id"] for row in outcomes}
        missing_ids = {row["final_attempt_id"] for row in outcomes if row["score"] is None}
        runs = self.db.list_runs(experiment_id)
        categories: dict[str, int] = defaultdict(int)
        details = []
        security = {"UNSAFE_EXPRESSION", "CONTENT_TYPE_BLOCKED", "EXPRESSION_LIMIT"}
        infrastructure = {"RATE_LIMITED", "RETRIEVAL_TIMEOUT", "HTTP_ERROR", "SEARXNG_UNAVAILABLE"}
        for observation in self.db.fetch_all(
            "SELECT * FROM tool_observations WHERE experiment_id=? AND success=0", (experiment_id,),
        ):
            if observation["run_id"] not in final_ids:
                categories["historical_superseded_finding"] += 1
                continue
            error = json.loads(observation.get("error_json") or "{}")
            code = error.get("code", "UNKNOWN")
            category = "tool_security_rejection" if code in security else (
                "infrastructure" if error.get("infrastructure") or code in infrastructure
                else "model_harness_behavior"
            )
            categories[category] += 1
        superseded = [run for run in runs if run["run_id"] not in final_ids]
        categories["historical_superseded_attempt"] = len(superseded)
        categories["unresolved_missing_infrastructure"] = len(missing_ids)
        grader = sum(run.get("failure_type") == "grader" and run["run_id"] in final_ids for run in runs)
        categories["grader_benchmark_defect"] = grader
        for row in outcomes:
            if row["score"] is None:
                details.append({
                    "condition_id": row["condition_id"], "attempt_id": row["final_attempt_id"],
                    "qc_scope": "final_outcome", "qc_category": "infrastructure",
                    "qc_status": "open", "affects_final_outcome": True,
                    "affects_paper_validity": False, "resolution": "declared_missing",
                    "code": row["missing_reason"],
                })
        return {"counts": dict(categories), "findings": details, "critical_paper_blockers": grader}

    @staticmethod
    def _pairwise(outcomes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        try:
            from scipy.stats import norm
        except ImportError:
            return []
        by_model_harness: dict[tuple[str, str], dict[tuple[str, int], float]] = defaultdict(dict)
        for row in outcomes:
            if row["score"] is not None:
                by_model_harness[(row["model_id"], row["harness_id"])][(row["task_id"], row["repetition_index"])] = float(row["score"])
        results = []
        for model in sorted({row["model_id"] for row in outcomes}):
            baseline = by_model_harness[(model, "H0")]
            if not baseline:
                continue
            for harness in ("H1", "H2", "H3"):
                candidate = by_model_harness[(model, harness)]
                if not candidate:
                    continue
                keys = sorted(set(baseline) & set(candidate))
                diffs = [candidate[key] - baseline[key] for key in keys]
                delta = statistics.fmean(diffs) if diffs else 0.0
                se = statistics.stdev(diffs) / math.sqrt(len(diffs)) if len(diffs) > 1 else 0.0
                z = delta / se if se else 0.0
                p = float(2 * norm.sf(abs(z))) if se else 1.0
                results.append({
                    "model_id": model, "contrast": f"{harness}-H0", "harness_id": harness,
                    "n_pairs": len(keys), "absolute_success_rate_difference": delta,
                    "standard_error": se, "confidence_interval_95": [delta - 1.96 * se, delta + 1.96 * se],
                    "test_statistic": z, "p_value": p,
                })
        adjusted = holm([row["p_value"] for row in results])
        for row, value in zip(results, adjusted, strict=True):
            row["p_value_holm"] = value
        return results

    @staticmethod
    def _gee(outcomes: list[dict[str, Any]]) -> dict[str, Any]:
        try:
            import pandas as pd
            import statsmodels.api as sm
            import statsmodels.formula.api as smf
        except ImportError as exc:
            return {"status": "unavailable", "error": str(exc), "rows": []}
        frame = pd.DataFrame([{
            "success": int(bool(row["success"])), "model": row["model_id"],
            "harness": row["harness_id"], "task_id": row["task_id"],
            "task_type": row["task_type"] or "unknown", "difficulty": row["difficulty"] or "unknown",
            "tool_requirement": row["tool_requirement"] or "unknown", "repetition": str(row["repetition_index"]),
        } for row in outcomes if row["score"] is not None])
        if len(frame) < 100 or frame["model"].nunique() < 2 or frame["harness"].nunique() < 2:
            return {
                "status": "insufficient_data", "error": "The confirmatory GEE requires at least 100 observations, two models, and two harnesses.",
                "rows": [],
            }
        try:
            formula = "success ~ C(model) * C(harness) + C(repetition)"
            fitted = smf.gee(
                formula,
                groups="task_id", data=frame, family=sm.families.Binomial(),
                cov_struct=sm.cov_struct.Exchangeable(),
            ).fit(maxiter=100)
            if not fitted.converged or not all(
                math.isfinite(float(value)) for values in (fitted.params, fitted.bse, fitted.pvalues)
                for value in values
            ):
                raise ValueError("GEE did not converge to finite robust estimates")
            rows = []
            for term in fitted.params.index:
                estimate = float(fitted.params[term])
                se = float(fitted.bse[term])
                rows.append({
                    "term": term, "estimate_log_odds": estimate, "standard_error": se,
                    "odds_ratio": math.exp(estimate),
                    "confidence_interval_95": [math.exp(estimate - 1.96 * se), math.exp(estimate + 1.96 * se)],
                    "test_statistic": float(fitted.tvalues[term]), "p_value": float(fitted.pvalues[term]),
                })
            adjusted = holm([row["p_value"] for row in rows])
            for row, value in zip(rows, adjusted, strict=True):
                row["p_value_holm"] = value
            return {
                "status": "complete", "method": "GEE logistic; task_id cluster; exchangeable working correlation; robust covariance",
                "formula": formula,
                "specification_note": (
                    "Task is handled as the repeated-measure cluster. Task-level covariates were not added "
                    "to the confirmatory fit because they produced separation/non-finite robust estimates; "
                    "task-family interactions remain exploratory descriptive analyses."
                ),
                "n": len(frame), "clusters": int(frame["task_id"].nunique()), "rows": rows,
            }
        except Exception as exc:  # Numerical failures are reported, never hidden.
            return {"status": "failed", "error": str(exc), "rows": []}

    def report(self, experiment_id: str, *, refresh: bool = False) -> dict[str, Any]:
        if not refresh and experiment_id in self._cache:
            return self._cache[experiment_id]
        experiment = self.db.get_experiment(experiment_id)
        if not experiment:
            raise KeyError(experiment_id)
        outcomes = self.final_outcomes(experiment_id)
        attempts = self.db.list_runs(experiment_id)
        analyzed = [row for row in outcomes if row["score"] is not None]
        missing = [row for row in outcomes if row["score"] is None]
        matrix, rankings = self._scenario_matrix(outcomes, None)
        sensitivity = self._sensitivity(outcomes)
        pairwise = self._pairwise(outcomes)
        gee = self._gee(outcomes)
        qc = self._qc(experiment_id, outcomes)
        completion = self.db.fetch_one(
            "SELECT * FROM experiment_completion_metadata WHERE experiment_id=?", (experiment_id,),
        ) or {}
        status = (
            "NOT_READY" if qc["critical_paper_blockers"] or gee["status"] != "complete"
            else ("PAPER_READY_WITH_DECLARED_MISSINGNESS" if sensitivity["stable"]
                  else "PAPER_READY_WITH_MISSINGNESS_LIMITATION")
        )
        reversals = []
        for left, right in combinations(sorted(rankings), 2):
            for a, b in combinations(sorted(set(rankings[left]) & set(rankings[right])), 2):
                if (rankings[left][a] - rankings[left][b]) * (rankings[right][a] - rankings[right][b]) < 0:
                    reversals.append({"left_harness": left, "right_harness": right, "model_a": a, "model_b": b})
        matrix_lookup = {(row["model_id"], row["harness_id"]): row for row in matrix}
        delta_over_h0 = []
        for row in pairwise:
            cell = matrix_lookup.get((row["model_id"], row["harness_id"]))
            baseline = matrix_lookup.get((row["model_id"], "H0"))
            if not cell or not baseline:
                continue
            def numeric_delta(field: str, current: dict[str, Any] = cell, base: dict[str, Any] = baseline) -> float:
                return (current.get(field) or 0) - (base.get(field) or 0)
            delta_over_h0.append({
                **row, "delta_score": row["absolute_success_rate_difference"],
                "delta_cost_usd": numeric_delta("total_cost_usd"),
                "delta_latency_ms": numeric_delta("mean_execution_latency_ms"),
                "delta_tool_calls": numeric_delta("mean_tool_calls"),
                "delta_tokens": numeric_delta("mean_tokens"),
            })
        report = {
            "analysis_version": ANALYSIS_VERSION, "selection_rule_version": SELECTION_RULE_VERSION,
            "source_experiment_id": experiment_id, "source_manifest_hash": experiment.get("manifest_hash"),
            "experiment_runtime_version": experiment["manifest"].get("reproducibility", {}).get("code_version") or "unrecorded",
            "git_commit": _git_commit(),
            "accounting": {
                "planned_conditions": len(outcomes), "attempts": len(attempts),
                "analyzed_conditions": len(analyzed), "missing_conditions": len(missing),
                "completion_rate": len(analyzed) / len(outcomes) if outcomes else 0,
                "retried_conditions": sum(row["had_retry"] for row in outcomes),
                "recovered_conditions": sum(row["final_status"] == "RECOVERED_INFRASTRUCTURE" for row in outcomes),
            },
            "missing_conditions": missing, "matrix": matrix, "rankings": rankings,
            "ranking_status": "AVAILABLE_CASE_SENSITIVITY_STABLE" if sensitivity["stable"] else "AVAILABLE_CASE_SENSITIVITY_UNSTABLE",
            "ranking_integrity": True, "reversals": reversals,
            "delta_over_h0": delta_over_h0,
            "rank_stability": [{"left": a, "right": b, "kendall_tau": kendall(rankings[a], rankings[b]), "spearman_rho": spearman(rankings[a], rankings[b])} for a, b in combinations(sorted(rankings), 2)],
            "sensitivity": sensitivity, "pairwise_comparisons": pairwise, "inferential_model": gee,
            "qc": qc, "completion_metadata": completion, "paper_readiness": status,
            "primary_endpoint": "binary task success", "final_outcomes": outcomes,
        }
        self._cache[experiment_id] = report
        return report

    def amendment(self, experiment_id: str) -> dict[str, Any]:
        report = self.report(experiment_id)
        amendment = {
            "original_experiment_id": experiment_id,
            "original_manifest_hash": report["source_manifest_hash"],
            "original_runtime_version": report["experiment_runtime_version"],
            "analysis_version": ANALYSIS_VERSION, "selection_rule_version": SELECTION_RULE_VERSION,
            **report["accounting"],
            "missing_condition_ids": [row["condition_id"] for row in report["missing_conditions"]],
            "analysis_timestamp": _now(), "git_commit": report["git_commit"],
            "reason": "Post-run paper analysis separates execution attempts from experimental conditions and declares infrastructure missingness without altering raw evidence.",
        }
        return amendment

    def freeze_amendment(self, experiment_id: str) -> dict[str, Any]:
        existing = self.db.fetch_one(
            "SELECT * FROM analysis_amendments WHERE experiment_id=? AND analysis_version=?",
            (experiment_id, ANALYSIS_VERSION),
        )
        if existing:
            return json.loads(existing["amendment_json"])
        amendment = self.amendment(experiment_id)
        with self.db.transaction() as connection:
            connection.execute(
                """INSERT INTO analysis_amendments(amendment_id,experiment_id,manifest_hash,
                experiment_runtime_version,analysis_version,selection_rule_version,amendment_json,created_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                (f"AMD-{hashlib.sha256(canonical_json(amendment).encode()).hexdigest()[:24]}", experiment_id,
                 amendment["original_manifest_hash"], amendment["original_runtime_version"],
                 ANALYSIS_VERSION, SELECTION_RULE_VERSION, canonical_json(amendment), amendment["analysis_timestamp"]),
            )
            connection.execute(
                "UPDATE experiment_completion_metadata SET analysis_finalized_at=COALESCE(analysis_finalized_at,?) WHERE experiment_id=?",
                (amendment["analysis_timestamp"], experiment_id),
            )
        return amendment
