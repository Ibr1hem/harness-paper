from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app import create_app, git_commit
from backend.config import Settings
from backend.db import canonical_json
from backend.providers import (
    OpenAIProviderAdapter,
    OpenRouterProviderAdapter,
    ProviderError,
    provider_error,
)
from backend.tools import BraveSearchProvider, ToolError, WebRetriever, validate_public_url


def test_openai_responses_text_tool_usage_normalization():
    message = OpenAIProviderAdapter.normalize({
        "id": "resp_1", "model": "exact", "status": "completed",
        "output": [
            {"type": "message", "content": [{"type": "output_text", "text": "OK"}]},
            {"type": "function_call", "call_id": "call_1", "name": "calculator", "arguments": '{"expression":"7*8"}'},
        ],
        "usage": {"input_tokens": 5, "output_tokens": 2, "total_tokens": 7},
    }, "request_1")
    assert message.final_answer == "OK"
    assert message.tool_calls[0].call_id == "call_1"
    assert message.tool_calls[0].arguments == {"expression": "7*8"}
    assert message.usage["total_tokens"] == 7
    assert message.provider_metadata["request_id"] == "request_1"


def test_openrouter_exact_model_usage_and_no_substitution():
    data = {"model": "requested/model", "choices": [{"message": {"content": "OK", "tool_calls": []}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4}, "provider": "upstream"}
    message = OpenRouterProviderAdapter.normalize(data, "requested/model")
    assert message.usage["input_tokens"] == 3
    assert message.provider_metadata["upstream_provider"] == "upstream"
    with pytest.raises(ProviderError, match="unexpected model"):
        OpenRouterProviderAdapter.normalize({**data, "model": "other/model"}, "requested/model")


def test_429_error_normalization_and_retry_after():
    request = httpx.Request("POST", "https://provider.test")
    response = httpx.Response(429, headers={"Retry-After": "2.5"}, json={"error": {"message": "slow down"}}, request=request)
    error = provider_error(response)
    assert error.rate_limited and error.retryable and error.retry_after == 2.5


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


def test_search_missing_credentials_and_normalized_result(monkeypatch):
    missing = BraveSearchProvider("https://search.test", None, 1, 2, "test")
    with pytest.raises(ToolError) as captured: missing.search({"query": "x"})
    assert captured.value.code == "SEARCH_UNAVAILABLE"
    response = httpx.Response(200, json={"web": {"results": [{"title": "T", "url": "https://example.com", "description": "S"}]}})
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: response)
    result = BraveSearchProvider("https://search.test", "secret", 1, 2, "test").search({"query": "q"})
    assert result == {"query": "q", "results": [{"title": "T", "url": "https://example.com", "snippet": "S", "published_at": None}]}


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
    with pytest.raises(ToolError) as too_large: retriever.retrieve({"url": "https://example.com"})
    assert too_large.value.code == "RESPONSE_TOO_LARGE"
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
