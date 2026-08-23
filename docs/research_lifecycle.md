# Research lifecycle

HarnessShift treats research as four explicit, non-overlapping stages:

1. **PILOT_0** — the completed 200-condition engineering smoke run. It remains visible but is excluded from research and paper defaults.
2. **PILOT_1** — 10 models × H0–H3 × 15 pre-registered tasks × one repetition = 600 conditions. Results are exploratory.
3. **PILOT_2** — the frozen ten-task coverage subset from Pilot 1, repeated twice = 800 conditions. Raw repetition indices start at one and remain unaveraged in storage.
4. **FULL_EXPERIMENT** — 10 models × H0–H3 × the frozen 72-task Benchmark v2 × three repetitions = 8,640 conditions. This is the only primary paper dataset.

The Research Progress API and page derive state from persisted experiments, terminal matrix conditions, task validation, benchmark membership, QC, and explicit stage decisions. A bounded experimental failure is a terminal research outcome, not missing work. Configuration, infrastructure, and grader failures reduce integrity coverage and block downstream ranking claims. Retry lineage remains visible, but a locked experiment cannot be retried after its harness or tool runtime version changes.

## Gates

Pilot 1 is loadable only when all 15 selected research tasks validate and the exact ten-model registry is enabled. Pilot 2 requires completed Pilot 1, an operationally clean Pilot 1 review, and a frozen ten-task subset. Researchers may explicitly skip Pilot 2 only after Pilot 1; the reason is written to the append-only Decision Log.

Pilot score matrices use an integrity-aware condition score: deterministic scores from completed answers plus zero-valued bounded experimental failures. Configuration, infrastructure, and grader failures are excluded from model scoring and reduce cell coverage. Rankings, correlations, reversals, and research-signal claims are suppressed unless every model Ã— harness cell has full integrity coverage. Complete-case score remains available separately as `score_given_completion` for diagnosis only.

The Full Experiment additionally requires Pilot 2 completion or an explicit skip, 72 valid Benchmark v2 tasks, a frozen benchmark, complete model pricing, researcher-confirmed OpenAI/OpenRouter/global caps, and a successful live preflight. Lock captures model IDs, harness and grader versions, task versions, Git commit, pricing, provider scheduling, SearXNG configuration, and seeded randomization. Start then requires the distinct `START FULL PAPER EXPERIMENT` confirmation.

## Benchmark versions

The original 800-run Pilot 1 remains frozen as `v2-pilot1-1`. The reduced pilot is a new frozen membership version, `v2-pilot1-2`; its replication subset is `v2-pilot2-2`. The paper target is `v2`, currently a draft populated with validated research tasks. `Freeze Benchmark` is rejected until exactly 72 valid members exist. Once frozen, database triggers reject task or membership edits. Changes must be made in a new version such as `v2.1`.

## Exports

Every package records experiment, stage, benchmark version, manifest hash, generation time, and whether the source is primary. Pilot packages and paper views are labeled `PILOT / EXPLORATORY — NOT PRIMARY PAPER RESULT`. Completed Full Experiment data becomes the default active paper source and is labeled `PRIMARY PAPER DATASET`.
