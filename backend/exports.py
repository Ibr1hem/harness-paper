from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .analytics import AnalysisEngine
from .db import Database, canonical_json

SAFE_RUN_FIELDS = [
    "run_id", "experiment_id", "model_id", "provider", "harness_id", "task_id", "repetition",
    "execution_order", "status", "failure_type", "error_code", "score", "input_tokens", "output_tokens",
    "total_tokens", "tool_calls", "tool_failures", "cost_usd", "queue_wait_ms", "provider_wait_ms",
    "execution_latency_ms", "tool_latency_ms", "grading_latency_ms", "total_wall_time_ms", "created_at",
    "started_at", "completed_at", "parent_run_id",
]


class ExportService:
    def __init__(self, db: Database, analysis: AnalysisEngine, root: Path):
        self.db, self.analysis, self.root = db, analysis, root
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

    def runs(self, experiment_id: str, format_name: str) -> tuple[bytes, str]:
        rows = [{key: run.get(key) for key in SAFE_RUN_FIELDS} for run in self.db.list_runs(experiment_id)]
        if format_name == "csv":
            return self._csv(rows).encode(), "text/csv"
        if format_name == "jsonl":
            return ("\n".join(canonical_json(row) for row in rows) + ("\n" if rows else "")).encode(), "application/x-ndjson"
        return json.dumps(rows, indent=2).encode(), "application/json"

    def table(self, experiment_id: str, format_name: str) -> tuple[bytes, str]:
        rows = self.analysis.overview(experiment_id)["matrix"]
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

    def package(self, experiment_id: str) -> Path:
        experiment = self.db.get_experiment(experiment_id)
        if not experiment:
            raise KeyError(experiment_id)
        analysis = self.analysis.overview(experiment_id)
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
            archive.writestr("benchmark/tasks.json", json.dumps(tasks, indent=2))
            archive.writestr("decision_log/entries.json", json.dumps(decisions, indent=2))
            archive.writestr("pricing/snapshot.json", json.dumps(experiment["manifest"].get("reproducibility", {}).get("pricing_snapshot", {}), indent=2))
            archive.writestr("README.md", f"# HarnessShift experiment {experiment_id}\n\nManifest SHA256: `{experiment['manifest_hash']}`\n\nGenerated {datetime.now(UTC).isoformat()}. No API secrets are included.\n")
        return output

    def figure(self, experiment_id: str, format_name: str, dpi: int = 150) -> tuple[bytes, str]:
        data = self.analysis.overview(experiment_id)
        if data["empty"]:
            raise ValueError("No experimental data yet.")
        try:
            import matplotlib.pyplot as plt
        except ImportError as exc:
            raise RuntimeError("Install the 'figures' dependency to export figures") from exc
        models = sorted({row["model_id"] for row in data["matrix"]})
        harnesses = [item for item in ("H0", "H1", "H2", "H3") if any(row["harness_id"] == item for row in data["matrix"])]
        lookup = {(row["model_id"], row["harness_id"]): row for row in data["matrix"]}
        values = [[lookup.get((model, harness), {}).get("score", float("nan")) for harness in harnesses] for model in models]
        figure, axis = plt.subplots(figsize=(9, max(3.5, len(models) * 0.55)), constrained_layout=True)
        color_map = plt.get_cmap("viridis").copy()
        color_map.set_bad(color="#293132")
        image = axis.imshow(values, vmin=0, vmax=1, cmap=color_map, aspect="auto")
        harness_names = {"H0": "Direct", "H1": "Tools", "H2": "Plan + Tools", "H3": "Verify + Tools"}
        axis.set_xticks(range(len(harnesses)), [f"{item}\n{harness_names[item]}" for item in harnesses])
        axis.set_yticks(range(len(models)), models)
        axis.set_title("Model × Harness Performance\nMean deterministic grader score; higher is better", pad=12)
        axis.set_xlabel("Cell label: mean score (n = completed observations)")
        for model_index, model in enumerate(models):
            for harness_index, harness in enumerate(harnesses):
                row = lookup.get((model, harness))
                if row is None:
                    axis.text(harness_index, model_index, "—\nNo data", ha="center", va="center", color="white", fontsize=7)
                    continue
                score = row["score"]
                text_color = "#111111" if score >= 0.68 else "white"
                axis.text(harness_index, model_index, f"{score:.3f}\n(n={row['n']})", ha="center", va="center", color=text_color, fontsize=7, fontweight="bold")
        colorbar = figure.colorbar(image, ax=axis, label="Mean score")
        colorbar.set_ticks([0, .25, .5, .75, 1])
        colorbar.set_ticklabels(["0.00 none passed", "0.25 low", "0.50 mixed", "0.75 strong", "1.00 all passed"])
        buffer = io.BytesIO()
        figure.savefig(buffer, format=format_name, dpi=dpi, metadata={"Title": f"{experiment_id} Model x Harness", "Subject": f"manifest={self.db.get_experiment(experiment_id)['manifest_hash']}"})  # type: ignore[index]
        plt.close(figure)
        media = {"svg": "image/svg+xml", "png": "image/png", "pdf": "application/pdf"}[format_name]
        return buffer.getvalue(), media
