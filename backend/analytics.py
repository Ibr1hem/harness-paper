from __future__ import annotations

import math
from collections import defaultdict
from itertools import combinations
from typing import Any

from .db import Database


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
    VERSION = "analysis-v3.0"

    def __init__(self, db: Database):
        self.db = db

    def overview(self, experiment_id: str) -> dict[str, Any]:
        runs = self.db.list_runs(experiment_id)
        completed = [run for run in runs if run["status"] == "COMPLETED"]
        qc = [*self.quality_control(runs), *self.control_event_warnings(experiment_id)]
        counts: dict[str, int] = defaultdict(int)
        for run in runs:
            counts[run["status"]] += 1
        if not completed:
            return {
                "empty": True, "message": "No experimental data yet.", "run_counts": dict(counts),
                "matrix": [], "rankings": {}, "stability": [], "reversals": [], "qc": qc,
                "analysis_version": self.VERSION,
            }
        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for run in completed:
            groups[(run["model_id"], run["harness_id"])].append(run)
        matrix = []
        by_harness: dict[str, dict[str, float]] = defaultdict(dict)
        for (model, harness), values in sorted(groups.items()):
            score = sum(value["score"] or 0 for value in values) / len(values)
            cost = sum(value["cost_usd"] for value in values)
            latency = sum(value["execution_latency_ms"] for value in values) / len(values)
            tool_calls = sum(value["tool_calls"] for value in values) / len(values)
            matrix.append({"model_id": model, "harness_id": harness, "score": score, "cost_usd": cost, "execution_latency_ms": latency, "tool_calls": tool_calls, "n": len(values)})
            by_harness[harness][model] = score
        rankings = {harness: _ranks(scores) for harness, scores in by_harness.items()}
        stability, reversals = [], []
        for left, right in combinations(sorted(rankings), 2):
            stability.append({"left": left, "right": right, "kendall_tau": kendall(rankings[left], rankings[right]), "spearman_rho": spearman(rankings[left], rankings[right])})
            common = sorted(set(rankings[left]) & set(rankings[right]))
            for model_a, model_b in combinations(common, 2):
                if (rankings[left][model_a] - rankings[left][model_b]) * (rankings[right][model_a] - rankings[right][model_b]) < 0:
                    reversals.append({"left_harness": left, "right_harness": right, "model_a": model_a, "model_b": model_b})
        return {
            "empty": False, "run_counts": dict(counts), "matrix": matrix, "rankings": rankings,
            "stability": stability, "reversals": reversals, "qc": qc,
            "totals": {"cost_usd": sum(run["cost_usd"] for run in completed), "tokens": sum(run["total_tokens"] for run in completed), "tool_calls": sum(run["tool_calls"] for run in completed)},
            "analysis_version": self.VERSION,
        }

    @staticmethod
    def quality_control(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        warnings = []
        for run in runs:
            if run["status"] == "COMPLETED" and not run.get("final_answer"):
                warnings.append({"run_id": run["run_id"], "code": "EMPTY_FINAL", "severity": "high"})
            if run.get("tool_calls", 0) and run.get("tool_failures", 0) / run["tool_calls"] > 0.5:
                warnings.append({"run_id": run["run_id"], "code": "HIGH_TOOL_FAILURE_RATE", "severity": "medium"})
            if run.get("total_tokens", 0) > 100_000:
                warnings.append({"run_id": run["run_id"], "code": "ABNORMAL_TOKEN_USAGE", "severity": "medium"})
            if run.get("execution_latency_ms", 0) > 300_000:
                warnings.append({"run_id": run["run_id"], "code": "HIGH_LATENCY", "severity": "medium"})
            if run.get("error_code") == "ENGINE_ERROR":
                warnings.append({"run_id": run["run_id"], "code": "INSTRUMENTATION_FAILURE", "severity": "high"})
        return warnings

    def control_event_warnings(self, experiment_id: str) -> list[dict[str, Any]]:
        warning_types = {
            "plan_normalized": ("PLAN_NORMALIZED", "medium"),
            "tool_call_rejected": ("DISALLOWED_TOOL_ATTEMPT", "medium"),
        }
        warnings, seen = [], set()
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
            })
        return warnings
