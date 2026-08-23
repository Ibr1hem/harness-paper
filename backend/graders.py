from __future__ import annotations

import json
import re
from typing import Any


def normalize(value: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", value.lower()).split())


def grade(grader_type: str, answer: str, ground_truth: dict[str, Any], constraints: list[Any]) -> dict[str, Any]:
    expected = ground_truth.get("answer")
    if grader_type == "exact_match":
        passed = answer == str(expected)
    elif grader_type in {"normalized_exact_match", "multiple_choice", "classification"}:
        passed = normalize(answer) == normalize(str(expected))
    elif grader_type == "numeric_tolerance":
        match = re.search(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", answer)
        passed = bool(match) and abs(float(match.group()) - float(expected)) <= float(ground_truth.get("tolerance", 0))
    elif grader_type == "json_schema":
        try:
            parsed = json.loads(answer)
            passed = all(field in parsed for field in ground_truth.get("required", []))
        except (json.JSONDecodeError, TypeError):
            passed = False
    elif grader_type == "json_exact":
        try:
            passed = json.loads(answer) == expected
        except (json.JSONDecodeError, TypeError):
            passed = False
    elif grader_type == "set_match":
        expected_set = {normalize(str(item)) for item in ground_truth.get("items", [])}
        answer_set = {normalize(item) for item in answer.split(",")}
        passed = answer_set == expected_set
    elif grader_type in {"structured_fields", "required_fact_units", "constraint_checker", "citation_evidence", "code_result"}:
        required = [normalize(str(item)) for item in ground_truth.get("required", [])]
        passed = all(item in normalize(answer) for item in required)
    else:
        raise ValueError(f"Unsupported deterministic grader: {grader_type}")
    constraint_results = []
    for constraint in constraints:
        if isinstance(constraint, dict) and constraint.get("type") == "max_length":
            ok = len(answer) <= int(constraint["value"])
        elif isinstance(constraint, dict) and constraint.get("type") == "contains":
            ok = str(constraint["value"]) in answer
        elif isinstance(constraint, dict) and constraint.get("type") == "prohibited":
            ok = normalize(str(constraint["value"])) not in normalize(answer)
        elif isinstance(constraint, dict) and constraint.get("type") == "lowercase":
            ok = answer == answer.lower()
        elif isinstance(constraint, dict) and constraint.get("type") == "csv_item_count":
            ok = len([item for item in answer.split(",") if item.strip()]) == int(constraint["value"])
        elif isinstance(constraint, dict) and constraint.get("type") == "distinct_initials":
            items = [item.strip() for item in answer.split(",") if item.strip()]
            ok = len(items) == len({item[0] for item in items}) if items else False
        elif isinstance(constraint, dict) and constraint.get("type") in {"json_only", "exact_json_keys"}:
            try:
                parsed = json.loads(answer)
                ok = constraint["type"] == "json_only" or (
                    isinstance(parsed, dict) and set(parsed) == set(constraint["value"])
                )
            except (json.JSONDecodeError, TypeError):
                ok = False
        else:
            ok = True
        constraint_results.append({"constraint": constraint, "passed": ok})
    passed = passed and all(result["passed"] for result in constraint_results)
    return {"passed": passed, "score": 1.0 if passed else 0.0, "grader_type": grader_type, "constraint_results": constraint_results, "version": "deterministic-v3.0"}
