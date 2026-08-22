from __future__ import annotations

import abc
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from .schemas import ProviderMessage


@dataclass
class ProviderError(Exception):
    message: str
    code: str
    retryable: bool = False
    rate_limited: bool = False
    retry_after: float | None = None
    permanent: bool = False
    metadata: dict[str, Any] | None = None

    def __str__(self) -> str:
        return self.message


def provider_error(response: httpx.Response) -> ProviderError:
    value = response.headers.get("retry-after")
    try:
        retry_after = float(value) if value else None
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value) if value else None
            retry_after = max(0, (parsed - datetime.now(UTC)).total_seconds()) if parsed else None
        except (TypeError, ValueError):
            retry_after = None
    try:
        error = response.json().get("error", {})
        detail = error.get("message", "") if isinstance(error, dict) else str(error)
        error_metadata = error.get("metadata", {}) if isinstance(error, dict) else {}
    except (ValueError, AttributeError, TypeError):
        detail, error_metadata = "", {}
    status = response.status_code
    codes = {401: "AUTHENTICATION_FAILED", 403: "AUTHORIZATION_FAILED", 404: "MODEL_UNAVAILABLE", 429: "RATE_LIMITED"}
    if status == 429 and (not detail or detail == "Provider returned error"):
        detail = "Provider capacity remained rate-limited and supplied no reset time"
    safe_metadata = {
        "http_status": status,
        "request_id": response.headers.get("x-request-id"),
        "retry_after_seconds": retry_after,
        "upstream_provider": error_metadata.get("provider_name") if isinstance(error_metadata, dict) else None,
    }
    return ProviderError(
        detail or f"Provider returned HTTP {status}", codes.get(status, f"HTTP_{status}"),
        retryable=status in {429, 502, 503, 504}, rate_limited=status == 429,
        retry_after=retry_after, permanent=status in {400, 401, 403, 404}, metadata=safe_metadata,
    )


class ProviderAdapter(abc.ABC):
    provider_id: str

    @abc.abstractmethod
    async def generate(self, *, model_id: str, messages: list[dict[str, Any]], max_tokens: int, temperature: float, seed: int | None, tools: list[dict[str, Any]] | None = None) -> ProviderMessage: ...

    @abc.abstractmethod
    async def health(self, selected_models: list[str]) -> dict[str, Any]: ...


class HTTPProvider(ProviderAdapter):
    def __init__(self, provider_id: str, base_url: str, api_key_env: str):
        self.provider_id, self.base_url, self.api_key_env = provider_id, base_url.rstrip("/"), api_key_env

    def key(self) -> str:
        value = os.getenv(self.api_key_env)
        if not value:
            raise ProviderError(
                f"{self.provider_id.title()} API key is not configured. Add {self.api_key_env} to the backend environment and restart the service.",
                "API_KEY_MISSING", permanent=True,
            )
        return value

    async def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            async with httpx.AsyncClient(timeout=120, follow_redirects=False) as client:
                response = await client.request(method, f"{self.base_url}{path}", headers={"Authorization": f"Bearer {self.key()}", "Content-Type": "application/json"}, **kwargs)
        except httpx.TimeoutException as exc:
            raise ProviderError("Provider timeout", "PROVIDER_TIMEOUT", retryable=True) from exc
        except httpx.TransportError as exc:
            raise ProviderError("Provider connection failure", "CONNECTION_ERROR", retryable=True) from exc
        if response.status_code >= 400:
            raise provider_error(response)
        return response

    async def health(self, selected_models: list[str]) -> dict[str, Any]:
        try:
            response = await self.request("GET", "/models")
            available = {item["id"] for item in response.json().get("data", [])}
            models = {model: model in available for model in selected_models}
            return {"ok": all(models.values()), "code": "OK" if all(models.values()) else "MODEL_UNAVAILABLE", "models": models}
        except ProviderError as exc:
            return {"ok": False, "code": exc.code, "message": exc.message, "models": {}}


class OpenAIProviderAdapter(HTTPProvider):
    """Normalizes OpenAI Responses API output; provider objects stop here."""

    def __init__(self, base_url: str, api_key_env: str = "OPENAI_API_KEY"):
        super().__init__("openai", base_url, api_key_env)

    @staticmethod
    def normalize(data: dict[str, Any], request_id: str | None = None) -> ProviderMessage:
        calls, texts = [], []
        for item in data.get("output", []):
            if item.get("type") == "function_call":
                try:
                    arguments = json.loads(item.get("arguments", "{}"))
                except json.JSONDecodeError as exc:
                    raise ProviderError("Malformed OpenAI tool call", "MALFORMED_TOOL_CALL") from exc
                calls.append({"id": item["name"], "call_id": item.get("call_id"), "arguments": arguments})
            elif item.get("type") == "message":
                texts.extend(part.get("text", "") for part in item.get("content", []) if part.get("type") == "output_text")
        usage = data.get("usage") or {}
        return ProviderMessage(
            final_answer=data.get("output_text") or "".join(texts) or None, tool_calls=calls,
            usage={"input_tokens": usage.get("input_tokens", 0), "output_tokens": usage.get("output_tokens", 0), "total_tokens": usage.get("total_tokens", usage.get("input_tokens", 0) + usage.get("output_tokens", 0))},
            provider_metadata={"request_id": request_id, "response_id": data.get("id"), "model_id": data.get("model"), "status": data.get("status"), "provider": "openai"},
        )

    async def generate(self, *, model_id: str, messages: list[dict[str, Any]], max_tokens: int, temperature: float, seed: int | None, tools: list[dict[str, Any]] | None = None) -> ProviderMessage:
        input_items = [message if message.get("type") in {"function_call", "function_call_output"} else {"role": message["role"], "content": message["content"]} for message in messages]
        payload: dict[str, Any] = {"model": model_id, "input": input_items, "max_output_tokens": max_tokens}
        if tools:
            payload["tools"] = [{"type": "function", **tool, "strict": True} for tool in tools]
        response = await self.request("POST", "/responses", json=payload)
        return self.normalize(response.json(), response.headers.get("x-request-id"))


class OpenRouterProviderAdapter(HTTPProvider):
    def __init__(self, base_url: str, api_key_env: str = "OPENROUTER_API_KEY"):
        super().__init__("openrouter", base_url, api_key_env)

    @staticmethod
    def normalize(data: dict[str, Any], requested_model: str, request_id: str | None = None) -> ProviderMessage:
        returned = data.get("model")
        if returned and returned != requested_model:
            raise ProviderError(f"OpenRouter returned unexpected model {returned}; requested {requested_model}", "MODEL_SUBSTITUTION", permanent=True)
        choice, calls = data["choices"][0], []
        message = choice["message"]
        for call in message.get("tool_calls", []):
            try:
                arguments = json.loads(call["function"]["arguments"])
            except (KeyError, json.JSONDecodeError) as exc:
                raise ProviderError("Malformed OpenRouter tool call", "MALFORMED_TOOL_CALL") from exc
            calls.append({"id": call["function"]["name"], "call_id": call.get("id"), "arguments": arguments})
        usage = data.get("usage") or {}
        return ProviderMessage(
            final_answer=message.get("content"), tool_calls=calls,
            usage={"input_tokens": usage.get("prompt_tokens", 0), "output_tokens": usage.get("completion_tokens", 0), "total_tokens": usage.get("total_tokens", 0)},
            provider_metadata={"request_id": request_id, "model_id": returned or requested_model, "upstream_provider": data.get("provider"), "finish_reason": choice.get("finish_reason"), "provider": "openrouter"},
        )

    async def generate(self, *, model_id: str, messages: list[dict[str, Any]], max_tokens: int, temperature: float, seed: int | None, tools: list[dict[str, Any]] | None = None) -> ProviderMessage:
        chat = []
        for message in messages:
            if message.get("type") == "function_call":
                chat.append({"role": "assistant", "tool_calls": [{"id": message["call_id"], "type": "function", "function": {"name": message["name"], "arguments": message["arguments"]}}]})
            elif message.get("type") == "function_call_output":
                chat.append({"role": "tool", "tool_call_id": message["call_id"], "content": message["output"]})
            else:
                chat.append(message)
        payload: dict[str, Any] = {"model": model_id, "messages": chat, "max_tokens": max_tokens, "temperature": temperature}
        if seed is not None: payload["seed"] = seed
        if tools: payload["tools"] = [{"type": "function", "function": tool} for tool in tools]
        response = await self.request("POST", "/chat/completions", json=payload)
        return self.normalize(response.json(), model_id, response.headers.get("x-request-id"))


class MockProvider(ProviderAdapter):
    def __init__(self, provider_id: str): self.provider_id, self.calls = provider_id, 0
    async def generate(self, *, model_id: str, messages: list[dict[str, Any]], max_tokens: int, temperature: float, seed: int | None, tools: list[dict[str, Any]] | None = None) -> ProviderMessage:
        self.calls += 1
        prompt = str(messages[-1].get("content", ""))
        if "needs_external_information" in prompt and "answer_strategy" in prompt:
            value = {"needs_external_information": False, "information_needed": [], "planned_tools": [], "answer_strategy": "answer directly"}
            return ProviderMessage(final_answer=json.dumps(value), operational_plan=value, usage={"input_tokens": 10, "output_tokens": 10, "total_tokens": 20})
        if '"needs_correction"' in prompt and '"issues"' in prompt:
            value = {"valid": True, "issues": [], "needs_correction": False}
            return ProviderMessage(final_answer=json.dumps(value), verification=value, usage={"input_tokens": 10, "output_tokens": 8, "total_tokens": 18})
        answer = prompt.split("TASK:", 1)[-1].splitlines()[0].strip() if "TASK:" in prompt else "OK"
        return ProviderMessage(final_answer=answer, usage={"input_tokens": 12, "output_tokens": 4, "total_tokens": 16}, provider_metadata={"mock": True, "model_id": model_id})
    async def health(self, selected_models: list[str]) -> dict[str, Any]:
        return {"ok": True, "code": "MOCK_ONLY", "models": {model: True for model in selected_models}, "mock": True}


def build_providers(mode: str, openai_base_url: str = "https://api.openai.com/v1", openrouter_base_url: str = "https://openrouter.ai/api/v1") -> dict[str, ProviderAdapter]:
    if mode == "mock":
        return {provider: MockProvider(provider) for provider in ("openai", "openrouter")}
    return {"openai": OpenAIProviderAdapter(openai_base_url), "openrouter": OpenRouterProviderAdapter(openrouter_base_url)}
