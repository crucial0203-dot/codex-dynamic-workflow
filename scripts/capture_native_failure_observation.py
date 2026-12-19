#!/usr/bin/env python3
"""Bind an observed native-tool terminal error to a run-local recovery record."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys


IDENTITY_FIELDS = {
    "protocol_version", "run_id", "node_id", "attempt_id", "lease_epoch",
    "dispatch_id", "agent_id", "execution_backend", "thread_id", "turn_id",
}


def canonical_json_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def run_local_file(run_dir: Path, supplied: str, *, must_exist: bool) -> Path:
    root = run_dir.resolve(strict=True)
    candidate = Path(supplied)
    if not candidate.is_absolute():
        candidate = root / candidate
    cursor = candidate
    while cursor != root and root in cursor.parents:
        if cursor.is_symlink():
            raise ValueError("run-local evidence path cannot contain symlinks")
        cursor = cursor.parent
    resolved = candidate.resolve(strict=must_exist)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("evidence path must be inside the exact run") from exc
    if must_exist and not resolved.is_file():
        raise ValueError("raw native tool result must be a regular file")
    if not must_exist and not resolved.parent.is_dir():
        raise ValueError("output parent directory must already exist inside the run")
    return resolved


def build_observation(identity: object, raw_tool_result: object, failure_code: str) -> dict:
    if not isinstance(identity, dict) or set(identity) != IDENTITY_FIELDS:
        raise ValueError("execution identity must contain the exact attempt identity fields")
    for field in ("run_id", "node_id", "attempt_id", "dispatch_id", "agent_id"):
        if not isinstance(identity.get(field), str) or not identity[field].strip():
            raise ValueError(f"execution identity is missing {field}")
    if (type(identity.get("protocol_version")) is not int or identity["protocol_version"] != 1
            or type(identity.get("lease_epoch")) is not int or identity["lease_epoch"] < 1
            or identity.get("execution_backend") != "NATIVE_AGENT"
            or identity.get("thread_id") is not None or identity.get("turn_id") is not None):
        raise ValueError("recovery observation requires a complete native-agent execution identity")
    if not isinstance(raw_tool_result, dict) or raw_tool_result.get("is_error") is not True:
        raise ValueError("raw native tool result must preserve a tool-level error object")
    if failure_code == "USAGE_LIMIT":
        message = raw_tool_result.get("message")
        if not isinstance(message, str) or not re.search(r"hit your usage limit|usage limit.{0,80}try again", message, re.I):
            raise ValueError("raw tool result does not establish an eligible usage-limit failure")
    elif failure_code == "HOST_UNAVAILABLE":
        if raw_tool_result.get("error_code") != "HOST_UNAVAILABLE":
            raise ValueError("raw tool result does not establish host unavailability")
    else:
        raise ValueError("failure code is not eligible for infrastructure recovery")
    raw_digest = hashlib.sha256(canonical_json_bytes(raw_tool_result)).hexdigest()
    return {
        "schema_version": 1,
        "kind": "codex_native_agent_terminal_observation",
        "identity": identity,
        "observed_status": "terminated",
        "failure_code": failure_code,
        "observer": "codex_main_agent",
        "observed_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "raw_tool_result": raw_tool_result,
        "raw_tool_result_sha256": raw_digest,
    }


def capture(run_dir: Path, raw_result_path: str, output_path: str, identity: object,
            failure_code: str) -> dict:
    raw_path = run_local_file(run_dir, raw_result_path, must_exist=True)
    output = run_local_file(run_dir, output_path, must_exist=False)
    if output.exists():
        raise FileExistsError(f"refusing to overwrite recovery evidence: {output}")
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    observation = build_observation(identity, raw, failure_code)
    payload = (json.dumps(observation, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with output.open("xb") as stream:
        stream.write(payload)
        stream.flush()
    return {"path": str(output), "sha256": hashlib.sha256(payload).hexdigest(),
            "raw_tool_result_sha256": observation["raw_tool_result_sha256"],
            "run_id": identity["run_id"], "node_id": identity["node_id"],
            "attempt_id": identity["attempt_id"], "lease_epoch": identity["lease_epoch"],
            "agent_id": identity["agent_id"], "failure_code": failure_code}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--raw-result", required=True, help="run-local JSON file containing the exact native tool error object")
    parser.add_argument("--output", required=True, help="new run-local observation JSON path; existing files are never overwritten")
    parser.add_argument("--identity-file", required=True, help="run-local JSON file with the exact current execution_identity")
    parser.add_argument("--failure-code", required=True, choices=("USAGE_LIMIT", "HOST_UNAVAILABLE"))
    args = parser.parse_args()
    try:
        identity_path = run_local_file(Path(args.run_dir), args.identity_file, must_exist=True)
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        receipt = capture(Path(args.run_dir), args.raw_result, args.output, identity, args.failure_code)
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"recovery observation not created: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
