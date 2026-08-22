# Provider scheduler

The scheduler maintains independent provider/model windows and semaphores. Each configuration can set concurrency, requests per second, requests per minute, tokens per minute, cooldown, maximum infrastructure retries, and exponential-backoff bounds.

HTTP 429, 502, 503, 504, transport failures, and short provider timeouts are retryable infrastructure events. `Retry-After` wins when present; otherwise delay is `min(base × 2^n, max) + jitter`. Rate limits emit `rate_limit` and `retry` evidence and do not become benchmark model failures unless infrastructure retry exhaustion prevents the condition from running.

Authentication, invalid model IDs, and unsupported configuration are permanent. Malformed outputs, tool/iteration/token limits, and empty final answers remain experimental failures. One provider's cooldown never holds another provider's semaphore.

Adaptive concurrency is intentionally not enabled for frozen experiments. A future pilot-only controller can be inserted around the existing logged scheduler gates without changing the harness runtime.

