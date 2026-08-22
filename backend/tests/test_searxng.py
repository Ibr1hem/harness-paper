from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import Settings
from backend.db import Database, canonical_json
from backend.tools import SearXNGSearchProvider, ToolError, validate_public_url


def response(status: int = 200, payload: dict | None = None) -> httpx.Response:
    request = httpx.Request("GET", "http://localhost:8080/search")
    return httpx.Response(status, json=payload or {"results": []}, request=request)


def provider(http_get=lambda *args, **kwargs: response(), validator=validate_public_url) -> SearXNGSearchProvider:
    return SearXNGSearchProvider(
        "http://localhost:8080", 1, 5, "test", language="en", safesearch=0,
        version="2026.8", engines=("bing",), http_get=http_get, url_validator=validator,
    )


def test_configuration_missing_configured_and_unsupported(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("HARNESSHIFT_ROOT", str(tmp_path))
    monkeypatch.setenv("SEARCH_PROVIDER", "searxng")
    monkeypatch.setenv("SEARXNG_BASE_URL", "")
    with pytest.raises(ValueError, match="SEARXNG_BASE_URL"):
        Settings.from_env()
    monkeypatch.setenv("SEARXNG_BASE_URL", "http://localhost:8080")
    assert Settings.from_env().searxng_base_url == "http://localhost:8080"
    monkeypatch.setenv("SEARCH_PROVIDER", "brave")
    with pytest.raises(ValueError, match="SEARCH_PROVIDER"):
        Settings.from_env()


def test_backend_env_overrides_root_env_without_overriding_parent_process(monkeypatch, tmp_path: Path):
    backend = tmp_path / "backend"
    backend.mkdir()
    (tmp_path / ".env").write_text(
        "HARNESSHIFT_PROVIDER_MODE=disabled\nOPENAI_API_KEY=\nOPENROUTER_API_KEY=\n",
        encoding="utf-8",
    )
    (backend / ".env").write_text(
        "HARNESSHIFT_PROVIDER_MODE=live\nOPENAI_API_KEY=backend-openai\nOPENROUTER_API_KEY=backend-openrouter\n",
        encoding="utf-8",
    )
    for key in ("HARNESSHIFT_PROVIDER_MODE", "OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HARNESSHIFT_ROOT", str(tmp_path))

    assert Settings.from_env().provider_mode == "live"
    assert os.getenv("OPENAI_API_KEY") == "backend-openai"
    assert os.getenv("OPENROUTER_API_KEY") == "backend-openrouter"

    monkeypatch.setenv("OPENAI_API_KEY", "parent-openai")
    Settings.from_env()
    assert os.getenv("OPENAI_API_KEY") == "parent-openai"


def test_valid_json_is_bounded_deduplicated_and_prefers_https():
    payload = {"results": [
        {"title": "HTTP", "url": "http://example.com/page#old", "content": "old", "engine": "a"},
        {"title": "HTTPS", "url": "https://example.com/page", "content": "new", "engines": ["b"]},
        {"title": "Missing URL"},
        {"title": "Other", "url": "https://other.example/item", "content": "other", "score": 1.5},
    ], "unresponsive_engines": [["google", "timeout"]]}
    result = provider(lambda *args, **kwargs: response(payload=payload), lambda url: url).search({"query": "test", "count": 99})
    assert len(result["results"]) == 2
    assert result["results"][0]["url"] == "https://example.com/page"
    assert result["results"][0]["engine"] == "b"
    assert result["metadata"]["unresponsive_engines"] == [["google", "timeout"]]


def test_request_parameters_and_result_limit_are_bounded():
    captured = {}
    payload = {"results": [
        {"title": str(index), "url": f"https://example{index}.com/page"}
        for index in range(7)
    ]}
    def get(*args, **kwargs):
        captured.update(kwargs)
        return response(payload=payload)
    result = provider(get, lambda url: url).search({"query": "bounded", "count": 999})
    assert len(result["results"]) == 5
    assert captured["params"] == {
        "q": "bounded", "format": "json", "language": "en",
        "safesearch": 0, "engines": "bing",
    }
    assert "X-Subscription-Token" not in captured["headers"]
    assert captured["follow_redirects"] is False


@pytest.mark.parametrize("payload", [{"results": []}, {"results": [{"title": "missing"}]}])
def test_empty_or_missing_result_fields_are_no_results(payload):
    with pytest.raises(ToolError) as captured:
        provider(lambda *args, **kwargs: response(payload=payload)).search({"query": "test"})
    assert captured.value.code == "SEARXNG_NO_RESULTS"
    assert captured.value.infrastructure


def test_malformed_json_and_response_shape():
    invalid_json = httpx.Response(200, content=b"not json", request=httpx.Request("GET", "http://localhost/search"))
    with pytest.raises(ToolError) as captured:
        provider(lambda *args, **kwargs: invalid_json).search({"query": "test"})
    assert captured.value.code == "SEARXNG_INVALID_RESPONSE"
    with pytest.raises(ToolError) as captured:
        provider(lambda *args, **kwargs: response(payload={"unexpected": []})).search({"query": "test"})
    assert captured.value.code == "SEARXNG_INVALID_RESPONSE"


@pytest.mark.parametrize("status,code", [
    (403, "SEARXNG_JSON_DISABLED"),
    (429, "SEARCH_ENGINE_TEMPORARILY_UNAVAILABLE"),
    (500, "SEARCH_ENGINE_TEMPORARILY_UNAVAILABLE"),
    (400, "SEARXNG_HTTP_ERROR"),
])
def test_http_status_normalization(status, code):
    with pytest.raises(ToolError) as captured:
        provider(lambda *args, **kwargs: response(status)).search({"query": "test"})
    assert captured.value.code == code
    assert captured.value.infrastructure
    if status == 429:
        assert captured.value.rate_limited and captured.value.retryable


def test_timeout_and_unavailable_normalization():
    def timeout(*args, **kwargs):
        raise httpx.ReadTimeout("slow")
    with pytest.raises(ToolError) as captured:
        provider(timeout).search({"query": "test"})
    assert captured.value.code == "SEARXNG_TIMEOUT"
    def unavailable(*args, **kwargs):
        raise httpx.ConnectError("down")
    with pytest.raises(ToolError) as captured:
        provider(unavailable).search({"query": "test"})
    assert captured.value.code == "SEARXNG_UNAVAILABLE"


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/x", "http://localhost/x", "http://169.254.169.254/x",
    "http://10.1.2.3/x", "http://172.16.0.1/x", "http://172.31.255.255/x",
    "http://192.168.1.1/x", "file:///etc/passwd", "ftp://example.com/x",
])
def test_unsafe_search_results_are_rejected(url):
    payload = {"results": [{"title": "unsafe", "url": url}]}
    with pytest.raises(ToolError) as captured:
        provider(lambda *args, **kwargs: response(payload=payload)).search({"query": "test"})
    assert captured.value.code == "SEARXNG_NO_RESULTS"


def test_health_reachable_json_disabled_and_unavailable():
    ready = provider(lambda *args, **kwargs: response(payload={"results": []})).health()
    assert ready["configured"] and ready["reachable"] and ready["json_enabled"] and ready["ready"]
    disabled = provider(lambda *args, **kwargs: response(403)).health()
    assert disabled["reachable"] and not disabled["json_enabled"] and disabled["error_type"] == "SEARXNG_JSON_DISABLED"
    def down(*args, **kwargs):
        raise httpx.ConnectError("down")
    unavailable = provider(down).health()
    assert not unavailable["reachable"] and unavailable["error_type"] == "SEARXNG_UNAVAILABLE"


def add_task_and_experiment(client: TestClient, app, tool_requirement: str, tools: list[str]):
    model = client.get("/api/models").json()[0]
    task_id = "search-required" if "web_search" in tools else "search-not-required"
    with app.state.db.transaction() as connection:
        connection.execute(
            """INSERT INTO tasks(task_id,task_version,benchmark_version,validity,task_type,
            difficulty,tool_requirement,allowed_tools_json,prompt,expected_output_type,grader_type,
            ground_truth_json,constraints_json,tags_json,source_snapshot_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (task_id, "1", "searxng-test", "fixture", "retrieval", "easy", tool_requirement,
             canonical_json(tools), "find x", "text", "exact_match", canonical_json({"answer": "x"}), "[]", "[]", "null"),
        )
    created = client.post("/api/experiments", json={
        "name": "search", "mode": "engineering_smoke", "benchmark_version": "searxng-test",
        "selected_model_ids": [model["model_id"]], "selected_harnesses": ["H1"],
        "selected_task_ids": [task_id], "provider_limits": {model["provider"]: {"max_concurrency": 1}},
        "budget": {"global_cap_usd": 1, "provider_caps_usd": {model["provider"]: 1}},
        "pricing_acknowledged": True,
    }).json()
    locked = client.post(f"/api/experiments/{created['experiment_id']}/lock").json()
    return locked


def test_preflight_checks_search_only_when_required_and_snapshot_is_frozen(tmp_path: Path):
    settings = Settings(tmp_path / "api.sqlite3", "mock", (), tmp_path / "exports")
    app = create_app(settings)
    with TestClient(app) as client:
        app.state.tools.search_provider.http_get = lambda *args, **kwargs: response(payload={"results": []})
        locked = add_task_and_experiment(client, app, "required", ["web_search", "page_retrieval"])
        search_environment = locked["manifest"]["reproducibility"]["search_environment"]
        assert search_environment["search_provider"] == "searxng"
        assert len(search_environment["search_config_hash"]) == 64
        assert "localhost" not in search_environment["searxng_base_url_identifier"]
        result = client.post(f"/api/experiments/{locked['experiment_id']}/preflight").json()
        checks = {item["id"]: item for item in result["checks"]}
        assert checks["searxng:configured"]["ok"]
        assert checks["searxng:reachable"]["ok"]
        assert checks["searxng:json"]["ok"]
        assert checks["tool:page_retrieval"]["ok"]


def test_preflight_search_not_required_performs_no_search_request(tmp_path: Path):
    settings = Settings(tmp_path / "api.sqlite3", "mock", (), tmp_path / "exports")
    app = create_app(settings)
    with TestClient(app) as client:
        def unexpected(*args, **kwargs):
            raise AssertionError("SearXNG must not be contacted")
        app.state.tools.search_provider.http_get = unexpected
        locked = add_task_and_experiment(client, app, "none", [])
        result = client.post(f"/api/experiments/{locked['experiment_id']}/preflight").json()
        checks = {item["id"]: item for item in result["checks"]}
        assert checks["searxng:not-required"]["ok"] and not checks["searxng:not-required"]["required"]


def test_search_trace_contains_observable_metadata(db: Database, manifest):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H1"]})
    db.lock_experiment(experiment["experiment_id"], {})
    run = db.list_runs(experiment["experiment_id"])[0]
    db.add_tool_observation(
        experiment["experiment_id"], run["run_id"], "web_search", {"query": "trace me"},
        {"provider": "searxng", "results": [{"url": "https://example.com"}], "metadata": {"unresponsive_engines": []}},
        None, 12.5,
    )
    event = [item for item in db.events(experiment["experiment_id"], run_id=run["run_id"]) if item["event_type"] == "tool_result"][0]
    assert event["metadata"] == {
        "error_type": None, "infrastructure": False, "latency_ms": 12.5, "query": "trace me",
        "rate_limited": False, "result_count": 1, "search_provider": "searxng", "status": "success",
        "success": True, "tool_id": "web_search", "tool_name": "search", "upstream_failures": [],
    }
