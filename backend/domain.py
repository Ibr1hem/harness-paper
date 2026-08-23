from __future__ import annotations

from enum import StrEnum


class HarnessId(StrEnum):
    H0 = "H0"
    H1 = "H1"
    H2 = "H2"
    H3 = "H3"


HARNESS_LABELS = {
    HarnessId.H0: "Direct",
    HarnessId.H1: "Tool-Enabled",
    HarnessId.H2: "Plan + Tools",
    HarnessId.H3: "Verify + Tools",
}


class ExperimentStatus(StrEnum):
    BLOCKED = "BLOCKED"
    NOT_READY = "NOT_READY"
    READY = "READY"
    DRAFT = "DRAFT"
    LOCKED = "LOCKED"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    STOPPED = "STOPPED"
    COMPLETED = "COMPLETED"
    COMPLETED_WITH_WARNINGS = "COMPLETED_WITH_WARNINGS"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class RunStatus(StrEnum):
    QUEUED = "QUEUED"
    WAITING_FOR_CAPACITY = "WAITING_FOR_CAPACITY"
    RUNNING = "RUNNING"
    PLANNING = "PLANNING"
    TOOL_EXECUTION = "TOOL_EXECUTION"
    DRAFTING = "DRAFTING"
    VERIFYING = "VERIFYING"
    FINALIZING = "FINALIZING"
    GRADING = "GRADING"
    RATE_LIMITED = "RATE_LIMITED"
    RETRY_WAIT = "RETRY_WAIT"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    TIMEOUT = "TIMEOUT"
    BUDGET_BLOCKED = "BUDGET_BLOCKED"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    CANCELLED = "CANCELLED"
    INVALID_CONFIG = "INVALID_CONFIG"


TERMINAL_RUN_STATES = {
    RunStatus.COMPLETED,
    RunStatus.FAILED,
    RunStatus.TIMEOUT,
    RunStatus.BUDGET_BLOCKED,
    RunStatus.MODEL_UNAVAILABLE,
    RunStatus.CANCELLED,
    RunStatus.INVALID_CONFIG,
}


class FailureType(StrEnum):
    INFRASTRUCTURE = "infrastructure"
    EXPERIMENTAL = "experimental"
    TOOL_INFRASTRUCTURE = "tool_infrastructure"
    GRADER = "grader"
    CONFIGURATION = "configuration"
