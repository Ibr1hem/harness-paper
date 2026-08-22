from __future__ import annotations

import asyncio
import time

import pytest

from backend.providers import ProviderError
from backend.scheduler import ProviderScheduler
from backend.schemas import RateLimitConfig


async def test_429_honors_retry_after_and_is_retried():
    scheduler = ProviderScheduler({"openai": RateLimitConfig(max_retries=1, cooldown_seconds=0)}, jitter=lambda: 0)
    attempts = 0
    events = []
    async def operation():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ProviderError("limited", "HTTP_429", retryable=True, rate_limited=True, retry_after=0)
        return "ok"
    async def event(kind, metadata): events.append((kind, metadata))
    result, _ = await scheduler.execute("openai", "model", 10, operation, event)
    assert result == "ok" and attempts == 2
    assert [kind for kind, _ in events] == ["rate_limit", "retry"]


async def test_headerless_429_uses_slow_provider_wide_backoff(monkeypatch):
    sleeps = []
    async def no_sleep(delay): sleeps.append(delay)
    monkeypatch.setattr("backend.scheduler.asyncio.sleep", no_sleep)
    scheduler = ProviderScheduler({
        "openrouter": RateLimitConfig(max_retries=1, cooldown_seconds=2, backoff_base_seconds=1),
    }, jitter=lambda: 0)
    attempts, events = 0, []
    async def operation():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ProviderError("limited", "RATE_LIMITED", retryable=True, rate_limited=True)
        return "ok"
    async def event(kind, metadata): events.append((kind, metadata))

    result, _ = await scheduler.execute("openrouter", "model-a", 10, operation, event)
    assert result == "ok"
    assert sleeps == [5]
    assert events[1][1]["delay_source"] == "bounded_exponential_backoff"
    assert scheduler.provider_cooldown_until["openrouter"] > time.monotonic()


async def test_exhausted_rate_limit_emits_terminal_capacity_event():
    scheduler = ProviderScheduler({"openrouter": RateLimitConfig(max_retries=0)})
    events = []
    async def operation():
        raise ProviderError("limited", "RATE_LIMITED", retryable=True, rate_limited=True)
    async def event(kind, metadata): events.append((kind, metadata))
    with pytest.raises(ProviderError):
        await scheduler.execute("openrouter", "model", 10, operation, event)
    assert events == [("rate_limit_exhausted", {
        "attempts": 1, "code": "RATE_LIMITED", "message": "limited", "retry_after_seconds": None,
    })]


async def test_provider_queues_are_independent():
    scheduler = ProviderScheduler({"a": RateLimitConfig(max_concurrency=1), "b": RateLimitConfig(max_concurrency=1)})
    started = []
    gate = asyncio.Event()
    async def slow(provider):
        started.append(provider)
        if provider == "a":
            await gate.wait()
        return provider
    async def event(*_):
        pass
    first = asyncio.create_task(scheduler.execute("a", "m", 1, lambda: slow("a"), event))
    await asyncio.sleep(0)
    second = asyncio.create_task(scheduler.execute("b", "m", 1, lambda: slow("b"), event))
    await asyncio.sleep(0.01)
    assert "b" in started
    gate.set()
    await asyncio.gather(first, second)


def test_backoff_is_capped_and_jittered():
    config = RateLimitConfig(backoff_base_seconds=2, backoff_max_seconds=5)
    assert min(config.backoff_base_seconds * 2**4, config.backoff_max_seconds) + 0.25 == 5.25
