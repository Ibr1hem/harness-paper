# HarnessShift v3

HarnessShift is a bounded, reproducible research console for measuring how four inference harnesses change model performance, cost, latency, tool use, failure behaviour, and rankings.

The repository intentionally contains no measured results. Development and tests use explicitly labelled mock providers; real provider dispatch is disabled unless `HARNESSHIFT_PROVIDER_MODE=live` is configured.

## Quick start

```powershell
python -m pip install -e ".[dev]"
python -m backend.app
```

In another terminal:

```powershell
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`. The API is at `http://localhost:8000`.

See [docs/architecture.md](docs/architecture.md), [docs/experiment_runtime.md](docs/experiment_runtime.md), and [docs/research_lifecycle.md](docs/research_lifecycle.md) before enabling live providers.
