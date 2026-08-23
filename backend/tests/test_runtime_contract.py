from __future__ import annotations

from backend.engine import ExperimentEngine
from backend.providers import MockProvider, ProviderError
from backend.stages import STAGE_DEFINITIONS, estimate_cost
from backend.tools import ToolRegistry


def test_retryable_provider_circuit_pauses_after_three_consecutive_failures(db, manifest):
    experiment = db.create_experiment({**manifest, "selected_harnesses": ["H0"]})
    db.lock_experiment(experiment["experiment_id"], {})
    db.set_experiment_status(experiment["experiment_id"], "RUNNING")
    run = db.list_runs(experiment["experiment_id"])[0]
    engine = ExperimentEngine(db, {"openai": MockProvider("openai")}, ToolRegistry())
    error = ProviderError("bad envelope", "MALFORMED_PROVIDER_RESPONSE", retryable=True)

    assert not engine._record_provider_failure(run, error)
    assert not engine._record_provider_failure(run, error)
    assert engine._record_provider_failure(run, error)
    assert db.get_experiment(experiment["experiment_id"])["status"] == "PAUSED"
    events = db.fetch_all("SELECT * FROM events WHERE experiment_id=?", (experiment["experiment_id"],))
    assert any(event["event_type"] == "model_circuit_open" for event in events)


def test_cost_upper_bound_uses_one_shared_token_cap_per_run(db):
    models = db.fetch_all("SELECT * FROM models WHERE enabled=1 ORDER BY rowid")
    full = next(item for item in STAGE_DEFINITIONS if item["id"] == "FULL_EXPERIMENT")
    estimate = estimate_cost(models, full)
    assert estimate["estimated_token_range"]["maximum"] == 8640 * 8192
    assert estimate["estimated_total_cost"]["maximum"] < 48
    assert "not per internal model call" in estimate["method"]
