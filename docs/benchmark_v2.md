# Benchmark v2 support

`benchmark/v2_fixture.json` is an explicitly labelled five-task engineering fixture, not a scientific benchmark release. It exercises exact, numeric, classification, JSON-schema, and constraint graders without claiming measured findings.

Task records have stable ID/version, benchmark version and validity, task family, difficulty, tool requirement, tool allow-list, expected output, deterministic grader, ground truth, constraints, tags, and optional source snapshot. Released tasks must receive a new task version when changed.

The runtime does not require a 72-task release. Import pilot, release-candidate, or frozen manifests into the same schema, preserving validity labels so fixture observations cannot be mistaken for paper data.

