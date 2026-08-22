# HarnessShift v3 — Codex Build Specification

You are working inside the existing **HarnessShift** research repository.

Your task is to build a **new, clean HarnessShift v3 research console** using the current system only as a reference implementation and source of proven components.

This is a rebuild, not another patch cycle.

Do **not** blindly modify the current architecture in place. First inspect the existing repository, identify reusable logic, preserve historical data and useful modules, and then build the new system with a deliberately cleaner architecture.

The product should feel like a serious research instrument:

> **One button to run. One screen to watch. One place to analyze. One click to export paper-ready evidence.**

The system studies how different bounded inference harnesses affect LLM performance, efficiency, failure behavior, tool use, and model ranking.

---

# 1. Research Objective

HarnessShift investigates:

> **How do bounded tool-use and inference orchestration strategies affect the performance, efficiency, failure behavior, and apparent ranking of large language models across generative-AI tasks?**

The central experimental factors are:

\[
Model
\]

\[
Harness
\]

\[
TaskType
\]

with primary interest in:

\[
Model \times Harness
\]

and secondary interest in:

\[
Model \times Harness \times TaskType
\]

A central research question is whether the apparent ordering of models changes when the surrounding inference harness changes.

Example:

```text
Direct:
Model A > Model B > Model C

Plan + Tools:
Model B > Model C > Model A
```

This is a ranking reversal and should be detectable automatically.

The system is **not** intended to evaluate autonomous CRM agents or open-ended business workflows.

---

# 2. Scope

HarnessShift v3 should evaluate **bounded tool-augmented GenAI**.

A normal run should look approximately like:

```text
User Task
   ↓
Model
   ↓
Inference Harness
   ↓
Optional bounded read-only tools
   ├── Browser / Web Search
   ├── Page Retrieval
   ├── Calculator
   ├── Python / Code Execution
   └── Local Retrieval
   ↓
Final Answer
   ↓
Deterministic Evaluation
```

The model's objective is to answer a question or generate an output.

It is **not** supposed to:

- manage a CRM
- send messages
- make purchases
- modify accounts
- mutate databases
- perform open-ended autonomous work
- run indefinitely
- create uncontrolled ReAct loops
- persist autonomous memory between tasks
- take external side-effecting actions

All tools used by the experimental models must be **read-only**.

---

# 3. Rebuild Strategy

Use the current HarnessShift codebase as a **reference implementation**, not as the final architecture.

Before coding:

1. Inspect the entire relevant repository.
2. Identify what is already correct and reusable.
3. Identify legacy assumptions that should not survive into v3.
4. Preserve historical research data.
5. Preserve proven graders, model-provider adapters, trace concepts, ranking analysis, cost accounting, task schemas, and other reliable modules where they are clean enough to reuse.
6. Build the new research console as a clean implementation.

Do not delete the old system before v3 passes validation.

Where practical, keep v3 separated clearly enough that it can be validated without breaking historical functionality.

Prefer a clean module boundary such as:

```text
backend/
frontend/
research/
benchmark/
docs/
scripts/
exports/
```

Adapt to the existing repository if there is already a sensible structure.

---

# 4. Core Design Principle

The new system must cleanly separate three layers:

## Experimental Engine

Responsible only for producing raw experimental observations.

## Analysis Engine

Responsible only for calculating metrics, statistics, rankings, summaries, and paper data from stored observations.

## UI

Responsible only for displaying actual stored data and controlling explicit user actions.

The UI must never invent research metrics.

There must be:

- no fake production metrics
- no demo fallback values in research pages
- no hard-coded benchmark outcomes
- no fabricated charts
- no manually altered rankings

If there is no experimental data, show a proper empty state:

> No experimental data yet.

---

# 5. Harness Conditions

Implement exactly four primary bounded inference conditions.

Use stable IDs and human-readable labels.

---

## H0 — Direct

Baseline GenAI generation.

```text
Task
 ↓
Model
 ↓
Final Answer
```

Rules:

- no tools
- one main generation path
- no explicit planning stage
- no verification stage
- no reflection loop

Purpose:

Measure baseline model capability.

---

## H1 — Tool-Enabled

The model may use the allowed read-only tools when it decides they are useful.

```text
Task
 ↓
Model
 ↓
Optional Tool Call
 ↓
Tool Result
 ↓
Final Answer
```

Rules:

- tool usage optional
- bounded tool calls
- bounded iterations
- no explicit planning stage
- no infinite ReAct loop
- final answer required

Purpose:

Measure the value of straightforward external tool access.

---

## H2 — Plan + Tools

The system performs a bounded operational planning stage before tool use.

```text
Task
 ↓
Operational Plan
 ↓
Tool Selection
 ↓
Bounded Tool Execution
 ↓
Synthesis
 ↓
Final Answer
```

Do not expose or require private chain-of-thought.

Use a concise structured operational plan such as:

```json
{
  "needs_external_information": true,
  "information_needed": [
    "..."
  ],
  "planned_tools": [
    "browser"
  ],
  "answer_strategy": "..."
}
```

Purpose:

Measure whether explicit orchestration improves tool selection and final performance.

---

## H3 — Verify + Tools

The system performs initial generation/research followed by one bounded verification/revision stage.

```text
Task
 ↓
Initial Research / Tool Use
 ↓
Draft
 ↓
Verification
 ↓
Optional Corrective Tool Use
 ↓
Revision
 ↓
Final Answer
```

Verification should check for:

- unsupported factual claims
- missing requirements
- calculation mistakes
- conflicting evidence
- incomplete answers
- invalid formatting

Rules:

- no infinite self-reflection loop
- one bounded verification phase unless explicitly configured otherwise
- final answer required

Purpose:

Measure whether verification-oriented orchestration is worth its additional inference cost.

---

# 6. Harness Limits

Every harness must enforce configurable limits.

At minimum:

```text
max_tool_calls
max_iterations
max_output_tokens
max_total_tokens
timeout_seconds
```

The system must never allow uncontrolled execution.

When a limit is reached, the run must terminate gracefully with a clear run status or proceed to the required final-answer stage if safe and defined.

Limits must be recorded in the experiment manifest.

---

# 7. Tools

The default research tools should be read-only.

Support the existing implementations where available:

- Browser / Web Search
- Webpage Retrieval
- Calculator
- Python / Code Execution
- Local Retrieval / Document Search

Do not introduce unnecessary tools.

Every tool must have:

- stable tool ID
- input schema
- output schema
- timeout
- structured errors
- trace events
- execution latency
- tool success/failure status

Tool results must be stored as raw research evidence.

Side-effecting tools must not be available to experimental models.

---

# 8. Model Registry

Build a first-class **Model Registry**.

All research models should be configured before experiments begin.

Each model record should support:

```text
provider
model_id
display_name
family
generation
input_price_per_1m
output_price_per_1m
tool_support
context_limit
enabled
notes
```

Never expose API keys in the frontend.

Never silently substitute a different model if the requested model is unavailable.

If a model is unavailable, record:

```text
MODEL_UNAVAILABLE
```

and report it clearly.

---

# 9. Frozen Model Set

The currently selected research set consists of 10 models across five families, with a previous/newer comparison pair in each family.

Use the exact frozen model IDs already present in the repository if they differ from this specification.

Do not guess or silently rewrite IDs.

The intended set is:

## OpenAI

Previous:

```text
gpt-5.4-nano-2026-03-17
```

New:

```text
gpt-5.6-luna
```

## Qwen via OpenRouter

Previous:

```text
qwen/qwen3.5-flash-02-23
```

New:

```text
qwen/qwen3.7-flash
```

## Gemini via OpenRouter

Previous:

```text
google/gemini-2.5-flash-lite
```

New:

```text
google/gemini-3.1-flash-lite
```

## Mistral via OpenRouter

Previous:

```text
mistralai/mistral-small-3.2-24b-instruct
```

New:

```text
mistralai/mistral-small-2603
```

## DeepSeek via OpenRouter

Previous:

```text
deepseek/deepseek-chat-v3-0324
```

New:

```text
deepseek/deepseek-v3.2
```

Important:

- perform availability preflight before any real experiment
- if one of these IDs does not exist in the actual current configuration, do not invent a replacement
- surface the mismatch and block the run until the model configuration is explicitly corrected
- keep model configuration editable before experiment lock
- freeze model configuration after experiment lock

---

# 10. Provider Configuration

Initially support:

- OpenAI
- OpenRouter

The provider layer must be isolated from harness logic.

Design providers behind a clean adapter interface.

A provider adapter should handle:

- API request
- response normalization
- token accounting
- provider metadata
- tool-call normalization
- rate-limit signals
- transient errors
- permanent errors
- pricing metadata where applicable

Future providers should be addable without rewriting the experiment runner.

---

# 11. Provider Rate Limiting

This is a core system requirement.

Different providers and models may impose:

- requests per second
- requests per minute
- tokens per minute
- concurrent request limits
- provider-specific cooldowns
- model-specific limits

Build a dedicated **Provider Scheduler / Rate-Limit Manager**.

The experiment runner should enqueue work.

The scheduler decides when each run may execute.

Conceptually:

```text
Experiment
   ↓
Run Queue
   ↓
Provider Scheduler
   ├── OpenAI Queue
   └── OpenRouter Queue
          ├── Qwen
          ├── Gemini
          ├── Mistral
          └── DeepSeek
```

Each provider/model configuration should support:

```text
max_concurrency
requests_per_second
requests_per_minute
tokens_per_minute
cooldown_seconds
```

Do not hard-code guessed limits.

Limits should be configurable.

---

# 12. Rate-Limit Behavior

A rate-limit event is **not a model benchmark failure**.

If the provider returns a temporary rate-limit signal such as HTTP 429:

```text
RUNNING
  ↓
RATE_LIMITED
  ↓
COOLDOWN
  ↓
RETRY_WAIT
  ↓
RUNNING
```

The event must be logged separately.

It must not count as a model failure unless the provider cannot execute the condition after the configured infrastructure retry policy is exhausted.

Prefer provider `Retry-After` headers when available.

Otherwise use exponential backoff with jitter:

\[
delay_n =
\min(base \times 2^n,\ maxDelay) + jitter
\]

Do not cause synchronized retry storms.

---

# 13. Retry Taxonomy

Differentiate infrastructure retries from experimental retries.

## Automatically retryable infrastructure errors

Examples:

- 429
- 502
- 503
- 504
- temporary connection failure
- short provider timeout
- transient provider capacity error

Use limited retries with recorded backoff events.

## Experimental failures

Do not automatically hide these:

- malformed task response
- invalid structured output
- tool limit exceeded
- context limit exceeded
- model refused required output where refusal is part of model behavior
- invalid calculation
- unsupported final answer
- harness execution error caused by model output

These remain benchmark observations.

## Permanent configuration problems

Examples:

- invalid API key
- model unavailable
- invalid model ID
- unsupported tool interface

Block or fail clearly.

Never silently substitute another provider/model.

---

# 14. Queue and Concurrency

Support:

```text
global_concurrency
provider_concurrency
model_concurrency
```

One provider being rate-limited must not freeze unrelated providers.

For example:

```text
OpenAI running
Qwen waiting for rate window
Gemini running
Mistral queued
DeepSeek provider cooldown
```

The UI should show this in real time.

---

# 15. Adaptive Concurrency

For pilot runs, optionally support adaptive concurrency.

Example behavior:

```text
2 → 3 → 4
```

when capacity is healthy.

If repeated rate limits occur:

```text
4 → 3 → 2
```

However:

- adaptive concurrency must be optional
- all changes must be logged
- final paper experiments should allow concurrency to be frozen for reproducibility

---

# 16. Latency Accounting

Separate:

```text
queue_wait_ms
provider_wait_ms
execution_latency_ms
tool_latency_ms
grading_latency_ms
total_wall_time_ms
```

Do not treat queue wait and rate-limit cooldown as pure model inference latency.

For paper analysis, allow latency metrics to use clearly defined components.

---

# 17. Experiment Designer

Create a visual experiment-design page.

The user should be able to configure:

```text
experiment_name
benchmark_version
selected_models
selected_harnesses
selected_tasks
task_filters
repetitions
temperature
seed where supported
max_output_tokens
max_total_tokens
max_tool_calls
max_iterations
timeout
global_concurrency
provider concurrency
rate-limit policy
provider budget caps
overall budget cap
```

Before execution, show the complete experiment matrix.

Example:

\[
10\ Models
\times
4\ Harnesses
\times
20\ Tasks
\times
3\ Repetitions
=
2400\ Runs
\]

Display:

- planned runs
- estimated requests
- estimated tokens if possible
- estimated OpenAI cost
- estimated OpenRouter cost
- overall estimated cost
- configured hard spending cap

---

# 18. Experiment Lock

Add a **Lock Experiment** action.

Before lock:

- configuration is editable

After lock:

- experiment manifest becomes immutable
- model set cannot change
- harness set cannot change
- benchmark/task selection cannot change
- core generation settings cannot change
- tool policy cannot change

To change the configuration, clone/create a new experiment.

This protects reproducibility.

---

# 19. One-Button Experiment Execution

The user should be able to start the complete matrix with one button:

```text
▶ Run Full Experiment
```

Do not require manually running each model.

Before execution, show a confirmation modal.

Example:

```text
START EXPERIMENT?

Experiment: Pilot 0

Models:            10
Harnesses:          4
Tasks:              5
Repetitions:        1

Planned runs:      200

Estimated OpenAI cost:      $...
Estimated OpenRouter cost:  $...
Hard budget cap:            $...

[Cancel] [Start Experiment]
```

Only after explicit user confirmation should real provider calls begin.

---

# 20. Experiment Controls

Provide:

```text
Pause
Resume
Stop
Retry Failed
```

Behavior:

## Pause

- do not dispatch new runs
- allow currently active requests to finish safely

## Resume

- continue queued runs

## Stop

- stop scheduling new provider work
- preserve completed observations
- preserve experiment history

## Retry Failed

- retry only eligible failed runs
- never overwrite the original failed observation
- store retry lineage

A browser refresh or frontend restart must not lose experiment state.

---

# 21. Run State Machine

Each condition run should have explicit states.

Suggested states:

```text
QUEUED
WAITING_FOR_CAPACITY
RUNNING
PLANNING
TOOL_EXECUTION
DRAFTING
VERIFYING
FINALIZING
GRADING
COMPLETED
```

Possible alternative/terminal states:

```text
RATE_LIMITED
RETRY_WAIT
FAILED
TIMEOUT
BUDGET_BLOCKED
MODEL_UNAVAILABLE
CANCELLED
INVALID_CONFIG
```

Use only states that are useful in the implementation, but keep them explicit and inspectable.

---

# 22. Live Experiment Dashboard

This is a major requirement.

The user must visually see the experiment happening.

The main experiment screen should display:

```text
Experiment status
Total runs
Completed runs
Running runs
Failed runs
Queued runs
Remaining runs
Overall progress
Elapsed time
Current actual cost
Budget remaining
Provider status
```

Example concept:

```text
EXPERIMENT #001

Models        10 / 10
Harnesses      4 / 4
Tasks          5 / 5
Repetitions    1

Total runs:       200
Completed:        117
Running:            6
Failed:             3
Remaining:          74

██████████████░░░░░░ 58.5%

OpenAI spent:      $0.41
OpenRouter spent:  $0.63
```

---

# 23. Per-Model Progress

Display each model with its harness/task progress.

Example:

```text
GPT Model X

H0  ███████████████  5/5 ✓
H1  ██████████░░░░░  3/5
H2  running
H3  waiting
```

The user should be able to quickly identify:

- completed models
- current active harness
- failures
- provider waits
- remaining work

---

# 24. Live Event Viewer

Click any running or completed run to inspect a timeline.

Example:

```text
Task: current-info-003
Model: Gemini ...
Harness: H3 Verify + Tools

[11:42:03] Model call started
[11:42:05] Browser search requested
[11:42:06] Search completed
[11:42:08] Draft generated
[11:42:09] Verification started
[11:42:10] Corrective search requested
[11:42:12] Final answer generated
[11:42:12] Grader: PASS
```

The inspector should expose:

- task
- system prompt
- harness prompt/template version
- model
- provider
- tool calls
- tool results
- draft where applicable
- verification where applicable
- final response
- grader output
- token usage
- cost
- latency
- provider metadata
- errors
- retry history

Do not expose hidden chain-of-thought.

Store only operational plans, structured verification outputs, observable tool calls, model messages intended to be recorded, and final outputs.

---

# 25. Real-Time Transport

Use a reliable server-to-client live update mechanism.

Prefer:

- Server-Sent Events for one-way experiment events, or
- WebSocket if two-way real-time control genuinely benefits the design

Do not implement polling-only live progress if a cleaner push mechanism is practical.

The system must survive frontend reconnects.

---

# 26. Error Handling UX

Error handling should be first-class.

Handle clearly:

- API key missing
- invalid API key
- insufficient provider balance
- provider rate limit
- model unavailable
- provider timeout
- provider outage
- malformed model response
- malformed tool call
- browser failure
- calculator failure
- Python failure
- retrieval failure
- grader exception
- token limit exceeded
- tool limit exceeded
- context limit exceeded
- experiment interrupted
- database issue
- network issue
- export failure

Do not show only generic 500 errors.

Display human-readable dialogs/toasts.

Example:

> **OpenRouter rate limit reached**
>
> 4 runs are temporarily waiting for provider capacity. Completed results are safe.
>
> `View affected runs`

Technical details may be available through:

```text
Advanced details
```

---

# 27. Pop-Ups and Confirmation Dialogs

Add clear confirmation dialogs for dangerous or expensive operations.

At minimum:

- Start Experiment
- Stop Experiment
- Retry Failed Runs
- Delete Draft Experiment
- Export Large Research Package
- Reset API/provider configuration

Use toasts for lightweight success/error feedback.

Do not use intrusive modal dialogs for ordinary navigation.

---

# 28. Preflight Check

Before `Run Full Experiment` becomes available, run a complete preflight.

Display:

```text
Experiment Preflight

✓ Database
✓ Backend health
✓ OpenAI API
✓ OpenRouter API
✓ Selected models available
✓ Browser/search tool
✓ Calculator
✓ Python
✓ Retrieval
✓ Benchmark tasks valid
✓ Graders loaded
✓ Harness H0
✓ Harness H1
✓ Harness H2
✓ Harness H3
✓ Budget guard configured
✓ Provider scheduler configured

READY
```

If something required fails:

```text
✕ Model X unavailable
```

Disable the main run button.

Do not silently continue.

---

# 29. Budget Guard

Build provider-level and global budget protection.

Configurable:

```text
openai_budget_cap
openrouter_budget_cap
global_budget_cap
```

Do not hard-code the user's current account balances.

Treat balances as external/provider information or user configuration.

Track:

- estimated spend
- actual spend
- committed/in-flight estimated spend
- remaining configured budget

When a hard cap would be exceeded:

```text
BUDGET_BLOCKED
```

Stop dispatching additional affected runs.

Preserve all completed data.

---

# 30. Cost Accounting

Store cost per:

- provider request
- model call
- harness stage
- condition run
- model
- harness
- task
- experiment

Support pricing snapshots.

Every experiment should record the pricing assumptions/version used for cost analysis.

Do not retroactively rewrite historical costs when provider prices change.

---

# 31. Benchmark Support

Support Benchmark v2 and future benchmark versions.

Current v2 development includes task families such as:

- closed-book factual
- current-information retrieval
- multi-source research
- fact verification
- external-data numerical reasoning
- structured extraction
- classification
- constraint following
- data/code reasoning
- retrieval + synthesis

Do not require the final 72-task release in order for the software to function.

The system must support:

- engineering smoke runs
- pilot subsets
- full benchmarks

Benchmark validity should be explicit.

Example labels:

```text
fixture
pilot
release_candidate
frozen
```

Do not pretend a 5-task fixture corpus is a full scientific benchmark.

---

# 32. Task Metadata

Tasks should support fields equivalent to:

```json
{
  "task_id": "...",
  "task_version": "...",
  "benchmark_version": "...",
  "task_type": "...",
  "difficulty": "easy",
  "tool_requirement": "none",
  "allowed_tools": [],
  "expected_output_type": "...",
  "grader_type": "...",
  "ground_truth": {},
  "constraints": [],
  "tags": [],
  "source_snapshot": null
}
```

Adapt to existing schema.

Keep stable IDs.

Do not silently change released tasks under the same version.

---

# 33. Grading

Prefer deterministic evaluation.

Support proven grader categories including:

```text
exact_match
normalized_exact_match
multiple_choice
classification
numeric_tolerance
json_schema
structured_fields
required_fact_units
constraint_checker
set_match
code_result
citation_evidence
```

Use an LLM judge only when necessary.

If an LLM judge is supported:

- make it optional
- isolate it from deterministic graders
- record exact judge model/configuration
- never use it silently as the default evaluator

---

# 34. Raw Evidence Vault

For every run, preserve immutable raw evidence.

At minimum:

- normalized task input
- provider request metadata
- model response
- tool calls
- tool outputs
- draft output if applicable
- verification output if applicable
- final answer
- grader input
- grader output
- token usage
- latency
- cost
- provider metadata
- error records
- infrastructure retry records

Processed analytics must be derived from this raw evidence.

Do not overwrite raw evidence when reprocessing analytics.

---

# 35. Run Replay

A completed run should have a replay/inspection view showing the complete observable execution path:

```text
Prompt
  ↓
Model
  ↓
Tool
  ↓
Tool Result
  ↓
Verification
  ↓
Final
  ↓
Grader
```

Add:

```text
Re-run this condition
```

but:

- create a new run
- do not overwrite the historical run
- link the new run to its parent/replay source

---

# 36. Reproducibility Snapshot

Every locked experiment must automatically store:

```text
experiment_id
created_at
started_at
completed_at
git_commit_hash
code_version
benchmark_name
benchmark_version
benchmark_manifest_hash
selected_task_ids
task_versions
harness_versions
prompt_template_versions
model_ids
provider_ids
temperature
seed
token limits
tool limits
timeouts
concurrency configuration
rate-limit configuration
grader versions
pricing snapshot
environment metadata
```

Never store secrets in the snapshot.

The experiment should be reconstructable later.

---

# 37. Experiment Fingerprint

Generate a stable experiment fingerprint or manifest hash.

Example display:

```text
EXP-2026-08-22-001
Manifest SHA256: ...
```

This should allow exported figures/tables to reference the exact experiment.

---

# 38. Experiment History

Maintain immutable experiment history.

Example:

```text
Pilot 0
Aug 22, 2026
200 planned runs
10 models
5 tasks
4 harnesses
Completed
```

Later:

```text
Pilot 1
Full Experiment
Replication 1
...
```

Never overwrite historical results.

Provide filters and search.

---

# 39. Experiment Comparison

Allow selecting two experiments and comparing:

- performance
- ranking
- cost
- latency
- failures
- tool behavior
- model availability
- benchmark differences
- configuration differences

Use this for:

- pilot vs full experiment
- benchmark version comparison
- replication comparison
- configuration regression analysis

---

# 40. Randomization and Order Control

Do not always run conditions in a predictable order such as:

```text
all GPT
then all Qwen
then all Gemini
```

Support reproducible execution-order randomization.

Record:

```text
execution_order
randomization_seed
```

This reduces correlation between provider/time effects and model/harness ordering.

Allow deterministic seeded randomization.

---

# 41. Quality-Control Dashboard

Create a dedicated **Quality Control** page separate from scientific Results.

Flag suspicious behaviors such as:

- abnormal token usage
- unusually high latency
- empty final responses
- high tool failure rate
- grader exceptions
- malformed structured responses
- one harness never using tools
- sudden provider degradation
- excessive rate-limit retries
- unusual cost spikes
- model availability changes

QC warnings should never alter raw scores automatically.

They should help researchers inspect instrumentation problems.

---

# 42. Research Notes / Decision Log

Add a lightweight research decision log.

Allow entries such as:

```text
Pilot revealed browser timeout bug.
Fixed before Pilot 1.

Task X excluded because ground truth was incorrect.
```

Each entry should have:

- timestamp
- author/user label if applicable
- experiment reference
- category
- text

Do not silently edit old notes.

If editing is supported, maintain revision history.

This helps distinguish legitimate bug fixes from post-hoc outcome-driven changes.

---

# 43. Ablation Mode

Prepare the architecture for later ablations.

Examples:

```text
H3 without corrective browsing
H2 without explicit planning
H1 with max_tool_calls=1
H3 verification only
```

Do not create dozens of default ablations now.

Instead, make harness composition/configuration flexible enough that ablations can be added later without rebuilding the runner.

Ablations must have separate harness/version IDs.

---

# 44. Analytics

The analysis engine must support at least:

```text
task_success
accuracy / score
latency
input_tokens
output_tokens
total_tokens
cost
tool_calls
tool_failures
retries
final_answer_validity
```

For tool-based tasks, where possible:

```text
citation_accuracy
source_coverage
source_count
successful_tool_calls
unnecessary_tool_calls
tool_selection_accuracy
```

Derived metrics may include:

\[
PerformanceGain =
Score_{Harness} - Score_{H0}
\]

\[
AdditionalCost =
Cost_{Harness} - Cost_{H0}
\]

\[
GainPerDollar =
\frac{PerformanceGain}{AdditionalCost}
\]

\[
GainPerToolCall =
\frac{PerformanceGain}{ToolCalls}
\]

Do not force mathematically inappropriate formulas.

Keep analytics transparent and reproducible.

---

# 45. Ranking Stability

This is a primary HarnessShift feature.

For every harness, calculate model ranking by:

- performance
- cost
- latency
- efficiency

Support:

- rank changes
- pairwise reversals
- Kendall τ
- Spearman ρ

Show ranking differences across harnesses.

Example:

```text
H0:
1. Model A
2. Model B
3. Model C

H3:
1. Model B
2. Model C
3. Model A
```

Detect and report pairwise reversals automatically.

---

# 46. Statistical Analysis

Preserve/implement support for later repeated-measure analysis.

The experiment structure should support:

\[
Model
\]

\[
Harness
\]

\[
TaskType
\]

\[
Model \times Harness
\]

\[
Model \times Harness \times TaskType
\]

If GEE support already exists and is correct, reuse or cleanly port it.

Do not force statistical tests to run automatically during live experiment execution.

Analysis should run from stored observations after or during data accumulation in a reproducible manner.

Failures must remain observations rather than disappearing from the dataset.

---

# 47. Results UI

The Results section should provide:

## Overview

- overall performance
- completed/failed conditions
- model summary
- harness summary
- cost summary
- latency summary
- tool usage summary

## Models

Detailed model comparison.

## Harnesses

Detailed H0–H3 comparison.

## Ranking

- rankings by harness
- rank changes
- reversals
- Kendall τ
- Spearman ρ

## Cost & Efficiency

- total cost
- average cost
- performance/cost tradeoffs
- tool cost contributions where identifiable

## Failures

- failure type
- model
- harness
- task type
- provider
- infrastructure vs experimental failure

---

# 48. Paper Figures Page

Create a dedicated page named:

```text
Paper Figures
```

This page should produce publication-quality figures from real experiment data.

At minimum support:

## Model × Harness Performance Heatmap

Rows:

```text
Models
```

Columns:

```text
H0 Direct
H1 Tool-Enabled
H2 Plan + Tools
H3 Verify + Tools
```

## Ranking by Harness

Visualize rank changes.

## Cost vs Performance

Scatter plot:

\[
X = Cost
\]

\[
Y = Performance
\]

One point per Model × Harness condition.

## Harness Improvement Over Baseline

For every model:

\[
\Delta_H =
Score_H - Score_{H0}
\]

## Ranking Stability

Visualize:

- pairwise reversals
- Kendall τ
- Spearman ρ

## Tool Usage

Average tool calls by Model × Harness.

## Latency

Model/harness latency comparison.

## Failure Analysis

Failure rate/category comparison.

## Confidence Intervals

When repetitions permit, support error bars/confidence intervals.

---

# 49. Figure Controls

Allow figure configuration such as:

```text
metric
task_family
difficulty
tool_requirement
models
harnesses
include_confidence_interval
experiment
```

Use sensible defaults.

Do not allow figure filters to silently change the underlying experiment definition.

---

# 50. Figure Export

Every paper figure must support:

```text
Export SVG
Export PDF
Export PNG
Export PNG @ 300 DPI
Export CSV
Export JSON
```

If PDF export is not straightforward in the chosen frontend library, implement reliable backend/server-side export or use SVG/PNG plus a dependable PDF conversion pipeline.

The export must be publication-quality.

Avoid screenshot-only exports.

Every exported figure should optionally include metadata such as:

```text
experiment_id
manifest_hash
metric
filters
generated_at
```

Store this metadata in a sidecar JSON file or embedded where practical.

---

# 51. Paper Tables Page

Create:

```text
Paper Tables
```

Generate publication-ready tables for:

- overall scores
- Model × Harness
- model ranking by harness
- ranking reversals
- cost
- latency
- token usage
- tool usage
- failures
- confidence intervals/statistics where applicable

Export:

```text
CSV
JSON
LaTeX
Markdown
```

LaTeX output should be clean enough to use in a paper with minor or no editing.

---

# 52. Research Export Package

Add:

```text
Export Experiment Package
```

This should create a reproducibility bundle containing appropriate files such as:

```text
manifest.json
experiment_metadata.json
runs.csv
runs.jsonl
raw/
metrics/
statistics/
figures/
tables/
benchmark/
pricing/
failures/
decision_log/
README.md
```

The package should make it possible to audit how every result was produced.

Do not include API secrets.

---

# 53. UI Navigation

Keep navigation simple.

Suggested sidebar:

```text
Overview

Experiment
  ├─ Control Center
  ├─ Live Runs
  └─ History

Results
  ├─ Overview
  ├─ Models
  ├─ Harnesses
  ├─ Ranking
  ├─ Cost & Efficiency
  └─ Failures

Paper
  ├─ Figures
  ├─ Tables
  └─ Export

Setup
  ├─ Models
  ├─ Tasks
  ├─ Harnesses
  └─ Providers

Research
  ├─ Quality Control
  └─ Decision Log

System
  ├─ Logs
  └─ Health
```

Do not turn this into a generic enterprise admin portal.

Navigation should be obvious to someone who opens the project after months away.

---

# 54. UI Quality

The interface should feel like a polished research console.

Requirements:

- responsive
- accessible
- clean visual hierarchy
- fast navigation
- consistent loading states
- empty states
- error states
- success states
- skeleton/loaders where useful
- tooltips
- confirmation dialogs
- toast notifications
- progress bars
- clear status badges
- searchable/filterable run tables
- pagination or virtualization for large run counts

Avoid decorative complexity.

Prioritize visibility of experimental state.

---

# 55. Backend Architecture

Preferred high-level architecture:

```text
React / Vite
      │
      │ REST + SSE/WebSocket
      ↓
FastAPI
      │
 ┌────┴─────────────────────┐
 │                          │
Experiment Engine      Analysis Engine
 │                          │
Run Queue              Metrics/Statistics
 │
Provider Scheduler
 │
Harness Runtime
 │
Provider Adapters
├── OpenAI
└── OpenRouter
 │
Read-Only Tools
├── Browser/Search
├── Page Retrieval
├── Calculator
├── Python
└── Retrieval
 │
PostgreSQL
```

Adapt if the existing repository already uses a clean equivalent.

Do not expose provider calls from the frontend.

---

# 56. Database Requirements

Use persistent storage suitable for:

- experiments
- experiment manifests
- models
- providers
- benchmark versions
- tasks
- runs
- run stages/events
- tool calls
- tool results
- grader outputs
- usage
- cost
- errors
- retries
- statistics
- export metadata
- decision logs

Historical data should not be destructively overwritten.

Use migrations.

Add useful indexes for large experiment tables.

---

# 57. Semantic Tracing

Relevant event types should include, where applicable:

```text
experiment_created
experiment_locked
run_queued
provider_wait
model_call
plan
tool_call
tool_result
draft
verification
revision
final_answer
grader_start
grader_result
rate_limit
retry
failure
run_complete
```

Each trace event should include useful metadata such as:

```text
experiment_id
run_id
timestamp
model
provider
harness
task_id
stage
tool_name
latency
token_usage
cost
status
```

Use the existing trace schema if it is already well designed.

---

# 58. Provider Health

Create a provider/system health page showing:

- OpenAI reachable
- OpenRouter reachable
- API key configured
- recent error rate
- recent rate limits
- model availability checks
- scheduler state
- active requests
- queue depth

Do not display API keys.

---

# 59. Security

Minimum requirements:

- provider API keys backend-only
- use environment variables or secure secret storage
- never write secrets into experiment manifests
- sanitize logs
- validate user-provided configuration
- protect file/export paths
- read-only experimental tools
- no arbitrary frontend-to-provider passthrough
- Python/code tool sandboxing or strong restrictions appropriate to the existing environment

The Python tool must not become a path to mutate the host or access secrets.

---

# 60. Pilot Modes

Support named execution modes without changing the underlying architecture.

Example:

## Engineering Smoke Run

Small fixture set.

Purpose:

- verify providers
- verify tools
- verify graders
- verify traces
- verify scheduler
- verify cost accounting

## Research Pilot

Balanced subset.

Purpose:

- detect whether experimental signal exists
- validate methodology

## Full Experiment

Frozen benchmark.

Purpose:

- paper data

Label these clearly so fixture results are not confused with final research findings.

---

# 61. Current Immediate Pilot

The current engineering smoke concept is:

\[
10\ Models
\times
4\ Harnesses
\times
5\ Tasks
\times
1\ Repetition
=
200\ Runs
\]

Do not automatically run this during implementation.

The UI should be capable of creating and running it once the user explicitly starts it.

No real provider API calls should occur during the build unless explicitly requested later.

Use mocks/stubs for testing.

---

# 62. Development Safety

During this rebuild:

**DO NOT RUN REAL RESEARCH EXPERIMENTS.**

Do not:

- start the 200-run smoke experiment
- execute a full benchmark
- burn provider credits
- schedule automatic experiments
- call paid model APIs as part of ordinary tests

Use mocked providers for development and automated tests.

Provider connectivity checks should be implemented, but not automatically consume meaningful paid inference.

---

# 63. Testing

Implement strong tests.

At minimum cover:

## Harness Tests

- H0 no-tools invariant
- H1 bounded tool use
- H2 structured plan behavior
- H3 bounded verification
- final-answer termination
- max tool calls
- max iterations
- timeout

## Scheduler Tests

- concurrency limits
- RPM/RPS limits
- TPM behavior where implemented
- independent provider queues
- 429 handling
- Retry-After
- exponential backoff
- jitter
- provider cooldown
- retry exhaustion

## Experiment Tests

- matrix creation
- lock immutability
- pause
- resume
- stop
- retry failed
- retry lineage
- browser refresh/reconnect state persistence

## Budget Tests

- provider cap
- global cap
- in-flight reservation
- stop-on-budget
- no overspend dispatch

## Trace Tests

- event order
- required metadata
- raw evidence preservation

## Grader Tests

- exact
- normalized exact
- numeric tolerance
- JSON/schema
- constraints
- fact units
- citation/evidence where implemented

## Analytics Tests

- Model × Harness aggregation
- ranking
- rank change
- pairwise reversals
- Kendall τ
- Spearman ρ
- cost aggregation
- latency decomposition

## Export Tests

- CSV
- JSON
- SVG
- PNG
- PDF where implemented
- LaTeX tables
- experiment package

## UI Tests

At least test critical flows:

- create experiment
- preflight
- lock
- run confirmation
- live status handling
- error state
- pause/resume
- results navigation
- paper export

---

# 64. Validation Commands

Use the repository's actual commands.

At minimum, where applicable:

```text
pytest -q
python -m compileall -q app
npm run build
```

Also run:

- linting
- type checking
- database migration validation
- frontend tests
- backend tests

Do not call real research providers just to satisfy tests.

---

# 65. No Fake Data Rule

This is critical.

No production research screen may display fabricated results.

Mock data may exist only in:

- automated tests
- Storybook-like isolated UI development
- explicit development fixtures

The production app must clearly distinguish mocks from real experiments.

Never silently show demo metrics as if they were measured.

---

# 66. Failure Semantics

Distinguish:

## Infrastructure Failure

Examples:

- rate limit
- provider outage
- network issue

## Model/Experimental Failure

Examples:

- wrong answer
- malformed output
- failure to use required information
- tool misuse
- context overflow caused by model/harness behavior where scientifically relevant

## Tool Infrastructure Failure

Examples:

- browser unavailable
- Python service failure

## Grader Failure

Examples:

- grader exception
- invalid benchmark ground truth

Do not merge all failures into one generic `failed` score.

---

# 67. Scientific Integrity Rules

The system must be capable of producing results that contradict expectations.

Never optimize implementation toward:

```text
H3 > H2 > H1 > H0
```

Negative results are valid.

Possible valid outcomes include:

```text
H0 > H3
```

or:

```text
No meaningful harness effect
```

or:

```text
Harness effects differ strongly by model
```

Do not alter data to produce a more interesting paper.

---

# 68. Reprocessing

Allow analytics and figures to be regenerated from immutable raw runs.

Changing a visualization or metric implementation must not require rerunning expensive model calls.

Where possible, version analysis code/results.

---

# 69. Data Export

Support raw-data export at multiple levels:

- experiment
- model
- harness
- task
- filtered run subset

Formats:

```text
CSV
JSON
JSONL
```

Do not force the user to scrape the dashboard.

---

# 70. Search and Filtering

Run tables should support filters such as:

```text
experiment
model
provider
harness
task
task_type
difficulty
tool_requirement
status
failure_type
date
```

Support quick access to:

- failed runs
- rate-limited runs
- most expensive runs
- slowest runs
- tool-heavy runs
- ranking-reversal cases

---

# 71. Overview Dashboard

The main Overview page should answer in seconds:

- What experiment is active?
- Is it healthy?
- How far along is it?
- What is currently running?
- What failed?
- How much have we spent?
- Which provider is constrained?
- Are there QC warnings?
- What are the latest results?

Keep it operational and research-focused.

---

# 72. Design Language

Use a modern research-console visual language.

Prefer:

- restrained typography
- dense but readable tables
- strong information hierarchy
- dark/light compatibility if easy
- clear charts
- professional empty/error states
- subtle motion only when useful for state changes

Avoid:

- generic SaaS marketing layouts
- excessive gradients
- decorative cards everywhere
- fake AI-looking neon
- unnecessary animation

---

# 73. Documentation

Create/update concise documentation covering:

```text
docs/architecture.md
docs/experiment_runtime.md
docs/harnesses.md
docs/provider_scheduler.md
docs/reproducibility.md
docs/paper_exports.md
docs/benchmark_v2.md
```

If the repository strongly prefers fewer docs, combine them logically.

Document:

- what changed from old HarnessShift
- why v3 exists
- how to configure providers
- how to create a smoke run
- how experiment locking works
- how rate limits work
- how cost guards work
- how to inspect traces
- how to export paper figures/tables
- how to create a reproducibility package

---

# 74. Migration / Legacy Compatibility

Preserve historical data if it exists.

Do not force old CRM/e-commerce/helpdesk concepts into the new runtime.

Use explicit versioning such as:

```text
experiment_type
benchmark_version
schema_version
```

Historical runs can remain viewable as legacy experiments if practical.

The new v3 runtime should not depend on legacy business-agent semantics.

---

# 75. Implementation Order

Follow this order unless repository realities require a justified change.

## Phase 1 — Audit

Inspect old HarnessShift completely.

Produce an internal map of reusable vs legacy components.

## Phase 2 — Architecture

Define clean backend/frontend/database boundaries.

## Phase 3 — Persistence

Implement new experiment/run/trace schema and migrations.

## Phase 4 — Model/Provider Layer

Implement registry, provider adapters, configuration, health checks.

## Phase 5 — Provider Scheduler

Implement queueing, concurrency, rate limits, retries, backoff, budget awareness.

## Phase 6 — Harness Runtime

Implement H0–H3 cleanly.

## Phase 7 — Experiment Engine

Implement matrix generation, lock, start, pause, resume, stop, retry.

## Phase 8 — Live Events

Implement SSE/WebSocket live progress.

## Phase 9 — Evaluation

Port/implement deterministic graders.

## Phase 10 — Analytics

Implement metrics, rankings, reversals, cost, latency, QC.

## Phase 11 — UI

Implement navigation, control center, live runs, history, results, setup, system health.

## Phase 12 — Paper Tools

Implement figures, tables, exports, research package.

## Phase 13 — Tests

Complete unit/integration/UI validation with mocked providers.

## Phase 14 — Final Validation

Ensure the entire system builds and runs locally.

Stop before any real experiment.

---

# 76. Acceptance Criteria

HarnessShift v3 is not complete until all of the following are true.

1. New clean runtime exists without requiring legacy CRM/autonomous-agent behavior.
2. H0, H1, H2, H3 are implemented.
3. Tool usage is read-only and bounded.
4. No harness can enter an uncontrolled loop.
5. All 10 selected research models are represented in the registry/configuration.
6. Exact model IDs are preflight-checked rather than silently substituted.
7. OpenAI and OpenRouter provider adapters exist.
8. Provider/model queues are independent.
9. Configurable concurrency exists.
10. Rate-limit handling exists.
11. 429 is not counted as an ordinary model failure.
12. Retry-After is honored where provided.
13. Exponential backoff with jitter exists.
14. Infrastructure and experimental failures are distinct.
15. TPM/RPM/RPS/concurrency configuration is supported where applicable.
16. Budget caps exist by provider and globally.
17. Experiment matrix preview exists.
18. One-button full experiment execution exists.
19. Start confirmation modal exists.
20. Experiment locking exists.
21. Locked manifests are immutable.
22. Pause/Resume/Stop exist.
23. Retry Failed exists with lineage.
24. Experiment state survives frontend refresh/reconnect.
25. Live progress is visible.
26. Per-model/per-harness progress is visible.
27. Live run event timeline is visible.
28. Run inspector exposes tool/model/grader evidence.
29. Raw evidence is immutable.
30. Reproducibility snapshot is captured.
31. Git/version/benchmark/harness/model configuration is recorded.
32. Experiment history exists.
33. Experiment comparison exists.
34. Execution-order randomization is supported and seeded.
35. QC dashboard exists.
36. Decision log exists.
37. Ablation-ready architecture exists.
38. Model × Harness analytics exist.
39. Ranking changes exist.
40. Pairwise reversals exist.
41. Kendall τ exists.
42. Spearman ρ exists.
43. Cost/latency/token/tool metrics exist.
44. Queue wait is separated from actual execution latency.
45. Paper Figures page exists.
46. Performance heatmap exists.
47. Cost vs Performance chart exists.
48. Harness delta-over-H0 chart exists.
49. Ranking visualization exists.
50. Tool usage visualization exists.
51. Failure visualization exists.
52. Charts export to publication-friendly formats.
53. SVG export exists.
54. 300-DPI PNG export exists.
55. PDF figure export exists or a robust equivalent pipeline is documented.
56. CSV/JSON underlying figure data export exists.
57. Paper Tables page exists.
58. LaTeX table export exists.
59. Experiment reproducibility package export exists.
60. No secrets are included in research exports.
61. Error handling uses clear UI states and pop-ups/toasts.
62. Preflight blocks unsafe/broken runs.
63. Missing model/provider/tool configuration is visible.
64. API keys remain backend-only.
65. No production fake metrics exist.
66. Empty data has a proper empty state.
67. Tests use mocked providers.
68. Backend tests pass.
69. Frontend build passes.
70. Lint/type checks pass where configured.
71. Database migrations pass.
72. No real research experiment is run during implementation.

---

# 77. Final Build Report

When implementation is complete, return a concise but complete report with these sections.

## 1. Old-System Audit

Explain:

- what was reused
- what was replaced
- what legacy behavior was intentionally removed

## 2. Architecture

Describe the final v3 backend/frontend/database architecture.

## 3. Files Changed

List major files/modules created, modified, deprecated, or migrated.

## 4. Harness Runtime

Explain H0–H3 execution.

## 5. Provider Scheduler

Explain:

- queues
- concurrency
- RPS/RPM/TPM handling
- 429 behavior
- backoff
- retries
- cooldown
- latency accounting

## 6. Experiment Engine

Explain:

- matrix generation
- preflight
- locking
- start
- pause
- resume
- stop
- retry
- persistence

## 7. Live UI

Explain:

- overview
- live progress
- per-model status
- timeline
- run inspector
- errors/pop-ups

## 8. Reproducibility

Explain:

- manifests
- hashes
- raw evidence
- version snapshots
- history

## 9. Analytics

Explain:

- Model × Harness
- rankings
- reversals
- Kendall τ
- Spearman ρ
- cost
- latency
- tools
- failures
- QC

## 10. Paper Output

Explain:

- figures
- formats
- tables
- LaTeX
- CSV/JSON
- experiment package

## 11. Tests

Report exact commands and results.

## 12. Remaining Issues

List anything still incomplete, mocked, or requiring external credentials/configuration.

## 13. Real-Run Readiness

End with exactly one:

```text
READY FOR REAL SMOKE EXPERIMENT
```

or:

```text
NOT READY FOR REAL SMOKE EXPERIMENT
```

If not ready, list every blocker.

---

# 78. Final Constraints

Do not run the real experiment during this build.

Do not consume meaningful OpenAI/OpenRouter research credits.

Do not fabricate model results.

Do not populate charts with fake production data.

Do not optimize the system toward a preferred scientific result.

Do not silently replace unavailable models.

Do not expose secrets.

Do not keep old CRM/autonomous-agent complexity merely for backward compatibility.

Build HarnessShift v3 as a clean, observable, bounded, reproducible research instrument.

The final experience should be:

```text
Configure
   ↓
Preflight
   ↓
Lock Experiment
   ↓
Run Full Experiment
   ↓
Watch Every Run Live
   ↓
Inspect Failures and Evidence
   ↓
Analyze Model × Harness Effects
   ↓
Export Paper Figures / Tables
   ↓
Export Reproducibility Package
```

The research system should make it easy to run the science correctly, difficult to run it accidentally, and trivial to trace how every published number was produced.
