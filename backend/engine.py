from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from typing import Any

from .db import Database, utcnow
from .domain import TERMINAL_RUN_STATES, ExperimentStatus, FailureType, HarnessId, RunStatus
from .graders import grade
from .harnesses import HarnessRuntime
from .providers import ProviderAdapter, ProviderError
from .scheduler import ProviderScheduler
from .schemas import HarnessLimits, RateLimitConfig
from .tools import ToolRegistry

TASK_JSON_FIELDS = {
    "allowed_tools_json": "allowed_tools", "ground_truth_json": "ground_truth",
    "constraints_json": "constraints", "tags_json": "tags", "source_snapshot_json": "source_snapshot",
}


def task_from_row(row: dict[str, Any]) -> dict[str, Any]:
    for source, target in TASK_JSON_FIELDS.items():
        row[target] = json.loads(row.pop(source)) if row.get(source) is not None else None
    return row


class ExperimentEngine:
    CIRCUIT_FAILURE_THRESHOLD = 3

    def __init__(self, db: Database, providers: dict[str, ProviderAdapter], tools: ToolRegistry):
        self.db = db
        self.providers = providers
        self.tools = tools
        self.runtime = HarnessRuntime(tools)
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.stop_flags: set[str] = set()
        self.failure_streaks: dict[tuple[str, str, str, str], int] = {}

    def _reset_model_failures(self, experiment_id: str, provider: str, model_id: str) -> None:
        for key in list(self.failure_streaks):
            if key[:3] == (experiment_id, provider, model_id):
                self.failure_streaks.pop(key, None)

    def _record_provider_failure(self, run: dict[str, Any], exc: ProviderError) -> bool:
        if not (exc.permanent or exc.retryable):
            return False
        key = (run["experiment_id"], run["provider"], run["model_id"], exc.code)
        self.failure_streaks[key] = self.failure_streaks.get(key, 0) + 1
        threshold = 1 if exc.permanent else self.CIRCUIT_FAILURE_THRESHOLD
        if self.failure_streaks[key] < threshold:
            return False
        experiment_id = run["experiment_id"]
        current = self.db.get_experiment(experiment_id)
        if current and current["status"] == ExperimentStatus.RUNNING:
            self.db.set_experiment_status(experiment_id, ExperimentStatus.PAUSED)
            self.db.add_event(experiment_id, run["run_id"], "model_circuit_open", "PAUSED", {
                "provider": run["provider"], "model_id": run["model_id"], "error_code": exc.code,
                "consecutive_failures": self.failure_streaks[key], "threshold": threshold,
                "message": "Dispatch paused to prevent systematic provider/model failures.",
            })
        return True

    def start(self, experiment_id: str) -> None:
        active = self.tasks.get(experiment_id)
        if active and not active.done():
            return
        self.stop_flags.discard(experiment_id)
        self.db.set_experiment_status(experiment_id, ExperimentStatus.RUNNING)
        self.tasks[experiment_id] = asyncio.create_task(self._dispatch(experiment_id), name=f"experiment-{experiment_id}")

    def pause(self, experiment_id: str) -> None:
        self.db.set_experiment_status(experiment_id, ExperimentStatus.PAUSED)

    def resume(self, experiment_id: str) -> None:
        self.start(experiment_id)

    def stop(self, experiment_id: str) -> None:
        self.stop_flags.add(experiment_id)
        self.db.set_experiment_status(experiment_id, ExperimentStatus.STOPPED)
        for run in self.db.list_runs(experiment_id, RunStatus.QUEUED):
            self.db.update_run(run["run_id"], RunStatus.CANCELLED, completed_at=utcnow())

    async def _dispatch(self, experiment_id: str) -> None:
        experiment = self.db.get_experiment(experiment_id)
        if not experiment:
            return
        manifest = experiment["manifest"]
        scheduler = ProviderScheduler({key: RateLimitConfig.model_validate(value) for key, value in manifest["provider_limits"].items()})
        semaphore = asyncio.Semaphore(manifest["global_concurrency"])
        active: set[asyncio.Task[None]] = set()
        while experiment_id not in self.stop_flags:
            experiment = self.db.get_experiment(experiment_id)
            if not experiment or experiment["status"] == ExperimentStatus.PAUSED:
                break
            queued = self.db.list_runs(experiment_id, RunStatus.QUEUED)
            if not queued:
                break
            for run in queued:
                if experiment_id in self.stop_flags or self.db.get_experiment(experiment_id)["status"] != ExperimentStatus.RUNNING:  # type: ignore[index]
                    break
                await semaphore.acquire()
                task = asyncio.create_task(self._execute_run(run, manifest, scheduler, semaphore))
                active.add(task)
                task.add_done_callback(active.discard)
            await asyncio.sleep(0)
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        experiment = self.db.get_experiment(experiment_id)
        runs = self.db.list_runs(experiment_id)
        if experiment and experiment["status"] == ExperimentStatus.RUNNING and all(run["status"] in TERMINAL_RUN_STATES for run in runs):
            self.db.set_experiment_status(experiment_id, ExperimentStatus.COMPLETED)

    async def _execute_run(self, run: dict[str, Any], manifest: dict[str, Any], scheduler: ProviderScheduler, semaphore: asyncio.Semaphore) -> None:
        run_id, experiment_id = run["run_id"], run["experiment_id"]
        estimate = self._estimate_cost(run["model_id"], manifest)
        budget = manifest["budget"]
        reserved = self.db.reserve_budget(experiment_id, run_id, run["provider"], estimate, budget["global_cap_usd"], budget["provider_caps_usd"].get(run["provider"]))
        if not reserved:
            self.db.update_run(run_id, RunStatus.BUDGET_BLOCKED, failure_type=FailureType.CONFIGURATION, error_code="BUDGET_BLOCKED", completed_at=utcnow())
            semaphore.release()
            return
        started = time.perf_counter()
        actual_cost = 0.0
        execution_started: float | None = None
        observed_responses: list[dict[str, Any]] = []
        observed_tool_failures = 0
        observed_control: dict[str, Any] = {"operational_plan": None, "draft": None, "verification": None}

        def partial_evidence() -> tuple[float, dict[str, Any]]:
            usage = {
                key: sum(int(item.get("usage", {}).get(key, 0)) for item in observed_responses)
                for key in ("input_tokens", "output_tokens", "total_tokens")
            }
            cost = self._actual_cost(run["model_id"], usage, manifest)
            execution_ms = (time.perf_counter() - execution_started) * 1000 if execution_started is not None else 0
            return cost, {
                "raw_response_json": {"messages": observed_responses},
                "operational_plan_json": observed_control["operational_plan"],
                "draft": observed_control["draft"],
                "verification_json": observed_control["verification"],
                "provider_metadata_json": [item.get("provider_metadata", {}) for item in observed_responses],
                "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
                "total_tokens": usage["total_tokens"],
                "tool_calls": sum(len(item.get("tool_calls", [])) for item in observed_responses),
                "tool_failures": observed_tool_failures, "cost_usd": cost,
                "execution_latency_ms": execution_ms,
                "total_wall_time_ms": (time.perf_counter() - started) * 1000,
            }
        try:
            task_row = self.db.fetch_one("SELECT * FROM tasks WHERE task_id=?", (run["task_id"],))
            task = task_from_row(task_row)  # type: ignore[arg-type]
            queue_wait_ms = (datetime.now(UTC) - datetime.fromisoformat(run["created_at"])).total_seconds() * 1000
            self.db.update_run(
                run_id, RunStatus.RUNNING, started_at=utcnow(), queue_wait_ms=queue_wait_ms,
                raw_request_json={
                    "task": run["normalized_input"], "harness_id": run["harness_id"],
                    "harness_version": HarnessRuntime.VERSION, "tool_version": ToolRegistry.VERSION,
                    "limits": manifest["limits"],
                    "temperature": manifest["temperature"], "seed": manifest["seed"] + run["execution_order"],
                },
            )

            async def event(kind: str, status: str | None, metadata: dict[str, Any]) -> None:
                if kind == "model_response":
                    observed_responses.append(metadata)
                elif kind == "plan_result":
                    observed_control["operational_plan"] = metadata.get("plan")
                elif kind == "draft":
                    observed_control["draft"] = metadata.get("draft")
                elif kind == "verification_result":
                    observed_control["verification"] = metadata.get("verification")
                self.db.add_event(experiment_id, run_id, kind, status, metadata, status)
                if status in {item.value for item in RunStatus} and status not in {RunStatus.RETRY_WAIT, RunStatus.WAITING_FOR_CAPACITY}:
                    self.db.update_run(run_id, status)

            def evidence(tool_id: str, arguments: dict[str, Any], output: dict[str, Any] | None, error: dict[str, Any] | None, latency: float) -> None:
                nonlocal observed_tool_failures
                observed_tool_failures += int(error is not None)
                self.db.add_tool_observation(experiment_id, run_id, tool_id, arguments, output, error, latency)

            execution_started = time.perf_counter()
            result = await self.runtime.run(
                harness_id=HarnessId(run["harness_id"]), provider=self.providers[run["provider"]],
                scheduler=scheduler, provider_id=run["provider"], model_id=run["model_id"], task=task,
                limits=HarnessLimits.model_validate(manifest["limits"]), temperature=manifest["temperature"],
                seed=manifest["seed"] + run["execution_order"], event=event, tool_evidence=evidence,
            )
            execution_latency = (time.perf_counter() - execution_started) * 1000
            grading_started = time.perf_counter()
            self.db.add_event(experiment_id, run_id, "grader_start", RunStatus.GRADING, {}, "GRADING")
            grader_input = {"answer": result.final_answer, "ground_truth": task["ground_truth"], "constraints": task["constraints"]}
            grader_output = grade(task["grader_type"], result.final_answer, task["ground_truth"], task["constraints"])
            grading_latency = (time.perf_counter() - grading_started) * 1000
            actual_cost = self._actual_cost(run["model_id"], result.usage, manifest)
            total_ms = (time.perf_counter() - started) * 1000
            self.db.update_run(
                run_id, RunStatus.COMPLETED, raw_response_json={"messages": observed_responses},
                operational_plan_json=result.operational_plan, draft=result.draft, verification_json=result.verification,
                final_answer=result.final_answer, grader_input_json=grader_input, grader_output_json=grader_output,
                provider_metadata_json=result.provider_metadata, input_tokens=result.usage["input_tokens"],
                output_tokens=result.usage["output_tokens"], total_tokens=result.usage["total_tokens"],
                tool_calls=result.tool_calls, tool_failures=result.tool_failures, score=grader_output["score"],
                cost_usd=actual_cost, provider_wait_ms=result.provider_wait_ms,
                execution_latency_ms=execution_latency, tool_latency_ms=result.tool_latency_ms,
                grading_latency_ms=grading_latency, total_wall_time_ms=total_ms, completed_at=utcnow(),
            )
            self.db.add_event(experiment_id, run_id, "grader_result", RunStatus.COMPLETED, grader_output, "GRADING")
            self.db.add_event(experiment_id, run_id, "run_complete", RunStatus.COMPLETED, {"cost_usd": actual_cost, "score": grader_output["score"]})
            self._reset_model_failures(experiment_id, run["provider"], run["model_id"])
        except TimeoutError:
            actual_cost, evidence_fields = partial_evidence()
            self.db.update_run(run_id, RunStatus.TIMEOUT, failure_type=FailureType.EXPERIMENTAL, error_code="TIMEOUT", error_message="Harness timeout reached", completed_at=utcnow(), **evidence_fields)
        except ProviderError as exc:
            failure = FailureType.CONFIGURATION if exc.permanent else FailureType.INFRASTRUCTURE if exc.retryable else FailureType.EXPERIMENTAL
            status = RunStatus.MODEL_UNAVAILABLE if exc.code in {"HTTP_404", "MODEL_UNAVAILABLE"} else RunStatus.FAILED
            actual_cost, evidence_fields = partial_evidence()
            self.db.update_run(run_id, status, failure_type=failure, error_code=exc.code, error_message=exc.message, completed_at=utcnow(), **evidence_fields)
            self._record_provider_failure(run, exc)
        except Exception as exc:  # preserve unexpected failures as inspectable infrastructure observations
            actual_cost, evidence_fields = partial_evidence()
            self.db.update_run(run_id, RunStatus.FAILED, failure_type=FailureType.INFRASTRUCTURE, error_code="ENGINE_ERROR", error_message=str(exc), completed_at=utcnow(), **evidence_fields)
        finally:
            self.db.settle_budget(experiment_id, run_id, estimate, actual_cost)
            semaphore.release()

    @staticmethod
    def _pricing(model_id: str, manifest: dict[str, Any]) -> dict[str, float | None]:
        return manifest.get("reproducibility", {}).get("pricing_snapshot", {}).get(model_id, {})

    def _estimate_cost(self, model_id: str, manifest: dict[str, Any]) -> float:
        limits = manifest["limits"]
        model = self._pricing(model_id, manifest)
        return ((limits["max_total_tokens"] - limits["max_output_tokens"]) * (model.get("input_price_per_1m") or 0) + limits["max_output_tokens"] * (model.get("output_price_per_1m") or 0)) / 1_000_000

    def _actual_cost(self, model_id: str, usage: dict[str, int], manifest: dict[str, Any]) -> float:
        model = self._pricing(model_id, manifest)
        return (usage["input_tokens"] * (model.get("input_price_per_1m") or 0) + usage["output_tokens"] * (model.get("output_price_per_1m") or 0)) / 1_000_000
