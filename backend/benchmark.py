from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .db import canonical_json, sha256_json

TASK_TYPES = {
    "closed_book_factual",
    "current_stable_web_retrieval",
    "multi_source_research",
    "fact_verification",
    "external_data_numerical_reasoning",
    "structured_extraction",
    "classification",
    "constraint_following",
    "data_code_reasoning",
    "retrieval_synthesis",
}
DIFFICULTIES = {"easy", "medium", "hard"}
TOOL_REQUIREMENTS = {"none", "optional", "required"}
ALLOWED_TOOLS = {"calculator", "python", "web_search", "page_retrieval"}
GRADERS = {
    "exact_match",
    "normalized_exact_match",
    "multiple_choice",
    "classification",
    "numeric_tolerance",
    "json_schema",
    "json_exact",
    "set_match",
    "structured_fields",
    "required_fact_units",
    "constraint_checker",
    "citation_evidence",
    "code_result",
}
CONTAMINATION = re.compile(
    r"\b(plan before answering|reflect before answering|verify your answer|"
    r"keep searching|use tools repeatedly)\b",
    re.IGNORECASE,
)


def validate_task(task: dict[str, Any], seen_ids: set[str], seen_prompts: set[str]) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    task_id = str(task.get("task_id", "")).strip()
    prompt = str(task.get("prompt", "")).strip()
    prompt_fingerprint = " ".join(prompt.lower().split())
    if not task_id:
        errors.append("task_id is required")
    elif task_id in seen_ids:
        errors.append("duplicate task_id")
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", str(task.get("task_version", ""))):
        errors.append("task_version must be a semantic numeric version")
    if not prompt:
        errors.append("prompt is required")
    elif prompt_fingerprint in seen_prompts:
        errors.append("identical prompt duplicate")
    if task.get("task_type") not in TASK_TYPES:
        errors.append("unsupported task_type")
    if task.get("difficulty") not in DIFFICULTIES:
        errors.append("invalid difficulty")
    requirement = task.get("tool_requirement")
    if requirement not in TOOL_REQUIREMENTS:
        errors.append("invalid tool_requirement")
    tools = task.get("allowed_tools")
    if not isinstance(tools, list) or any(tool not in ALLOWED_TOOLS for tool in tools):
        errors.append("allowed_tools contains an unknown or side-effecting tool")
    elif requirement == "none" and tools:
        errors.append("no-tool task cannot allow tools")
    elif requirement == "required" and not tools:
        errors.append("required-tool task has no allowed tool")
    if task.get("grader_type") not in GRADERS:
        errors.append("grader does not exist")
    truth = task.get("ground_truth")
    if not isinstance(truth, dict) or not truth:
        errors.append("ground_truth is required")
    if not task.get("expected_output_type"):
        errors.append("expected_output_type is required")
    if CONTAMINATION.search(prompt):
        errors.append("prompt contains harness-orchestration contamination")
    if task.get("task_type") in {
        "current_stable_web_retrieval", "multi_source_research", "retrieval_synthesis"
    }:
        snapshot = task.get("source_snapshot")
        if not isinstance(snapshot, dict) or not snapshot.get("sources") or not snapshot.get("captured_at"):
            errors.append("web-grounded task requires source provenance")
    seen_ids.add(task_id)
    seen_prompts.add(prompt_fingerprint)
    return {
        "task_id": task_id,
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "validator_version": "benchmark-validator-v1.0",
    }


def validate_document(document: dict[str, Any]) -> dict[str, Any]:
    seen_ids: set[str] = set()
    seen_prompts: set[str] = set()
    results = [validate_task(task, seen_ids, seen_prompts) for task in document.get("tasks", [])]
    tasks = document.get("tasks", [])
    return {
        "valid": bool(tasks) and all(result["valid"] for result in results),
        "task_count": len(tasks),
        "valid_task_count": sum(result["valid"] for result in results),
        "results": results,
        "distributions": {
            "difficulty": dict(Counter(task.get("difficulty") for task in tasks)),
            "tool_requirement": dict(Counter(task.get("tool_requirement") for task in tasks)),
            "families": dict(Counter(task.get("task_type") for task in tasks)),
        },
        "content_hash": sha256_json(tasks),
    }


def task_row_payload(task: dict[str, Any], document: dict[str, Any], validation: dict[str, Any]) -> tuple[Any, ...]:
    return (
        task["task_id"], task["task_version"], document["benchmark_version"], document["validity"],
        task["task_type"], task["difficulty"], task["tool_requirement"],
        canonical_json(task["allowed_tools"]), task["prompt"], task["expected_output_type"],
        task["grader_type"], canonical_json(task["ground_truth"]),
        canonical_json(task.get("constraints", [])), canonical_json(task.get("tags", [])),
        canonical_json(task.get("source_snapshot")), task.get("pilot"),
        "VALID" if validation["valid"] else "INVALID", canonical_json(validation),
        task.get("source_task_id"), canonical_json(task.get("selection_metadata")),
    )
