# Paper exports

The Paper pages operate only on stored completed observations. With no data they show `No experimental data yet.`

Raw run data exports as CSV, JSON, and JSONL. Model × Harness tables export as CSV, JSON, Markdown, and booktabs-style LaTeX. The heatmap exports as vector SVG/PDF and PNG; request `dpi=300` for paper raster output. Install `pip install -e ".[figures]"` for figure rendering.

Figure metadata includes experiment ID and manifest fingerprint. The reproducibility package is the preferred paper archive because it binds raw observations, metrics, benchmark/task definitions, decisions, pricing, and manifest.

## Paper analysis v3.2.3

The v3.2.3 analysis revision deterministically joins every selected final outcome to the exact frozen benchmark referenced by the locked experiment manifest. Task type, difficulty, and tool requirement always come from that frozen task definition; missing, ambiguous, version-mismatched, or hash-mismatched joins stop analysis with an integrity error.

The primary task-clustered logistic GEE remains `success ~ model * harness + repetition`, using an exchangeable working correlation and robust covariance. Its complete Model × Harness interaction coefficient block is reported as one predefined, unadjusted joint Wald test. Planned pairwise comparisons retain Holm adjustment. Task-type, difficulty, and tool-requirement tables are explicitly exploratory.
