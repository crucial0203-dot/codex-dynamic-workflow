#!/usr/bin/env python3
"""Preflight a V5 reconcile result and emit a run-bound Controller data file.

This helper does not change Controller state or bypass Controller validation.
Relative path evidence is defined relative to the run root, checked on disk,
and rewritten to its canonical absolute path before the Controller call.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def contained(path: Path, root: Path, label: str, *, must_exist: bool) -> Path:
    try:
        resolved = path.resolve(strict=must_exist)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise ValueError(f"{label} must resolve inside the bound run: {path}") from exc
    if must_exist and not resolved.is_file():
        raise ValueError(f"{label} is not a regular file: {resolved}")
    return resolved


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--expected-run-id", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--result-file", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path,
                        help="new Controller --data-file path inside this run")
    args = parser.parse_args()

    run_dir = args.run_dir.resolve(strict=True)
    if not run_dir.is_dir():
        raise ValueError(f"run directory does not exist: {run_dir}")
    state_path = contained(run_dir / "state.json", run_dir, "state snapshot", must_exist=True)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if state.get("run_id") != args.expected_run_id:
        raise ValueError("expected run ID does not match the authoritative state snapshot")

    result_path = contained(args.result_file, run_dir, "result file", must_exist=True)
    result: dict[str, Any] = json.loads(result_path.read_text(encoding="utf-8"))
    if result.get("task_id") != args.task_id:
        raise ValueError("result task_id does not match the requested task")
    if result.get("run_id") is not None and result["run_id"] != args.expected_run_id:
        raise ValueError("result run_id does not match the bound run")

    tasks = state.get("tasks")
    task = next((item for item in tasks or [] if item.get("task_id") == args.task_id), None)
    if task is None:
        raise ValueError("task_id is not present in the authoritative run snapshot")
    criteria = {item["criterion_id"] for item in task.get("acceptance_criteria", [])}
    rows = result.get("results")
    if not isinstance(rows, list):
        raise ValueError("result requires a results array")
    got = [row.get("criterion_id") for row in rows]
    if len(got) != len(set(got)) or set(got) != criteria:
        raise ValueError(f"results must cover exactly the task criteria: {sorted(criteria)}")

    for row in rows:
        if row.get("passed") is not True:
            raise ValueError(f"criterion did not pass: {row.get('criterion_id')}")
        evidence = row.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise ValueError(f"criterion requires evidence: {row.get('criterion_id')}")
        normalized: list[str] = []
        for locator in evidence:
            if not isinstance(locator, str):
                raise ValueError("evidence locators must be strings")
            kind, separator, value = locator.partition(":")
            if not separator or not value.strip() or kind not in {"path", "url", "note"}:
                raise ValueError(f"unsupported evidence locator: {locator!r}")
            if kind == "path":
                candidate = Path(value)
                if not candidate.is_absolute():
                    candidate = run_dir / candidate
                evidence_path = contained(candidate, run_dir, "evidence file", must_exist=True)
                normalized.append(f"path:{evidence_path}")
            else:
                normalized.append(locator)
        row["evidence"] = normalized

    artifacts = result.get("artifact_paths", [])
    if not isinstance(artifacts, list):
        raise ValueError("artifact_paths must be an array")
    normalized_artifacts: list[str] = []
    for artifact in artifacts:
        if not isinstance(artifact, str) or not artifact.strip():
            raise ValueError("artifact paths must be non-empty strings")
        candidate = Path(artifact)
        if not candidate.is_absolute():
            candidate = run_dir / candidate
        artifact_path = contained(candidate, run_dir, "artifact file", must_exist=True)
        normalized_artifacts.append(str(artifact_path))
    if "artifact_paths" in result:
        result["artifact_paths"] = normalized_artifacts

    data: dict[str, Any] = {"result": result}
    execution_identity = result.pop("execution_identity", None)
    termination_evidence = result.pop("termination_evidence", None)
    if task.get("stage") == "v42_source_lock":
        if not isinstance(execution_identity, dict):
            raise ValueError("V4.2 source reconciliation requires execution_identity")
        if (not isinstance(termination_evidence, list) or not termination_evidence
                or any(not isinstance(item, str) or not item.strip() for item in termination_evidence)):
            raise ValueError("V4.2 source reconciliation requires native terminal evidence")
        data["execution_identity"] = execution_identity
        data["termination_evidence"] = termination_evidence
    elif execution_identity is not None or termination_evidence is not None:
        raise ValueError("native reconciliation fields are only supported for V4.2 source-lock nodes")

    output_path = contained(args.output, run_dir, "output data file", must_exist=False)
    if output_path.exists():
        raise FileExistsError(f"refusing to overwrite existing data file: {output_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "run_id": args.expected_run_id, "task_id": args.task_id,
                      "result_file": str(result_path), "data_file": str(output_path),
                      "evidence_paths": [item for row in result["results"] for item in row["evidence"]
                                         if item.startswith("path:")]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"reconcile preflight rejected: {exc}")
