"""Run a small experiment with simulated model replies.

No API key, network access or search service is needed. The scores mean nothing,
because every reply is scripted. The demo shows the experiment pipeline only.
"""

from __future__ import annotations

import tempfile
import time
import warnings
from collections import Counter
from pathlib import Path

from backend.app import create_app
from backend.config import Settings

BENCHMARK = "v2-fixture-1"
HARNESSES = {"H0": "Direct", "H1": "Tool-Enabled", "H2": "Plan + Tools", "H3": "Verify + Tools"}
FINISHED = {"COMPLETED", "STOPPED", "FAILED"}


def call(response):
    response.raise_for_status()
    return response.json()


def main() -> int:
    with warnings.catch_warnings():
        # Starlette warns about its own test client, which is irrelevant here.
        warnings.simplefilter("ignore")
        from fastapi.testclient import TestClient

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        settings = Settings(root / "demo.sqlite3", "mock", (), root / "exports")
        with TestClient(create_app(settings)) as client:
            models = call(client.get("/api/models"))[:2]
            tasks = call(client.get("/api/tasks", params={"benchmark_version": BENCHMARK}))
            providers = {model["provider"] for model in models}
            experiment = call(client.post("/api/experiments", json={
                "name": "Demo with simulated replies",
                "mode": "engineering_smoke",
                "benchmark_version": BENCHMARK,
                "selected_model_ids": [model["model_id"] for model in models],
                "selected_harnesses": list(HARNESSES),
                "selected_task_ids": [task["task_id"] for task in tasks],
                "provider_limits": {name: {"max_concurrency": 4} for name in providers},
                "budget": {"global_cap_usd": 1, "provider_caps_usd": dict.fromkeys(providers, 1)},
            }))
            url = f"/api/experiments/{experiment['experiment_id']}"

            locked = call(client.post(f"{url}/lock"))
            print(f"1. Locked the plan      fingerprint {locked['manifest_hash'][:12]}")

            preflight = call(client.post(f"{url}/preflight"))
            failed = [check["message"] for check in preflight["checks"] if not check["ok"]]
            if not preflight["ready"]:
                print("2. Checks failed:", *failed, sep="\n   ")
                return 1
            print(f"2. Passed the checks    {len(preflight['checks'])} checks")

            call(client.post(f"{url}/start", json={
                "confirmation": "START EXPERIMENT",
                "preflight_id": preflight["preflight_id"],
            }))
            deadline = time.monotonic() + 60
            while call(client.get(url))["status"] not in FINISHED:
                if time.monotonic() > deadline:
                    print("3. Timed out")
                    return 1
                time.sleep(0.2)

            runs = call(client.get(f"{url}/runs"))
            print(f"3. Ran the experiment   {len(runs)} runs: "
                  f"{len(models)} models x {len(HARNESSES)} harnesses x {len(tasks)} tasks\n")
            for harness_id, name in HARNESSES.items():
                counts = Counter(run["status"] for run in runs if run["harness_id"] == harness_id)
                summary = ", ".join(f"{count} {status}" for status, count in sorted(counts.items()))
                print(f"   {harness_id} {name:<15} {summary}")
            print("\nReplies were simulated, so no scores are shown.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
