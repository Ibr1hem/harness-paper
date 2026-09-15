from __future__ import annotations

import csv
import io
import json
import statistics
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .analytics import AnalysisEngine
from .db import Database, canonical_json
from .paper import ANALYSIS_VERSION, PaperAnalysis
from .stages import infer_stage

SAFE_RUN_FIELDS = [
    "run_id", "experiment_id", "model_id", "provider", "harness_id", "task_id", "repetition",
    "execution_order", "status", "failure_type", "error_code", "score", "input_tokens", "output_tokens",
    "total_tokens", "tool_calls", "tool_failures", "cost_usd", "queue_wait_ms", "provider_wait_ms",
    "execution_latency_ms", "tool_latency_ms", "grading_latency_ms", "total_wall_time_ms", "created_at",
    "started_at", "completed_at", "parent_run_id", "stage", "task_type", "difficulty",
    "tool_requirement",
]


class ExportService:
    def __init__(self, db: Database, analysis: AnalysisEngine, root: Path):
        self.db, self.analysis, self.root = db, analysis, root
        self.paper = PaperAnalysis(db)
        root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _csv(rows: list[dict[str, Any]], fields: list[str] | None = None) -> str:
        if not rows:
            return ""
        fields = fields or list(rows[0])
        output = io.StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        return output.getvalue()

    @staticmethod
    def _figure_save_metadata(format_name: str, title: str, subject: str) -> dict[str, str]:
        if format_name == "pdf":
            return {"Title": title, "Subject": subject}
        return {"Title": title, "Description": subject}

    def runs(self, experiment_id: str, format_name: str) -> tuple[bytes, str]:
        rows = [{key: run.get(key) for key in SAFE_RUN_FIELDS} for run in self.db.list_runs(experiment_id)]
        if format_name == "csv":
            return self._csv(rows).encode(), "text/csv"
        if format_name == "jsonl":
            return ("\n".join(canonical_json(row) for row in rows) + ("\n" if rows else "")).encode(), "application/x-ndjson"
        return json.dumps(rows, indent=2).encode(), "application/json"

    def paper_tables(self, experiment_id: str) -> dict[str, list[dict[str, Any]]]:
        report = self.paper.report(experiment_id)
        accounting = report["accounting"]
        omnibus = report.get("primary_interaction_test")
        inferential_rows = []
        if omnibus:
            inferential_rows.append({
                "record_type": "omnibus",
                "term": "Model × Harness interaction — omnibus",
                "test": omnibus["test"], "method": omnibus["method"],
                "chi_square": omnibus["chi_square"], "df": omnibus["df"],
                "estimate_log_odds": None, "standard_error": None, "odds_ratio": None,
                "confidence_interval_95": None, "test_statistic": omnibus["chi_square"],
                "p_value": omnibus["p_value"], "p_value_holm": None,
                "n": omnibus["n"], "clusters": omnibus["clusters"],
                "multiplicity": omnibus["multiplicity"],
            })
        inferential_rows.extend({
            "record_type": "coefficient", "term": row["term"], "test": None,
            "method": "GEE coefficient Wald test", "chi_square": None, "df": None,
            "estimate_log_odds": row["estimate_log_odds"],
            "standard_error": row["standard_error"], "odds_ratio": row["odds_ratio"],
            "confidence_interval_95": row["confidence_interval_95"],
            "test_statistic": row["test_statistic"], "p_value": row["p_value"],
            "p_value_holm": row["p_value_holm"],
            "n": report["inferential_model"].get("n"),
            "clusters": report["inferential_model"].get("clusters"),
            "multiplicity": "coefficient table; Holm values retained",
        } for row in report["inferential_model"].get("rows", []))
        ranking_rows = [
            {"harness_id": harness, "rank": rank, "model_id": model,
             **next(row for row in report["matrix"] if row["model_id"] == model and row["harness_id"] == harness)}
            for harness, ranks in report["rankings"].items() for model, rank in sorted(ranks.items(), key=lambda item: item[1])
        ]
        sensitivity_rows = []
        for scenario, value in report["sensitivity"]["scenarios"].items():
            for row in value["matrix"]:
                sensitivity_rows.append({"scenario": scenario, **row})
        repetition: dict[tuple[int, str], list[float]] = {}
        for row in report["final_outcomes"]:
            if row["score"] is not None:
                repetition.setdefault((row["repetition_index"], row["harness_id"]), []).append(row["score"])
        repetition_rows = [
            {"repetition": key[0], "harness_id": key[1], "n": len(values),
             "success_rate": statistics.fmean(values)}
            for key, values in sorted(repetition.items())
        ]
        return {
            "experiment-completion": [{**accounting, "completion_percentage": accounting["completion_rate"] * 100}],
            "model-harness-performance": report["matrix"],
            "harness-delta": report["delta_over_h0"],
            "model-ranking": ranking_rows,
            "cost-efficiency": report["matrix"],
            "tool-failure-behavior": [{"category": key, "count": value} for key, value in report["qc"]["counts"].items()],
            "inferential-model": inferential_rows,
            "pairwise-comparisons": report["pairwise_comparisons"],
            "missingness-sensitivity": sensitivity_rows,
            "repetition-stability": repetition_rows,
            "task-type-analysis": report["subgroup_tables"]["task_type"],
            "difficulty-analysis": report["subgroup_tables"]["difficulty"],
            "tool-requirement-analysis": report["subgroup_tables"]["tool_requirement"],
        }

    @staticmethod
    def paper_summary_markdown(report: dict[str, Any]) -> str:
        test = report.get("primary_interaction_test")
        if not test:
            interaction = "Primary interaction test was unavailable."
        else:
            interaction = f"""## Primary interaction test

- Test: {test['test']}
- χ²({test['df']}): {test['chi_square']:.6g}
- p-value: {test['p_value']:.6g}
- N: {test['n']:,}
- Task clusters: {test['clusters']}
- Interpretation: {test['interpretation']}
"""
        reconciliation = report["subgroup_reconciliation"]
        return f"""# HarnessShift Paper Analysis Summary

Analysis revision: {report['analysis_version']}

Primary analyzed N: {report['accounting']['analyzed_conditions']:,}

{interaction}
## Multiple comparisons

- Omnibus interaction test: unadjusted primary hypothesis test
- Pairwise comparisons: Holm-adjusted

## Exploratory subgroup reconciliation

- Task type: {reconciliation['task_type']:,}
- Difficulty: {reconciliation['difficulty']:,}
- Tool requirement: {reconciliation['tool_requirement']:,}
"""

    def table(
        self, experiment_id: str, format_name: str, table_name: str = "model-harness-performance",
    ) -> tuple[bytes, str]:
        if not any(row["score"] is not None for row in self.paper.final_outcomes(experiment_id)):
            rows = []
        else:
            rows = self.paper_tables(experiment_id).get(table_name)
        if rows is None:
            raise KeyError(table_name)
        if format_name == "csv":
            return self._csv(rows).encode(), "text/csv"
        if format_name == "markdown":
            if not rows:
                return b"No experimental data yet.\n", "text/markdown"
            fields = list(rows[0])
            lines = ["| " + " | ".join(fields) + " |", "| " + " | ".join("---" for _ in fields) + " |"]
            lines.extend("| " + " | ".join(str(row[field]) for field in fields) + " |" for row in rows)
            return ("\n".join(lines) + "\n").encode(), "text/markdown"
        if format_name == "latex":
            if not rows:
                return b"% No experimental data yet.\n", "application/x-latex"
            fields = list(rows[0])
            def escaped(value: Any) -> str:
                return str(value).replace("_", "\\_")
            body = " \\\\\n".join(" & ".join(escaped(row[field]) for field in fields) for row in rows)
            source = "\\begin{tabular}{" + "l" * len(fields) + "}\n\\toprule\n" + " & ".join(escaped(field) for field in fields) + " \\\\\n\\midrule\n" + body + " \\\\\n\\bottomrule\n\\end{tabular}\n"
            return source.encode(), "application/x-latex"
        return json.dumps(rows, indent=2).encode(), "application/json"

    def figure_data(self, experiment_id: str, figure_name: str) -> list[dict[str, Any]]:
        tables = self.paper_tables(experiment_id)
        mapping = {
            "model-harness-heatmap": "model-harness-performance",
            "harness-delta": "harness-delta", "ranking-by-harness": "model-ranking",
            "cost-vs-performance": "cost-efficiency", "tool-usage": "model-harness-performance",
            "execution-latency": "model-harness-performance",
            "failure-tool-behavior": "tool-failure-behavior",
            "repetition-stability": "repetition-stability",
        }
        if figure_name not in mapping:
            raise KeyError(figure_name)
        return tables[mapping[figure_name]]

    def figure_metadata(self, experiment_id: str, figure_name: str) -> dict[str, Any]:
        report = self.paper.report(experiment_id)
        experiment = self.db.get_experiment(experiment_id) or {}
        return {
            "figure_name": figure_name, "experiment_id": experiment_id,
            "source_manifest_hash": experiment.get("manifest_hash"), "paper_analysis_version": ANALYSIS_VERSION,
            "n_planned": report["accounting"]["planned_conditions"],
            "n_analyzed": report["accounting"]["analyzed_conditions"],
            "n_missing": report["accounting"]["missing_conditions"],
            "primary_metric": "binary task success", "filters": {"stage": "FULL_EXPERIMENT"},
            "analysis_method": "available-case with worst/best missingness sensitivity",
            "generated_at": datetime.now(UTC).isoformat(), "git_commit": report["git_commit"],
        }

    def package(self, experiment_id: str) -> Path:
        experiment = self.db.get_experiment(experiment_id)
        if not experiment:
            raise KeyError(experiment_id)
        analysis = self.analysis.overview(experiment_id)
        paper = self.paper.report(experiment_id)
        amendment = self.paper.freeze_amendment(experiment_id)
        amendment_rows = self.db.fetch_all(
            "SELECT * FROM analysis_amendments WHERE experiment_id=? ORDER BY created_at", (experiment_id,),
        )
        source_metadata = self.source_metadata(experiment)
        runs_csv, _ = self.runs(experiment_id, "csv")
        runs_jsonl, _ = self.runs(experiment_id, "jsonl")
        events = self.db.events(experiment_id)
        decisions = self.db.fetch_all("SELECT * FROM decision_log WHERE experiment_id=? ORDER BY created_at", (experiment_id,))
        tasks = self.db.fetch_all("SELECT * FROM tasks WHERE task_id IN (SELECT DISTINCT task_id FROM runs WHERE experiment_id=?)", (experiment_id,))
        output = self.root / f"{experiment_id}-reproducibility.zip"
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(experiment["manifest"], indent=2))
            archive.writestr("experiment_metadata.json", json.dumps({key: value for key, value in experiment.items() if key != "manifest"}, indent=2))
            archive.writestr("runs.csv", runs_csv)
            archive.writestr("runs.jsonl", runs_jsonl)
            archive.writestr("raw/events.jsonl", "\n".join(canonical_json(event) for event in events))
            archive.writestr("metrics/overview.json", json.dumps(analysis, indent=2))
            archive.writestr("paper/analysis_amendment.json", json.dumps(amendment, indent=2))
            archive.writestr("paper/analysis_amendments.json", json.dumps([
                {**{key: value for key, value in row.items() if key != "amendment_json"},
                 "amendment": json.loads(row["amendment_json"])}
                for row in amendment_rows
            ], indent=2))
            archive.writestr("paper/final_outcomes.jsonl", "\n".join(canonical_json(row) for row in paper["final_outcomes"]))
            archive.writestr("paper/analyzed_outcomes.jsonl", "\n".join(
                canonical_json(row) for row in paper["final_outcomes"] if row["score"] is not None
            ))
            archive.writestr("paper/missing_conditions.json", json.dumps(paper["missing_conditions"], indent=2))
            archive.writestr("paper/retry_lineage.json", json.dumps([
                {"condition_id": row["condition_id"], "attempt_ids": row["attempt_ids"], "selected_attempt_id": row["final_attempt_id"]}
                for row in paper["final_outcomes"] if row["had_retry"]
            ], indent=2))
            archive.writestr("paper/qc_classification.json", json.dumps(paper["qc"], indent=2))
            archive.writestr("paper/sensitivity.json", json.dumps(paper["sensitivity"], indent=2))
            archive.writestr("paper/inferential_model.json", json.dumps(paper["inferential_model"], indent=2))
            archive.writestr("paper/omnibus_interaction.json", json.dumps(paper["primary_interaction_test"], indent=2))
            archive.writestr("paper/task_metadata_integrity.json", json.dumps(paper["metadata_integrity"], indent=2))
            archive.writestr("paper/analysis_summary.json", json.dumps(paper["paper_summary"], indent=2))
            archive.writestr("paper/analysis_summary.md", self.paper_summary_markdown(paper))
            archive.writestr("paper/analysis_revision.json", json.dumps({
                "analysis_version": paper["analysis_version"],
                "parent_analysis_version": paper["parent_analysis_version"],
                "source_experiment_id": paper["source_experiment_id"],
                "source_manifest_hash": paper["source_manifest_hash"],
                "git_commit": paper["git_commit"],
                "reason": "task metadata join repair + formal omnibus interaction test",
                "experimental_data_changed": False,
            }, indent=2))
            for table_name in self.paper_tables(experiment_id):
                for format_name, extension in (("csv", "csv"), ("json", "json"), ("markdown", "md"), ("latex", "tex")):
                    archive.writestr(
                        f"paper/tables/{table_name}.{extension}",
                        self.table(experiment_id, format_name, table_name)[0],
                    )
            if any(row["score"] is not None for row in paper["final_outcomes"]):
                for figure_name in (
                    "model-harness-heatmap", "harness-delta", "ranking-by-harness",
                    "cost-vs-performance", "tool-usage", "execution-latency",
                    "failure-tool-behavior", "repetition-stability",
                ):
                    archive.writestr(
                        f"paper/figures/{figure_name}.svg",
                        self.figure(experiment_id, "svg", 150, figure_name)[0],
                    )
                    archive.writestr(
                        f"paper/figures/{figure_name}.metadata.json",
                        json.dumps(self.figure_metadata(experiment_id, figure_name), indent=2),
                    )
            archive.writestr("research_source_metadata.json", json.dumps(source_metadata, indent=2))
            archive.writestr("benchmark/tasks.json", json.dumps(tasks, indent=2))
            archive.writestr("decision_log/entries.json", json.dumps(decisions, indent=2))
            archive.writestr("pricing/snapshot.json", json.dumps(experiment["manifest"].get("reproducibility", {}).get("pricing_snapshot", {}), indent=2))
            accounting = paper["accounting"]
            archive.writestr("README.md", f"""# HarnessShift experiment {experiment_id}

{source_metadata['result_label']}

Manifest SHA256: `{experiment['manifest_hash']}`

## Sample accounting

- {accounting['planned_conditions']:,} planned conditions
- {accounting['analyzed_conditions']:,} analyzable selected final outcomes
- {accounting['missing_conditions']:,} infrastructure-missing outcomes
- {accounting['attempts']:,} execution attempts
- {accounting['retried_conditions']:,} conditions with retry history

Retries are immutable attempt history, not independent observations. The primary paper N is {accounting['analyzed_conditions']:,}.

Generated {source_metadata['generated_at']}. No API secrets are included.
""")
        return output

    def paper_bundle(
        self, experiment_id: str, sections: set[str], figure_format: str = "png",
    ) -> bytes:
        experiment = self.db.get_experiment(experiment_id)
        if not experiment:
            raise KeyError(experiment_id)
        report = self.paper.report(experiment_id)
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("README.md", self._paper_bundle_readme(report, sections, figure_format))
            if "final_dataset" in sections:
                archive.writestr("data/final_outcomes.jsonl", "\n".join(
                    canonical_json(row) for row in report["final_outcomes"]
                ))
                archive.writestr("data/analyzed_outcomes.jsonl", "\n".join(
                    canonical_json(row) for row in report["final_outcomes"] if row["score"] is not None
                ))
                archive.writestr("data/missing_conditions.json", json.dumps(report["missing_conditions"], indent=2))
            if "raw_attempts" in sections:
                archive.writestr("raw/attempts.csv", self.runs(experiment_id, "csv")[0])
                archive.writestr("raw/attempts.jsonl", self.runs(experiment_id, "jsonl")[0])
                archive.writestr("raw/events.jsonl", "\n".join(
                    canonical_json(row) for row in self.db.events(experiment_id)
                ))
            if "tables" in sections:
                for table_name in self.paper_tables(experiment_id):
                    for format_name, extension in (
                        ("csv", "csv"), ("json", "json"),
                        ("markdown", "md"), ("latex", "tex"),
                    ):
                        archive.writestr(
                            f"tables/{table_name}.{extension}",
                            self.table(experiment_id, format_name, table_name)[0],
                        )
            if "figures" in sections:
                for figure_name in self.paper_figure_names():
                    archive.writestr(
                        f"figures/{figure_name}.{figure_format}",
                        self.figure(experiment_id, figure_format, 300, figure_name)[0],
                    )
                    archive.writestr(
                        f"figures/{figure_name}.metadata.json",
                        json.dumps(self.figure_metadata(experiment_id, figure_name), indent=2),
                    )
            if "statistics" in sections:
                archive.writestr("analysis/inferential_model.json", json.dumps(report["inferential_model"], indent=2))
                archive.writestr("analysis/pairwise_comparisons.json", json.dumps(report["pairwise_comparisons"], indent=2))
                archive.writestr("analysis/missingness_sensitivity.json", json.dumps(report["sensitivity"], indent=2))
            if "qc" in sections:
                archive.writestr("analysis/qc.json", json.dumps(report["qc"], indent=2))
            if "provenance" in sections:
                archive.writestr("provenance/original_manifest.json", json.dumps(experiment["manifest"], indent=2))
                archive.writestr("provenance/source_metadata.json", json.dumps(self.source_metadata(experiment), indent=2))
                amendments = self.db.fetch_all(
                    "SELECT * FROM analysis_amendments WHERE experiment_id=? ORDER BY created_at",
                    (experiment_id,),
                )
                archive.writestr("provenance/analysis_amendments.json", json.dumps([
                    {**{key: value for key, value in row.items() if key != "amendment_json"},
                     "amendment": json.loads(row["amendment_json"])}
                    for row in amendments
                ], indent=2))
        return output.getvalue()

    @staticmethod
    def paper_figure_names() -> tuple[str, ...]:
        return (
            "model-harness-heatmap", "harness-delta", "ranking-by-harness",
            "cost-vs-performance", "tool-usage", "execution-latency",
            "failure-tool-behavior", "repetition-stability",
        )

    @staticmethod
    def _paper_bundle_readme(
        report: dict[str, Any], sections: set[str], figure_format: str,
    ) -> str:
        accounting = report["accounting"]
        return f"""# HarnessShift paper export

Analysis: {report['analysis_version']}

- Planned conditions: {accounting['planned_conditions']:,}
- Analyzed outcomes: {accounting['analyzed_conditions']:,}
- Missing infrastructure outcomes: {accounting['missing_conditions']:,}
- Execution attempts: {accounting['attempts']:,}

Attempts are provenance, not independent observations.

Included sections: {', '.join(sorted(sections)) or 'none'}
Figure format: {figure_format}
"""

    def paper_overview_png(self, experiment_id: str, dpi: int = 150) -> bytes:
        from PIL import Image, ImageDraw

        rendered = []
        for name in self.paper_figure_names():
            content, _ = self.figure(experiment_id, "png", dpi, name)
            image = Image.open(io.BytesIO(content)).convert("RGB")
            image.thumbnail((1400, 900))
            rendered.append((name, image.copy()))
        margin, title_height, label_height = 40, 90, 40
        cell_width = max(image.width for _, image in rendered) + margin * 2
        cell_height = max(image.height for _, image in rendered) + label_height + margin
        canvas = Image.new("RGB", (cell_width * 2, title_height + cell_height * 4), "white")
        draw = ImageDraw.Draw(canvas)
        report = self.paper.report(experiment_id)
        draw.text((margin, 25), (
            f"HarnessShift Paper Figures | {report['analysis_version']} | "
            f"N={report['accounting']['analyzed_conditions']:,} | "
            f"Missing={report['accounting']['missing_conditions']}"
        ), fill="black")
        for index, (name, image) in enumerate(rendered):
            column, row = index % 2, index // 2
            x, y = column * cell_width + margin, title_height + row * cell_height
            draw.text((x, y), name.replace("-", " ").title(), fill="black")
            canvas.paste(image, (x, y + label_height))
        output = io.BytesIO()
        canvas.save(output, format="PNG", dpi=(dpi, dpi), optimize=True)
        return output.getvalue()

    @staticmethod
    def source_metadata(experiment: dict[str, Any]) -> dict[str, Any]:
        stage = infer_stage(experiment) or "UNSPECIFIED"
        primary = stage == "FULL_EXPERIMENT"
        return {
            "experiment": experiment["experiment_id"], "stage": stage,
            "benchmark_version": experiment["benchmark_version"],
            "manifest_hash": experiment.get("manifest_hash"),
            "generated_at": datetime.now(UTC).isoformat(),
            "primary_paper_dataset": primary,
            "result_label": "PRIMARY PAPER DATASET" if primary else "PILOT / EXPLORATORY — NOT PRIMARY PAPER RESULT",
        }

    def figure(
        self, experiment_id: str, format_name: str, dpi: int = 150,
        figure_name: str = "model-harness-heatmap",
    ) -> tuple[bytes, str]:
        report = self.paper.report(experiment_id)
        if not report["final_outcomes"]:
            raise ValueError("No experimental data yet.")
        try:
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
        except ImportError as exc:
            raise RuntimeError("Install the 'figures' dependency to export figures") from exc
        data = report["matrix"]
        models = sorted({row["model_id"] for row in data})
        harnesses = [item for item in ("H0", "H1", "H2", "H3") if any(row["harness_id"] == item for row in data)]
        lookup = {(row["model_id"], row["harness_id"]): row for row in data}
        values = [[lookup.get((model, harness), {}).get("score") if lookup.get((model, harness), {}).get("score") is not None else float("nan") for harness in harnesses] for model in models]
        figure, axis = plt.subplots(figsize=(10, max(4, len(models) * 0.55)), constrained_layout=True)
        if figure_name != "model-harness-heatmap":
            axis.clear()
            if figure_name == "harness-delta":
                for harness, marker in zip(("H1", "H2", "H3"), ("o", "s", "^"), strict=True):
                    rows = [row for row in report["delta_over_h0"] if row["harness_id"] == harness]
                    axis.plot(range(len(rows)), [row["delta_score"] for row in rows], marker=marker, label=harness)
                axis.axhline(0, color="black", linewidth=.8); axis.set_xticks(range(len(models)), models, rotation=45, ha="right"); axis.legend(); axis.set_ylabel("Success-rate difference vs H0")
            elif figure_name == "ranking-by-harness":
                ranked_harnesses = [item for item in harnesses if item in report["rankings"]]
                for model in models:
                    values_for_model = [report["rankings"][h].get(model) for h in ranked_harnesses]
                    if values_for_model and all(value is not None for value in values_for_model):
                        axis.plot(ranked_harnesses, values_for_model, marker="o", label=model)
                axis.invert_yaxis(); axis.set_ylabel("Rank (1 is best)")
                if ranked_harnesses:
                    axis.legend(fontsize=6, ncol=2)
                else:
                    axis.text(.5, .5, "No analyzable ranking data", ha="center", va="center", transform=axis.transAxes)
            elif figure_name == "cost-vs-performance":
                for row in data:
                    axis.scatter(row["mean_cost_usd"], row["success_rate"], label=f"{row['model_id']} {row['harness_id']}")
                axis.set_xlabel("Mean cost per condition (USD)"); axis.set_ylabel("Success rate")
            elif figure_name in {"tool-usage", "execution-latency"}:
                field = "mean_tool_calls" if figure_name == "tool-usage" else "mean_execution_latency_ms"
                for index, harness in enumerate(harnesses):
                    rows = [lookup[(model, harness)][field] for model in models]
                    axis.bar([x + index * .2 for x in range(len(models))], rows, width=.2, label=harness)
                axis.set_xticks([x + .3 for x in range(len(models))], models, rotation=45, ha="right"); axis.legend(); axis.set_ylabel(field.replace("_", " "))
            elif figure_name == "failure-tool-behavior":
                rows = self.figure_data(experiment_id, figure_name)
                axis.bar([row["category"] for row in rows], [row["count"] for row in rows]); axis.tick_params(axis="x", rotation=35); axis.set_ylabel("Count")
            elif figure_name == "repetition-stability":
                rows = self.figure_data(experiment_id, figure_name)
                for harness in harnesses:
                    subset = [row for row in rows if row["harness_id"] == harness]
                    axis.plot([row["repetition"] for row in subset], [row["success_rate"] for row in subset], marker="o", label=harness)
                axis.set_xticks([1, 2, 3]); axis.set_ylabel("Success rate"); axis.legend()
            axis.set_title(figure_name.replace("-", " ").title())
            buffer = io.BytesIO()
            metadata = self.figure_metadata(experiment_id, figure_name)
            figure.savefig(
                buffer, format=format_name, dpi=dpi,
                metadata=self._figure_save_metadata(format_name, figure_name, canonical_json(metadata)),
            )
            plt.close(figure)
            media = {"svg": "image/svg+xml", "png": "image/png", "pdf": "application/pdf"}[format_name]
            return buffer.getvalue(), media
        color_map = plt.get_cmap("viridis").with_extremes(bad="#293132")
        image = axis.imshow(values, vmin=0, vmax=1, cmap=color_map, aspect="auto")
        harness_names = {"H0": "Direct", "H1": "Tools", "H2": "Plan + Tools", "H3": "Verify + Tools"}
        axis.set_xticks(range(len(harnesses)), [f"{item}\n{harness_names[item]}" for item in harnesses])
        axis.set_yticks(range(len(models)), models)
        axis.set_title("Model × Harness Performance\nIntegrity-aware condition score; higher is better", pad=12)
        axis.set_xlabel("Cell label: condition score (analyzable / total conditions)")
        for model_index, model in enumerate(models):
            for harness_index, harness in enumerate(harnesses):
                row = lookup.get((model, harness))
                if row is None or row["score"] is None:
                    axis.text(harness_index, model_index, "—\nNo data", ha="center", va="center", color="white", fontsize=7)
                    continue
                score = row["score"]
                text_color = "#111111" if score >= 0.68 else "white"
                axis.text(harness_index, model_index, f"{score:.3f}\n({row['analyzable_n']}/{row['condition_n']})", ha="center", va="center", color=text_color, fontsize=7, fontweight="bold")
        colorbar = figure.colorbar(image, ax=axis, label="Condition score")
        colorbar.set_ticks([0, .25, .5, .75, 1])
        colorbar.set_ticklabels(["0.00 none passed", "0.25 low", "0.50 mixed", "0.75 strong", "1.00 all passed"])
        buffer = io.BytesIO()
        experiment = self.db.get_experiment(experiment_id)
        source = self.source_metadata(experiment)  # type: ignore[arg-type]
        title = f"{experiment_id} Model x Harness"
        figure.savefig(
            buffer, format=format_name, dpi=dpi,
            metadata=self._figure_save_metadata(format_name, title, canonical_json(source)),
        )
        plt.close(figure)
        media = {"svg": "image/svg+xml", "png": "image/png", "pdf": "application/pdf"}[format_name]
        return buffer.getvalue(), media
