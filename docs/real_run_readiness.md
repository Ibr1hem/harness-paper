# Real-run readiness

OpenAI uses the Responses API and OpenRouter uses chat completions behind one normalized provider interface. Catalog/model checks are explicit and non-inference. Exact model IDs are mandatory; returned substitutions are rejected.

Pilot 0 loads ten frozen models, H0–H3, five fixture tasks, and one repetition: 200 conditions. Conservative application defaults are global concurrency 3, OpenAI 1, OpenRouter 2, three tool calls, four iterations, and three retrieved pages. They remain editable and are not provider-limit claims.

Configure or acknowledge pricing provenance and positive provider/global caps before lock. Lock freezes pricing and configuration. Post-lock preflight validates the Git commit, credentials, exact models, task-aware tools, harnesses, benchmark, scheduler, and budgets. Start stays disabled until it passes.

Search discovery uses a self-hosted SearXNG JSON endpoint with bounded, sanitized results. Page retrieval remains separate and GET-only with DNS/IP SSRF checks, redirect, timeout, content-type, byte, page-count, and text bounds. Python is arithmetic-only, not host execution.

Restart never resumes paid work: active work returns to queued state, the experiment becomes paused, reservations are reconciled, and explicit Resume is required.
