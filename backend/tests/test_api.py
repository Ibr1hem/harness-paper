from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import Settings


def test_critical_create_lock_preflight_flow(tmp_path: Path):
    app = create_app(Settings(tmp_path / "api.sqlite3", "mock", ("http://test",), tmp_path / "exports"))
    with TestClient(app) as client:
        models = client.get("/api/models").json()
        tasks = client.get("/api/tasks", params={"benchmark_version": "v2-fixture-1"}).json()
        payload = {
            "name": "API test", "mode": "engineering_smoke", "benchmark_version": "v2-fixture-1",
            "selected_model_ids": [models[0]["model_id"]], "selected_harnesses": ["H0"],
            "selected_task_ids": [tasks[0]["task_id"]], "repetitions": 1, "temperature": 0, "seed": 1,
            "limits": {"max_tool_calls": 1, "max_iterations": 1, "max_output_tokens": 50, "max_total_tokens": 100, "timeout_seconds": 5},
            "global_concurrency": 1,
            "provider_limits": {models[0]["provider"]: {"max_concurrency": 1, "requests_per_minute": 100}},
            "budget": {"global_cap_usd": 1, "provider_caps_usd": {models[0]["provider"]: 1}},
        }
        created = client.post("/api/experiments", json=payload)
        assert created.status_code == 201
        experiment_id = created.json()["experiment_id"]
        assert client.post(f"/api/experiments/{experiment_id}/lock").status_code == 200
        cost_tracking = client.get(f"/api/experiments/{experiment_id}").json()["cost_tracking"]
        assert cost_tracking["complete"]
        assert cost_tracking["missing_model_ids"] == []
        preflight = client.post(f"/api/experiments/{experiment_id}/preflight")
        assert preflight.status_code == 200 and preflight.json()["ready"]
        start = client.post(f"/api/experiments/{experiment_id}/start", json={"confirmation": "START EXPERIMENT", "preflight_id": preflight.json()["preflight_id"]})
        assert start.status_code == 202
        assert client.get(f"/api/experiments/{experiment_id}/runs").status_code == 200


def test_start_requires_exact_confirmation(tmp_path: Path):
    app = create_app(Settings(tmp_path / "api.sqlite3", "disabled", (), tmp_path / "exports"))
    with TestClient(app) as client:
        response = client.post("/api/experiments/nope/start", json={"confirmation": "yes", "preflight_id": "x"})
        assert response.status_code == 422


def test_fresh_registry_has_verified_pricing(tmp_path: Path):
    app = create_app(Settings(tmp_path / "pricing.sqlite3", "disabled", (), tmp_path / "exports"))
    with TestClient(app) as client:
        models = {row["model_id"]: row for row in client.get("/api/models").json()}

    assert models["gpt-5.6-luna"]["input_price_per_1m"] == 0.20
    assert models["gpt-5.6-luna"]["output_price_per_1m"] == 1.20
    assert models["gpt-5.6-luna"]["price_source"].startswith("https://developers.openai.com/")
    assert models["qwen/qwen3.7-flash"]["input_price_per_1m"] == 0.03
    assert models["qwen/qwen3.7-flash"]["output_price_per_1m"] == 0.13
    assert models["qwen/qwen3.7-flash"]["price_source"] == "https://openrouter.ai/api/v1/models"
