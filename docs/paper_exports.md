# Paper exports

The Paper pages operate only on stored completed observations. With no data they show `No experimental data yet.`

Raw run data exports as CSV, JSON, and JSONL. Model × Harness tables export as CSV, JSON, Markdown, and booktabs-style LaTeX. The heatmap exports as vector SVG/PDF and PNG; request `dpi=300` for paper raster output. Install `pip install -e ".[figures]"` for figure rendering.

Figure metadata includes experiment ID and manifest fingerprint. The reproducibility package is the preferred paper archive because it binds raw observations, metrics, benchmark/task definitions, decisions, pricing, and manifest.

