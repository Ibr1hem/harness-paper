from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from .domain import HarnessId
from .providers import ProviderAdapter, ProviderError, provider_continuation_messages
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


def normalize_verification(value: Any) -> tuple[dict[str, Any], list[str]]:
    """Normalize public verification data without turning format variance into a lost run."""
    warnings: list[str] = []
    verification = value
    if isinstance(verification, dict):
        for wrapper in ("VERIFICATION_JSON", "verification", "result"):
            if isinstance(verification.get(wrapper), dict):
                verification = verification[wrapper]
                warnings.append(f"unwrapped_{wrapper.lower()}")
                break
    if isinstance(verification, list) and len(verification) == 1 and isinstance(verification[0], dict):
        verification = verification[0]
        warnings.append("unwrapped_single_item_array")
    if not isinstance(verification, dict):
        warnings.append(f"replaced_{type(verification).__name__}_with_unverified_result")
        verification = {}

    issues = verification.get("issues")
    if isinstance(issues, str):
        issues = [issues] if issues.strip() else []
        warnings.append("normalized_string_issues")
    elif not isinstance(issues, list):
        issues = []
        warnings.append("defaulted_issues")
    else:
        normalized = [str(item).strip() for item in issues if str(item).strip()]
        if normalized != issues:
            warnings.append("normalized_issues")
        issues = normalized

    def boolean(key: str, default: bool) -> bool:
        value = verification.get(key)
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
            warnings.append(f"coerced_{key}")
            return value.strip().lower() == "true"
        warnings.append(f"defaulted_{key}")
        return default

    valid = boolean("valid", not issues)
    needs_correction = boolean("needs_correction", bool(issues) and not valid)
    return {"valid": valid, "issues": issues, "needs_correction": needs_correction}, warnings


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
    last_text: str = ""


class HarnessRuntime:
    VERSION = "harnesses-v3.2.2"
    FINAL_RESERVE_TOKENS = 768
    FALLBACK_ANSWER = "Unable to produce a final answer within the bounded inference budget."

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

    @staticmethod
    def _estimated_input_tokens(messages: list[dict[str, Any]]) -> int:
        return max(1, math.ceil(len(json.dumps(messages, ensure_ascii=False, separators=(",", ":"))) / 4))

    async def _call(
        self, result: RuntimeResult, provider: ProviderAdapter, scheduler: ProviderScheduler,
        provider_id: str, model_id: str, messages: list[dict[str, Any]], limits: HarnessLimits,
        temperature: float, seed: int, event: EventCallback,
        tools: list[dict[str, Any]] | None = None, *, phase: str = "answer",
        reserve_tokens: int = 0, max_tokens_override: int | None = None,
    ) -> ProviderMessage:
        estimated_input = self._estimated_input_tokens(messages)
        remaining = limits.max_total_tokens - result.usage["total_tokens"]
        budgeted_input = min(estimated_input, max(1, remaining // 2))
        available_output = remaining - budgeted_input - reserve_tokens
        requested = min(limits.max_output_tokens, max_tokens_override or limits.max_output_tokens)
        call_max_tokens = min(requested, available_output)
        if call_max_tokens < 1:
            raise ProviderError(
                f"Insufficient remaining token budget for {phase}", "TOKEN_BUDGET_EXHAUSTED",
                metadata={"phase": phase, "remaining_tokens": remaining, "estimated_input_tokens": estimated_input},
            )
        await event("model_call", "RUNNING", {
            "model_id": model_id, "phase": phase, "max_output_tokens": call_max_tokens,
            "remaining_tokens_before_call": remaining, "reserved_tokens": reserve_tokens,
        })
        async def operation() -> ProviderMessage:
            return await provider.generate(model_id=model_id, messages=messages, max_tokens=call_max_tokens, temperature=temperature, seed=seed, tools=tools)
        async def scheduler_event(kind: str, metadata: dict[str, Any]) -> None:
            await event(kind, "RETRY_WAIT" if kind == "retry" else "WAITING_FOR_CAPACITY", metadata)
        message, wait_ms = await scheduler.execute(provider_id, model_id, estimated_input + call_max_tokens, operation, scheduler_event)
        result.provider_wait_ms += wait_ms
        for key in result.usage:
            result.usage[key] += message.usage.get(key, 0)
        result.provider_metadata.append(message.provider_metadata)
        if message.final_answer and message.final_answer.strip():
            result.last_text = message.final_answer.strip()
        await event("model_response", None, {
            "final_answer": message.final_answer,
            "tool_calls": [call.model_dump(mode="json") for call in message.tool_calls],
            "usage": message.usage,
            "provider_metadata": message.provider_metadata,
        })
        if result.usage["total_tokens"] > limits.max_total_tokens:
            await event("token_budget_overrun", None, {
                "phase": phase, "limit": limits.max_total_tokens,
                "observed_total_tokens": result.usage["total_tokens"],
                "usable_terminal_answer": bool(message.final_answer and not message.tool_calls),
            })
            if message.tool_calls or not message.final_answer:
                raise ProviderError("Run exceeded max_total_tokens before a final answer", "TOKEN_BUDGET_EXHAUSTED")
        return message

    @staticmethod
    def _compact_tool_evidence(messages: list[dict[str, Any]], max_chars: int = 6000) -> str:
        pieces: list[str] = []
        for message in messages:
            if message.get("type") != "function_call_output":
                continue
            value = str(message.get("output", ""))
            pieces.append(value[:2000])
        return "\n".join(pieces)[-max_chars:] or "No usable tool output was returned."

    async def _bounded_final(
        self, result: RuntimeResult, provider: ProviderAdapter, scheduler: ProviderScheduler,
        provider_id: str, model_id: str, task: dict[str, Any], messages: list[dict[str, Any]],
        limits: HarnessLimits, temperature: float, seed: int, event: EventCallback, reason: str,
    ) -> RuntimeResult:
        await event("bounded_finalization", "FINALIZING", {"reason": reason})
        prompt = (
            "The bounded tool/reasoning phase is complete. Do not call tools. Return only the final answer "
            "in the exact format requested by the task. Use the compact evidence below when relevant.\n"
            f"TASK: {task['prompt']}\nEVIDENCE:\n{self._compact_tool_evidence(messages)}"
        )
        try:
            message = await self._call(
                result, provider, scheduler, provider_id, model_id,
                [{"role": "user", "content": prompt}], limits, temperature, seed, event,
                phase="bounded_final", max_tokens_override=512,
            )
            result.final_answer = (message.final_answer or "").strip()
        except ProviderError as exc:
            if exc.code != "TOKEN_BUDGET_EXHAUSTED":
                raise
            result.final_answer = result.last_text or self.FALLBACK_ANSWER
            await event("bounded_fallback", "FINALIZING", {"reason": exc.code, "used_prior_text": bool(result.last_text)})
        if not result.final_answer:
            result.final_answer = result.last_text or self.FALLBACK_ANSWER
        await event("final_answer", "FINALIZING", {"length": len(result.final_answer), "bounded": True})
        return result

    async def _recover_empty(
        self, result: RuntimeResult, provider: ProviderAdapter, scheduler: ProviderScheduler,
        provider_id: str, model_id: str, task: dict[str, Any], limits: HarnessLimits,
        temperature: float, seed: int, event: EventCallback,
    ) -> str:
        await event("empty_answer_recovery", "FINALIZING", {})
        try:
            recovered = await self._call(
                result, provider, scheduler, provider_id, model_id,
                [{"role": "user", "content": f"Return only the concise final answer. Do not explain your reasoning.\nTASK: {task['prompt']}"}],
                limits, temperature, seed, event, phase="empty_answer_recovery", max_tokens_override=256,
            )
            return (recovered.final_answer or "").strip()
        except ProviderError as exc:
            if exc.code != "TOKEN_BUDGET_EXHAUSTED":
                raise
            return ""

    async def _h0(self, provider: ProviderAdapter, scheduler: ProviderScheduler, provider_id: str, model_id: str, task: dict[str, Any], limits: HarnessLimits, temperature: float, seed: int, event: EventCallback) -> RuntimeResult:
        result = RuntimeResult(final_answer="")
        prompt = f"Answer the task directly. Do not use tools or describe a plan.\nTASK: {task['prompt']}"
        message = await self._call(result, provider, scheduler, provider_id, model_id, [{"role": "user", "content": prompt}], limits, temperature, seed, event)
        if message.tool_calls:
            raise ProviderError("H0 attempted a tool call", "H0_TOOL_INVARIANT")
        result.final_answer = (message.final_answer or "").strip()
        if not result.final_answer:
            result.final_answer = await self._recover_empty(
                result, provider, scheduler, provider_id, model_id, task, limits,
                temperature, seed + 1, event,
            ) or self.FALLBACK_ANSWER
        await event("final_answer", "FINALIZING", {"length": len(result.final_answer)})
        return result

    async def _execute_tool_calls(
        self, provider_message: ProviderMessage, messages: list[dict[str, Any]], result: RuntimeResult,
        task: dict[str, Any], limits: HarnessLimits, iteration: int, event: EventCallback,
        tool_evidence: ToolEvidenceCallback,
    ) -> None:
        calls = provider_message.tool_calls
        allowed = task.get("allowed_tools", [])
        next_call_number = result.tool_calls + 1
        for index, call in enumerate(calls):
            if not call.call_id:
                call.call_id = f"call_{next_call_number + index}"
        messages.extend(provider_continuation_messages(provider_message))
        for call in calls:
            call_id = call.call_id
            if result.tool_calls >= limits.max_tool_calls:
                await event("tool_call_skipped", "TOOL_EXECUTION", {
                    "tool_id": call.id, "iteration": iteration, "reason": "tool_limit_reached",
                })
                error = {
                    "code": "TOOL_LIMIT_REACHED", "message": "Tool-call budget is exhausted",
                    "infrastructure": False, "retryable": False, "rate_limited": False,
                }
                messages.append({
                    "type": "function_call_output", "call_id": call_id,
                    "output": json.dumps({"error": error, "instruction": "Use existing evidence and answer directly."}),
                })
                tool_evidence(call.id, call.arguments, None, error, 0)
                continue
            if call.id not in allowed:
                result.tool_calls += 1
                result.tool_failures += 1
                error = {
                    "code": "DISALLOWED_TOOL", "message": f"Tool {call.id} is not allowed for this task",
                    "infrastructure": False, "retryable": False, "rate_limited": False,
                }
                await event("tool_call_rejected", "TOOL_EXECUTION", {"tool_id": call.id, "iteration": iteration, "allowed_tools": allowed})
                tool_evidence(call.id, call.arguments, None, error, 0)
                messages.append({"type": "function_call_output", "call_id": call_id, "output": json.dumps({"error": error, "instruction": "Do not call this tool. Answer directly or use an exact allowed tool name."})})
                continue
            if call.id == "page_retrieval" and result.pages_retrieved >= limits.max_pages_per_run:
                result.tool_calls += 1
                result.tool_failures += 1
                error = {
                    "code": "PAGE_LIMIT_REACHED", "message": "Page retrieval budget is exhausted",
                    "infrastructure": False, "retryable": False, "rate_limited": False,
                }
                messages.append({"type": "function_call_output", "call_id": call_id, "output": json.dumps({"error": error, "instruction": "Use evidence already collected and answer without another page retrieval."})})
                tool_evidence(call.id, call.arguments, None, error, 0)
                continue
            result.tool_calls += 1
            if call.id == "page_retrieval":
                result.pages_retrieved += 1
            await event("tool_call", "TOOL_EXECUTION", {"tool_id": call.id, "iteration": iteration})
            started = time.perf_counter()
            try:
                output, latency = self.tools.execute(call.id, call.arguments)
                if call.id == "page_retrieval" and isinstance(output.get("text"), str):
                    evidence_limit = min(limits.max_chars_per_page, max(1000, limits.max_total_tokens // 2))
                    output["text"] = output["text"][:evidence_limit]
                if call.id == "web_search" and isinstance(output.get("results"), list):
                    output["results"] = output["results"][: limits.max_search_results]
                error = None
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
                messages.append({"type": "function_call_output", "call_id": call_id, "output": json.dumps({"error": error})})
            result.tool_latency_ms += latency
            tool_evidence(call.id, call.arguments, output, error, latency)

    async def _reject_invalid_tool_calls(
        self, message: ProviderMessage, result: RuntimeResult, task: dict[str, Any],
        iteration: int, event: EventCallback, tool_evidence: ToolEvidenceCallback,
    ) -> bool:
        """Reject malformed/disallowed calls before provider-native continuation is constructed."""
        allowed = set(task.get("allowed_tools", []))
        invalid = [
            call for call in message.tool_calls
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", call.id or "") or call.id not in allowed
        ]
        if not invalid:
            return False
        for call in invalid:
            result.tool_calls += 1
            result.tool_failures += 1
            error = {
                "code": "MALFORMED_TOOL_NAME" if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", call.id or "") else "DISALLOWED_TOOL",
                "message": f"Tool {call.id!r} was rejected before provider continuation",
                "infrastructure": False, "retryable": False, "rate_limited": False,
            }
            await event("tool_call_rejected", "TOOL_EXECUTION", {
                "tool_id": call.id, "iteration": iteration, "allowed_tools": sorted(allowed),
                "provider_continuation_suppressed": True,
            })
            tool_evidence(call.id, call.arguments, None, error, 0)
        if message.final_answer and message.final_answer.strip():
            result.final_answer = message.final_answer.strip()
            await event("final_answer", "FINALIZING", {
                "length": len(result.final_answer), "preserved_after_invalid_tool_call": True,
            })
        return True

    async def _tool_loop(self, provider: ProviderAdapter, scheduler: ProviderScheduler, provider_id: str, model_id: str, task: dict[str, Any], limits: HarnessLimits, temperature: float, seed: int, event: EventCallback, tool_evidence: ToolEvidenceCallback, initial_messages: list[dict[str, Any]] | None = None, result: RuntimeResult | None = None) -> RuntimeResult:
        result = result or RuntimeResult(final_answer="")
        allowed = task.get("allowed_tools", [])
        tool_instruction = (
            f"The only allowed tool names are: {', '.join(allowed)}. Do not invent aliases or other tool names."
            if allowed else "No tools are available or allowed. Do not call a tool."
        )
        messages = initial_messages or [{"role": "user", "content": f"Use allowed read-only tools only when useful, then provide a final answer. {tool_instruction}\nTASK: {task['prompt']}"}]
        schemas = self.tools.schemas(allowed)
        for iteration in range(limits.max_iterations):
            if result.tool_calls >= limits.max_tool_calls:
                return await self._bounded_final(
                    result, provider, scheduler, provider_id, model_id, task, messages, limits,
                    temperature, seed + iteration, event, "tool_limit_reached",
                )
            try:
                message = await self._call(
                    result, provider, scheduler, provider_id, model_id, messages, limits,
                    temperature, seed + iteration, event, schemas, phase="tool_loop",
                    reserve_tokens=min(self.FINAL_RESERVE_TOKENS, max(64, limits.max_total_tokens // 4)),
                )
            except ProviderError as exc:
                if exc.code != "TOKEN_BUDGET_EXHAUSTED":
                    raise
                return await self._bounded_final(
                    result, provider, scheduler, provider_id, model_id, task, messages, limits,
                    temperature, seed + iteration, event, "token_budget_reserve_reached",
                )
            if not message.tool_calls:
                result.final_answer = (message.final_answer or "").strip()
                if not result.final_answer:
                    return await self._bounded_final(
                        result, provider, scheduler, provider_id, model_id, task, messages, limits,
                        temperature, seed + iteration + 1, event, "empty_tool_loop_answer",
                    )
                await event("final_answer", "FINALIZING", {"length": len(result.final_answer)})
                return result
            if await self._reject_invalid_tool_calls(
                message, result, task, iteration, event, tool_evidence,
            ):
                if result.final_answer:
                    return result
                return await self._bounded_final(
                    result, provider, scheduler, provider_id, model_id, task, messages, limits,
                    temperature, seed + iteration + 1, event, "invalid_tool_call_rejected",
                )
            await self._execute_tool_calls(
                message, messages, result, task, limits, iteration, event, tool_evidence,
            )
        return await self._bounded_final(
            result, provider, scheduler, provider_id, model_id, task, messages, limits,
            temperature, seed + limits.max_iterations, event, "iteration_limit_reached",
        )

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
        plan_message = await self._call(
            result, provider, scheduler, provider_id, model_id,
            [{"role": "user", "content": plan_prompt}], limits, temperature, seed, event,
            phase="planning", max_tokens_override=384,
        )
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
        await event("draft", "DRAFTING", {"length": len(result.draft), "draft": result.draft})
        await event("verification", "VERIFYING", {})
        verify_prompt = (
            "Return only one valid JSON object. Do not add a label, prose, or Markdown fences. "
            'Use exactly this schema: {"valid": true, "issues": [], "needs_correction": false}. '
            "Check factual support, requirements, calculations, conflicts, completeness, and format. "
            f"Do not reveal private reasoning.\nTASK: {task['prompt']}\nDRAFT: {result.draft}"
        )
        parse_warnings: list[str] = []
        try:
            verification_message = await self._call(
                result, provider, scheduler, provider_id, model_id,
                [{"role": "user", "content": verify_prompt}], limits, temperature,
                seed + 1000, event, phase="verification", max_tokens_override=512,
            )
            try:
                verification = verification_message.verification or parse_structured_response(verification_message.final_answer or "")
            except json.JSONDecodeError:
                verification = {}
                parse_warnings.append("replaced_invalid_json_with_unverified_result")
        except ProviderError as exc:
            if exc.code != "TOKEN_BUDGET_EXHAUSTED":
                raise
            verification = {}
            parse_warnings.append("verification_skipped_token_budget_exhausted")
        verification, normalization_warnings = normalize_verification(verification)
        parse_warnings.extend(normalization_warnings)
        if parse_warnings:
            await event("verification_normalized", "VERIFYING", {"warnings": parse_warnings})
        result.verification = verification
        await event("verification_result", None, {"verification": verification})
        if verification["needs_correction"]:
            correction_prompt = f"Revise the draft once using the recorded verification. Return only the final answer.\nTASK: {task['prompt']}\nDRAFT: {result.draft}\nVERIFICATION: {json.dumps(verification)}"
            correction_messages: list[dict[str, Any]] = [{"role": "user", "content": correction_prompt}]
            try:
                corrected = await self._call(
                    result, provider, scheduler, provider_id, model_id, correction_messages,
                    limits, temperature, seed + 1001, event,
                    self.tools.schemas(task.get("allowed_tools", [])), phase="correction",
                )
            except ProviderError as exc:
                if exc.code != "TOKEN_BUDGET_EXHAUSTED":
                    raise
                result.final_answer = result.draft or result.last_text or self.FALLBACK_ANSWER
                await event("correction_skipped", "FINALIZING", {"reason": exc.code})
                return result
            if corrected.tool_calls:
                if await self._reject_invalid_tool_calls(
                    corrected, result, task, limits.max_iterations, event, tool_evidence,
                ):
                    if result.final_answer:
                        return result
                    result.final_answer = result.draft or result.last_text or self.FALLBACK_ANSWER
                    return result
                await self._execute_tool_calls(
                    corrected, correction_messages, result, task, limits,
                    limits.max_iterations, event, tool_evidence,
                )
                return await self._bounded_final(
                    result, provider, scheduler, provider_id, model_id, task, correction_messages,
                    limits, temperature, seed + 1002, event, "corrective_tool_round_complete",
                )
            result.final_answer = (corrected.final_answer or "").strip()
            await event("revision", "FINALIZING", {"length": len(result.final_answer)})
        if not result.final_answer:
            result.final_answer = result.last_text or self.FALLBACK_ANSWER
        return result
