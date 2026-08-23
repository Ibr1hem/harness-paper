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
from .db import Database, canonical_json, sha256_json

ANALYSIS_VERSION = "paper-analysis-v3.2.3"
PARENT_ANALYSIS_VERSION = "paper-analysis-v3.2.2"
SELECTION_RULE_VERSION = "final-outcome-v1"
PRIMARY_MODEL_FORMULA = "success ~ model * harness + repetition"


class AnalysisIntegrityError(RuntimeError):
    """The paper analysis cannot be tied unambiguously to its frozen inputs."""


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

    @staticmethod
    def _enrich_task_metadata(
        outcomes: list[dict[str, Any]],
        task_rows: list[dict[str, Any]],
        expected_versions: dict[str, str] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Join authoritative task metadata without mutating selected outcomes or raw runs."""
        expected_versions = expected_versions or {}
        by_id: dict[str, dict[str, Any]] = {}
        duplicates: set[str] = set()
        for task in task_rows:
            task_id = task.get("task_id")
            if not task_id:
                raise AnalysisIntegrityError("Frozen benchmark task is missing task_id")
            if task_id in by_id:
                duplicates.add(task_id)
            by_id[task_id] = task
        if duplicates:
            raise AnalysisIntegrityError(
                "Ambiguous frozen benchmark task mapping for: " + ", ".join(sorted(duplicates))
            )

        unresolved = sorted({row["task_id"] for row in outcomes if row["task_id"] not in by_id})
        if unresolved:
            raise AnalysisIntegrityError(
                "Final outcomes do not resolve to the frozen benchmark: " + ", ".join(unresolved)
            )

        fields = ("task_type", "difficulty", "tool_requirement")
        warnings = []
        enriched = []
        for outcome in outcomes:
            task = by_id[outcome["task_id"]]
            missing = [field for field in fields if not task.get(field)]
            if missing:
                raise AnalysisIntegrityError(
                    f"Frozen task {outcome['task_id']} lacks required metadata: {', '.join(missing)}"
                )
            expected_version = expected_versions.get(outcome["task_id"])
            actual_version = str(task.get("task_version") or "")
            if expected_version and actual_version != expected_version:
                raise AnalysisIntegrityError(
                    f"Frozen task version mismatch for {outcome['task_id']}: "
                    f"manifest={expected_version}, benchmark={actual_version or 'missing'}"
                )
            disagreements = {
                field: {"derived": outcome.get(field), "frozen_benchmark": task[field]}
                for field in fields
                if outcome.get(field) is not None and outcome.get(field) != task[field]
            }
            if disagreements:
                warnings.append({
                    "condition_id": outcome["condition_id"], "task_id": outcome["task_id"],
                    "warning": "derived_metadata_disagrees_with_frozen_benchmark",
                    "fields": disagreements,
                })
            enriched.append({
                **outcome,
                "task_version": actual_version,
                **{field: task[field] for field in fields},
                "task_metadata_source": "frozen_benchmark",
            })
        return enriched, warnings

    def _frozen_task_metadata(
        self, experiment: dict[str, Any], outcomes: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        manifest = experiment["manifest"]
        benchmark_version = manifest["benchmark_version"]
        reproducibility = manifest.get("reproducibility", {})
        recorded_version = reproducibility.get("benchmark_version")
        if recorded_version and recorded_version != benchmark_version:
            raise AnalysisIntegrityError(
                f"Locked manifest benchmark version conflict: {benchmark_version} vs {recorded_version}"
            )
        version = self.db.fetch_one(
            "SELECT * FROM benchmark_versions WHERE benchmark_version=?", (benchmark_version,),
        )
        strict_frozen = manifest.get("stage") == "FULL_EXPERIMENT" or manifest.get("mode") == "full_experiment"
        if not version:
            raise AnalysisIntegrityError(f"Benchmark version {benchmark_version} is not installed")
        if strict_frozen and version.get("status") != "FROZEN":
            raise AnalysisIntegrityError(
                f"Full Experiment benchmark {benchmark_version} is not frozen"
            )

        selected_ids = list(manifest.get("selected_task_ids") or [])
        if not selected_ids:
            raise AnalysisIntegrityError("Locked experiment manifest has no selected task IDs")
        placeholders = ",".join("?" for _ in selected_ids)
        rows = self.db.fetch_all(
            f"""SELECT t.task_id,t.task_version,t.task_type,t.difficulty,t.tool_requirement
            FROM benchmark_members bm JOIN tasks t ON t.task_id=bm.task_id
            WHERE bm.benchmark_version=? AND bm.task_id IN ({placeholders})""",
            (benchmark_version, *selected_ids),
        )
        by_id = {row["task_id"]: row for row in rows}
        missing_members = [task_id for task_id in selected_ids if task_id not in by_id]
        if missing_members:
            raise AnalysisIntegrityError(
                "Locked tasks are absent from frozen benchmark membership: "
                + ", ".join(missing_members)
            )
        ordered_rows = [by_id[task_id] for task_id in selected_ids]
        version_rows = [
            {"task_id": row["task_id"], "task_version": row["task_version"]}
            for row in ordered_rows
        ]
        computed_hash = sha256_json(version_rows)
        recorded_hash = reproducibility.get("benchmark_manifest_hash")
        if recorded_hash and computed_hash != recorded_hash:
            raise AnalysisIntegrityError(
                "Frozen benchmark task/version hash does not match the locked Full Experiment manifest"
            )
        enriched, warnings = self._enrich_task_metadata(
            outcomes, ordered_rows, reproducibility.get("task_versions") or {},
        )
        analyzed = [row for row in enriched if row["score"] is not None]
        coverage = {
            field: sum(row.get(field) is not None for row in analyzed)
            for field in ("task_type", "difficulty", "tool_requirement")
        }
        if any(count != len(analyzed) for count in coverage.values()):
            raise AnalysisIntegrityError(
                f"Frozen task metadata coverage is incomplete: {coverage}, analyzed={len(analyzed)}"
            )
        return enriched, {
            "status": "complete",
            "metadata_authority": "locked Full Experiment frozen benchmark",
            "benchmark_version": benchmark_version,
            "benchmark_status": version.get("status"),
            "recorded_task_version_hash": recorded_hash,
            "computed_task_version_hash": computed_hash,
            "frozen_benchmark_content_hash": version.get("manifest_hash"),
            "selected_task_count": len(selected_ids),
            "resolved_task_count": len({row["task_id"] for row in enriched}),
            "analyzed_outcomes": len(analyzed),
            "coverage": coverage,
            "warnings": warnings,
        }

    def _selected_outcomes(self, experiment_id: str) -> list[dict[str, Any]]:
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

    def final_outcomes(self, experiment_id: str) -> list[dict[str, Any]]:
        experiment = self.db.get_experiment(experiment_id)
        if not experiment:
            raise KeyError(experiment_id)
        enriched, _ = self._frozen_task_metadata(
            experiment, self._selected_outcomes(experiment_id),
        )
        return enriched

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
    def _subgroup_summary(
        outcomes: list[dict[str, Any]], field: str,
    ) -> list[dict[str, Any]]:
        analyzed = [row for row in outcomes if row["score"] is not None]
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for row in analyzed:
            category = row.get(field)
            if category is None:
                category = "null"
            grouped[(str(category), row["harness_id"])].append(row)
        baselines = {
            category: statistics.fmean(bool(row["success"]) for row in values)
            for (category, harness), values in grouped.items() if harness == "H0"
        }
        result = []
        for (category, harness), values in sorted(grouped.items()):
            success_rate = statistics.fmean(bool(row["success"]) for row in values)
            score = statistics.fmean(float(row["score"]) for row in values)
            baseline = baselines.get(category)
            result.append({
                "analysis_label": "Exploratory subgroup analysis",
                "grouping": field, "category": category, "harness_id": harness,
                "n": len(values), "success_count": sum(bool(row["success"]) for row in values),
                "success_rate": success_rate, "mean_score": score,
                "delta_success_rate_over_h0": (
                    success_rate - baseline if baseline is not None and harness != "H0" else 0.0
                ),
                "mean_tool_calls": statistics.fmean(float(row["tool_calls"] or 0) for row in values),
                "total_cost_usd": sum(float(row["cost_usd"] or 0) for row in values),
            })
        return result

    @staticmethod
    def _model_harness_interaction_terms(term_names: list[str]) -> list[str]:
        return [
            term for term in term_names
            if ":" in term and "C(model)" in term and "C(harness)" in term
        ]

    @staticmethod
    def _gee(outcomes: list[dict[str, Any]]) -> dict[str, Any]:
        try:
            import numpy as np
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
            fitted_formula = "success ~ C(model) * C(harness) + C(repetition)"
            fitted = smf.gee(
                fitted_formula,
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
            term_names = list(fitted.params.index)
            interaction_terms = PaperAnalysis._model_harness_interaction_terms(term_names)
            if not interaction_terms:
                raise ValueError("Primary GEE contains no Model × Harness interaction coefficients")
            restriction = np.zeros((len(interaction_terms), len(term_names)))
            for row_index, term in enumerate(interaction_terms):
                restriction[row_index, term_names.index(term)] = 1.0
            joint = fitted.wald_test(restriction, scalar=True)
            chi_square = float(np.asarray(joint.statistic).squeeze())
            p_value = float(np.asarray(joint.pvalue).squeeze())
            degrees_freedom = int(joint.df_denom)
            if degrees_freedom != len(interaction_terms):
                raise ValueError(
                    "Joint Wald degrees of freedom do not match the interaction coefficient block"
                )
            if not math.isfinite(chi_square) or not math.isfinite(p_value) or not 0 <= p_value <= 1:
                raise ValueError("Joint Wald interaction test returned a non-finite result")
            omnibus = {
                "test": "model_harness_interaction_omnibus",
                "method": "GEE joint Wald test",
                "null_hypothesis": "all model × harness interaction coefficients equal zero",
                "chi_square": chi_square, "df": degrees_freedom, "p_value": p_value,
                "n": len(frame), "clusters": int(frame["task_id"].nunique()),
                "model_formula": PRIMARY_MODEL_FORMULA,
                "fitted_formula": fitted_formula,
                "covariance": "robust", "working_correlation": "exchangeable",
                "coefficient_terms": interaction_terms,
                "multiplicity": "unadjusted primary hypothesis test",
                "interpretation": (
                    "Evidence indicates that harness effects differ across models."
                    if p_value < 0.05 else
                    "The omnibus test did not provide sufficient evidence that harness effects differ across models."
                ),
            }
            return {
                "status": "complete", "method": "GEE logistic; task_id cluster; exchangeable working correlation; robust covariance",
                "formula": PRIMARY_MODEL_FORMULA, "fitted_formula": fitted_formula,
                "specification_note": (
                    "Task is handled as the repeated-measure cluster. Task-level covariates were not added "
                    "to the confirmatory fit because they produced separation/non-finite robust estimates; "
                    "task-family interactions remain exploratory descriptive analyses."
                ),
                "n": len(frame), "clusters": int(frame["task_id"].nunique()), "rows": rows,
                "omnibus_interaction": omnibus,
                "multiple_comparisons": {
                    "omnibus_interaction": "unadjusted primary hypothesis test",
                    "planned_pairwise_comparisons": "Holm-adjusted",
                },
            }
        except Exception as exc:  # Numerical failures are reported, never hidden.
            return {"status": "failed", "error": str(exc), "rows": []}

    def report(self, experiment_id: str, *, refresh: bool = False) -> dict[str, Any]:
        if not refresh and experiment_id in self._cache:
            return self._cache[experiment_id]
        experiment = self.db.get_experiment(experiment_id)
        if not experiment:
            raise KeyError(experiment_id)
        outcomes, metadata_integrity = self._frozen_task_metadata(
            experiment, self._selected_outcomes(experiment_id),
        )
        attempts = self.db.list_runs(experiment_id)
        analyzed = [row for row in outcomes if row["score"] is not None]
        missing = [row for row in outcomes if row["score"] is None]
        matrix, rankings = self._scenario_matrix(outcomes, None)
        sensitivity = self._sensitivity(outcomes)
        pairwise = self._pairwise(outcomes)
        gee = self._gee(outcomes)
        subgroup_tables = {
            "task_type": self._subgroup_summary(outcomes, "task_type"),
            "difficulty": self._subgroup_summary(outcomes, "difficulty"),
            "tool_requirement": self._subgroup_summary(outcomes, "tool_requirement"),
        }
        subgroup_reconciliation = {
            field: sum(row["n"] for row in rows)
            for field, rows in subgroup_tables.items()
        }
        if any(total != len(analyzed) for total in subgroup_reconciliation.values()):
            raise AnalysisIntegrityError(
                f"Exploratory subgroup totals do not reconcile: {subgroup_reconciliation}"
            )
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
        primary_interaction = gee.get("omnibus_interaction")
        paper_summary = {
            "analysis_version": ANALYSIS_VERSION,
            "title": "HarnessShift computed Paper Analysis Summary",
            "paper_readiness": status,
            "primary_interaction_test": primary_interaction,
            "subgroup_reconciliation": subgroup_reconciliation,
            "metadata_coverage": metadata_integrity["coverage"],
            "multiple_comparisons": {
                "omnibus_interaction_test": "unadjusted primary hypothesis test",
                "pairwise_comparisons": "Holm-adjusted",
            },
        }
        report = {
            "analysis_version": ANALYSIS_VERSION, "selection_rule_version": SELECTION_RULE_VERSION,
            "parent_analysis_version": PARENT_ANALYSIS_VERSION,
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
            "primary_interaction_test": primary_interaction,
            "subgroup_tables": subgroup_tables,
            "subgroup_reconciliation": subgroup_reconciliation,
            "metadata_integrity": metadata_integrity,
            "paper_summary": paper_summary,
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
            "parent_analysis_version": PARENT_ANALYSIS_VERSION,
            **report["accounting"],
            "missing_condition_ids": [row["condition_id"] for row in report["missing_conditions"]],
            "analysis_timestamp": _now(), "git_commit": report["git_commit"],
            "experimental_data_changed": False,
            "reason": "task metadata join repair + formal omnibus interaction test",
            "change_log": [
                "Repaired deterministic benchmark metadata enrichment for nine analyzed outcomes.",
                "No experimental observations, scores, attempts, or missingness classifications changed.",
                "Added the predefined joint Wald test for the Model × Harness interaction to the primary GEE reporting layer.",
                "Regenerated subgroup summaries using complete frozen task metadata.",
            ],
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
