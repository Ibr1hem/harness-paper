from __future__ import annotations

from pathlib import Path

import pytest

from backend.db import Database


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test.sqlite3")
    database.migrate()
    database.import_benchmark(Path(__file__).resolve().parents[2] / "benchmark" / "v2_fixture.json")
    return database


@pytest.fixture
def manifest() -> dict:
    return {
        "name": "test", "mode": "engineering_smoke", "benchmark_version": "v2-fixture-1",
        "selected_model_ids": ["gpt-5.6-luna"], "selected_harnesses": ["H0", "H1", "H2", "H3"],
        "selected_task_ids": ["fixture-exact-001"], "repetitions": 1, "temperature": 0,
        "seed": 7, "randomize_order": True,
        "limits": {"max_tool_calls": 2, "max_iterations": 2, "max_output_tokens": 100, "max_total_tokens": 1000, "timeout_seconds": 5},
        "global_concurrency": 2,
        "provider_limits": {"openai": {"max_concurrency": 2, "requests_per_minute": 100, "cooldown_seconds": 0, "max_retries": 1, "backoff_base_seconds": 0, "backoff_max_seconds": 0}},
        "budget": {"global_cap_usd": 1, "provider_caps_usd": {"openai": 1}},
    }

