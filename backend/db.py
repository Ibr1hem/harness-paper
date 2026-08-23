from __future__ import annotations

import hashlib
import json
import random
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .domain import ExperimentStatus, RunStatus
from .models_registry import FROZEN_MODELS


def utcnow() -> str:
    return datetime.now(UTC).isoformat()


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def loads(value: str | None, default: Any = None) -> Any:
    return default if value is None else json.loads(value)


JSON_COLUMNS = {
    "manifest_json": "manifest",
    "normalized_input_json": "normalized_input",
    "raw_request_json": "raw_request",
    "raw_response_json": "raw_response",
    "operational_plan_json": "operational_plan",
    "verification_json": "verification",
    "grader_input_json": "grader_input",
    "grader_output_json": "grader_output",
    "provider_metadata_json": "provider_metadata",
    "metadata_json": "metadata",
    "checks_json": "checks",
    "validation_json": "validation",
    "selection_metadata_json": "selection_metadata",
}


def decode_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    result = dict(row)
    for source, target in JSON_COLUMNS.items():
        if source in result:
            result[target] = loads(result.pop(source))
    for field in ("tool_support", "enabled", "ready", "success"):
        if field in result:
            result[field] = bool(result[field])
    return result


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        return connection

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock, self.connect() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                yield connection
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def migrate(self) -> None:
        migration_dir = Path(__file__).with_name("migrations")
        with self.connect() as connection:
            for path in sorted(migration_dir.glob("*.sql")):
                version = int(path.name.split("_", 1)[0])
                exists = connection.execute(
                    "SELECT 1 FROM schema_migrations WHERE version=?", (version,)
                ).fetchone() if self._table_exists(connection, "schema_migrations") else None
                if not exists:
                    connection.executescript(path.read_text(encoding="utf-8"))
                    connection.execute(
                        "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?,?)",
                        (version, utcnow()),
                    )
            connection.commit()
        self.seed_models()

    def import_benchmark(self, path: Path) -> int:
        document = json.loads(path.read_text(encoding="utf-8"))
        from .benchmark import task_row_payload, validate_document

        validation = validate_document(document)
        if document.get("validity") != "fixture" and not validation["valid"]:
            failures = [
                f"{item['task_id']}: {', '.join(item['errors'])}"
                for item in validation["results"] if not item["valid"]
            ]
            raise ValueError("Benchmark validation failed: " + "; ".join(failures))
        by_id = {item["task_id"]: item for item in validation["results"]}
        with self.transaction() as connection:
            for task in document["tasks"]:
                connection.execute(
                    """INSERT INTO tasks(task_id,task_version,benchmark_version,validity,task_type,
                    difficulty,tool_requirement,allowed_tools_json,prompt,expected_output_type,grader_type,
                    ground_truth_json,constraints_json,tags_json,source_snapshot_json,pilot,
                    validation_status,validation_json,source_task_id,selection_metadata_json)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(task_id) DO NOTHING""",
                    task_row_payload(task, document, by_id[task["task_id"]]),
                )
            version = document["benchmark_version"]
            status = document.get("status", "DRAFT")
            connection.execute(
                """INSERT INTO benchmark_versions(benchmark_version,name,status,target_task_count,
                manifest_hash,metadata_json,created_at,frozen_at) VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(benchmark_version) DO NOTHING""",
                (
                    version, document.get("name", version), status,
                    document.get("target_task_count", len(document["tasks"])),
                    validation["content_hash"] if status == "FROZEN" else None,
                    canonical_json({"validation": validation}), utcnow(),
                    utcnow() if status == "FROZEN" else None,
                ),
            )
            next_position = connection.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 FROM benchmark_members WHERE benchmark_version=?",
                (version,),
            ).fetchone()[0]
            for position, task in enumerate(document["tasks"]):
                connection.execute(
                    """INSERT INTO benchmark_members(benchmark_version,task_id,position,selection_metadata_json)
                    VALUES (?,?,?,?) ON CONFLICT(benchmark_version,task_id) DO NOTHING""",
                    (version, task["task_id"], next_position + position, canonical_json({})),
                )
        return len(document["tasks"])

    def initialize_research_benchmarks(self, root: Path) -> None:
        pilot1 = root / "benchmark" / "pilot1" / "pilot1_v1.json"
        if pilot1.exists():
            self.import_benchmark(pilot1)

        def import_selection(selection_path: Path) -> None:
            if not selection_path.exists():
                return
            selection = json.loads(selection_path.read_text(encoding="utf-8"))
            with self.transaction() as connection:
                connection.execute(
                    """INSERT INTO benchmark_versions(benchmark_version,name,status,target_task_count,
                    manifest_hash,metadata_json,created_at,frozen_at) VALUES (?,?,?,?,?,?,?,?)
                    ON CONFLICT(benchmark_version) DO NOTHING""",
                    (
                        selection["benchmark_version"], selection["name"], selection["status"],
                        len(selection["tasks"]), sha256_json(selection["tasks"]),
                        canonical_json({
                            "source_pilot": selection.get("source_pilot"),
                            "source_benchmark": selection.get("source_benchmark"),
                            "selected_before_execution": selection.get(
                                "selected_before_pilot2_execution",
                                selection.get("selected_before_execution", True),
                            ),
                            "selection_policy": selection["selection_policy"],
                        }), utcnow(), utcnow(),
                    ),
                )
                for position, item in enumerate(selection["tasks"]):
                    connection.execute(
                        """INSERT INTO benchmark_members(benchmark_version,task_id,position,selection_metadata_json)
                        VALUES (?,?,?,?) ON CONFLICT(benchmark_version,task_id) DO NOTHING""",
                        (
                            selection["benchmark_version"], item["task_id"], position,
                            canonical_json({
                                "source_pilot": selection.get("source_pilot"),
                                "source_benchmark": selection.get("source_benchmark"),
                                "selection_reason": item["selection_reason"],
                                "selected_before_execution": True,
                            }),
                        ),
                    )

        import_selection(root / "benchmark" / "pilot1" / "pilot1_v2_selection.json")
        import_selection(root / "benchmark" / "pilot2_selection.json")
        import_selection(root / "benchmark" / "pilot2_selection_v2.json")

        selection_path = root / "benchmark" / "pilot2_selection_v2.json"
        if selection_path.exists():
            with self.transaction() as connection:
                connection.execute(
                    """INSERT INTO benchmark_versions(benchmark_version,name,status,target_task_count,
                    metadata_json,created_at) VALUES ('v2','Benchmark v2','DRAFT',72,?,?)
                    ON CONFLICT(benchmark_version) DO NOTHING""",
                    (canonical_json({"target_distribution": "24 easy / 24 medium / 24 hard; 24 per tool band"}), utcnow()),
                )
                pilot_rows = connection.execute(
                    "SELECT task_id FROM tasks WHERE pilot='pilot_1' ORDER BY task_id"
                ).fetchall()
                for position, row in enumerate(pilot_rows):
                    connection.execute(
                        """INSERT INTO benchmark_members(benchmark_version,task_id,position,selection_metadata_json)
                        VALUES ('v2',?,?,?) ON CONFLICT(benchmark_version,task_id) DO NOTHING""",
                        (row["task_id"], position, canonical_json({"source": "pilot_1_research_task"})),
                    )
                decisions = [
                    ("methodology", "Pilot 1 task set frozen."),
                    ("methodology", "Pilot 2 subset selected from Pilot 1 and frozen before execution."),
                ]
                for category, text in decisions:
                    exists = connection.execute(
                        "SELECT 1 FROM decision_log WHERE experiment_id IS NULL AND text=?", (text,)
                    ).fetchone()
                    if not exists:
                        connection.execute(
                            """INSERT INTO decision_log(entry_id,experiment_id,author,category,text,created_at)
                            VALUES (?,?,?,?,?,?)""",
                            (f"NOTE-{uuid.uuid4().hex}", None, "system", category, text, utcnow()),
                        )

        completion = root / "benchmark" / "v2_completion.json"
        if completion.exists():
            self.import_benchmark(completion)

    @staticmethod
    def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
        return bool(connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone())

    def seed_models(self) -> None:
        with self.transaction() as connection:
            for model in FROZEN_MODELS:
                connection.execute(
                    """INSERT INTO models(model_id,provider,display_name,family,generation,
                    input_price_per_1m,output_price_per_1m,tool_support,context_limit,enabled,notes,updated_at,
                    price_currency,price_source,price_effective_date,price_verified_at)
                    VALUES (?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?) ON CONFLICT(model_id) DO NOTHING""",
                    (
                        model["model_id"], model["provider"], model["display_name"],
                        model["family"], model["generation"], model["input_price_per_1m"],
                        model["output_price_per_1m"], int(model["tool_support"]), model["context_limit"],
                        model["notes"], utcnow(), model["price_currency"], model["price_source"],
                        model["price_effective_date"], model["price_verified_at"],
                    ),
                )

    def fetch_all(self, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [decode_row(row) for row in connection.execute(query, params).fetchall()]  # type: ignore[misc]

    def fetch_one(self, query: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        with self.connect() as connection:
            return decode_row(connection.execute(query, params).fetchone())

    def create_experiment(self, manifest: dict[str, Any]) -> dict[str, Any]:
        experiment_id = f"EXP-{datetime.now(UTC).strftime('%Y%m%d')}-{uuid.uuid4().hex[:8].upper()}"
        now = utcnow()
        manifest = {**manifest, "experiment_id": experiment_id, "schema_version": "3.2"}
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO experiments(experiment_id,name,mode,status,schema_version,
                benchmark_version,manifest_json,created_at,stage) VALUES (?,?,?,?,?,?,?,?,?)""",
                (experiment_id, manifest["name"], manifest["mode"], ExperimentStatus.DRAFT,
                 "3.2", manifest["benchmark_version"], canonical_json(manifest), now, manifest.get("stage")),
            )
            self._event(connection, experiment_id, None, "experiment_created", "DRAFT", {})
        return self.get_experiment(experiment_id)  # type: ignore[return-value]

    def get_experiment(self, experiment_id: str) -> dict[str, Any] | None:
        return self.fetch_one("SELECT * FROM experiments WHERE experiment_id=?", (experiment_id,))

    def list_experiments(self) -> list[dict[str, Any]]:
        return self.fetch_all("SELECT * FROM experiments ORDER BY created_at DESC")

    def lock_experiment(self, experiment_id: str, snapshot: dict[str, Any]) -> dict[str, Any]:
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT status,manifest_json FROM experiments WHERE experiment_id=?", (experiment_id,)
            ).fetchone()
            if not row:
                raise KeyError(experiment_id)
            if row["status"] != ExperimentStatus.DRAFT:
                raise ValueError("only draft experiments can be locked")
            manifest = json.loads(row["manifest_json"])
            manifest["reproducibility"] = snapshot
            digest = sha256_json(manifest)
            now = utcnow()
            connection.execute(
                """UPDATE experiments SET manifest_json=?,manifest_hash=?,locked_at=?,status=?
                WHERE experiment_id=?""",
                (canonical_json(manifest), digest, now, ExperimentStatus.LOCKED, experiment_id),
            )
            self._create_matrix(connection, experiment_id, manifest)
            self._event(connection, experiment_id, None, "experiment_locked", "LOCKED", {"manifest_hash": digest})
        return self.get_experiment(experiment_id)  # type: ignore[return-value]

    def _create_matrix(self, connection: sqlite3.Connection, experiment_id: str, manifest: dict[str, Any]) -> None:
        combinations: list[tuple[str, str, str, int]] = []
        for model_id in manifest["selected_model_ids"]:
            for harness_id in manifest["selected_harnesses"]:
                for task_id in manifest["selected_task_ids"]:
                    for repetition in range(1, manifest["repetitions"] + 1):
                        combinations.append((model_id, harness_id, task_id, repetition))
        if manifest.get("randomize_order", True):
            random.Random(manifest["seed"]).shuffle(combinations)
        for order, (model_id, harness_id, task_id, repetition) in enumerate(combinations):
            provider = connection.execute(
                "SELECT provider FROM models WHERE model_id=?", (model_id,)
            ).fetchone()["provider"]
            task = connection.execute(
                "SELECT * FROM tasks WHERE task_id=?", (task_id,)
            ).fetchone()
            normalized = {
                "task_id": task_id,
                "task_version": task["task_version"],
                "prompt": task["prompt"],
                "constraints": json.loads(task["constraints_json"]),
            }
            run_id = f"RUN-{uuid.uuid4().hex}"
            connection.execute(
                """INSERT INTO runs(run_id,experiment_id,model_id,provider,harness_id,task_id,
                repetition,execution_order,status,normalized_input_json,created_at,stage,
                task_type,difficulty,tool_requirement)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (run_id, experiment_id, model_id, provider, harness_id, task_id, repetition,
                 order, RunStatus.QUEUED, canonical_json(normalized), utcnow(), manifest.get("stage"),
                 task["task_type"], task["difficulty"], task["tool_requirement"]),
            )
            self._event(connection, experiment_id, run_id, "run_queued", "QUEUED", {"execution_order": order})

    def list_runs(
        self,
        experiment_id: str,
        status: str | None = None,
        compact: bool = False,
    ) -> list[dict[str, Any]]:
        columns = (
            "run_id,model_id,provider,harness_id,task_id,repetition,stage,task_type,difficulty,"
            "tool_requirement,status,score,cost_usd,total_tokens,tool_calls,failure_type,error_code,"
            "execution_latency_ms"
            if compact else "*"
        )
        if status:
            return self.fetch_all(
                f"SELECT {columns} FROM runs WHERE experiment_id=? AND status=? ORDER BY execution_order",
                (experiment_id, status),
            )
        return self.fetch_all(
            f"SELECT {columns} FROM runs WHERE experiment_id=? ORDER BY execution_order", (experiment_id,)
        )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        return self.fetch_one("SELECT * FROM runs WHERE run_id=?", (run_id,))

    def events(self, experiment_id: str, after: int = 0, run_id: str | None = None) -> list[dict[str, Any]]:
        if run_id:
            return self.fetch_all(
                "SELECT * FROM events WHERE experiment_id=? AND run_id=? AND event_id>? ORDER BY event_id",
                (experiment_id, run_id, after),
            )
        return self.fetch_all(
            "SELECT * FROM events WHERE experiment_id=? AND event_id>? ORDER BY event_id",
            (experiment_id, after),
        )

    def latest_event_id(self, experiment_id: str) -> int:
        row = self.fetch_one(
            "SELECT COALESCE(MAX(event_id), 0) AS event_id FROM events WHERE experiment_id=?",
            (experiment_id,),
        )
        return int(row["event_id"]) if row else 0

    def add_event(self, experiment_id: str, run_id: str | None, event_type: str, status: str | None, metadata: dict[str, Any], stage: str | None = None) -> None:
        with self.transaction() as connection:
            self._event(connection, experiment_id, run_id, event_type, status, metadata, stage)

    @staticmethod
    def _event(connection: sqlite3.Connection, experiment_id: str, run_id: str | None, event_type: str, status: str | None, metadata: dict[str, Any], stage: str | None = None) -> None:
        connection.execute(
            "INSERT INTO events(experiment_id,run_id,timestamp,event_type,stage,status,metadata_json) VALUES (?,?,?,?,?,?,?)",
            (experiment_id, run_id, utcnow(), event_type, stage, status, canonical_json(metadata)),
        )

    def update_run(self, run_id: str, status: str, **fields: Any) -> None:
        allowed = {
            "failure_type", "error_code", "error_message", "raw_request_json", "raw_response_json",
            "operational_plan_json", "draft", "verification_json", "final_answer", "grader_input_json",
            "grader_output_json", "provider_metadata_json", "input_tokens", "output_tokens", "total_tokens",
            "tool_calls", "tool_failures", "score", "cost_usd", "queue_wait_ms", "provider_wait_ms",
            "execution_latency_ms", "tool_latency_ms", "grading_latency_ms", "total_wall_time_ms",
            "started_at", "completed_at", "attempt", "retry_kind",
        }
        invalid = set(fields) - allowed
        if invalid:
            raise ValueError(f"invalid run update fields: {sorted(invalid)}")
        normalized = {key: canonical_json(value) if key.endswith("_json") and value is not None else value for key, value in fields.items()}
        assignments = ["status=?", *(f"{key}=?" for key in normalized)]
        params = [status, *normalized.values(), run_id]
        with self.transaction() as connection:
            row = connection.execute("SELECT experiment_id FROM runs WHERE run_id=?", (run_id,)).fetchone()
            connection.execute(f"UPDATE runs SET {','.join(assignments)} WHERE run_id=?", params)
            self._event(connection, row["experiment_id"], run_id, "run_state", status, {})

    def add_tool_observation(
        self, experiment_id: str, run_id: str, tool_id: str, input_value: dict[str, Any],
        output: dict[str, Any] | None, error: dict[str, Any] | None, latency_ms: float,
    ) -> None:
        event_metadata = {"tool_id": tool_id, "success": error is None, "latency_ms": latency_ms}
        if tool_id == "web_search":
            event_metadata.update({
                "tool_name": "search", "search_provider": (output or {}).get("provider", "searxng"),
                "query": input_value.get("query"),
                "result_count": len((output or {}).get("results", [])),
                "status": "success" if error is None else "error",
                "error_type": (error or {}).get("code"),
                "infrastructure": bool((error or {}).get("infrastructure")),
                "rate_limited": bool((error or {}).get("rate_limited")),
                "upstream_failures": (output or {}).get("metadata", {}).get("unresponsive_engines", []),
            })
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO tool_observations(observation_id,experiment_id,run_id,tool_id,
                input_json,output_json,error_json,success,latency_ms,created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (f"TOOL-{uuid.uuid4().hex}", experiment_id, run_id, tool_id,
                 canonical_json(input_value), canonical_json(output) if output is not None else None,
                 canonical_json(error) if error is not None else None, int(error is None), latency_ms, utcnow()),
            )
            self._event(
                connection, experiment_id, run_id, "tool_result", "COMPLETED" if error is None else "FAILED",
                event_metadata, "TOOL_EXECUTION",
            )

    def retry_summary(self, experiment_id: str) -> dict[str, Any]:
        rows = self.fetch_all(
            "SELECT status,COUNT(*) AS count FROM runs WHERE experiment_id=? AND retry_kind IS NOT NULL GROUP BY status",
            (experiment_id,),
        )
        counts = {row["status"]: row["count"] for row in rows}
        retryable = self.fetch_one(
            """SELECT COUNT(*) AS count FROM runs AS source
            WHERE source.experiment_id=? AND source.status IN ('FAILED','TIMEOUT','MODEL_UNAVAILABLE')
            AND NOT EXISTS (
                SELECT 1 FROM runs AS child
                WHERE child.parent_run_id=source.run_id AND child.status!='CANCELLED'
            )""",
            (experiment_id,),
        )
        terminal = {
            "COMPLETED", "FAILED", "TIMEOUT", "BUDGET_BLOCKED", "MODEL_UNAVAILABLE",
            "CANCELLED", "INVALID_CONFIG",
        }
        return {
            "counts": counts,
            "total": sum(counts.values()),
            "queued": counts.get("QUEUED", 0),
            "in_progress": sum(count for status, count in counts.items() if status not in terminal),
            "retryable_failures": retryable["count"] if retryable else 0,
        }

    def create_retry_runs(self, experiment_id: str) -> dict[str, int]:
        with self.transaction() as connection:
            experiment = connection.execute(
                "SELECT status FROM experiments WHERE experiment_id=?", (experiment_id,),
            ).fetchone()
            if not experiment:
                raise KeyError(experiment_id)
            if experiment["status"] not in {ExperimentStatus.COMPLETED, ExperimentStatus.STOPPED}:
                raise ValueError("Retry Failed is available only after the experiment has completed or stopped")

            queued = connection.execute(
                """SELECT run_id,parent_run_id FROM runs
                WHERE experiment_id=? AND retry_kind IS NOT NULL AND status='QUEUED'
                ORDER BY execution_order""",
                (experiment_id,),
            ).fetchall()
            retained_parents: set[str] = set()
            retained = deduplicated = 0
            for row in queued:
                parent_id = row["parent_run_id"]
                if parent_id not in retained_parents:
                    retained_parents.add(parent_id)
                    retained += 1
                    continue
                now = utcnow()
                connection.execute(
                    """UPDATE runs SET status='CANCELLED',failure_type='configuration',
                    error_code='DUPLICATE_RETRY_SUPERSEDED',
                    error_message='Duplicate queued retry was superseded before dispatch',completed_at=?
                    WHERE run_id=?""",
                    (now, row["run_id"]),
                )
                self._event(
                    connection, experiment_id, row["run_id"], "run_state", "CANCELLED",
                    {"reason": "duplicate_retry_superseded"},
                )
                deduplicated += 1
            if retained:
                return {"created": 0, "queued": retained, "deduplicated": deduplicated}

            failed = connection.execute(
                """SELECT source.* FROM runs AS source
                WHERE source.experiment_id=? AND source.status IN ('FAILED','TIMEOUT','MODEL_UNAVAILABLE')
                AND NOT EXISTS (
                    SELECT 1 FROM runs AS child
                    WHERE child.parent_run_id=source.run_id AND child.status!='CANCELLED'
                )
                ORDER BY source.execution_order""",
                (experiment_id,),
            ).fetchall()
            max_order = connection.execute(
                "SELECT COALESCE(MAX(execution_order),-1) AS value FROM runs WHERE experiment_id=?",
                (experiment_id,),
            ).fetchone()["value"]
            for offset, source in enumerate(failed, 1):
                run_id = f"RUN-{uuid.uuid4().hex}"
                connection.execute(
                    """INSERT INTO runs(run_id,experiment_id,model_id,provider,harness_id,task_id,
                    repetition,execution_order,status,parent_run_id,retry_kind,attempt,normalized_input_json,created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (run_id, experiment_id, source["model_id"], source["provider"], source["harness_id"],
                     source["task_id"], source["repetition"], max_order + offset, RunStatus.QUEUED,
                     source["run_id"], "experimental_retry", source["attempt"] + 1,
                     source["normalized_input_json"], utcnow()),
                )
                self._event(connection, experiment_id, run_id, "run_queued", "QUEUED", {"parent_run_id": source["run_id"]})
            return {"created": len(failed), "queued": len(failed), "deduplicated": 0}


    def set_experiment_status(self, experiment_id: str, status: str) -> None:
        timestamp_field = "started_at" if status == ExperimentStatus.RUNNING else None
        with self.transaction() as connection:
            if timestamp_field:
                connection.execute(
                    f"UPDATE experiments SET status=?,{timestamp_field}=COALESCE({timestamp_field},?) WHERE experiment_id=?",
                    (status, utcnow(), experiment_id),
                )
            else:
                connection.execute("UPDATE experiments SET status=? WHERE experiment_id=?", (status, experiment_id))
            self._event(connection, experiment_id, None, f"experiment_{status.lower()}", status, {})

    def recover_interrupted(self) -> None:
        with self.transaction() as connection:
            running = connection.execute("SELECT experiment_id FROM experiments WHERE status='RUNNING'").fetchall()
            for row in running:
                connection.execute(
                    "UPDATE runs SET status='QUEUED',started_at=NULL WHERE experiment_id=? AND status NOT IN ('COMPLETED','FAILED','TIMEOUT','BUDGET_BLOCKED','MODEL_UNAVAILABLE','CANCELLED','INVALID_CONFIG')",
                    (row["experiment_id"],),
                )
                connection.execute("UPDATE experiments SET status='PAUSED' WHERE experiment_id=?", (row["experiment_id"],))
                connection.execute(
                    "UPDATE experiments SET committed_cost_usd=0 WHERE experiment_id=?",
                    (row["experiment_id"],),
                )
                connection.execute(
                    "UPDATE runs SET reserved_cost_usd=0 WHERE experiment_id=?",
                    (row["experiment_id"],),
                )
                self._event(connection, row["experiment_id"], None, "experiment_recovered", "PAUSED", {})

    def reserve_budget(self, experiment_id: str, run_id: str, provider: str, estimate: float, global_cap: float, provider_cap: float | None) -> bool:
        with self.transaction() as connection:
            experiment = connection.execute(
                "SELECT actual_cost_usd,committed_cost_usd FROM experiments WHERE experiment_id=?", (experiment_id,)
            ).fetchone()
            provider_spend = connection.execute(
                "SELECT COALESCE(SUM(cost_usd),0) AS value FROM runs WHERE experiment_id=? AND provider=?",
                (experiment_id, provider),
            ).fetchone()["value"]
            provider_committed = connection.execute(
                "SELECT COALESCE(SUM(reserved_cost_usd),0) AS value FROM runs WHERE experiment_id=? AND provider=?",
                (experiment_id, provider),
            ).fetchone()["value"]
            if experiment["actual_cost_usd"] + experiment["committed_cost_usd"] + estimate > global_cap:
                return False
            if provider_cap is not None and provider_spend + provider_committed + estimate > provider_cap:
                return False
            connection.execute(
                "UPDATE experiments SET committed_cost_usd=committed_cost_usd+? WHERE experiment_id=?",
                (estimate, experiment_id),
            )
            connection.execute(
                "UPDATE runs SET reserved_cost_usd=? WHERE run_id=?", (estimate, run_id)
            )
            return True

    def settle_budget(self, experiment_id: str, run_id: str, estimate: float, actual: float) -> None:
        with self.transaction() as connection:
            connection.execute(
                """UPDATE experiments SET committed_cost_usd=MAX(0,committed_cost_usd-?),
                actual_cost_usd=actual_cost_usd+? WHERE experiment_id=?""",
                (estimate, actual, experiment_id),
            )
            connection.execute(
                "UPDATE runs SET reserved_cost_usd=0 WHERE run_id=?", (run_id,)
            )
