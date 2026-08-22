# Self-hosted SearXNG

HarnessShift uses a researcher-controlled SearXNG instance only for search discovery. It does not use public-instance fallback. Search results are normalized and sanitized before the existing secure page-retrieval tool fetches any source.

The included service follows the official [SearXNG container deployment](https://docs.searxng.org/admin/installation-docker.html) pattern and binds port 8080 to host loopback.

## Start and stop

From the repository root:

```bash
docker compose -f docker-compose.searxng.yml up -d
docker compose -f docker-compose.searxng.yml down
```

These commands are manual; HarnessShift never starts or stops Docker.

## HarnessShift configuration

```env
SEARCH_PROVIDER=searxng
SEARXNG_BASE_URL=http://localhost:8080
SEARXNG_TIMEOUT_SECONDS=10
SEARXNG_MAX_RESULTS=5
SEARXNG_LANGUAGE=en
SEARXNG_SAFESEARCH=0
```

Optionally pin `SEARXNG_VERSION` to the deployed container tag and set a fixed comma-separated `SEARXNG_ENGINES` list. Both enter the frozen search metadata. If the version is blank, HarnessShift records `unknown` rather than guessing.

## Check JSON manually

```bash
curl "http://localhost:8080/search?q=test&format=json"
```

Then restart the HarnessShift backend and use **Setup → Providers → Check SearXNG**. Merely opening the page does not contact SearXNG.

## JSON-disabled 403

The included [settings file](../searxng/settings.yml) enables both HTML and JSON:

```yaml
search:
  formats:
    - html
    - json
```

If the health check reports `SEARXNG_JSON_DISABLED`, enable `json` in the active SearXNG settings and restart the service.

## Troubleshooting

- `SEARXNG_UNAVAILABLE`: confirm the container is running and the configured base URL is correct.
- `SEARXNG_TIMEOUT`: increase the timeout only after checking container and upstream-engine health.
- `SEARCH_ENGINE_TEMPORARILY_UNAVAILABLE`: SearXNG returned 429 or 5xx; this is recorded as infrastructure instability, not a model failure.
- `SEARXNG_NO_RESULTS`: no usable public result survived normalization and URL safety checks.

Do not expose the included local-only service publicly without replacing its server secret and applying normal SearXNG reverse-proxy, TLS, limiter, and access-control guidance.
