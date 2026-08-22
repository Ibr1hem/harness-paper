from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from .domain import HarnessId
from .providers import ProviderAdapter, ProviderError
from .scheduler import ProviderScheduler
from .schemas import HarnessLimits, ProviderMessage
from .tools import ToolError, ToolRegistry

EventCallback = Callable[[str, str | None, dict[str, Any]], Awaitable[None]]
ToolEvidenceCallback = Callable[[str, dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, float], None]


def parse_structured_response(value: str) -> Any:
    """Decode JSON while tolerating provider-added labels and Markdown fences."""
    text = value.strip().lstrip("\ufeff")
    try:
        return json.loads(text)
    except json.JSONDecodeError as direct_error:
        decoder = json.JSONDecoder()
        for index, character in enumerate(text):
            if character not in "{[":
                continue
            try:
                decoded, _ = decoder.raw_decode(text, index)
            except json.JSONDecodeError:
                continue
            return decoded
        raise direct_error


def normalize_operational_plan(value: Any, allowed_tools: list[str]) -> tuple[dict[str, Any], list[str]]:
    """Normalize public plan data without ever broadening the task's tool allow-list."""
    warnings: list[str] = []
    plan = value
    if isinstance(plan, dict):
        for wrapper in ("OPERATIONAL_PLAN_JSON", "operational_plan", "plan"):
            if isinstance(plan.get(wrapper), dict):
                plan = plan[wrapper]
                warnings.append(f"unwrapped_{wrapper.lower()}")
                break
    if isinstance(plan, list) and len(plan) == 1 and isinstance(plan[0], dict):
        plan = plan[0]
        warnings.append("unwrapped_single_item_array")
    if not isinstance(plan, dict):
        warnings.append(f"replaced_{type(plan).__name__}_with_safe_plan")
        plan = {}

    information = plan.get("information_needed")
    if not isinstance(information, list):
        information = []
        warnings.append("defaulted_information_needed")
    else:
        normalized_information = [item.strip() for item in information if isinstance(item, str) and item.strip()]
        if normalized_information != information:
            warnings.append("normalized_information_needed")
        information = normalized_information

    planned = plan.get("planned_tools")
    if not isinstance(planned, list):
        planned = []
        warnings.append("defaulted_planned_tools")
    else:
        normalized_tools = list(dict.fromkeys(item for item in planned if isinstance(item, str) and item in allowed_tools))
        if normalized_tools != planned:
            warnings.append("removed_unknown_or_disallowed_planned_tools")
        planned = normalized_tools

    needs_external = plan.get("needs_external_information")
    if not isinstance(needs_external, bool):
        needs_external = bool(information or planned)
        warnings.append("defaulted_needs_external_information")
    strategy = plan.get("answer_strategy")
    if not isinstance(strategy, str) or not strategy.strip():
        strategy = "Answer the task directly and obey its requested output format."
        warnings.append("defaulted_answer_strategy")

    return {
        "needs_external_information": needs_external,
        "information_needed": information,
        "planned_tools": planned,
        "answer_strategy": strategy.strip(),
    }, warnings


@dataclass
class RuntimeResult:
    final_answer: str
    operational_plan: dict[str, Any] | None = None
    draft: str | None = None
    verification: dict[str, Any] | None = None
    usage: dict[str, int] = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0})
    provider_metadata: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: int = 0
    tool_failures: int = 0
    tool_latency_ms: float = 0
    provider_wait_ms: float = 0
    pages_retrieved: int = 0


class HarnessRuntime:
    VERSION = "harnesses-v3.0"

    def __init__(self, tools: ToolRegistry):
        self.tools = tools

    async def run(
        self, *, harness_id: HarnessId, provider: ProviderAdapter, scheduler: ProviderScheduler,
        provider_id: str, model_id: str, task: dict[str, Any], limits: HarnessLimits,
        temperature: float, seed: int, event: EventCallback, tool_evidence: ToolEvidenceCallback,
    ) -> RuntimeResult:
        async with asyncio.timeout(limits.timeout_seconds):
            if harness_id == HarnessId.H0:
                return await self._h0(provider, scheduler, provider_id, model_id, task, limits, temperature, seed, event)
            if harness_id == HarnessId.H1:
                return await self._tool_loop(provider, scheduler, provider_id, model_id, task, limits, temperature, seed, event, tool_evidence)
            if harness_id == HarnessId.H2:
                return await self._h2(provider, scheduler, provider_id, model_id, task, limits, temperature, seed, event, tool_evidence)
            return await self._h3(provider, scheduler, provider_id, model_id, task, limits, temperature, seed, event, tool_evidence)

    async def _call(self, result: RuntimeResult, provider: ProviderAdapter, scheduler: ProviderScheduler, provider_id: str, model_id: str, messages: list[dict[str, Any]], limits: HarnessLimits, temperature: float, seed: int, event: EventCallback, tools: list[dict[str, Any]] | None = None) -> ProviderMessage:
        await event("model_call", "RUNNING", {"model_id": model_id})
        async def operation() -> ProviderMessage:
            return await provider.generate(model_id=model_id, messages=messages, max_tokens=limits.max_output_tokens, temperature=temperature, seed=seed, tools=tools)
        async def scheduler_event(kind: str, metadata: dict[str, Any]) -> None:
            await event(kind, "RETRY_WAIT" if kind == "retry" else "WAITING_FOR_CAPACITY", metadata)
        message, wait_ms = await scheduler.execute(provider_id, model_id, limits.max_output_tokens, operation, scheduler_event)
        result.provider_wait_ms += wait_ms
        for key in result.usage:
            result.usage[key] += message.usage.get(key, 0)
        result.provider_metadata.append(message.provider_metadata)
        await event("model_response", None, {
            "final_answer": message.final_answer,
            "tool_calls": [call.model_dump(mode="json") for call in message.tool_calls],
            "usage": message.usage,
            "provider_metadata": message.provider_metadata,
        })
        if result.usage["total_tokens"] > limits.max_total_tokens:
            raise ProviderError("Run exceeded max_total_tokens", "TOKEN_LIMIT_EXCEEDED")
        return message

    async def _h0(self, provider: ProviderAdapter, scheduler: ProviderScheduler, provider_id: str, model_id: str, task: dict[str, Any], limits: HarnessLimits, temperature: float, seed: int, event: EventCallback) -> RuntimeResult:
        result = RuntimeResult(final_answer="")
        prompt = f"Answer the task directly. Do not use tools or describe a plan.\nTASK: {task['prompt']}"
        message = await self._call(result, provider, scheduler, provider_id, model_id, [{"role": "user", "content": prompt}], limits, temperature, seed, event)
        if message.tool_calls:
            raise ProviderError("H0 attempted a tool call", "H0_TOOL_INVARIANT")
        result.final_answer = (message.final_answer or "").strip()
        if not result.final_answer:
            raise ProviderError("Empty final answer", "EMPTY_FINAL_ANSWER")
        await event("final_answer", "FINALIZING", {"length": len(result.final_answer)})
        return result

    async def _tool_loop(self, provider: ProviderAdapter, scheduler: ProviderScheduler, provider_id: str, model_id: str, task: dict[str, Any], limits: HarnessLimits, temperature: float, seed: int, event: EventCallback, tool_evidence: ToolEvidenceCallback, initial_messages: list[dict[str, str]] | None = None, result: RuntimeResult | None = None) -> RuntimeResult:
        result = result or RuntimeResult(final_answer="")
        allowed = task.get("allowed_tools", [])
        tool_instruction = (
            f"The only allowed tool names are: {', '.join(allowed)}. Do not invent aliases or other tool names."
            if allowed else "No tools are available or allowed. Do not call a tool."
        )
        messages = initial_messages or [{"role": "user", "content": f"Use allowed read-only tools only when useful, then provide a final answer. {tool_instruction}\nTASK: {task['prompt']}"}]
        schemas = self.tools.schemas(allowed)
        for iteration in range(limits.max_iterations):
            message = await self._call(result, provider, scheduler, provider_id, model_id, messages, limits, temperature, seed + iteration, event, schemas)
            if not message.tool_calls:
                result.final_answer = (message.final_answer or "").strip()
                if not result.final_answer:
                    raise ProviderError("Empty final answer", "EMPTY_FINAL_ANSWER")
                await event("final_answer", "FINALIZING", {"length": len(result.final_answer)})
                return result
            for call in message.tool_calls:
                if result.tool_calls >= limits.max_tool_calls:
                    raise ProviderError("Tool call limit exceeded", "TOOL_LIMIT_EXCEEDED")
                if call.id not in allowed:
                    result.tool_calls += 1
                    result.tool_failures += 1
                    error = {
                        "code": "DISALLOWED_TOOL", "message": f"Tool {call.id} is not allowed for this task",
                        "infrastructure": False, "retryable": False, "rate_limited": False,
                    }
                    call_id = call.call_id or f"call_{result.tool_calls}"
                    await event("tool_call_rejected", "TOOL_EXECUTION", {"tool_id": call.id, "iteration": iteration, "allowed_tools": allowed})
                    tool_evidence(call.id, call.arguments, None, error, 0)
                    messages.append({"type": "function_call", "call_id": call_id, "name": call.id, "arguments": json.dumps(call.arguments)})
                    messages.append({"type": "function_call_output", "call_id": call_id, "output": json.dumps({"error": error, "instruction": "Do not call this tool. Answer directly or use an exact allowed tool name."})})
                    continue
                if call.id == "page_retrieval" and result.pages_retrieved >= limits.max_pages_per_run:
                    raise ProviderError("Page retrieval limit exceeded", "PAGE_LIMIT_EXCEEDED")
                result.tool_calls += 1
                if call.id == "page_retrieval":
                    result.pages_retrieved += 1
                await event("tool_call", "TOOL_EXECUTION", {"tool_id": call.id, "iteration": iteration})
                started = time.perf_counter()
                try:
                    output, latency = self.tools.execute(call.id, call.arguments)
                    if call.id == "page_retrieval" and isinstance(output.get("text"), str):
                        output["text"] = output["text"][: limits.max_chars_per_page]
                    if call.id == "web_search" and isinstance(output.get("results"), list):
                        output["results"] = output["results"][: limits.max_search_results]
                    error = None
                    call_id = call.call_id or f"call_{result.tool_calls}"
                    messages.append({"type": "function_call", "call_id": call_id, "name": call.id, "arguments": json.dumps(call.arguments)})
                    messages.append({"type": "function_call_output", "call_id": call_id, "output": json.dumps(output)})
                except ToolError as exc:
                    latency = (time.perf_counter() - started) * 1000
                    output = None
                    error = {
                        "code": exc.code, "message": str(exc),
                        "infrastructure": exc.infrastructure,
                        "retryable": exc.retryable, "rate_limited": exc.rate_limited,
                    }
                    result.tool_failures += 1
                    call_id = call.call_id or f"call_{result.tool_calls}"
                    messages.append({"type": "function_call_output", "call_id": call_id, "output": json.dumps({"error": error})})
                result.tool_latency_ms += latency
                tool_evidence(call.id, call.arguments, output, error, latency)
        if result.tool_calls >= limits.max_tool_calls:
            raise ProviderError("Tool call limit exceeded", "TOOL_LIMIT_EXCEEDED")
        raise ProviderError("Harness iteration limit exceeded", "ITERATION_LIMIT_EXCEEDED")

    async def _h2(self, provider: ProviderAdapter, scheduler: ProviderScheduler, provider_id: str, model_id: str, task: dict[str, Any], limits: HarnessLimits, temperature: float, seed: int, event: EventCallback, tool_evidence: ToolEvidenceCallback) -> RuntimeResult:
        result = RuntimeResult(final_answer="")
        await event("plan", "PLANNING", {})
        plan_prompt = (
            "Return only one valid JSON object. Do not add a label, prose, or Markdown fences. "
            'Use exactly this schema: {"needs_external_information": false, "information_needed": [], '
            '"planned_tools": [], "answer_strategy": "concise public strategy"}. '
            f"planned_tools may contain only these exact names: {task.get('allowed_tools', [])}. "
            "The task's requested answer format applies later, not to this planning response. "
            "Do not include private reasoning.\nTASK: " + task["prompt"]
        )
        plan_message = await self._call(result, provider, scheduler, provider_id, model_id, [{"role": "user", "content": plan_prompt}], limits, temperature, seed, event)
        parse_warnings: list[str] = []
        try:
            plan = plan_message.operational_plan or parse_structured_response(plan_message.final_answer or "")
        except json.JSONDecodeError:
            plan = {}
            parse_warnings.append("replaced_invalid_json_with_safe_plan")
        plan, normalization_warnings = normalize_operational_plan(plan, task.get("allowed_tools", []))
        normalization_warnings = [*parse_warnings, *normalization_warnings]
        if normalization_warnings:
            await event("plan_normalized", "PLANNING", {"warnings": normalization_warnings})
        result.operational_plan = plan
        await event("plan_result", None, {"plan": plan, "normalized": bool(normalization_warnings)})
        allowed = task.get("allowed_tools", [])
        tool_instruction = (
            f"You may call only these exact tool names: {', '.join(allowed)}. Do not invent aliases."
            if allowed else "No tools are available or allowed; do not call a tool."
        )
        initial = [{"role": "user", "content": f"Execute this recorded operational plan, then answer. {tool_instruction}\nPLAN: {json.dumps(plan)}\nTASK: {task['prompt']}"}]
        return await self._tool_loop(provider, scheduler, provider_id, model_id, task, limits, temperature, seed + 1, event, tool_evidence, initial, result)

    async def _h3(self, provider: ProviderAdapter, scheduler: ProviderScheduler, provider_id: str, model_id: str, task: dict[str, Any], limits: HarnessLimits, temperature: float, seed: int, event: EventCallback, tool_evidence: ToolEvidenceCallback) -> RuntimeResult:
        result = await self._tool_loop(provider, scheduler, provider_id, model_id, task, limits, temperature, seed, event, tool_evidence)
        result.draft = result.final_answer
        await event("draft", "DRAFTING", {"length": len(result.draft)})
        await event("verification", "VERIFYING", {})
        verify_prompt = (
            "Return only one valid JSON object. Do not add a label, prose, or Markdown fences. "
            'Use exactly this schema: {"valid": true, "issues": [], "needs_correction": false}. '
            "Check factual support, requirements, calculations, conflicts, completeness, and format. "
            f"Do not reveal private reasoning.\nTASK: {task['prompt']}\nDRAFT: {result.draft}"
        )
        verification_message = await self._call(result, provider, scheduler, provider_id, model_id, [{"role": "user", "content": verify_prompt}], limits, temperature, seed + 1000, event)
        try:
            verification = verification_message.verification or parse_structured_response(verification_message.final_answer or "")
        except json.JSONDecodeError as exc:
            raise ProviderError("Invalid verification JSON", "INVALID_STRUCTURED_OUTPUT") from exc
        if isinstance(verification, dict) and isinstance(verification.get("VERIFICATION_JSON"), dict):
            verification = verification["VERIFICATION_JSON"]
        elif isinstance(verification, dict) and isinstance(verification.get("verification"), dict):
            verification = verification["verification"]
        if not isinstance(verification, dict):
            raise ProviderError("Verification must be a JSON object", "INVALID_STRUCTURED_OUTPUT")
        if not {"valid", "issues", "needs_correction"}.issubset(verification):
            raise ProviderError("Verification is missing required fields", "INVALID_STRUCTURED_OUTPUT")
        result.verification = verification
        await event("verification_result", None, {"verification": verification})
        if verification["needs_correction"]:
            correction_prompt = f"Revise the draft once using the recorded verification. Return only the final answer.\nTASK: {task['prompt']}\nDRAFT: {result.draft}\nVERIFICATION: {json.dumps(verification)}"
            corrected = await self._call(result, provider, scheduler, provider_id, model_id, [{"role": "user", "content": correction_prompt}], limits, temperature, seed + 1001, event, self.tools.schemas(task.get("allowed_tools", [])))
            if corrected.tool_calls:
                raise ProviderError("Corrective tool calls require another loop and are not enabled in this bounded version", "CORRECTIVE_TOOL_LIMIT")
            result.final_answer = (corrected.final_answer or "").strip()
            await event("revision", "FINALIZING", {"length": len(result.final_answer)})
        if not result.final_answer:
            raise ProviderError("Empty final answer", "EMPTY_FINAL_ANSWER")
        return result
