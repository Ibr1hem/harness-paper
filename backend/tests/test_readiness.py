from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app import create_app, git_commit, model_capability_canary
from backend.config import Settings
from backend.db import canonical_json
from backend.providers import (
    MockProvider,
    OpenAIProviderAdapter,
    OpenRouterProviderAdapter,
    ProviderError,
    provider_error,
)
from backend.tools import (
    SearXNGSearchProvider,
    ToolError,
    ToolRegistry,
    WebRetriever,
    validate_public_url,
)


def test_openai_responses_text_tool_usage_normalization():
    message = OpenAIProviderAdapter.normalize({
        "id": "resp_1", "model": "exact", "status": "completed",
        "output": [
            {"type": "message", "content": [{"type": "output_text", "text": "OK"}]},
            {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "opaque"},
            {"type": "function_call", "call_id": "call_1", "name": "calculator", "arguments": '{"expression":"7*8"}'},
        ],
        "usage": {"input_tokens": 5, "output_tokens": 2, "total_tokens": 7},
    }, "request_1")
    assert message.final_answer == "OK"
    assert message.tool_calls[0].call_id == "call_1"
    assert message.tool_calls[0].provider_item_id is None
    assert message.tool_calls[0].arguments == {"expression": "7*8"}
    assert [entry["item"]["type"] for entry in message.continuation_items] == ["reasoning", "function_call"]
    assert message.continuation_items[0]["item"]["encrypted_content"] == "opaque"
    assert message.usage["total_tokens"] == 7
    assert message.provider_metadata["request_id"] == "request_1"


def test_openrouter_exact_model_usage_and_no_substitution():
    data = {"model": "requested/model", "choices": [{"message": {"content": "OK", "tool_calls": []}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4}, "provider": "upstream"}
    message = OpenRouterProviderAdapter.normalize(data, "requested/model")
    assert message.usage["input_tokens"] == 3
    assert message.provider_metadata["upstream_provider"] == "upstream"
    with pytest.raises(ProviderError, match="unexpected model"):
        OpenRouterProviderAdapter.normalize({**data, "model": "other/model"}, "requested/model")


def test_openrouter_error_shaped_success_response_is_inspectable_provider_error():
    with pytest.raises(ProviderError) as captured:
        OpenRouterProviderAdapter.normalize(
            {"error": {"message": "upstream tool transcript rejected"}}, "requested/model", "request_1",
        )
    assert captured.value.code == "MALFORMED_PROVIDER_RESPONSE"
    assert captured.value.retryable
    assert captured.value.metadata == {"request_id": "request_1", "response_shape": ["error"]}


@pytest.mark.parametrize("value", [None, {}, "wrong"])
def test_openrouter_invalid_choices_envelope_is_provider_error(value):
    with pytest.raises(ProviderError) as captured:
        OpenRouterProviderAdapter.normalize({"choices": value}, "requested/model", "request_2")
    assert captured.value.code == "MALFORMED_PROVIDER_RESPONSE"
    assert captured.value.retryable


async def test_openai_stateless_continuation_preserves_native_function_item_id(monkeypatch):
    adapter = OpenAIProviderAdapter("https://api.openai.com/v1")
    captured = {}

    async def request(_method, _path, **kwargs):
        captured.update(kwargs["json"])
        return httpx.Response(
            200,
            json={
                "id": "resp_2", "model": "exact", "status": "completed",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": "4"}]}],
                "usage": {"input_tokens": 5, "output_tokens": 1, "total_tokens": 6},
            },
            request=httpx.Request("POST", "https://api.openai.com/v1/responses"),
        )

    monkeypatch.setattr(adapter, "request", request)
    await adapter.generate(
        model_id="exact",
        messages=[
            {"role": "user", "content": "calculate"},
            {"type": "provider_output_item", "provider": "openai", "item": {
                "type": "reasoning", "id": "rs_native", "summary": [], "encrypted_content": "opaque",
            }},
            {"type": "provider_output_item", "provider": "openai", "item": {
                "type": "function_call", "id": "fc_native", "call_id": "call_native",
                "name": "calculator", "arguments": '{"expression":"2+2"}', "status": "completed",
            }},
            {"type": "function_call_output", "call_id": "call_native", "output": '{"result":4}'},
        ],
        max_tokens=16, temperature=0, seed=1,
    )
    assert captured["input"][1] == {
        "type": "reasoning", "id": "rs_native", "summary": [], "encrypted_content": "opaque",
    }
    assert captured["input"][2] == {
        "type": "function_call", "id": "fc_native", "call_id": "call_native",
        "name": "calculator", "arguments": '{"expression":"2+2"}', "status": "completed",
    }
    assert captured["input"][3]["call_id"] == "call_native"
    assert captured["include"] == ["reasoning.encrypted_content"]


async def test_model_call_contract_canary_covers_all_four_phases():
    schema = ToolRegistry().schemas(["calculator"])[0]
    result = await model_capability_canary(MockProvider("openai"), "mock", schema)
    assert result == {"ok": True, "code": "OK", "model_id": "mock", "calls": 4, "recoveries": []}


async def test_model_call_contract_canary_recovers_once_from_truncated_json():
    class TruncatedJsonOnceProvider(MockProvider):
        async def generate(self, **kwargs):
            result = await super().generate(**kwargs)
            prompt = str(kwargs["messages"][-1].get("content", ""))
            if "HARNESSHIFT_CAPABILITY_JSON " in prompt:
                result.final_answer = ""
                result.usage["output_tokens"] = kwargs["max_tokens"]
                result.provider_metadata["finish_reason"] = "length"
            return result

    schema = ToolRegistry().schemas(["calculator"])[0]
    result = await model_capability_canary(TruncatedJsonOnceProvider("openrouter"), "qwen", schema)
    assert result == {
        "ok": True, "code": "OK", "model_id": "qwen", "calls": 5,
        "recoveries": ["structured_json"],
    }


async def test_model_call_contract_canary_recovers_once_from_empty_text():
    class EmptyTextOnceProvider(MockProvider):
        async def generate(self, **kwargs):
            result = await super().generate(**kwargs)
            prompt = str(kwargs["messages"][-1].get("content", ""))
            if "HARNESSHIFT_CAPABILITY_TEXT " in prompt:
                result.final_answer = ""
                result.usage["output_tokens"] = kwargs["max_tokens"]
                result.provider_metadata["finish_reason"] = "length"
            return result

    schema = ToolRegistry().schemas(["calculator"])[0]
    result = await model_capability_canary(EmptyTextOnceProvider("openrouter"), "qwen", schema)
    assert result == {
        "ok": True, "code": "OK", "model_id": "qwen", "calls": 5,
        "recoveries": ["plain_text"],
    }


def test_429_error_normalization_and_retry_after():
    request = httpx.Request("POST", "https://provider.test")
    response = httpx.Response(429, headers={"Retry-After": "2.5"}, json={"error": {"message": "slow down"}}, request=request)
    error = provider_error(response)
    assert error.rate_limited and error.retryable and error.retry_after == 2.5


def test_headerless_429_has_actionable_safe_metadata():
    request = httpx.Request("POST", "https://provider.test")
    response = httpx.Response(
        429, headers={"x-request-id": "request-safe"},
        json={"error": {"message": "Provider returned error", "metadata": {"provider_name": "upstream"}}},
        request=request,
    )
    error = provider_error(response)
    assert error.message == "Provider capacity remained rate-limited and supplied no reset time"
    assert error.retry_after is None
    assert error.metadata == {
        "http_status": 429, "request_id": "request-safe",
        "retry_after_seconds": None, "upstream_provider": "upstream",
    }


async def test_missing_openai_key_is_actionable(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    result = await OpenAIProviderAdapter("https://api.openai.com/v1").health(["exact"])
    assert result["code"] == "API_KEY_MISSING"
    assert "OPENAI_API_KEY" in result["message"]


@pytest.mark.parametrize("url", [
    "http://127.0.0.1", "http://localhost", "http://169.254.169.254",
    "http://10.0.0.1", "file:///etc/passwd", "ftp://example.com/file",
])
def test_ssrf_targets_are_rejected_before_request(url):
    with pytest.raises(ToolError) as captured:
        validate_public_url(url, resolver=lambda host, port, **kwargs: [(None, None, None, None, (host, port))])
    assert captured.value.code in {"SSRF_BLOCKED", "URL_SCHEME_BLOCKED"}


def test_public_url_is_accepted_with_public_dns():
    assert validate_public_url("https://example.com/page", resolver=lambda *_args, **_kwargs: [(None, None, None, None, ("93.184.216.34", 443))]) == "https://example.com/page"


def test_searxng_normalized_result():
    response = httpx.Response(200, json={"results": [{"title": "T", "url": "https://example.com", "content": "S", "engine": "bing"}]})
    provider = SearXNGSearchProvider(
        "http://localhost:8080", 1, 2, "test", http_get=lambda *args, **kwargs: response,
        url_validator=lambda url: url,
    )
    result = provider.search({"query": "q"})
    assert result["provider"] == "searxng"
    assert result["results"] == [{"title": "T", "url": "https://example.com/", "snippet": "S", "published_at": None, "engine": "bing", "score": None}]


class FakeResponse:
    def __init__(self, content_type="text/html", chunks=(b"<p>Hello</p>",), status=200):
        self.status_code, self.headers, self._chunks = status, {"content-type": content_type}, chunks
        self.encoding, self.url = "utf-8", "https://example.com/page"
    def __enter__(self): return self
    def __exit__(self, *_): return None
    def iter_bytes(self): yield from self._chunks


class FakeClient:
    response = FakeResponse()
    def __init__(self, **_): pass
    def __enter__(self): return self
    def __exit__(self, *_): return None
    def stream(self, *_args, **_kwargs): return self.response


def test_retrieval_success_size_and_content_type(monkeypatch):
    monkeypatch.setattr("backend.tools.validate_public_url", lambda url: url)
    retriever = WebRetriever(1, 20, 10, "test", FakeClient)
    assert retriever.retrieve({"url": "https://example.com"})["text"] == "Hello"
    FakeClient.response = FakeResponse(chunks=(b"x" * 21,))
    bounded = retriever.retrieve({"url": "https://example.com"})
    assert bounded["text"] == "x" * 10 and bounded["truncated"]
    FakeClient.response = FakeResponse(content_type="application/octet-stream")
    with pytest.raises(ToolError) as invalid: retriever.retrieve({"url": "https://example.com"})
    assert invalid.value.code == "CONTENT_TYPE_BLOCKED"
    FakeClient.response = FakeResponse()


def test_retrieval_timeout(monkeypatch):
    monkeypatch.setattr("backend.tools.validate_public_url", lambda url: url)
    class TimeoutClient(FakeClient):
        def stream(self, *_args, **_kwargs): raise httpx.ReadTimeout("timeout")
    with pytest.raises(ToolError) as captured:
        WebRetriever(1, 20, 10, "test", TimeoutClient).retrieve({"url": "https://example.com"})
    assert captured.value.code == "RETRIEVAL_TIMEOUT"


def test_smoke_preset_is_exact_200_and_diagnostic_is_non_research(tmp_path: Path):
    app = create_app(Settings(tmp_path / "api.sqlite3", "mock", (), tmp_path / "exports"))
    with TestClient(app) as client:
        preset = client.get("/api/presets/pilot-0").json()
        assert len(preset["selected_model_ids"]) == 10
        assert len(preset["selected_harnesses"]) == 4
        assert len(preset["selected_task_ids"]) == 5
        assert preset["repetitions"] == 1 and preset["planned_runs"] == 200
        denied = client.post("/api/diagnostics", json={"confirmation": "yes", "model_id": preset["selected_model_ids"][0]})
        assert denied.status_code == 422
        result = client.post("/api/diagnostics", json={"confirmation": "RUN ONE DIAGNOSTIC REQUEST", "model_id": preset["selected_model_ids"][0], "diagnostic_type": "text"})
        assert result.status_code == 201 and result.json()["diagnostic_id"].startswith("DIAG-")
        assert client.get("/api/experiments").json() == []


def test_required_missing_tool_and_budget_block_preflight(tmp_path: Path):
    app = create_app(Settings(tmp_path / "api.sqlite3", "mock", (), tmp_path / "exports"))
    with TestClient(app) as client:
        model = client.get("/api/models").json()[0]
        with app.state.db.transaction() as connection:
            connection.execute(
                """INSERT INTO tasks(task_id,task_version,benchmark_version,validity,task_type,
                difficulty,tool_requirement,allowed_tools_json,prompt,expected_output_type,grader_type,
                ground_truth_json,constraints_json,tags_json,source_snapshot_json)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                ("required-local", "1", "required-test", "fixture", "retrieval", "easy", "required",
                 canonical_json(["local_retrieval"]), "find x", "text", "exact_match",
                 canonical_json({"answer": "x"}), "[]", "[]", "null"),
            )
        payload = {
            "name": "required", "mode": "engineering_smoke", "benchmark_version": "required-test",
            "selected_model_ids": [model["model_id"]], "selected_harnesses": ["H0"],
            "selected_task_ids": ["required-local"], "provider_limits": {model["provider"]: {"max_concurrency": 1}},
            "budget": {"global_cap_usd": 1, "provider_caps_usd": {}}, "pricing_acknowledged": True,
        }
        created = client.post("/api/experiments", json=payload).json()
        client.post(f"/api/experiments/{created['experiment_id']}/lock")
        result = client.post(f"/api/experiments/{created['experiment_id']}/preflight").json()
        assert not result["ready"]
        checks = {item["id"]: item for item in result["checks"]}
        assert not checks["tool:local_retrieval"]["ok"]
        assert not checks[f"budget:{model['provider']}"]["ok"]


def test_retry_endpoint_starts_once_and_keeps_original_progress_stable(tmp_path: Path):
    app = create_app(Settings(tmp_path / "api.sqlite3", "mock", (), tmp_path / "exports"))
    with TestClient(app) as client:
        model = client.get("/api/models").json()[0]
        task = client.get("/api/tasks").json()[0]
        created = client.post("/api/experiments", json={
            "name": "retry", "mode": "engineering_smoke",
            "benchmark_version": task["benchmark_version"],
            "selected_model_ids": [model["model_id"]], "selected_harnesses": ["H0"],
            "selected_task_ids": [task["task_id"]],
            "provider_limits": {model["provider"]: {"max_concurrency": 1}},
            "budget": {"global_cap_usd": 1, "provider_caps_usd": {model["provider"]: 1}},
        }).json()
        experiment_id = created["experiment_id"]
        client.post(f"/api/experiments/{experiment_id}/lock")
        original = app.state.db.list_runs(experiment_id)[0]
        app.state.db.update_run(original["run_id"], "FAILED", error_code="TEST")
        app.state.db.set_experiment_status(experiment_id, "COMPLETED")
        started = []
        def start(retry_experiment_id):
            started.append(retry_experiment_id)
            app.state.db.set_experiment_status(retry_experiment_id, "RUNNING")
        app.state.engine.start = start
        result = client.post(
            f"/api/experiments/{experiment_id}/retry-failed",
            json={"confirmation": "RETRY FAILED RUNS"},
        )
        assert result.status_code == 202
        assert result.json() == {"created": 1, "queued": 1, "deduplicated": 0, "status": "RUNNING"}
        assert started == [experiment_id]
        detail = client.get(f"/api/experiments/{experiment_id}").json()
        assert detail["planned_runs"] == 1
        assert detail["run_counts"] == {"FAILED": 1}
        assert detail["retry_summary"]["queued"] == 1
        duplicate = client.post(
            f"/api/experiments/{experiment_id}/retry-failed",
            json={"confirmation": "RETRY FAILED RUNS"},
        )
        assert duplicate.status_code == 409


def test_retry_is_blocked_without_provider_dispatch_before_rows_are_created(tmp_path: Path):
    app = create_app(Settings(tmp_path / "api.sqlite3", "disabled", (), tmp_path / "exports"))
    with TestClient(app) as client:
        model = client.get("/api/models").json()[0]
        task = client.get("/api/tasks").json()[0]
        created = client.post("/api/experiments", json={
            "name": "blocked retry", "mode": "engineering_smoke",
            "benchmark_version": task["benchmark_version"],
            "selected_model_ids": [model["model_id"]], "selected_harnesses": ["H0"],
            "selected_task_ids": [task["task_id"]],
            "provider_limits": {model["provider"]: {"max_concurrency": 1}},
            "budget": {"global_cap_usd": 1, "provider_caps_usd": {model["provider"]: 1}},
        }).json()
        experiment_id = created["experiment_id"]
        client.post(f"/api/experiments/{experiment_id}/lock")
        original = app.state.db.list_runs(experiment_id)[0]
        app.state.db.update_run(original["run_id"], "FAILED", error_code="TEST")
        app.state.db.set_experiment_status(experiment_id, "COMPLETED")

        result = client.post(
            f"/api/experiments/{experiment_id}/retry-failed",
            json={"confirmation": "RETRY FAILED RUNS"},
        )
        assert result.status_code == 409
        assert "Provider dispatch is disabled" in result.json()["detail"]
        assert app.state.db.retry_summary(experiment_id)["total"] == 0


def test_restart_reconciles_reservations_and_pauses(db, manifest):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H0"]})
    db.lock_experiment(experiment["experiment_id"], {})
    run = db.list_runs(experiment["experiment_id"])[0]
    db.set_experiment_status(experiment["experiment_id"], "RUNNING")
    assert db.reserve_budget(experiment["experiment_id"], run["run_id"], "openai", .5, 1, 1)
    db.update_run(run["run_id"], "RUNNING")
    db.recover_interrupted()
    recovered = db.get_experiment(experiment["experiment_id"])
    assert recovered["status"] == "PAUSED" and recovered["committed_cost_usd"] == 0
    assert db.get_run(run["run_id"])["status"] == "QUEUED"
    assert db.get_run(run["run_id"])["reserved_cost_usd"] == 0


def test_git_commit_capture_and_fallback(tmp_path: Path):
    import subprocess
    empty = tmp_path / "empty"; empty.mkdir()
    assert git_commit(empty) == "unavailable-no-commit"
    repo = tmp_path / "repo"; repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    (repo / "README.md").write_text("test", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "test"], cwd=repo, check=True, capture_output=True)
    captured = git_commit(repo)
    assert len(captured) == 40 and all(character in "0123456789abcdef" for character in captured)
