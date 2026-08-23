from __future__ import annotations

import json

import pytest

from backend.domain import HarnessId
from backend.harnesses import HarnessRuntime, parse_structured_response
from backend.providers import MockProvider, ProviderAdapter, ProviderMessage
from backend.scheduler import ProviderScheduler
from backend.schemas import HarnessLimits, RateLimitConfig, ToolCall
from backend.tools import ToolRegistry


async def _run(harness: HarnessId, provider: ProviderAdapter | None = None):
    events = []
    evidence = []
    runtime = HarnessRuntime(ToolRegistry())
    result = await runtime.run(
        harness_id=harness, provider=provider or MockProvider("openai"),
        scheduler=ProviderScheduler({"openai": RateLimitConfig(max_concurrency=2, requests_per_minute=100)}),
        provider_id="openai", model_id="mock", task={"prompt": "HarnessShift", "allowed_tools": ["calculator"]},
        limits=HarnessLimits(max_tool_calls=2, max_iterations=2, max_output_tokens=100, max_total_tokens=1000, timeout_seconds=2),
        temperature=0, seed=1,
        event=lambda kind, status, metadata: _append_async(events, (kind, status, metadata)),
        tool_evidence=lambda *args: evidence.append(args),
    )
    return result, events, evidence


async def _append_async(collection, value):
    collection.append(value)


@pytest.mark.parametrize("harness", list(HarnessId))
async def test_all_harnesses_terminate_with_final_answer(harness):
    result, events, _ = await _run(harness)
    assert result.final_answer
    assert len(events) < 20


async def test_h0_never_exposes_tools():
    provider = MockProvider("openai")
    result, _, _ = await _run(HarnessId.H0, provider)
    assert result.tool_calls == 0
    assert provider.calls == 1


async def test_h2_records_structured_plan_and_h3_one_verification():
    h2, _, _ = await _run(HarnessId.H2)
    h3, events, _ = await _run(HarnessId.H3)
    assert h2.operational_plan and "answer_strategy" in h2.operational_plan
    assert h3.draft and h3.verification
    assert sum(kind == "verification" for kind, _, _ in events) == 1


@pytest.mark.parametrize("value", [
    '```json\n{"valid": true}\n```',
    'VERIFICATION_JSON:\n{"valid": true}',
    'Here is the requested object:\n{"valid": true}\nDone.',
])
def test_structured_response_tolerates_provider_formatting(value):
    assert parse_structured_response(value) == {"valid": True}


def test_structured_response_still_rejects_text_without_json():
    with pytest.raises(json.JSONDecodeError):
        parse_structured_response("This is not structured output.")


class WrongStructuredShapeProvider(MockProvider):
    def __init__(self, marker: str, encoded_value: str):
        super().__init__("openai")
        self.marker, self.encoded_value = marker, encoded_value

    async def generate(self, **kwargs):
        prompt = str(kwargs["messages"][-1].get("content", ""))
        if self.marker in prompt:
            return ProviderMessage(final_answer=self.encoded_value, usage={})
        return await super().generate(**kwargs)


@pytest.mark.parametrize("encoded_value", ["42", "[]", "null", '"not an object"'])
async def test_wrong_verification_shape_is_normalized_and_inspectable(encoded_value):
    result, events, _ = await _run(
        HarnessId.H3, WrongStructuredShapeProvider('"needs_correction"', encoded_value),
    )
    assert result.final_answer
    assert result.verification == {"valid": True, "issues": [], "needs_correction": False}
    assert any(kind == "verification_normalized" for kind, _, _ in events)


@pytest.mark.parametrize("encoded_value", ["42", "[]", "null", '"not an object"', "not JSON at all"])
async def test_wrong_plan_shape_is_safely_normalized(encoded_value):
    result, events, _ = await _run(
        HarnessId.H2, WrongStructuredShapeProvider("needs_external_information", encoded_value),
    )
    assert result.final_answer
    assert result.operational_plan == {
        "needs_external_information": False,
        "information_needed": [],
        "planned_tools": [],
        "answer_strategy": "Answer the task directly and obey its requested output format.",
    }
    assert any(kind == "plan_normalized" for kind, _, _ in events)


class DecoratedStructuredProvider(MockProvider):
    async def generate(self, **kwargs):
        prompt = str(kwargs["messages"][-1].get("content", ""))
        if "needs_external_information" in prompt and "answer_strategy" in prompt:
            return ProviderMessage(
                final_answer=(
                    'OPERATIONAL_PLAN_JSON:\n```json\n{"needs_external_information": false, '
                    '"information_needed": [], "planned_tools": [], "answer_strategy": "direct"}\n```'
                ),
                usage={},
            )
        if '"needs_correction"' in prompt and '"issues"' in prompt:
            return ProviderMessage(
                final_answer=(
                    '```json\n{"VERIFICATION_JSON": {"valid": true, "issues": [], '
                    '"needs_correction": false}}\n```'
                ),
                usage={},
            )
        return await super().generate(**kwargs)


@pytest.mark.parametrize("harness", [HarnessId.H2, HarnessId.H3])
async def test_decorated_structured_outputs_complete(harness):
    result, _, _ = await _run(harness, DecoratedStructuredProvider("openai"))
    assert result.final_answer


class ToolLoopProvider(MockProvider):
    async def generate(self, **kwargs):
        return ProviderMessage(tool_calls=[ToolCall(id="calculator", arguments={"expression": "2+2"})], usage={})


async def test_tool_limit_is_an_observation_not_an_infinite_loop():
    result, events, _ = await _run(HarnessId.H1, ToolLoopProvider("openai"))
    assert result.final_answer == HarnessRuntime.FALLBACK_ANSWER
    assert result.tool_calls == 2
    assert any(kind == "bounded_finalization" for kind, _, _ in events)


class FailedToolThenAnswerProvider(MockProvider):
    def __init__(self):
        super().__init__("openai")
        self.followup_messages = []

    async def generate(self, **kwargs):
        if any(message.get("type") == "function_call_output" for message in kwargs["messages"]):
            self.followup_messages = kwargs["messages"]
            return ProviderMessage(final_answer="4", usage={})
        return ProviderMessage(
            tool_calls=[ToolCall(id="calculator", call_id="failed_call", arguments={"expression": "1/0"})],
            usage={},
        )


async def test_failed_tool_output_keeps_matching_assistant_function_call():
    provider = FailedToolThenAnswerProvider()
    result, _, evidence = await _run(HarnessId.H1, provider)
    assert result.final_answer == "4"
    paired = [message for message in provider.followup_messages if message.get("call_id") == "failed_call"]
    assert [message["type"] for message in paired] == ["function_call", "function_call_output"]
    assert evidence[0][3]["code"] == "CALCULATION_ERROR"


class AnswerWithMalformedToolProvider(MockProvider):
    async def generate(self, **kwargs):
        self.calls += 1
        return ProviderMessage(
            final_answer="usable answer",
            tool_calls=[ToolCall(id="bad tool,name\n", call_id="bad", arguments={})],
            usage={},
        )


async def test_usable_answer_with_invalid_tool_is_preserved_without_continuation():
    provider = AnswerWithMalformedToolProvider("openai")
    result, events, evidence = await _run(HarnessId.H1, provider)
    assert result.final_answer == "usable answer"
    assert provider.calls == 1
    assert evidence[0][3]["code"] == "MALFORMED_TOOL_NAME"
    assert any(metadata.get("provider_continuation_suppressed") for _, _, metadata in events)


class ReasoningToolContinuationProvider(MockProvider):
    def __init__(self):
        super().__init__("openai")
        self.followup_messages = []

    async def generate(self, **kwargs):
        if any(message.get("type") == "function_call_output" for message in kwargs["messages"]):
            self.followup_messages = kwargs["messages"]
            return ProviderMessage(final_answer="4", usage={})
        return ProviderMessage(
            tool_calls=[ToolCall(
                id="calculator", call_id="reasoning_call", provider_item_id="fc_native",
                arguments={"expression": "2+2"},
            )],
            continuation_items=[
                {"provider": "openai", "item": {
                    "type": "reasoning", "id": "rs_native", "summary": [],
                    "encrypted_content": "opaque",
                }},
                {"provider": "openai", "item": {
                    "type": "function_call", "id": "fc_native", "call_id": "reasoning_call",
                    "name": "calculator", "arguments": '{"expression":"2+2"}', "status": "completed",
                }},
            ],
            usage={},
        )


async def test_tool_loop_preserves_reasoning_and_native_call_before_tool_output():
    provider = ReasoningToolContinuationProvider()
    result, _, _ = await _run(HarnessId.H1, provider)
    assert result.final_answer == "4"
    transcript = [
        message for message in provider.followup_messages
        if message.get("type") in {"provider_output_item", "function_call", "function_call_output"}
    ]
    assert [message["type"] for message in transcript] == [
        "provider_output_item", "provider_output_item", "function_call_output",
    ]
    assert transcript[0]["item"]["id"] == "rs_native"
    assert transcript[1]["item"]["id"] == "fc_native"
    assert transcript[2]["call_id"] == "reasoning_call"


class CorrectiveToolProvider(MockProvider):
    def __init__(self):
        super().__init__("openai")
        self.step = 0

    async def generate(self, **kwargs):
        self.step += 1
        if self.step == 1:
            return ProviderMessage(final_answer="3", usage={})
        if self.step == 2:
            value = {"valid": False, "issues": ["calculation"], "needs_correction": True}
            return ProviderMessage(final_answer=json.dumps(value), verification=value, usage={})
        if self.step == 3:
            return ProviderMessage(
                tool_calls=[ToolCall(id="calculator", call_id="correction", arguments={"expression": "2+2"})],
                usage={},
            )
        return ProviderMessage(final_answer="4", usage={})


async def test_h3_allows_one_bounded_corrective_tool_round():
    result, _, evidence = await _run(HarnessId.H3, CorrectiveToolProvider())
    assert result.draft == "3"
    assert result.final_answer == "4"
    assert result.tool_calls == 1
    assert evidence[0][2]["result"] == 4


def test_bounded_python_supports_statistics_and_numpy_style_correlation():
    tools = ToolRegistry()
    deviation, _ = tools.execute("python", {"expression": "import statistics\nx=[4,7,7,9,13,16,21,25]\nstatistics.pstdev(x)"})
    correlation, _ = tools.execute("python", {"expression": "import numpy as np\nx=[1,2,3,4,5,6]\ny=[2,1,4,3,7,8]\nprint(np.corrcoef(x,y)[0,1])"})
    assert deviation["result"] == pytest.approx(6.9417216885)
    assert correlation["result"] == pytest.approx(0.9014600868)


class InventedToolThenAnswerProvider(MockProvider):
    async def generate(self, **kwargs):
        prompt = str(kwargs["messages"][-1].get("content", ""))
        if prompt.startswith("The bounded tool/reasoning phase is complete"):
            return ProviderMessage(final_answer="391", usage={})
        if prompt.startswith("Return only one valid JSON object"):
            return await super().generate(**kwargs)
        return ProviderMessage(tool_calls=[ToolCall(id="evaluate", arguments={"expression": "17*23"})], usage={})


async def test_disallowed_tool_is_rejected_then_model_gets_bounded_correction():
    result, events, evidence = await _run(HarnessId.H2, InventedToolThenAnswerProvider("openai"))
    assert result.final_answer == "391"
    assert result.tool_calls == 1
    assert result.tool_failures == 1
    assert evidence[0][0] == "evaluate"
    assert evidence[0][3]["code"] == "DISALLOWED_TOOL"
    assert any(kind == "tool_call_rejected" for kind, _, _ in events)


class SlowProvider(MockProvider):
    async def generate(self, **kwargs):
        import asyncio
        await asyncio.sleep(0.1)
        return await super().generate(**kwargs)


async def test_timeout_is_enforced():
    runtime = HarnessRuntime(ToolRegistry())
    async def event(*_): pass
    with pytest.raises(TimeoutError):
        await runtime.run(
            harness_id=HarnessId.H0, provider=SlowProvider("openai"), scheduler=ProviderScheduler({"openai": RateLimitConfig()}),
            provider_id="openai", model_id="mock", task={"prompt": "x", "allowed_tools": []},
            limits=HarnessLimits(max_output_tokens=10, max_total_tokens=20, timeout_seconds=0.01),
            temperature=0, seed=1, event=event, tool_evidence=lambda *_: None,
        )
