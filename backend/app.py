from __future__ import annotations

import asyncio
import json
import os
import platform
import subprocess
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from .analytics import AnalysisEngine
from .config import Settings
from .db import Database, canonical_json, sha256_json, utcnow
from .domain import ExperimentStatus
from .engine import ExperimentEngine, task_from_row
from .exports import ExportService
from .harnesses import HarnessRuntime, parse_structured_response
from .paper import ANALYSIS_VERSION, PaperAnalysis
from .providers import (
    ProviderAdapter,
    ProviderError,
    build_providers,
    provider_continuation_messages,
)
from .schemas import (
    BudgetConfig,
    DecisionLogCreate,
    DiagnosticRequest,
    ExperimentCreate,
    FreezeBenchmarkConfirmation,
    PaperBundleRequest,
    RetryConfirmation,
    SkipPilot2Confirmation,
    StartConfirmation,
    StopConfirmation,
)
from .stages import STAGE_DEFINITIONS, ResearchLifecycle, estimate_cost
from .tools import ToolRegistry


async def model_capability_canary(
    adapter: ProviderAdapter, model_id: str, calculator_schema: dict[str, Any],
) -> dict[str, Any]:
    """Exercise the exact text, JSON, tool-call, and continuation contract before dispatch."""
    calls = 0
    recoveries: list[str] = []
    text_attempts: list[dict[str, Any]] = []
    structured_attempts: list[dict[str, Any]] = []

    def structured_canary_value(result: Any, max_tokens: int) -> dict[str, Any] | None:
        answer = (result.final_answer or "").strip()
        structured_attempts.append({
            "max_tokens": max_tokens,
            "visible_answer_chars": len(answer),
            "output_tokens": result.usage.get("output_tokens", 0),
            "finish_reason": result.provider_metadata.get("finish_reason"),
        })
        try:
            value = parse_structured_response(answer)
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) and value.get("ok") is True else None

    try:
        text_result = await adapter.generate(
            model_id=model_id,
            messages=[{"role": "user", "content": "HARNESSHIFT_CAPABILITY_TEXT Return only OK."}],
            max_tokens=1024, temperature=0, seed=9101,
        )
        calls += 1
        text_answer = (text_result.final_answer or "").strip()
        text_attempts.append({
            "max_tokens": 1024, "visible_answer_chars": len(text_answer),
            "output_tokens": text_result.usage.get("output_tokens", 0),
            "finish_reason": text_result.provider_metadata.get("finish_reason"),
        })
        if not text_answer:
            recoveries.append("plain_text")
            text_result = await adapter.generate(
                model_id=model_id,
                messages=[{
                    "role": "user",
                    "content": "HARNESSHIFT_CAPABILITY_TEXT_RECOVERY Output exactly OK and nothing else.",
                }],
                max_tokens=2048, temperature=0, seed=9106,
            )
            calls += 1
            text_answer = (text_result.final_answer or "").strip()
            text_attempts.append({
                "max_tokens": 2048, "visible_answer_chars": len(text_answer),
                "output_tokens": text_result.usage.get("output_tokens", 0),
                "finish_reason": text_result.provider_metadata.get("finish_reason"),
            })
        if not text_answer:
            raise ProviderError(
                "Plain-text canary remained empty after one bounded recovery",
                "CANARY_EMPTY_TEXT", metadata={"text_attempts": text_attempts},
            )

        json_result = await adapter.generate(
            model_id=model_id,
            messages=[{"role": "user", "content": 'HARNESSHIFT_CAPABILITY_JSON Return only {"ok":true} as valid JSON.'}],
            max_tokens=1024, temperature=0, seed=9102,
        )
        calls += 1
        structured = structured_canary_value(json_result, 1024)
        if structured is None:
            recoveries.append("structured_json")
            json_result = await adapter.generate(
                model_id=model_id,
                messages=[{
                    "role": "user",
                    "content": 'HARNESSHIFT_CAPABILITY_JSON_RECOVERY Output exactly {"ok":true} and nothing else.',
                }],
                max_tokens=2048, temperature=0, seed=9105,
            )
            calls += 1
            structured = structured_canary_value(json_result, 2048)
        if structured is None:
            raise ProviderError(
                "Structured-output canary remained invalid after one bounded recovery",
                "CANARY_INVALID_JSON", metadata={"structured_attempts": structured_attempts},
            )

        tool_prompt = "HARNESSHIFT_CAPABILITY_TOOL Call the calculator tool exactly once with expression 2+2."
        tool_result = await adapter.generate(
            model_id=model_id, messages=[{"role": "user", "content": tool_prompt}],
            max_tokens=256, temperature=0, seed=9103, tools=[calculator_schema],
        )
        calls += 1
        if len(tool_result.tool_calls) != 1 or tool_result.tool_calls[0].id != "calculator":
            raise ProviderError("Tool-call canary did not return one calculator call", "CANARY_TOOL_CALL_FAILED")
        call = tool_result.tool_calls[0]
        call_id = call.call_id or "canary_call"
        call.call_id = call_id
        continuation = await adapter.generate(
            model_id=model_id,
            messages=[
                {"role": "user", "content": tool_prompt},
                *provider_continuation_messages(tool_result),
                {"type": "function_call_output", "call_id": call_id, "output": '{"result":4}'},
            ],
            max_tokens=256, temperature=0, seed=9104, tools=[calculator_schema],
        )
        calls += 1
        if not (continuation.final_answer or "").strip() or continuation.tool_calls:
            raise ProviderError("Tool-result continuation did not produce a final answer", "CANARY_CONTINUATION_FAILED")
        return {
            "ok": True, "code": "OK", "model_id": model_id, "calls": calls,
            "recoveries": recoveries,
        }
    except (json.JSONDecodeError, ProviderError) as exc:
        code = exc.code if isinstance(exc, ProviderError) else "CANARY_INVALID_JSON"
        message = exc.message if isinstance(exc, ProviderError) else "Structured-output canary returned invalid JSON"
        result = {"ok": False, "code": code, "message": message, "model_id": model_id, "calls": calls}
        if isinstance(exc, ProviderError) and exc.metadata:
            result["diagnostics"] = exc.metadata
        return result


class ModelUpdate(BaseModel):
    replacement_model_id: str | None = Field(None, min_length=1, max_length=300)
    display_name: str | None = Field(None, min_length=1, max_length=200)
    input_price_per_1m: float | None = Field(None, ge=0)
    output_price_per_1m: float | None = Field(None, ge=0)
    context_limit: int | None = Field(None, ge=1)
    enabled: bool | None = None
    notes: str | None = Field(None, max_length=2000)
    price_currency: str | None = Field(None, min_length=3, max_length=3)
    price_source: str | None = Field(None, max_length=500)
    price_effective_date: str | None = None
    price_verified_at: str | None = None


def git_commit(root: Path) -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root,
            capture_output=True, text=True, timeout=2, check=True,
        ).stdout.strip()
    except (subprocess.SubprocessError, FileNotFoundError):
        return "unavailable-no-commit"


def _snapshot(db: Database, manifest: dict[str, Any], search_metadata: dict[str, Any]) -> dict[str, Any]:
    commit = git_commit(Path(__file__).resolve().parents[1])
    models = db.fetch_all(
        f"SELECT * FROM models WHERE model_id IN ({','.join('?' for _ in manifest['selected_model_ids'])})",
        tuple(manifest["selected_model_ids"]),
    )
    tasks = db.fetch_all(
        f"SELECT task_id,task_version FROM tasks WHERE task_id IN ({','.join('?' for _ in manifest['selected_task_ids'])})",
        tuple(manifest["selected_task_ids"]),
    )
    return {
        "captured_at": utcnow(), "git_commit_hash": commit, "code_version": "3.2.3",
        "benchmark_name": "HarnessShift Benchmark", "benchmark_version": manifest["benchmark_version"],
        "benchmark_manifest_hash": sha256_json(tasks), "selected_task_ids": manifest["selected_task_ids"],
        "task_versions": {task["task_id"]: task["task_version"] for task in tasks},
        "harness_versions": {item: HarnessRuntime.VERSION for item in manifest["selected_harnesses"]},
        "prompt_template_versions": {item: "v3.2" for item in manifest["selected_harnesses"]},
        "provider_contract_version": ProviderAdapter.CONTRACT_VERSION,
        "tool_versions": {item: ToolRegistry.VERSION for item in sorted({
            tool_id
            for task in db.fetch_all(
                f"SELECT allowed_tools_json FROM tasks WHERE task_id IN ({','.join('?' for _ in manifest['selected_task_ids'])})",
                tuple(manifest["selected_task_ids"]),
            )
            for tool_id in json.loads(task.get("allowed_tools_json") or "[]")
        })},
        "model_ids": manifest["selected_model_ids"], "provider_ids": sorted({model["provider"] for model in models}),
        "temperature": manifest["temperature"], "seed": manifest["seed"], "limits": manifest["limits"],
        "concurrency_configuration": {"global": manifest["global_concurrency"], "providers": manifest["provider_limits"]},
        "grader_versions": ["deterministic-v3.0"],
        "pricing_snapshot": {model["model_id"]: {
            "provider": model["provider"], "model_id": model["model_id"],
            "input_price_per_1m": model["input_price_per_1m"],
            "output_price_per_1m": model["output_price_per_1m"],
            "currency": model.get("price_currency", "USD"), "source": model.get("price_source"),
            "effective_date": model.get("price_effective_date"), "verified_at": model.get("price_verified_at"),
        } for model in models},
        "environment_metadata": {"python": platform.python_version(), "platform": platform.platform()},
        "search_environment": search_metadata,
    }


def _runtime_compatibility(manifest: dict[str, Any]) -> dict[str, Any]:
    frozen = manifest.get("reproducibility", {})
    harness_versions = frozen.get("harness_versions", {})
    tool_versions = frozen.get("tool_versions", {})
    mismatches = [
        f"{harness}: frozen {version}, current {HarnessRuntime.VERSION}"
        for harness, version in harness_versions.items()
        if version != HarnessRuntime.VERSION
    ]
    mismatches.extend(
        f"{tool_id}: frozen {version}, current {ToolRegistry.VERSION}"
        for tool_id, version in tool_versions.items()
        if version != ToolRegistry.VERSION
    )
    provider_contract = frozen.get("provider_contract_version")
    if provider_contract and provider_contract != ProviderAdapter.CONTRACT_VERSION:
        mismatches.append(
            f"provider contract: frozen {provider_contract}, current {ProviderAdapter.CONTRACT_VERSION}"
        )
    elif harness_versions and not provider_contract:
        mismatches.append("locked manifest predates frozen provider-contract tracking")
    if harness_versions and not tool_versions and any(
        harness in {"H1", "H2", "H3"} for harness in manifest.get("selected_harnesses", [])
    ):
        mismatches.append("locked manifest predates frozen tool-version tracking")
    return {
        "compatible": not mismatches,
        "mismatches": mismatches,
        "message": (
            "Locked runtime versions match the current service."
            if not mismatches
            else "Runtime changed after lock; create a fresh versioned experiment instead of retrying."
        ),
    }


def _cost_tracking(manifest: dict[str, Any]) -> dict[str, Any]:
    pricing = manifest.get("reproducibility", {}).get("pricing_snapshot", {})
    missing = [
        model_id
        for model_id in manifest.get("selected_model_ids", [])
        if pricing.get(model_id, {}).get("input_price_per_1m") is None
        or pricing.get(model_id, {}).get("output_price_per_1m") is None
    ]
    return {
        "complete": not missing,
        "status": "tracked" if not missing else "not_tracked",
        "currency": "USD",
        "missing_model_ids": missing,
        "message": (
            "Costs use the pricing snapshot frozen when the experiment was locked."
            if not missing
            else "Pricing was missing when the experiment was locked. Provider billing may still have occurred."
        ),
    }


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    db = Database(settings.database_path)
    tools = ToolRegistry(
        search_provider=settings.search_provider, searxng_base_url=settings.searxng_base_url,
        searxng_language=settings.searxng_language,
        searxng_safesearch=settings.searxng_safesearch,
        searxng_version=settings.searxng_version,
        searxng_engines=settings.searxng_engines, user_agent=settings.user_agent,
        timeout=settings.web_timeout_seconds, search_timeout=settings.searxng_timeout_seconds,
        max_search_results=settings.max_search_results,
        max_chars_per_page=settings.max_chars_per_page,
        max_response_bytes=settings.web_max_response_bytes,
    )
    providers = build_providers(
        settings.provider_mode, settings.openai_base_url, settings.openrouter_base_url
    )
    provider_status = {
        name: {
            "configured": bool(os.getenv("OPENAI_API_KEY" if name == "openai" else "OPENROUTER_API_KEY")),
            "reachable": None, "last_checked_at": None, "status": "Not checked",
        }
        for name in providers
    }
    engine = ExperimentEngine(db, providers, tools)
    analysis = AnalysisEngine(db)
    paper = PaperAnalysis(db)
    exports = ExportService(db, analysis, settings.export_root)
    lifecycle = ResearchLifecycle(db, analysis)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        db.migrate()
        fixture = Path(__file__).resolve().parents[1] / "benchmark" / "v2_fixture.json"
        if fixture.exists():
            db.import_benchmark(fixture)
        db.initialize_research_benchmarks(Path(__file__).resolve().parents[1])
        db.recover_interrupted()
        yield
        for task in engine.tasks.values():
            if not task.done():
                task.cancel()

    app = FastAPI(title="HarnessShift v3", version="3.2.3", lifespan=lifespan)
    app.state.db, app.state.engine, app.state.settings, app.state.tools = db, engine, settings, tools
    app.add_middleware(
        CORSMiddleware, allow_origins=list(settings.cors_origins), allow_credentials=True,
        allow_methods=["*"], allow_headers=["*"],
    )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True, "version": "3.2.3", "database": db.path.exists(),
            "provider_mode": settings.provider_mode, "live_dispatch_enabled": settings.provider_mode == "live",
            "warning": "Mock provider outputs are test-only." if settings.provider_mode == "mock" else None,
        }

    @app.get("/api/models")
    def models() -> list[dict[str, Any]]:
        return db.fetch_all("SELECT * FROM models ORDER BY family,generation")

    @app.get("/api/providers/status")
    def providers_status() -> dict[str, Any]:
        return provider_status

    @app.post("/api/providers/check")
    async def check_providers() -> dict[str, Any]:
        """Explicit, catalog-only connectivity check; never called on page load."""
        models_by_provider: dict[str, list[str]] = {}
        for model in db.fetch_all("SELECT provider,model_id FROM models WHERE enabled=1"):
            models_by_provider.setdefault(model["provider"], []).append(model["model_id"])
        for name, adapter in providers.items():
            checked_at = utcnow()
            result = await adapter.health(models_by_provider.get(name, []))
            provider_status[name] = {
                "configured": result.get("code") != "API_KEY_MISSING",
                "reachable": True if result.get("code") in {"OK", "MODEL_UNAVAILABLE", "MOCK_ONLY"} else False,
                "last_checked_at": checked_at,
                "status": result.get("code", "UNAVAILABLE"), "detail": result.get("message"),
            }
        return provider_status

    @app.post("/api/models/preflight")
    async def model_preflight() -> dict[str, Any]:
        rows = db.fetch_all("SELECT * FROM models WHERE enabled=1 ORDER BY family,generation")
        grouped: dict[str, list[str]] = {}
        for model in rows: grouped.setdefault(model["provider"], []).append(model["model_id"])
        checks = {name: await providers[name].health(ids) for name, ids in grouped.items()}
        checked_at = utcnow()
        result = []
        for model in rows:
            provider_result = checks[model["provider"]]
            available = provider_result.get("models", {}).get(model["model_id"], False)
            result.append({
                "configured": provider_result.get("code") != "API_KEY_MISSING",
                "provider": model["provider"], "model_id": model["model_id"],
                "available": available, "tool_support": model["tool_support"],
                "status": "AVAILABLE" if available else provider_result.get("code", "UNAVAILABLE"),
                "status_detail": provider_result.get("message") or (None if available else "Exact model ID not found; HarnessShift will not substitute another model."),
                "checked_at": checked_at,
            })
        return {"checked_at": checked_at, "models": result, "ready": all(item["available"] for item in result)}

    @app.get("/api/presets/pilot-0")
    def pilot_zero() -> dict[str, Any]:
        return preset_for("pilot-0")

    def preset_for(slug: str) -> dict[str, Any]:
        definition = next((item for item in STAGE_DEFINITIONS if item["slug"] == slug), None)
        if not definition:
            raise HTTPException(404, "Unknown research stage")
        model_ids = [item["model_id"] for item in db.fetch_all("SELECT model_id FROM models WHERE enabled=1 ORDER BY rowid")]
        if slug == "pilot-0":
            task_ids = [item["task_id"] for item in db.fetch_all("SELECT task_id FROM tasks WHERE benchmark_version='v2-fixture-1' ORDER BY task_id LIMIT 5")]
            mode = "engineering_smoke"
        elif slug == "pilot-1":
            task_ids = [item["task_id"] for item in db.fetch_all(
                "SELECT task_id FROM benchmark_members WHERE benchmark_version='v2-pilot1-2' ORDER BY position"
            )]
            mode = "research_pilot"
        elif slug == "pilot-2":
            task_ids = [item["task_id"] for item in db.fetch_all("SELECT task_id FROM benchmark_members WHERE benchmark_version='v2-pilot2-2' ORDER BY position")]
            mode = "stability_pilot"
        else:
            task_ids = [item["task_id"] for item in db.fetch_all("SELECT task_id FROM benchmark_members WHERE benchmark_version='v2' ORDER BY position")]
            mode = "full_experiment"
        models = db.fetch_all("SELECT * FROM models WHERE enabled=1 ORDER BY rowid")
        value = {
            "name": definition["name"], "mode": mode, "stage": definition["id"],
            "benchmark_version": definition["benchmark"], "selected_model_ids": model_ids,
            "selected_harnesses": ["H0", "H1", "H2", "H3"], "selected_task_ids": task_ids,
            "repetitions": definition["repetitions"], "temperature": 0,
            "seed": {"PILOT_0": 42, "PILOT_1": 1101, "PILOT_2": 2203, "FULL_EXPERIMENT": 8640}[definition["id"]],
            "randomize_order": True,
            "limits": {"max_tool_calls": 3, "max_iterations": 4, "max_output_tokens": 1024, "max_total_tokens": 8192, "timeout_seconds": 120, "max_search_results": settings.max_search_results, "max_pages_per_run": settings.max_pages_per_run, "max_chars_per_page": settings.max_chars_per_page},
            "global_concurrency": int(os.getenv("DEFAULT_GLOBAL_CONCURRENCY", "3")),
            "provider_limits": {
                "openai": {"max_concurrency": int(os.getenv("DEFAULT_OPENAI_CONCURRENCY", "1")), "requests_per_minute": 30, "cooldown_seconds": 2, "max_retries": 3},
                "openrouter": {"max_concurrency": int(os.getenv("DEFAULT_OPENROUTER_CONCURRENCY", "2")), "requests_per_minute": 30, "cooldown_seconds": 2, "max_retries": 3},
            },
            "budget": {"global_cap_usd": float(os.getenv("GLOBAL_BUDGET_CAP", "10")), "provider_caps_usd": {"openai": float(os.getenv("OPENAI_BUDGET_CAP", "5")), "openrouter": float(os.getenv("OPENROUTER_BUDGET_CAP", "5"))}},
            "pricing_acknowledged": False,
            "planned_runs": definition["planned_run_count"],
            "target_planned_runs": definition["planned_run_count"],
            "cost_plan": estimate_cost(models, definition),
            "evidence_label": definition["evidence_label"],
        }
        return value

    @app.get("/api/presets/{slug}")
    def stage_preset(slug: str) -> dict[str, Any]:
        stage = next((item for item in lifecycle.stages()["stages"] if item["slug"] == slug), None)
        if not stage:
            raise HTTPException(404, "Unknown research stage")
        return {**preset_for(slug), "stage_status": stage["status"], "requirements": stage["requirements"], "can_load": stage["can_load"]}

    @app.get("/api/research/stages")
    def research_stages() -> dict[str, Any]:
        value = lifecycle.stages()
        models = db.fetch_all("SELECT * FROM models WHERE enabled=1 ORDER BY rowid")
        value["stages"] = [
            {**stage, "cost_plan": estimate_cost(models, stage)} for stage in value["stages"]
        ]
        return value

    @app.get("/api/research/pilot-1/review")
    def pilot1_review() -> dict[str, Any]:
        stage = next(item for item in lifecycle.stages()["stages"] if item["id"] == "PILOT_1")
        if not stage["experiment_id"]:
            raise HTTPException(409, "Pilot 1 has not been created")
        return lifecycle.pilot1_review(stage["experiment_id"])

    @app.post("/api/research/pilot-2/skip", status_code=201)
    def skip_pilot2(payload: SkipPilot2Confirmation) -> dict[str, Any]:
        stages = lifecycle.stages()["stages"]
        pilot1 = next(item for item in stages if item["id"] == "PILOT_1")
        pilot2 = next(item for item in stages if item["id"] == "PILOT_2")
        if pilot2["status"] in {"RUNNING", "COMPLETED"}:
            raise HTTPException(409, "Pilot 2 cannot be skipped after execution has started")
        if pilot1["status"] != "COMPLETED":
            raise HTTPException(409, "Pilot 1 must be completed before Pilot 2 can be skipped")
        if db.fetch_one("SELECT 1 AS yes FROM stage_actions WHERE stage_id='PILOT_2' AND action='SKIPPED'"):
            raise HTTPException(409, "Pilot 2 has already been explicitly skipped")
        action_id = f"ACTION-{uuid.uuid4().hex}"
        text = f"Pilot 2 skipped by researcher. Replication will instead be incorporated into the Full Experiment. Reason: {payload.reason}"
        with db.transaction() as connection:
            connection.execute(
                "INSERT INTO stage_actions(action_id,stage_id,action,metadata_json,created_at) VALUES (?,?,?,?,?)",
                (action_id, "PILOT_2", "SKIPPED", canonical_json({"reason": payload.reason}), utcnow()),
            )
            connection.execute(
                "INSERT INTO decision_log(entry_id,experiment_id,author,category,text,created_at) VALUES (?,?,?,?,?,?)",
                (f"NOTE-{uuid.uuid4().hex}", None, "researcher", "methodology", text, utcnow()),
            )
        return {"action_id": action_id, "status": "SKIPPED", "decision": text}

    @app.post("/api/benchmarks/v2/freeze")
    def freeze_benchmark(_: FreezeBenchmarkConfirmation) -> dict[str, Any]:
        summary = lifecycle.benchmark_summary()
        if summary["status"] == "FROZEN":
            raise HTTPException(409, "Benchmark v2 is already frozen; changes require a new version")
        if summary["ready_task_count"] != 72:
            raise HTTPException(409, f"Benchmark v2 has {summary['ready_task_count']} / 72 valid tasks")
        tasks = db.fetch_all(
            """SELECT t.* FROM benchmark_members bm JOIN tasks t ON t.task_id=bm.task_id
            WHERE bm.benchmark_version='v2' ORDER BY bm.position"""
        )
        digest = sha256_json(tasks)
        with db.transaction() as connection:
            connection.execute(
                "UPDATE benchmark_versions SET status='FROZEN',manifest_hash=?,frozen_at=? WHERE benchmark_version='v2'",
                (digest, utcnow()),
            )
            connection.execute(
                "INSERT INTO decision_log(entry_id,experiment_id,author,category,text,created_at) VALUES (?,?,?,?,?,?)",
                (f"NOTE-{uuid.uuid4().hex}", None, "researcher", "methodology", "Benchmark v2 frozen.", utcnow()),
            )
        return lifecycle.benchmark_summary()

    @app.patch("/api/models/{model_id:path}")
    def update_model(model_id: str, payload: ModelUpdate) -> dict[str, Any]:
        values = payload.model_dump(exclude_unset=True)
        if not values:
            raise HTTPException(400, "No model fields supplied")
        values["updated_at"] = utcnow()
        if "replacement_model_id" in values:
            values["model_id"] = values.pop("replacement_model_id")
        assignments = ",".join(f"{field}=?" for field in values)
        normalized = [int(value) if isinstance(value, bool) else value for value in values.values()]
        with db.transaction() as connection:
            result = connection.execute(f"UPDATE models SET {assignments} WHERE model_id=?", (*normalized, model_id))
            if not result.rowcount:
                raise HTTPException(404, "Model not found")
        return db.fetch_one("SELECT * FROM models WHERE model_id=?", (model_id,))  # type: ignore[return-value]

    @app.post("/api/diagnostics", status_code=201)
    async def run_diagnostic(payload: DiagnosticRequest) -> dict[str, Any]:
        model = db.fetch_one("SELECT * FROM models WHERE model_id=? AND enabled=1", (payload.model_id,))
        if not model: raise HTTPException(404, "Exact model ID is not configured; no substitute will be used")
        diagnostic_id, now = f"DIAG-{uuid.uuid4().hex}", utcnow()
        with db.transaction() as connection:
            connection.execute("INSERT INTO diagnostics(diagnostic_id,provider,model_id,diagnostic_type,status,created_at) VALUES (?,?,?,?,?,?)", (diagnostic_id, model["provider"], payload.model_id, payload.diagnostic_type, "RUNNING", now))
        try:
            prompt = "Return exactly: OK" if payload.diagnostic_type == "text" else "Use the calculator to compute 7 * 8 and return the number."
            tool_schema = tools.schemas(["calculator"]) if payload.diagnostic_type == "calculator" else None
            result = await providers[model["provider"]].generate(model_id=payload.model_id, messages=[{"role": "user", "content": prompt}], max_tokens=32, temperature=0, seed=1, tools=tool_schema)
            if result.tool_calls and payload.diagnostic_type == "calculator":
                call = result.tool_calls[0]; output, _ = tools.execute(call.id, call.arguments); call_id = call.call_id or "diagnostic_call"
                call.call_id = call_id
                result = await providers[model["provider"]].generate(model_id=payload.model_id, messages=[{"role": "user", "content": prompt}, *provider_continuation_messages(result), {"type": "function_call_output", "call_id": call_id, "output": json.dumps(output)}], max_tokens=32, temperature=0, seed=1, tools=tool_schema)
            with db.transaction() as connection:
                connection.execute("UPDATE diagnostics SET status='COMPLETED',response_text=?,usage_json=?,provider_metadata_json=?,completed_at=? WHERE diagnostic_id=?", (result.final_answer, canonical_json(result.usage), canonical_json(result.provider_metadata), utcnow(), diagnostic_id))
        except ProviderError as exc:
            with db.transaction() as connection:
                connection.execute("UPDATE diagnostics SET status='FAILED',error_code=?,error_message=?,completed_at=? WHERE diagnostic_id=?", (exc.code, exc.message, utcnow(), diagnostic_id))
        return db.fetch_one("SELECT * FROM diagnostics WHERE diagnostic_id=?", (diagnostic_id,))  # type: ignore[return-value]

    @app.get("/api/tasks")
    def tasks(benchmark_version: str | None = None) -> list[dict[str, Any]]:
        rows = db.fetch_all("SELECT * FROM tasks WHERE benchmark_version=? ORDER BY task_id", (benchmark_version,)) if benchmark_version else db.fetch_all("SELECT * FROM tasks ORDER BY benchmark_version,task_id")
        return [task_from_row(row) for row in rows]

    @app.post("/api/experiments", status_code=201)
    def create_experiment(payload: ExperimentCreate) -> dict[str, Any]:
        model_count = db.fetch_one(
            f"SELECT COUNT(*) AS count FROM models WHERE enabled=1 AND model_id IN ({','.join('?' for _ in payload.selected_model_ids)})",
            tuple(payload.selected_model_ids),
        )["count"]  # type: ignore[index]
        if payload.stage:
            task_count = db.fetch_one(
                f"""SELECT COUNT(*) AS count FROM benchmark_members WHERE benchmark_version=?
                AND task_id IN ({','.join('?' for _ in payload.selected_task_ids)})""",
                (payload.benchmark_version, *payload.selected_task_ids),
            )["count"]  # type: ignore[index]
        else:
            task_count = db.fetch_one(
                f"SELECT COUNT(*) AS count FROM tasks WHERE benchmark_version=? AND task_id IN ({','.join('?' for _ in payload.selected_task_ids)})",
                (payload.benchmark_version, *payload.selected_task_ids),
            )["count"]  # type: ignore[index]
        if model_count != len(payload.selected_model_ids):
            raise HTTPException(422, "One or more selected models are missing or disabled")
        if task_count != len(payload.selected_task_ids):
            raise HTTPException(422, "One or more selected tasks do not match the benchmark version")
        if payload.stage:
            stage = next(item for item in lifecycle.stages()["stages"] if item["id"] == payload.stage)
            expected = (stage["model_count"], stage["harness_count"], stage["task_count"], stage["repetitions"])
            actual = (
                len(payload.selected_model_ids), len(payload.selected_harnesses),
                len(payload.selected_task_ids), payload.repetitions,
            )
            if actual != expected:
                raise HTTPException(422, f"{payload.stage} requires matrix {expected}; received {actual}")
            superseded = db.get_experiment(payload.supersedes_experiment_id) if payload.supersedes_experiment_id else None
            valid_repair_supersession = bool(
                payload.stage == "PILOT_1"
                and superseded
                and superseded["status"] in {
                    ExperimentStatus.COMPLETED, ExperimentStatus.PAUSED, ExperimentStatus.STOPPED,
                }
                and superseded["manifest"].get("stage") == "PILOT_1"
                and not _runtime_compatibility(superseded["manifest"])["compatible"]
            )
            if payload.supersedes_experiment_id and not valid_repair_supersession:
                raise HTTPException(409, "Fresh Pilot 1 supersession requires an incompatible terminal or paused Pilot 1 source")
            if not stage["can_load"] and payload.stage != "PILOT_0" and not valid_repair_supersession:
                missing = [requirement["label"] for requirement in stage["requirements"] if not requirement["met"]]
                detail = "; ".join(missing) or "the stage already has a completed experiment"
                raise HTTPException(409, "Stage is blocked: " + detail)
        providers_needed = {model["provider"] for model in db.fetch_all(f"SELECT provider FROM models WHERE model_id IN ({','.join('?' for _ in payload.selected_model_ids)})", tuple(payload.selected_model_ids))}
        if not providers_needed.issubset(payload.provider_limits):
            raise HTTPException(422, "Rate limits must be configured for every selected provider")
        if payload.supersedes_experiment_id:
            existing = db.fetch_one(
                """SELECT experiment_id FROM experiments
                WHERE json_extract(manifest_json,'$.supersedes_experiment_id')=?
                AND status IN ('DRAFT','LOCKED','RUNNING','PAUSED') ORDER BY created_at DESC LIMIT 1""",
                (payload.supersedes_experiment_id,),
            )
            if existing:
                existing_item = db.get_experiment(existing["experiment_id"])
                if existing_item and existing_item["status"] == ExperimentStatus.DRAFT and payload.cost_plan:
                    updated_manifest = {**existing_item["manifest"], "cost_plan": payload.cost_plan}
                    with db.transaction() as connection:
                        connection.execute(
                            "UPDATE experiments SET manifest_json=? WHERE experiment_id=? AND status='DRAFT'",
                            (canonical_json(updated_manifest), existing["experiment_id"]),
                        )
                    existing_item = db.get_experiment(existing["experiment_id"])
                return existing_item  # type: ignore[return-value]
        created = db.create_experiment(payload.model_dump(mode="json"))
        if payload.supersedes_experiment_id:
            text = (
                f"{created['experiment_id']} created as a fresh versioned Pilot 1 replacement for "
                f"{payload.supersedes_experiment_id}. Historical evidence remains immutable and is not retried."
            )
            with db.transaction() as connection:
                connection.execute(
                    "INSERT INTO decision_log(entry_id,experiment_id,author,category,text,created_at) VALUES (?,?,?,?,?,?)",
                    (f"NOTE-{uuid.uuid4().hex}", created["experiment_id"], "system", "methodology", text, utcnow()),
                )
        return created

    @app.get("/api/experiments")
    def experiments() -> list[dict[str, Any]]:
        return db.list_experiments()

    @app.patch("/api/experiments/{experiment_id}/budget")
    def update_budget(experiment_id: str, payload: BudgetConfig) -> dict[str, Any]:
        item = db.get_experiment(experiment_id)
        if not item:
            raise HTTPException(404, "Experiment not found")
        if item["status"] != "DRAFT":
            raise HTTPException(409, "Budget caps can only be changed before experiment lock")
        manifest = {**item["manifest"], "budget": payload.model_dump(), "budget_caps_confirmed": True}
        with db.transaction() as connection:
            connection.execute(
                "UPDATE experiments SET manifest_json=? WHERE experiment_id=?",
                (canonical_json(manifest), experiment_id),
            )
        return db.get_experiment(experiment_id)  # type: ignore[return-value]

    @app.get("/api/experiments/{experiment_id}")
    def experiment(experiment_id: str) -> dict[str, Any]:
        result = db.get_experiment(experiment_id)
        if not result:
            raise HTTPException(404, "Experiment not found")
        runs = db.list_runs(experiment_id)
        counts: dict[str, int] = {}
        for run in (item for item in runs if item.get("parent_run_id") is None):
            counts[run["status"]] = counts.get(run["status"], 0) + 1
        result["run_counts"] = counts
        result["planned_runs"] = len(result["manifest"]["selected_model_ids"]) * len(result["manifest"]["selected_harnesses"]) * len(result["manifest"]["selected_task_ids"]) * result["manifest"]["repetitions"]
        result["retry_summary"] = db.retry_summary(experiment_id)
        result["runtime_compatibility"] = _runtime_compatibility(result["manifest"])
        result["cost_tracking"] = _cost_tracking(result["manifest"])
        return result

    @app.post("/api/experiments/{experiment_id}/lock")
    def lock(experiment_id: str) -> dict[str, Any]:
        item = db.get_experiment(experiment_id)
        if not item:
            raise HTTPException(404, "Experiment not found")
        stage_id = item["manifest"].get("stage")
        if stage_id == "FULL_EXPERIMENT":
            stage = next(value for value in lifecycle.stages()["stages"] if value["id"] == stage_id)
            missing = [requirement["label"] for requirement in stage["requirements"] if not requirement["met"]]
            caps = item["manifest"].get("budget", {})
            if not item["manifest"].get("budget_caps_confirmed"):
                missing.append("Researcher-confirmed hard caps")
            if not caps.get("global_cap_usd") or not all(
                caps.get("provider_caps_usd", {}).get(provider) for provider in ("openai", "openrouter")
            ):
                missing.append("Explicit OpenAI, OpenRouter, and global hard caps")
            if missing:
                raise HTTPException(409, "Full Experiment cannot be locked: " + "; ".join(missing))
        try:
            locked = db.lock_experiment(experiment_id, _snapshot(db, item["manifest"], tools.search_metadata()))
            if stage_id:
                text = "Full Experiment locked." if stage_id == "FULL_EXPERIMENT" else f"{stage_id.replace('_', ' ').title()} experiment locked."
                with db.transaction() as connection:
                    connection.execute(
                        "INSERT INTO decision_log(entry_id,experiment_id,author,category,text,created_at) VALUES (?,?,?,?,?,?)",
                        (f"NOTE-{uuid.uuid4().hex}", experiment_id, "system", "methodology", text, utcnow()),
                    )
            return locked
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/experiments/{experiment_id}/preflight")
    async def preflight(experiment_id: str) -> dict[str, Any]:
        item = db.get_experiment(experiment_id)
        if not item or not item["manifest_hash"]:
            raise HTTPException(409, "Lock the experiment before preflight")
        manifest = item["manifest"]
        selected = db.fetch_all(f"SELECT * FROM models WHERE model_id IN ({','.join('?' for _ in manifest['selected_model_ids'])})", tuple(manifest["selected_model_ids"]))
        commit = manifest.get("reproducibility", {}).get("git_commit_hash")
        selected_tasks = [task_from_row(db.fetch_one("SELECT * FROM tasks WHERE task_id=?", (task_id,))) for task_id in manifest["selected_task_ids"]]  # type: ignore[arg-type]
        checks: list[dict[str, Any]] = [
            {"section": "System", "id": "database", "ok": True, "message": "Persistent database available"},
            {"section": "System", "id": "sse", "ok": True, "message": "Replayable SSE endpoint enabled"},
            {"section": "System", "id": "git", "ok": bool(commit and not commit.startswith("unavailable")) or settings.provider_mode == "mock", "message": f"Git commit captured: {commit}" if commit else "No Git commit was captured"},
            {"section": "Benchmark", "id": "benchmark", "ok": len(selected_tasks) == len(manifest["selected_task_ids"]), "message": f"{len(selected_tasks)} selected fixture tasks valid"},
            {"section": "Harnesses", "id": "harnesses", "ok": set(manifest["selected_harnesses"]).issubset({"H0", "H1", "H2", "H3"}), "message": "All selected bounded harnesses loaded"},
            {"section": "Research configuration", "id": "global_budget", "ok": manifest["budget"]["global_cap_usd"] > 0, "message": "Global budget cap configured"},
            {"section": "Research configuration", "id": "scheduler", "ok": all(model["provider"] in manifest["provider_limits"] for model in selected), "message": "Provider rate limits configured"},
        ]
        providers_selected = {model["provider"] for model in selected}
        for provider in sorted(providers_selected):
            cap = manifest["budget"]["provider_caps_usd"].get(provider)
            checks.append({"section": "Research configuration", "id": f"budget:{provider}", "ok": bool(cap and cap > 0), "message": f"{provider.title()} budget cap configured" if cap else f"{provider.title()} budget cap is missing"})
        required_tools = {tool for task in selected_tasks if task["tool_requirement"] not in {"none", "optional"} for tool in task["allowed_tools"]}
        search_required = "web_search" in required_tools
        if search_required:
            search_health = tools.check_search()
            checks.extend([
                {"section": "Required tools", "id": "searxng:configured", "ok": bool(search_health["configured"]), "required": True, "message": "SearXNG configured" if search_health["configured"] else search_health.get("message", "SearXNG is not configured")},
                {"section": "Required tools", "id": "searxng:reachable", "ok": bool(search_health["reachable"]), "required": True, "message": "SearXNG reachable" if search_health["reachable"] else search_health.get("message", "SearXNG is unavailable")},
                {"section": "Required tools", "id": "searxng:json", "ok": bool(search_health["json_enabled"]), "required": True, "message": "SearXNG JSON API enabled" if search_health["json_enabled"] else search_health.get("message", "SearXNG JSON API is unavailable")},
            ])
        else:
            checks.append({"section": "Not required", "id": "searxng:not-required", "ok": True, "required": False, "message": "SearXNG not required by this experiment"})
        tool_health = tools.health()
        for tool, health in sorted(tool_health.items()):
            required = tool in required_tools
            ok = bool(health.get("usable")) if required else True
            checks.append({"section": "Required tools" if required else "Not required", "id": f"tool:{tool}", "ok": ok, "required": required, "message": "Configured, read-only, and security policy enabled" if required and ok else "Required by selected tasks but unavailable" if required else "Not required by this experiment"})
        by_provider: dict[str, list[str]] = {}
        frozen_pricing = manifest.get("reproducibility", {}).get("pricing_snapshot", {})
        for model in selected:
            by_provider.setdefault(model["provider"], []).append(model["model_id"])
            model_pricing = frozen_pricing.get(model["model_id"], {})
            if settings.provider_mode == "live" and (
                model_pricing.get("input_price_per_1m") is None
                or model_pricing.get("output_price_per_1m") is None
            ):
                checks.append({"section": "Research configuration", "id": f"pricing:{model['model_id']}", "ok": bool(manifest.get("pricing_acknowledged")), "message": "Missing frozen pricing acknowledged; experiment cost will be reported as not tracked" if manifest.get("pricing_acknowledged") else "Pricing is unverified; explicit acknowledgment was not recorded before lock"})
        if settings.provider_mode == "disabled":
            checks.append({"section": "Providers", "id": "providers", "ok": False, "message": "Provider dispatch is disabled. Set HARNESSHIFT_PROVIDER_MODE=live and restart."})
        else:
            results = await asyncio.gather(*(providers[provider].health(model_ids) for provider, model_ids in by_provider.items()))
            healthy_models: set[str] = set()
            for provider, result in zip(by_provider, results, strict=True):
                checks.append({"section": "Providers / Models", "id": f"provider:{provider}", "ok": result["ok"], "message": result.get("message") or (f"{sum(result.get('models', {}).values())}/{len(by_provider[provider])} exact models available"), "details": result})
                provider_status[provider] = {"configured": result.get("code") != "API_KEY_MISSING", "reachable": result.get("code") in {"OK", "MODEL_UNAVAILABLE", "MOCK_ONLY"}, "last_checked_at": utcnow(), "status": result.get("code"), "detail": result.get("message")}
                healthy_models.update(model_id for model_id, ok in result.get("models", {}).items() if ok)
            calculator_schemas = tools.schemas(["calculator"])
            if calculator_schemas:
                semaphores = {
                    provider: asyncio.Semaphore(max(1, int(manifest["provider_limits"][provider]["max_concurrency"])))
                    for provider in by_provider
                }

                async def canary(model: dict[str, Any]) -> dict[str, Any]:
                    if model["model_id"] not in healthy_models:
                        return {"ok": False, "code": "MODEL_UNAVAILABLE", "message": "Model health check failed", "model_id": model["model_id"], "calls": 0}
                    async with semaphores[model["provider"]]:
                        return await model_capability_canary(
                            providers[model["provider"]], model["model_id"], calculator_schemas[0],
                        )

                canary_results = await asyncio.gather(*(canary(model) for model in selected))
                for result in canary_results:
                    checks.append({
                        "section": "Model call contract", "id": f"canary:{result['model_id']}",
                        "ok": result["ok"], "message": "Text, JSON, tool call, and continuation passed" if result["ok"] else result.get("message", result["code"]),
                        "details": result,
                    })
            else:
                checks.append({"section": "Model call contract", "id": "canary:calculator", "ok": False, "message": "Calculator schema unavailable for capability canaries"})
        ready = all(check["ok"] for check in checks if check.get("required", True))
        preflight_id = f"PF-{uuid.uuid4().hex}"
        expires_at = datetime.now(UTC) + timedelta(minutes=15)
        with db.transaction() as connection:
            connection.execute("INSERT INTO preflights(preflight_id,experiment_id,manifest_hash,ready,checks_json,created_at,expires_at) VALUES (?,?,?,?,?,?,?)", (preflight_id, experiment_id, item["manifest_hash"], int(ready), canonical_json(checks), utcnow(), expires_at.isoformat()))
        return {"preflight_id": preflight_id, "ready": ready, "checks": checks, "expires_at": expires_at.isoformat(), "provider_mode": settings.provider_mode}

    @app.post("/api/experiments/{experiment_id}/start", status_code=202)
    async def start(experiment_id: str, payload: StartConfirmation) -> dict[str, str]:
        item = db.get_experiment(experiment_id)
        preflight = db.fetch_one("SELECT * FROM preflights WHERE preflight_id=? AND experiment_id=?", (payload.preflight_id, experiment_id))
        if not item or item["status"] not in {ExperimentStatus.LOCKED, ExperimentStatus.PAUSED}:
            raise HTTPException(409, "Experiment must be locked or paused")
        compatibility = _runtime_compatibility(item["manifest"])
        if not compatibility["compatible"]:
            raise HTTPException(409, compatibility["message"] + " " + "; ".join(compatibility["mismatches"]))
        if item["manifest"].get("stage") == "FULL_EXPERIMENT" and payload.confirmation != "START FULL PAPER EXPERIMENT":
            raise HTTPException(409, "Full Experiment requires the deliberate paper-experiment confirmation")
        if not preflight or not preflight["ready"] or preflight["manifest_hash"] != item["manifest_hash"] or datetime.fromisoformat(preflight["expires_at"]) < datetime.now(UTC):
            raise HTTPException(409, "A current successful preflight is required")
        engine.start(experiment_id)
        return {"status": "RUNNING"}

    @app.post("/api/experiments/{experiment_id}/pause")
    def pause(experiment_id: str) -> dict[str, str]:
        engine.pause(experiment_id)
        return {"status": "PAUSED"}

    @app.post("/api/experiments/{experiment_id}/resume", status_code=202)
    async def resume(experiment_id: str) -> dict[str, str]:
        item = db.get_experiment(experiment_id)
        if not item or item["status"] != ExperimentStatus.PAUSED:
            raise HTTPException(409, "Experiment is not paused")
        compatibility = _runtime_compatibility(item["manifest"])
        if not compatibility["compatible"]:
            raise HTTPException(409, compatibility["message"] + " " + "; ".join(compatibility["mismatches"]))
        engine.resume(experiment_id)
        return {"status": "RUNNING"}

    @app.post("/api/experiments/{experiment_id}/stop")
    def stop(experiment_id: str, _: StopConfirmation) -> dict[str, str]:
        engine.stop(experiment_id)
        return {"status": "STOPPED"}

    @app.post("/api/experiments/{experiment_id}/retry-failed", status_code=202)
    async def retry_failed(experiment_id: str, _: RetryConfirmation) -> dict[str, Any]:
        item = db.get_experiment(experiment_id)
        if not item:
            raise HTTPException(404, "Experiment not found")
        compatibility = _runtime_compatibility(item["manifest"])
        if not compatibility["compatible"]:
            raise HTTPException(409, compatibility["message"] + " " + "; ".join(compatibility["mismatches"]))
        if settings.provider_mode == "disabled":
            raise HTTPException(
                409,
                "Provider dispatch is disabled. Load the backend environment and restart before retrying failed runs.",
            )
        if settings.provider_mode == "live":
            required_providers = {
                row["provider"]
                for row in db.fetch_all(
                    """SELECT DISTINCT source.provider FROM runs AS source
                    WHERE source.experiment_id=? AND (
                        (source.retry_kind IS NOT NULL AND source.status='QUEUED')
                        OR (
                            source.status IN ('FAILED','TIMEOUT','MODEL_UNAVAILABLE')
                            AND NOT EXISTS (
                                SELECT 1 FROM runs AS child
                                WHERE child.parent_run_id=source.run_id AND child.status!='CANCELLED'
                            )
                        )
                    )""",
                    (experiment_id,),
                )
            }
            key_names = {"openai": "OPENAI_API_KEY", "openrouter": "OPENROUTER_API_KEY"}
            missing = [
                key_names[provider]
                for provider in sorted(required_providers)
                if provider in key_names and not os.getenv(key_names[provider])
            ]
            if missing:
                raise HTTPException(
                    409,
                    f"Retry blocked because required provider keys are missing: {', '.join(missing)}",
                )
        try:
            prepared = db.create_retry_runs(experiment_id)
        except KeyError as exc:
            raise HTTPException(404, "Experiment not found") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if prepared["queued"] == 0:
            raise HTTPException(409, "No failed runs are eligible for retry")
        engine.start(experiment_id)
        return {**prepared, "status": "RUNNING"}

    @app.get("/api/experiments/{experiment_id}/runs")
    def runs(
        experiment_id: str,
        status: str | None = None,
        compact: bool = Query(False),
    ) -> list[dict[str, Any]]:
        return db.list_runs(experiment_id, status, compact)

    @app.get("/api/runs/{run_id}")
    def run(run_id: str) -> dict[str, Any]:
        item = db.get_run(run_id)
        if not item:
            raise HTTPException(404, "Run not found")
        item["events"] = db.events(item["experiment_id"], run_id=run_id)
        item["tool_observations"] = db.fetch_all("SELECT * FROM tool_observations WHERE run_id=? ORDER BY created_at", (run_id,))
        return item

    @app.get("/api/experiments/{experiment_id}/events")
    async def events(
        experiment_id: str,
        request: Request,
        after: int = Query(0, ge=0),
        tail: bool = Query(False),
    ) -> StreamingResponse:
        async def stream():
            cursor = db.latest_event_id(experiment_id) if tail else after
            while not await request.is_disconnected():
                items = db.events(experiment_id, cursor)
                for item in items:
                    cursor = item["event_id"]
                    yield f"id: {cursor}\nevent: {item['event_type']}\ndata: {json.dumps(item)}\n\n"
                if not items:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(1)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/experiments/{experiment_id}/analysis")
    def experiment_analysis(experiment_id: str) -> dict[str, Any]:
        item = db.get_experiment(experiment_id)
        if item and item["manifest"].get("stage") == "FULL_EXPERIMENT" and item["status"] == "COMPLETED":
            paper_result = paper.report(experiment_id)
            result = {
                "empty": False,
                "matrix": paper_result["matrix"], "rankings": paper_result["rankings"],
                "reversals": paper_result["reversals"], "stability": paper_result["rank_stability"],
                "delta_over_h0": paper_result["delta_over_h0"],
                "ranking_integrity": paper_result["ranking_integrity"],
                "ranking_status": paper_result["ranking_status"],
                "qc": paper_result["qc"]["findings"], "qc_summary": paper_result["qc"],
                "paper_analysis": {key: value for key, value in paper_result.items() if key != "final_outcomes"},
                "analysis_version": paper_result["analysis_version"],
                "research_signal": {
                    "label": paper_result["paper_readiness"], "available": True,
                    "delta_over_h0": paper_result["delta_over_h0"],
                    "ranking_reversal_count": len(paper_result["reversals"]),
                    "statistical_note": paper_result["sensitivity"]["conclusion"],
                },
                "totals": {
                    "cost_usd": sum(row["cost_usd"] for row in paper_result["final_outcomes"]),
                    "tokens": sum(row["total_tokens"] for row in paper_result["final_outcomes"]),
                    "tool_calls": sum(row["tool_calls"] for row in paper_result["final_outcomes"]),
                    "execution_latency_ms": sum(row["execution_latency_ms"] for row in paper_result["final_outcomes"]),
                },
            }
        else:
            result = analysis.overview(experiment_id)
        if item and item["manifest"].get("stage") == "PILOT_2":
            pilot1 = next(
                (candidate for candidate in db.list_experiments() if candidate.get("stage") == "PILOT_1" and candidate["status"] == "COMPLETED"),
                None,
            )
            if pilot1:
                result["pilot1_vs_pilot2"] = analysis.compare_rankings(
                    pilot1["experiment_id"], experiment_id, set(item["manifest"]["selected_task_ids"])
                )
        return result

    @app.get("/api/experiments/{experiment_id}/paper-analysis")
    def paper_analysis(experiment_id: str) -> dict[str, Any]:
        result = paper.report(experiment_id)
        return {key: value for key, value in result.items() if key != "final_outcomes"}

    @app.get("/api/experiments/{experiment_id}/final-outcomes")
    def final_outcomes(experiment_id: str) -> list[dict[str, Any]]:
        return paper.final_outcomes(experiment_id)

    @app.post("/api/experiments/{experiment_id}/paper-analysis/finalize")
    def finalize_paper_analysis(experiment_id: str) -> dict[str, Any]:
        return paper.freeze_amendment(experiment_id)

    @app.get("/api/experiments/{experiment_id}/analysis-amendment")
    def analysis_amendment(experiment_id: str) -> dict[str, Any]:
        row = db.fetch_one(
            "SELECT amendment_json FROM analysis_amendments WHERE experiment_id=? AND analysis_version=?",
            (experiment_id, ANALYSIS_VERSION),
        )
        return json.loads(row["amendment_json"]) if row else paper.amendment(experiment_id)

    @app.get("/api/system/health")
    def system_health() -> dict[str, Any]:
        recent = db.fetch_one("SELECT COUNT(*) AS count FROM events WHERE event_type='rate_limit' AND timestamp>=datetime('now','-1 hour')")
        return {"database": {"ok": True}, "providers": provider_status, "provider_mode": settings.provider_mode, "tools": tools.health(), "recent_rate_limits": recent["count"], "active_experiments": [key for key, task in engine.tasks.items() if not task.done()]}

    @app.post("/api/tools/search/check")
    def check_search() -> dict[str, Any]:
        return tools.check_search()

    @app.post("/api/decision-log", status_code=201)
    def add_decision(payload: DecisionLogCreate) -> dict[str, Any]:
        entry_id = f"NOTE-{uuid.uuid4().hex}"
        with db.transaction() as connection:
            connection.execute("INSERT INTO decision_log(entry_id,experiment_id,author,category,text,created_at) VALUES (?,?,?,?,?,?)", (entry_id, payload.experiment_id, payload.author, payload.category, payload.text, utcnow()))
        return db.fetch_one("SELECT * FROM decision_log WHERE entry_id=?", (entry_id,))  # type: ignore[return-value]

    @app.get("/api/decision-log")
    def decision_log(experiment_id: str | None = None) -> list[dict[str, Any]]:
        return db.fetch_all("SELECT * FROM decision_log WHERE experiment_id=? ORDER BY created_at DESC", (experiment_id,)) if experiment_id else db.fetch_all("SELECT * FROM decision_log ORDER BY created_at DESC")

    @app.get("/api/experiments/{experiment_id}/export/runs.{format_name}")
    def export_runs(experiment_id: str, format_name: str) -> Response:
        if format_name not in {"csv", "json", "jsonl"}:
            raise HTTPException(404, "Unsupported export format")
        content, media = exports.runs(experiment_id, format_name)
        return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{experiment_id}-runs.{format_name}"'})

    @app.get("/api/experiments/{experiment_id}/export/table.{format_name}")
    def export_table(experiment_id: str, format_name: str) -> Response:
        if format_name not in {"csv", "json", "latex", "markdown"}:
            raise HTTPException(404, "Unsupported table format")
        content, media = exports.table(experiment_id, format_name)
        extension = {"latex": "tex", "markdown": "md"}.get(format_name, format_name)
        return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{experiment_id}-model-harness.{extension}"'})

    @app.get("/api/experiments/{experiment_id}/export/tables/{table_name}.{format_name}")
    def export_named_table(experiment_id: str, table_name: str, format_name: str) -> Response:
        if format_name not in {"csv", "json", "latex", "markdown"}:
            raise HTTPException(404, "Unsupported table format")
        try:
            content, media = exports.table(experiment_id, format_name, table_name)
        except KeyError as exc:
            raise HTTPException(404, "Unknown paper table") from exc
        extension = {"latex": "tex", "markdown": "md"}.get(format_name, format_name)
        return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{experiment_id}-{table_name}.{extension}"'})

    @app.get("/api/experiments/{experiment_id}/export/figure.{format_name}")
    def export_figure(experiment_id: str, format_name: str, dpi: int = Query(150, ge=72, le=600)) -> Response:
        if format_name not in {"svg", "png", "pdf"}:
            raise HTTPException(404, "Unsupported figure format")
        try:
            content, media = exports.figure(experiment_id, format_name, dpi)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{experiment_id}-heatmap.{format_name}"'})

    @app.get("/api/experiments/{experiment_id}/export/figures/{figure_name}.{format_name}")
    def export_named_figure(
        experiment_id: str, figure_name: str, format_name: str,
        dpi: int = Query(150, ge=72, le=600),
    ) -> Response:
        if format_name in {"csv", "json"}:
            try:
                rows = exports.figure_data(experiment_id, figure_name)
            except KeyError as exc:
                raise HTTPException(404, "Unknown paper figure") from exc
            content = exports._csv(rows).encode() if format_name == "csv" else json.dumps(rows, indent=2).encode()
            return Response(content, media_type="text/csv" if format_name == "csv" else "application/json")
        if format_name not in {"svg", "png", "pdf"}:
            raise HTTPException(404, "Unsupported figure format")
        try:
            content, media = exports.figure(experiment_id, format_name, dpi, figure_name)
        except (KeyError, ValueError, RuntimeError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return Response(content, media_type=media)

    @app.get("/api/experiments/{experiment_id}/export/figures/{figure_name}/metadata.json")
    def export_figure_metadata(experiment_id: str, figure_name: str) -> dict[str, Any]:
        return exports.figure_metadata(experiment_id, figure_name)

    @app.post("/api/experiments/{experiment_id}/export/package")
    def export_package(experiment_id: str) -> FileResponse:
        try:
            path = exports.package(experiment_id)
        except KeyError as exc:
            raise HTTPException(404, "Experiment not found") from exc
        return FileResponse(path, media_type="application/zip", filename=path.name)

    @app.post("/api/experiments/{experiment_id}/export/paper-bundle")
    def export_paper_bundle(experiment_id: str, payload: PaperBundleRequest) -> Response:
        if not payload.sections:
            raise HTTPException(422, "Select at least one paper-export section")
        try:
            content = exports.paper_bundle(
                experiment_id, set(payload.sections), payload.figure_format,
            )
        except KeyError as exc:
            raise HTTPException(404, "Experiment not found") from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return Response(
            content,
            media_type="application/zip",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{experiment_id}-paper-export.zip"'
                ),
            },
        )

    @app.get("/api/experiments/{experiment_id}/export/paper-overview.png")
    def export_paper_overview_png(
        experiment_id: str, dpi: int = Query(150, ge=72, le=300),
    ) -> Response:
        try:
            content = exports.paper_overview_png(experiment_id, dpi)
        except KeyError as exc:
            raise HTTPException(404, "Experiment not found") from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return Response(
            content,
            media_type="image/png",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{experiment_id}-all-paper-figures.png"'
                ),
            },
        )

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("backend.app:app", host="127.0.0.1", port=8000, reload=False)
