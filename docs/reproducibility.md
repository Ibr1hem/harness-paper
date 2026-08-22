# Reproducibility and evidence

Locking captures code version, git hash (or an explicit unavailable marker), benchmark/task hashes and versions, harness/prompt versions, exact model/provider IDs, generation limits, random seed, concurrency/rate configuration, deterministic grader versions, pricing snapshot, and non-secret environment metadata.

Events, tool observations, and decision-log entries are append-only at the database level. A completed run preserves normalized task input, provider metadata, observable model output, operational plan, tool evidence, draft, verification, final answer, grader input/output, usage, cost, latency, error, and retry lineage. Analytics can be regenerated without provider calls.

The reproducibility ZIP contains the manifest, metadata, CSV and JSONL runs, raw semantic events, derived metrics, selected task records, frozen pricing, decisions, and an audit README. No API secrets are serialized.

