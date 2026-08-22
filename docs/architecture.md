# HarnessShift v3 architecture

## Audit and rebuild boundary

The supplied workspace contained only the v3 build specification. There was no legacy source tree, historical database, benchmark corpus, provider adapter, grader, or frontend to migrate. v3 is therefore a clean implementation; no historical artifact was deleted or overwritten.

The system has three strict layers:

1. `backend/engine.py`, `harnesses.py`, `scheduler.py`, `providers.py`, and `tools.py` produce raw observations.
2. `backend/analytics.py` and `exports.py` derive metrics and publication artifacts from stored observations.
3. `frontend/` controls explicit actions and renders API data. It contains no benchmark outcome constants or production fallback metrics.

FastAPI exposes REST and replayable SSE. SQLite provides a zero-setup persistent development database with WAL, foreign keys, migrations, and indexes. Its repository boundary is deliberately narrow so a PostgreSQL repository can replace it for multi-host production deployment. Provider calls are backend-only.

The default provider mode is `disabled`. `mock` must be selected explicitly and is test-only. `live` enables OpenAI/OpenRouter adapters after a successful, current preflight and exact start confirmation.

## Security boundary

Secrets are read only from backend environment variables. They never enter manifests, run records, browser responses, or exports. Calculator and Python use a restricted arithmetic AST. Search discovery uses the configured private SearXNG JSON endpoint without an API key or public-instance fallback. Page retrieval remains separate: it permits public HTTP/HTTPS GET requests only and rejects private, loopback, link-local, metadata, reserved, and non-global destinations on the initial URL and redirects. Local retrieval remains explicitly unavailable and blocks only tasks that require it.
