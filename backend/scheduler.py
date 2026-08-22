from __future__ import annotations

import asyncio
import random
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from .providers import ProviderError
from .schemas import RateLimitConfig

T = TypeVar("T")


@dataclass
class Window:
    request_times: deque[float] = field(default_factory=deque)
    token_events: deque[tuple[float, int]] = field(default_factory=deque)
    cooldown_until: float = 0
    active: int = 0


class ProviderScheduler:
    """Independent provider/model gates with RPS, RPM, TPM, cooldown, and retries."""

    def __init__(self, configs: dict[str, RateLimitConfig], jitter: Callable[[], float] | None = None):
        self.configs = configs
        self.windows: dict[tuple[str, str], Window] = defaultdict(Window)
        self.provider_semaphores = {
            provider: asyncio.Semaphore(config.max_concurrency) for provider, config in configs.items()
        }
        self.model_semaphores: dict[tuple[str, str], asyncio.Semaphore] = {}
        self.lock = asyncio.Lock()
        self.jitter = jitter or random.random

    def snapshot(self) -> dict[str, Any]:
        return {
            provider: {
                "active": sum(window.active for (item_provider, _), window in self.windows.items() if item_provider == provider),
                "cooldown_seconds_remaining": max(0, max((window.cooldown_until - time.monotonic() for (item_provider, _), window in self.windows.items() if item_provider == provider), default=0)),
                "configured_concurrency": config.max_concurrency,
            }
            for provider, config in self.configs.items()
        }

    async def execute(
        self, provider: str, model_id: str, estimated_tokens: int, operation: Callable[[], Awaitable[T]],
        event: Callable[[str, dict[str, Any]], Awaitable[None]],
    ) -> tuple[T, float]:
        config = self.configs[provider]
        key = (provider, model_id)
        if key not in self.model_semaphores:
            self.model_semaphores[key] = asyncio.Semaphore(config.max_concurrency)
        provider_wait_started = time.perf_counter()
        async with self.provider_semaphores[provider], self.model_semaphores[key]:
            await self._wait_for_window(key, config, estimated_tokens, event)
            provider_wait_ms = (time.perf_counter() - provider_wait_started) * 1000
            for attempt in range(config.max_retries + 1):
                try:
                    self.windows[key].active += 1
                    result = await operation()
                    async with self.lock:
                        now = time.monotonic()
                        self.windows[key].request_times.append(now)
                        self.windows[key].token_events.append((now, estimated_tokens))
                    return result, provider_wait_ms
                except ProviderError as exc:
                    if not exc.retryable or attempt >= config.max_retries:
                        raise
                    if exc.rate_limited:
                        await event("rate_limit", {"attempt": attempt + 1, "code": exc.code})
                    delay = exc.retry_after
                    if delay is None:
                        delay = min(
                            config.backoff_base_seconds * (2**attempt), config.backoff_max_seconds
                        ) + self.jitter()
                    self.windows[key].cooldown_until = max(
                        self.windows[key].cooldown_until,
                        time.monotonic() + max(delay, config.cooldown_seconds if exc.rate_limited else 0),
                    )
                    await event("retry", {"attempt": attempt + 1, "delay_seconds": delay, "code": exc.code})
                    await asyncio.sleep(delay)
                    provider_wait_ms += delay * 1000
                finally:
                    self.windows[key].active -= 1
        raise RuntimeError("unreachable")

    async def _wait_for_window(
        self, key: tuple[str, str], config: RateLimitConfig, estimated_tokens: int,
        event: Callable[[str, dict[str, Any]], Awaitable[None]],
    ) -> None:
        notified = False
        while True:
            async with self.lock:
                now = time.monotonic()
                window = self.windows[key]
                while window.request_times and window.request_times[0] <= now - 60:
                    window.request_times.popleft()
                while window.token_events and window.token_events[0][0] <= now - 60:
                    window.token_events.popleft()
                waits = [max(0, window.cooldown_until - now)]
                if config.requests_per_second and window.request_times:
                    recent = [stamp for stamp in window.request_times if stamp > now - 1]
                    if len(recent) >= config.requests_per_second:
                        waits.append(1 - (now - min(recent)))
                if config.requests_per_minute and len(window.request_times) >= config.requests_per_minute:
                    waits.append(60 - (now - window.request_times[0]))
                token_total = sum(tokens for _, tokens in window.token_events)
                if config.tokens_per_minute and token_total + estimated_tokens > config.tokens_per_minute and window.token_events:
                    waits.append(60 - (now - window.token_events[0][0]))
                wait_for = max(waits)
            if wait_for <= 0:
                return
            if not notified:
                await event("provider_wait", {"wait_seconds": wait_for, "provider": key[0], "model_id": key[1]})
                notified = True
            await asyncio.sleep(min(wait_for, 1))

