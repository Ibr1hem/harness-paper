from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .domain import HarnessId


class RateLimitConfig(BaseModel):
    max_concurrency: int = Field(2, ge=1, le=100)
    requests_per_second: float | None = Field(None, gt=0)
    requests_per_minute: int | None = Field(None, ge=1)
    tokens_per_minute: int | None = Field(None, ge=1)
    cooldown_seconds: float = Field(2, ge=0, le=600)
    max_retries: int = Field(3, ge=0, le=10)
    backoff_base_seconds: float = Field(1, ge=0, le=60)
    backoff_max_seconds: float = Field(30, ge=0, le=3600)


class HarnessLimits(BaseModel):
    max_tool_calls: int = Field(4, ge=0, le=50)
    max_iterations: int = Field(4, ge=1, le=50)
    max_output_tokens: int = Field(2048, ge=1)
    max_total_tokens: int = Field(8192, ge=1)
    timeout_seconds: float = Field(120, gt=0, le=3600)
    max_search_results: int = Field(5, ge=1, le=20)
    max_pages_per_run: int = Field(3, ge=0, le=20)
    max_chars_per_page: int = Field(12000, ge=100, le=100000)

    @model_validator(mode="after")
    def output_within_total(self) -> HarnessLimits:
        if self.max_output_tokens > self.max_total_tokens:
            raise ValueError("max_output_tokens cannot exceed max_total_tokens")
        return self


class BudgetConfig(BaseModel):
    global_cap_usd: float = Field(..., gt=0)
    provider_caps_usd: dict[str, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid_provider_caps(self) -> BudgetConfig:
        if any(cap <= 0 for cap in self.provider_caps_usd.values()):
            raise ValueError("provider budget caps must be positive")
        return self


class ExperimentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    mode: Literal["engineering_smoke", "research_pilot", "stability_pilot", "full_experiment"]
    stage: Literal["PILOT_0", "PILOT_1", "PILOT_2", "FULL_EXPERIMENT"] | None = None
    benchmark_version: str = Field(min_length=1)
    selected_model_ids: list[str] = Field(min_length=1)
    selected_harnesses: list[HarnessId] = Field(min_length=1)
    selected_task_ids: list[str] = Field(min_length=1)
    repetitions: int = Field(1, ge=1, le=100)
    temperature: float = Field(0, ge=0, le=2)
    seed: int = 42
    randomize_order: bool = True
    limits: HarnessLimits = Field(default_factory=HarnessLimits)
    global_concurrency: int = Field(4, ge=1, le=100)
    provider_limits: dict[str, RateLimitConfig]
    budget: BudgetConfig
    budget_caps_confirmed: bool = False
    cost_plan: dict[str, Any] | None = None
    pricing_acknowledged: bool = False
    supersedes_experiment_id: str | None = None

    @model_validator(mode="after")
    def unique_matrix_axes(self) -> ExperimentCreate:
        for values, label in [
            (self.selected_model_ids, "models"),
            (self.selected_harnesses, "harnesses"),
            (self.selected_task_ids, "tasks"),
        ]:
            if len(values) != len(set(values)):
                raise ValueError(f"duplicate {label} are not allowed")
        return self


class StartConfirmation(BaseModel):
    confirmation: Literal["START EXPERIMENT", "START FULL PAPER EXPERIMENT"]
    preflight_id: str


class RetryConfirmation(BaseModel):
    confirmation: Literal["RETRY FAILED RUNS"]


class StopConfirmation(BaseModel):
    confirmation: Literal["STOP EXPERIMENT"]


class SkipPilot2Confirmation(BaseModel):
    confirmation: Literal["SKIP PILOT 2"]
    reason: str = Field(min_length=10, max_length=2000)


class FreezeBenchmarkConfirmation(BaseModel):
    confirmation: Literal["FREEZE BENCHMARK v2"]


class DiagnosticRequest(BaseModel):
    confirmation: Literal["RUN ONE DIAGNOSTIC REQUEST"]
    model_id: str
    diagnostic_type: Literal["text", "calculator"] = "text"


class PaperBundleRequest(BaseModel):
    sections: list[Literal[
        "final_dataset",
        "raw_attempts",
        "tables",
        "figures",
        "statistics",
        "qc",
        "provenance",
    ]] = Field(default_factory=lambda: [
        "final_dataset",
        "tables",
        "figures",
        "statistics",
        "qc",
        "provenance",
    ])
    figure_format: Literal["png", "svg", "pdf"] = "png"


class DecisionLogCreate(BaseModel):
    experiment_id: str | None = None
    author: str = Field("researcher", min_length=1, max_length=100)
    category: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=10_000)


class ToolCall(BaseModel):
    id: str
    arguments: dict[str, Any]
    call_id: str | None = None
    provider_item_id: str | None = None


class ProviderMessage(BaseModel):
    final_answer: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    continuation_items: list[dict[str, Any]] = Field(default_factory=list)
    operational_plan: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None
    usage: dict[str, int] = Field(default_factory=dict)
    provider_metadata: dict[str, Any] = Field(default_factory=dict)
    model_config = ConfigDict(extra="forbid")
