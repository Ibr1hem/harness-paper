# Experiment runtime

The safe sequence is Configure → Lock → Preflight → Confirm Start → Observe → Analyze → Export.

A locked experiment stores a canonical JSON manifest and SHA-256 fingerprint. The database trigger rejects later manifest changes. Matrix rows are generated once, reproducibly shuffled with the recorded seed, and persist independently of the UI. On backend restart, interrupted work returns to `QUEUED` and the experiment becomes `PAUSED`; the researcher must explicitly resume it.

Pause stops new dispatch while active calls finish. Resume reopens dispatch. Stop cancels queued work without deleting completed evidence. Retry Failed creates new rows linked through `parent_run_id`; originals remain unchanged.

Budget checks reserve worst-case request cost before dispatch. Provider and global caps include committed in-flight cost. A rejected reservation produces `BUDGET_BLOCKED`. Queue, provider, execution, tool, grading, and total wall times are stored separately.

## Enabling a real smoke run

1. Copy `.env.example`, set `OPENAI_API_KEY`, `OPENROUTER_API_KEY`, and `HARNESSHIFT_PROVIDER_MODE=live`, then load those variables into the backend process.
2. Enter and verify input/output pricing for every selected exact model ID.
3. Configure realistic provider/model concurrency, RPS/RPM/TPM, cooldown, retry, and budget caps. No limits are guessed.
4. Start the API, create a named engineering-smoke experiment, lock it, and run preflight.
5. Resolve every failed check. Confirm Start in the UI only when all checks pass.

The implementation never schedules an experiment at startup.

Setup / Providers does not contact providers automatically. Its explicit catalog check uses model-list endpoints. `Run Diagnostic` requires confirmation and stores one `DIAGNOSTIC` record outside research analytics.
