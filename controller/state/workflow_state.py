#!/usr/bin/env python3
"""Small, dependency-free state protocol for learning workflow runs."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

SCHEMA_VERSION = 1
STATES = {"待执行", "等待依赖", "就绪", "进行中", "cancel_requested", "已完成", "阻塞", "返工中", "失败", "需用户输入", "unknown", "reconciling", "cancelled"}
DEFAULT_LIMITS = {"max_parallel_tasks": 1, "max_attempts_per_task": 2,
                  "max_infrastructure_recovery_credits_per_task": 0}
ATTEMPT_PROTOCOL_VERSION = 1
EXECUTION_BACKENDS = {"NATIVE_AGENT", "APP_SERVER_THREAD", "MANUAL_RELAY"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def emit(value: Any, stream=sys.stdout) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2), file=stream)


def workflow_limits(value: Any = None) -> dict[str, int]:
    """Validate explicit run limits and supply defaults for older v1 states/plans."""
    if value is None:
        return dict(DEFAULT_LIMITS)
    if not isinstance(value, dict):
        raise ValueError("limits must be an object")
    limits = dict(DEFAULT_LIMITS)
    for name in limits:
        if name in value:
            item = value[name]
            minimum = 0 if name == "max_infrastructure_recovery_credits_per_task" else 1
            maximum = 1 if name == "max_infrastructure_recovery_credits_per_task" else None
            if type(item) is not int or item < minimum or (maximum is not None and item > maximum):
                qualifier = "0 or 1" if maximum == 1 else "a positive integer"
                raise ValueError(f"limits.{name} must be {qualifier}")
            limits[name] = item
    unknown = sorted(set(value) - set(limits))
    if unknown:
        raise ValueError(f"unsupported workflow limits: {unknown}")
    return limits


def validate_state(state: dict[str, Any]) -> None:
    if state.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"unsupported schema_version: {state.get('schema_version')!r}")
    if not isinstance(state.get("run_id"), str) or not state["run_id"]:
        raise ValueError("state is missing run_id")
    if not isinstance(state.get("revision"), int) or state["revision"] < 0:
        raise ValueError("state requires a non-negative integer revision")
    if not isinstance(state.get("tasks"), list) or not isinstance(state.get("execution_log"), list):
        raise ValueError("state requires tasks and execution_log arrays")
    workflow_limits(state.get("limits"))
    if type(state.get("plan_version", 1)) is not int or state.get("plan_version", 1) < 1:
        raise ValueError("plan_version must be a positive integer")
    ids = [task.get("task_id") for task in state["tasks"]]
    if any(not isinstance(item, str) or not item for item in ids) or len(ids) != len(set(ids)):
        raise ValueError("task_id values must be unique non-empty strings")
    by_id = {task["task_id"]: task for task in state["tasks"]}
    for task in state["tasks"]:
        attempts = task.get("attempts", 0)
        if type(attempts) is not int or attempts < 0:
            raise ValueError(f"attempts must be a non-negative integer for {task['task_id']}")
        if task.get("status") not in STATES:
            raise ValueError(f"invalid status for {task['task_id']}: {task.get('status')!r}")
        if type(task.get("cancellation_requested", False)) is not bool:
            raise ValueError(f"cancellation_requested must be boolean for {task['task_id']}")
        if not isinstance(task.get("cancellation_evidence", []), list):
            raise ValueError(f"cancellation_evidence must be a list for {task['task_id']}")
        if task.get("cancellation_requested") and task.get("status") not in {"cancel_requested", "unknown", "reconciling"}:
            raise ValueError(f"cancellation intent conflicts with status for {task['task_id']}")
        if not isinstance(task.get("depends_on"), list):
            raise ValueError(f"depends_on must be a list for {task['task_id']}")
        unknown = [dep for dep in task["depends_on"] if dep not in by_id]
        if unknown:
            raise ValueError(f"unknown dependencies for {task['task_id']}: {unknown}")
    validate_graph({task["task_id"]: task["depends_on"] for task in state["tasks"]})
    for task in state["tasks"]:
        protocol = task.get("attempt_protocol_version")
        if protocol is None:
            continue  # Historical state remains readable; its unbound receipts are not valid for new mutations.
        if type(protocol) is not int or protocol != ATTEMPT_PROTOCOL_VERSION:
            raise ValueError(f"unsupported attempt protocol for {task['task_id']}: {protocol!r}")
        if type(task.get("lease_epoch")) is not int or task["lease_epoch"] < 0:
            raise ValueError(f"lease_epoch must be a non-negative integer for {task['task_id']}")
        attempt_id = task.get("attempt_id")
        if task.get("attempts", 0) == 0:
            if attempt_id is not None or task["lease_epoch"] != 0:
                raise ValueError(f"unclaimed task {task['task_id']} has an execution attempt identity")
        else:
            if not isinstance(attempt_id, str) or not attempt_id:
                raise ValueError(f"attempt_id is required for claimed task {task['task_id']}")
            if task["lease_epoch"] != task.get("attempts"):
                raise ValueError(f"lease_epoch must match monotonic attempts for {task['task_id']}")
        backend = task.get("execution_backend")
        if backend is not None and backend not in EXECUTION_BACKENDS:
            raise ValueError(f"invalid execution_backend for {task['task_id']}: {backend!r}")
        if task.get("agent_id") is None:
            if backend is not None or task.get("thread_id") is not None or task.get("turn_id") is not None:
                raise ValueError(f"unlinked task {task['task_id']} has host identity fields")
        elif backend == "APP_SERVER_THREAD":
            if not task.get("thread_id") or not task.get("turn_id") or task.get("agent_id") != task.get("thread_id"):
                raise ValueError(f"APP_SERVER_THREAD identity is incomplete for {task['task_id']}")
        elif task.get("thread_id") is not None or task.get("turn_id") is not None:
            raise ValueError(f"non-App-Server task {task['task_id']} has thread/turn fields")
        if task.get("status") == "cancelled" and task.get("attempts", 0) > 0 and not task.get("cancellation_evidence"):
            raise ValueError(f"attempted cancellation requires termination evidence for {task['task_id']}")
        if not isinstance(task.get("review_receipts", []), list):
            raise ValueError(f"review_receipts must be a list for {task['task_id']}")
        credits = task.get("infrastructure_recovery_credits", [])
        if not isinstance(credits, list):
            raise ValueError(f"infrastructure_recovery_credits must be a list for {task['task_id']}")
        seen_sources: set[str] = set()
        for credit in credits:
            required = {"credit_id", "source_attempt_id", "source_lease_epoch", "source_dispatch_id",
                        "source_agent_id", "reason_code", "evidence_path", "evidence_sha256",
                        "raw_tool_result_sha256", "granted_at", "status"}
            if not isinstance(credit, dict) or not required.issubset(credit):
                raise ValueError(f"invalid infrastructure recovery credit for {task['task_id']}")
            if (not isinstance(credit["credit_id"], str) or not credit["credit_id"]
                    or not isinstance(credit["source_attempt_id"], str) or not credit["source_attempt_id"]
                    or type(credit["source_lease_epoch"]) is not int or credit["source_lease_epoch"] < 1
                    or not isinstance(credit["source_dispatch_id"], str) or not credit["source_dispatch_id"]
                    or not isinstance(credit["source_agent_id"], str) or not credit["source_agent_id"]
                    or credit["reason_code"] not in {"USAGE_LIMIT", "HOST_UNAVAILABLE"}
                    or not isinstance(credit["evidence_path"], str) or not credit["evidence_path"]
                    or not isinstance(credit["evidence_sha256"], str)
                    or len(credit["evidence_sha256"]) != 64
                    or any(c not in "0123456789abcdef" for c in credit["evidence_sha256"])
                    or not isinstance(credit["raw_tool_result_sha256"], str)
                    or len(credit["raw_tool_result_sha256"]) != 64
                    or any(c not in "0123456789abcdef" for c in credit["raw_tool_result_sha256"])
                    or not isinstance(credit["granted_at"], str)
                    or credit["status"] not in {"available", "consumed"}):
                raise ValueError(f"invalid infrastructure recovery credit fields for {task['task_id']}")
            if credit["source_attempt_id"] in seen_sources:
                raise ValueError(f"duplicate infrastructure recovery source attempt for {task['task_id']}")
            seen_sources.add(credit["source_attempt_id"])
            try:
                grant_time = datetime.fromisoformat(credit["granted_at"].replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"invalid recovery credit timestamp for {task['task_id']}") from exc
            if grant_time.tzinfo is None:
                raise ValueError(f"recovery credit timestamp must include timezone for {task['task_id']}")
            grants = [event for event in state["execution_log"]
                      if event.get("action") == "grant_infra_recovery" and event.get("task_id") == task["task_id"]
                      and credit["credit_id"] in (event.get("reason") or "")
                      and event.get("attempt_id") == credit["source_attempt_id"]
                      and event.get("lease_epoch") == credit["source_lease_epoch"]
                      and event.get("agent_id") == credit["source_agent_id"]]
            if not grants:
                raise ValueError(f"infrastructure recovery credit lacks its Controller grant event for {task['task_id']}")
            if credit["status"] == "consumed":
                consumed_id = credit.get("consumed_by_attempt_id")
                consumed_epoch = credit.get("consumed_lease_epoch")
                normal_attempt_cap = workflow_limits(state.get("limits"))["max_attempts_per_task"]
                if (not isinstance(consumed_id, str) or not consumed_id
                        or consumed_id == credit["source_attempt_id"]
                        or type(consumed_epoch) is not int
                        or consumed_epoch <= max(credit["source_lease_epoch"], normal_attempt_cap)):
                    raise ValueError(f"consumed recovery credit must identify a later fenced attempt beyond the normal attempt cap for {task['task_id']}")
                claims = [event for event in state["execution_log"]
                          if event.get("action") in {"claim", "start"} and event.get("task_id") == task["task_id"]
                          and event.get("attempt_id") == consumed_id and event.get("lease_epoch") == consumed_epoch]
                if not claims:
                    raise ValueError(f"consumed recovery credit lacks its matching claim event for {task['task_id']}")
                consumed_at = credit.get("consumed_at")
                try:
                    parsed_consumed_at = datetime.fromisoformat(consumed_at.replace("Z", "+00:00"))
                except (AttributeError, ValueError) as exc:
                    raise ValueError(f"consumed recovery credit lacks a valid consumption time for {task['task_id']}") from exc
                if parsed_consumed_at.tzinfo is None:
                    raise ValueError(f"recovery credit consumption time must include timezone for {task['task_id']}")
                consumption_events = [event for event in state["execution_log"]
                                      if event.get("action") == "infra_recovery_credit_consumed"
                                      and event.get("task_id") == task["task_id"]
                                      and f"credit_id={credit['credit_id']}" in (event.get("reason") or "")
                                      and event.get("attempt_id") == consumed_id
                                      and event.get("lease_epoch") == consumed_epoch]
                if not consumption_events:
                    raise ValueError(f"consumed recovery credit lacks its consumption event for {task['task_id']}")
            elif (credit.get("consumed_by_attempt_id") is not None
                  or credit.get("consumed_lease_epoch") is not None or credit.get("consumed_at") is not None):
                raise ValueError(f"available recovery credit has consumption fields for {task['task_id']}")
        if len(credits) > workflow_limits(state.get("limits"))["max_infrastructure_recovery_credits_per_task"]:
            raise ValueError(f"infrastructure recovery credit limit exceeded for {task['task_id']}")


def execution_identity(state: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    return {
        "protocol_version": ATTEMPT_PROTOCOL_VERSION,
        "run_id": state["run_id"],
        "node_id": task["task_id"],
        "attempt_id": task.get("attempt_id"),
        "lease_epoch": task.get("lease_epoch"),
        "dispatch_id": task.get("dispatch_id"),
        "agent_id": task.get("agent_id"),
        "execution_backend": task.get("execution_backend"),
        "thread_id": task.get("thread_id"),
        "turn_id": task.get("turn_id"),
    }


def has_current_attempt_terminal_receipt(state: dict[str, Any], task: dict[str, Any]) -> bool:
    """Return whether the current claimed attempt has a persisted terminal receipt.

    A node can be marked blocked by older Controller versions while its native
    Agent may still be running. Never treat the node status alone as proof that
    the attempt ended; match a successful terminal event to the exact current
    attempt identity instead.
    """
    if task.get("attempts", 0) == 0:
        return True
    identity = execution_identity(state, task)
    if not identity.get("attempt_id") or type(identity.get("lease_epoch")) is not int:
        return False
    terminal_actions = {"complete", "fail", "reconcile_failed", "reconcile_complete", "reconcile_cancelled"}
    for event in state.get("execution_log", []):
        if (event.get("task_id") != task.get("task_id")
                or event.get("attempt_id") != identity["attempt_id"]
                or event.get("lease_epoch") != identity["lease_epoch"]
                or event.get("result") != "accepted"):
            continue
        if identity.get("agent_id") is not None and event.get("agent_id") != identity["agent_id"]:
            continue
        if event.get("action") in terminal_actions and event.get("to_status") in {"已完成", "失败", "cancelled"}:
            return True
        if event.get("action") == "cancel" and event.get("to_status") == "cancelled":
            return True
    return False


def validate_execution_identity(state: dict[str, Any], task: dict[str, Any], identity: Any,
                                *, require_linked: bool) -> dict[str, Any]:
    required = {"protocol_version", "run_id", "node_id", "attempt_id", "lease_epoch",
                "dispatch_id", "agent_id", "execution_backend", "thread_id", "turn_id"}
    if not isinstance(identity, dict) or set(identity) != required:
        raise ValueError("execution_identity fields do not match the attempt protocol")
    if type(identity["protocol_version"]) is not int or identity["protocol_version"] != ATTEMPT_PROTOCOL_VERSION:
        raise ValueError("unsupported execution_identity protocol_version")
    if identity["run_id"] != state["run_id"] or identity["node_id"] != task["task_id"]:
        raise ValueError("execution_identity run_id or node_id mismatch")
    if task.get("attempt_protocol_version") != ATTEMPT_PROTOCOL_VERSION:
        raise ValueError("legacy attempt has no attempt-bound execution identity")
    if identity["attempt_id"] != task.get("attempt_id"):
        raise ValueError("attempt_id mismatch")
    if type(identity["lease_epoch"]) is not int or identity["lease_epoch"] != task.get("lease_epoch"):
        raise ValueError("lease_epoch mismatch")
    if identity["dispatch_id"] != task.get("dispatch_id"):
        raise ValueError("dispatch_id mismatch")
    if not isinstance(identity["agent_id"], str) or not identity["agent_id"].strip():
        raise ValueError("execution_identity requires a non-empty agent_id")
    backend = identity["execution_backend"]
    if backend not in EXECUTION_BACKENDS:
        raise ValueError("execution_identity has an unsupported execution_backend")
    if backend == "APP_SERVER_THREAD":
        if not isinstance(identity["thread_id"], str) or not identity["thread_id"]:
            raise ValueError("APP_SERVER_THREAD requires thread_id")
        if not isinstance(identity["turn_id"], str) or not identity["turn_id"]:
            raise ValueError("APP_SERVER_THREAD requires turn_id")
        if identity["agent_id"] != identity["thread_id"]:
            raise ValueError("APP_SERVER_THREAD agent_id must equal thread_id")
    elif identity["thread_id"] is not None or identity["turn_id"] is not None:
        raise ValueError("thread_id and turn_id are only valid for APP_SERVER_THREAD")
    if require_linked and identity != execution_identity(state, task):
        raise ValueError("execution_identity is not the exact identity linked to the current attempt")
    return identity


def verify_infrastructure_terminal_observation(state: dict[str, Any], task: dict[str, Any],
                                               identity: Any, evidence_path: str,
                                               evidence_sha256: str, run_dir: Path,
                                               *, allowed_statuses: set[str] | None = None,
                                               require_controller_failure_receipt: bool = True) -> dict[str, Any]:
    """Validate a coordinator-captured native terminal observation, fail closed.

    The Controller verifies durable binding and the observation envelope. The
    Codex host does not currently provide a cryptographic terminal attestation;
    the authenticated main Agent is therefore the named observer of the raw
    native tool result. This is not a host signature and is reported as such.
    """
    required_identity = {"protocol_version", "run_id", "node_id", "attempt_id", "lease_epoch",
                         "dispatch_id", "agent_id", "execution_backend", "thread_id", "turn_id"}
    if not isinstance(identity, dict) or set(identity) != required_identity:
        raise ValueError("infrastructure recovery requires a full attempt identity")
    for key in ("run_id", "node_id", "attempt_id", "dispatch_id", "agent_id"):
        if not isinstance(identity.get(key), str) or not identity[key].strip():
            raise ValueError("infrastructure recovery attempt identity is incomplete")
    if (identity["run_id"] != state["run_id"] or identity["node_id"] != task["task_id"]
            or identity["execution_backend"] != "NATIVE_AGENT"
            or type(identity["lease_epoch"]) is not int or identity["lease_epoch"] < 1
            or type(identity["protocol_version"]) is not int
            or identity["protocol_version"] != ATTEMPT_PROTOCOL_VERSION):
        raise ValueError("infrastructure recovery requires matching native attempt identity")
    if not isinstance(evidence_sha256, str) or len(evidence_sha256) != 64 or any(c not in "0123456789abcdef" for c in evidence_sha256):
        raise ValueError("infrastructure recovery evidence requires a lowercase SHA-256")
    raw_candidate = Path(evidence_path)
    if raw_candidate.is_symlink():
        raise ValueError("infrastructure recovery evidence cannot be a symlink")
    candidate = raw_candidate.resolve()
    root = run_dir.resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError("infrastructure recovery evidence must be inside this run") from exc
    if not candidate.is_file():
        raise ValueError("infrastructure recovery evidence file is missing")
    try:
        evidence_bytes = candidate.read_bytes()
    except OSError as exc:
        raise ValueError("infrastructure recovery evidence cannot be read") from exc
    import hashlib
    actual_digest = hashlib.sha256(evidence_bytes).hexdigest()
    if actual_digest != evidence_sha256:
        raise ValueError("infrastructure recovery evidence SHA-256 mismatch")
    try:
        observation = json.loads(evidence_bytes.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("infrastructure recovery evidence is not valid UTF-8 JSON") from exc
    expected_fields = {"schema_version", "kind", "identity", "observed_status", "failure_code",
                       "observer", "observed_at", "raw_tool_result", "raw_tool_result_sha256"}
    if not isinstance(observation, dict) or set(observation) != expected_fields:
        raise ValueError("infrastructure terminal observation fields do not match schema")
    if (observation["schema_version"] != 1 or observation["kind"] != "codex_native_agent_terminal_observation"
            or observation["identity"] != identity or observation["observed_status"] != "terminated"
            or observation["observer"] != "codex_main_agent"):
        raise ValueError("infrastructure terminal observation identity or provenance mismatch")
    observed_at = observation["observed_at"]
    if not isinstance(observed_at, str):
        raise ValueError("infrastructure terminal observation requires an ISO-8601 timestamp")
    try:
        parsed_time = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("infrastructure terminal observation requires an ISO-8601 timestamp") from exc
    if parsed_time.tzinfo is None:
        raise ValueError("infrastructure terminal observation timestamp must include a timezone")
    raw = observation["raw_tool_result"]
    if not isinstance(raw, dict):
        raise ValueError("raw native tool result must be an object")
    raw_digest = hashlib.sha256(canonical_json_bytes(raw)).hexdigest()
    if observation["raw_tool_result_sha256"] != raw_digest:
        raise ValueError("raw native tool result digest mismatch")
    code = observation["failure_code"]
    if code not in {"USAGE_LIMIT", "HOST_UNAVAILABLE"}:
        raise ValueError("terminal cause is not eligible infrastructure failure")
    if raw.get("is_error") is not True:
        raise ValueError("native tool result does not record a tool-level error")
    if code == "USAGE_LIMIT":
        message = raw.get("message")
        if not isinstance(message, str) or not __import__("re").search(r"hit your usage limit|usage limit.{0,80}try again", message, __import__("re").I):
            raise ValueError("raw native tool result does not substantiate a usage-limit failure")
    elif raw.get("error_code") != "HOST_UNAVAILABLE":
        raise ValueError("raw native tool result does not substantiate host unavailability")

    # Recover the same attempt identity from durable claim and agent-link receipts.
    claim_receipts = [event.get("controller_command", {}).get("receipt", {})
                      for event in state.get("execution_log", [])
                      if event.get("task_id") == task["task_id"] and event.get("action") == "claim"]
    link_receipts = [event.get("controller_command", {}).get("receipt", {})
                     for event in state.get("execution_log", [])
                     if event.get("task_id") == task["task_id"] and event.get("action") == "agent_link"]
    def matches(receipt: dict[str, Any]) -> bool:
        return (receipt.get("run_id") == identity["run_id"]
                and receipt.get("task_id") == identity["node_id"]
                and all(receipt.get(key) == identity.get(key) for key in
                        ("attempt_id", "lease_epoch", "dispatch_id")))
    if not any(matches(row) for row in claim_receipts):
        raise ValueError("attempt identity has no matching durable Controller claim receipt")
    linked = [row for row in link_receipts if matches(row) and row.get("agent_id") == identity["agent_id"]
              and row.get("execution_backend") == "NATIVE_AGENT"]
    if len(linked) != 1:
        raise ValueError("attempt identity lacks one exact durable native agent-link receipt")
    if execution_identity(state, task) != identity:
        raise ValueError("infrastructure observation must match the task's current attempt identity")
    for event in state.get("execution_log", []):
        if (event.get("task_id") == task["task_id"] and event.get("action") in {"complete", "reconcile_complete"}
                and event.get("attempt_id") == identity["attempt_id"]
                and event.get("lease_epoch") == identity["lease_epoch"]):
            raise ValueError("attempt already has an accepted completion")
        if (event.get("task_id") == task["task_id"] and event.get("action") in {"cancel", "reconcile_cancelled"}
                and event.get("attempt_id") == identity["attempt_id"]
                and event.get("lease_epoch") == identity["lease_epoch"]):
            raise ValueError("user-cancelled attempts are not eligible for infrastructure recovery")
    permitted_statuses = allowed_statuses or {"失败"}
    if task.get("status") not in permitted_statuses or task.get("cancellation_requested"):
        raise ValueError("task must have the required terminal status and not be cancellation-requested")
    if any(node.get("task_id") != task["task_id"] and node.get("status") in
           {"unknown", "reconciling", "cancel_requested"} for node in state["tasks"]):
        raise ValueError("all UNKNOWN and cancellation states must be reconciled before recovery credit")
    limits = workflow_limits(state.get("limits"))
    if limits["max_infrastructure_recovery_credits_per_task"] != 1:
        raise ValueError("this run plan does not authorize an infrastructure recovery credit")
    if task.get("acceptance_result") is not None:
        raise ValueError("task has an accepted outcome; recovery credit cannot reopen it")
    terminal_events = [event for event in state.get("execution_log", [])
                       if event.get("task_id") == task["task_id"]
                       and event.get("action") in {"fail", "reconcile_failed"}
                       and event.get("result") == "accepted"
                       and event.get("attempt_id") == identity["attempt_id"]
                       and event.get("lease_epoch") == identity["lease_epoch"]
                       and event.get("agent_id") == identity["agent_id"]]
    if require_controller_failure_receipt and not terminal_events:
        raise ValueError("current attempt has no identity-bound Controller failure receipt")
    return {"identity": identity, "failure_code": code, "evidence_path": str(candidate),
            "evidence_sha256": evidence_sha256, "raw_tool_result_sha256": raw_digest}


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def read_state(path: Path) -> dict[str, Any]:
    state = json.loads(path.read_text(encoding="utf-8"))
    validate_state(state)
    return state


class StateLock:
    """Exclusive sibling lock. A stale lock is reported and never stolen automatically."""
    def __init__(self, state_path: Path):
        self.path = state_path.with_name(state_path.name + ".lock")
        self.fd: int | None = None

    def __enter__(self):
        deadline = time.monotonic() + 10
        while True:
            try:
                self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.write(self.fd, f"pid={os.getpid()} time={now()}\n".encode("utf-8"))
                return self
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"state lock already exists: {self.path}; inspect it and remove only if no writer is active")
                time.sleep(0.05)

    def __exit__(self, exc_type, exc, tb):
        if self.fd is not None:
            os.close(self.fd)
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


LAST_COMMITTED_STATE_BYTES: bytes | None = None


def write_state(path: Path, state: dict[str, Any]) -> None:
    """Commit one canonical payload and retain its exact bytes for V5 snapshots."""
    global LAST_COMMITTED_STATE_BYTES
    LAST_COMMITTED_STATE_BYTES = None
    update_checkpoint(state)
    validate_state(state)
    path.parent.mkdir(parents=True, exist_ok=True)
    previous_revision = state["revision"]
    state["revision"] = previous_revision + 1
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        payload = (json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
        LAST_COMMITTED_STATE_BYTES = payload
    except Exception:
        state["revision"] = previous_revision
        raise
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def task_map(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {task["task_id"]: task for task in state["tasks"]}


def validate_graph(graph: dict[str, list[str]]) -> None:
    """Reject unknown edges, self-edges, duplicate dependencies, and cycles."""
    for node, deps in graph.items():
        if len(deps) != len(set(deps)) or node in deps or any(dep not in graph for dep in deps):
            raise ValueError(f"invalid dependencies for {node}")
    visiting: set[str] = set()
    visited: set[str] = set()
    def visit(node: str) -> None:
        if node in visiting:
            raise ValueError(f"dependency cycle detected at {node}")
        if node in visited:
            return
        visiting.add(node)
        for dep in graph[node]:
            visit(dep)
        visiting.remove(node)
        visited.add(node)
    for node in graph:
        visit(node)


def update_checkpoint(state: dict[str, Any]) -> None:
    """Keep a compact recovery summary beside the append-only event history."""
    tasks = state.get("tasks", [])
    states = {task.get("task_id"): task.get("status") for task in tasks}
    ready = [task["task_id"] for task in tasks if task.get("status") in {"就绪", "返工中"}
             and all(states.get(dep) == "已完成" for dep in task.get("depends_on", []))]
    uncertain = [task["task_id"] for task in tasks if task.get("status") in {"unknown", "reconciling", "cancel_requested"}]
    prior_summary = state.get("checkpoint", {}).get("operator_summary") if isinstance(state.get("checkpoint"), dict) else None
    state["checkpoint"] = {
        "at": state.get("updated_at", now()), "run_id": state.get("run_id"),
        "revision": state.get("revision", 0) + 1,
        "objective": state.get("objective"),
        "plan_version": state.get("plan_version", 1),
        "completed": [task["task_id"] for task in tasks if task.get("status") == "已完成"],
        "pending": [task["task_id"] for task in tasks if task.get("status") not in {"已完成", "cancelled"}],
        "uncertain": uncertain, "ready": ready,
        "failures": {task["task_id"]: {"status": task.get("status"), "reason": task.get("blocker_reason")}
                     for task in tasks if task.get("status") in {"失败", "阻塞", "需用户输入", "unknown", "reconciling", "cancel_requested"}},
        "artifacts": {task["task_id"]: task.get("artifact_paths", []) for task in tasks if task.get("artifact_paths")},
        "next_action": "reconcile" if uncertain else ("dispatch" if ready else
                       ("wait_for_agents" if any(task.get("status") in {"进行中", "cancel_requested"} for task in tasks) else "await_user_or_finish")),
    }
    if prior_summary:
        state["checkpoint"]["operator_summary"] = prior_summary


def dependency_report(state: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    tasks = task_map(state)
    unmet = [dep for dep in task["depends_on"] if tasks[dep]["status"] != "已完成"]
    return {"task_id": task["task_id"], "dependencies": task["depends_on"], "unmet": unmet, "passed": not unmet}


def add_event(state: dict[str, Any], *, executor: str, action: str, task_id: str | None,
              result: str, reason: str | None = None, from_status: str | None = None,
              to_status: str | None = None, evidence: list[str] | None = None,
              attempt_id: str | None = None, lease_epoch: int | None = None,
              agent_id: str | None = None, reviewer_id: str | None = None) -> None:
    event = {
        "event_id": str(uuid.uuid4()), "at": now(), "executor": executor, "action": action,
        "task_id": task_id, "from_status": from_status, "to_status": to_status,
        "result": result, "reason": reason, "evidence": evidence or [],
    }
    for key, value in (("attempt_id", attempt_id), ("lease_epoch", lease_epoch),
                       ("agent_id", agent_id), ("reviewer_id", reviewer_id)):
        if value is not None:
            event[key] = value
    state["execution_log"].append(event)
    state["updated_at"] = now()
    if task_id and task_id in task_map(state):
        task_map(state)[task_id]["updated_at"] = state["updated_at"]


def refresh_readiness(state: dict[str, Any], executor: str) -> None:
    tasks = task_map(state)
    for task in state["tasks"]:
        if task["status"] == "等待依赖" and all(tasks[dep]["status"] == "已完成" for dep in task["depends_on"]):
            before = task["status"]
            task["status"] = "就绪"
            add_event(state, executor=executor, action="dependency_unlocked", task_id=task["task_id"],
                      result="accepted", from_status=before, to_status="就绪")


def validate_plan(plan: dict[str, Any]) -> None:
    if not isinstance(plan.get("objective"), str) or not plan["objective"].strip():
        raise ValueError("plan requires a non-empty objective")
    workflow_limits(plan.get("limits"))
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("plan requires a non-empty tasks array")
    if any(not isinstance(task, dict) for task in tasks):
        raise ValueError("each plan task must be an object")
    ids = [task.get("task_id") for task in tasks]
    if any(not isinstance(item, str) or not item for item in ids) or len(ids) != len(set(ids)):
        raise ValueError("plan task_id values must be unique non-empty strings")
    id_set = set(ids)
    graph: dict[str, list[str]] = {}
    for task in tasks:
        deps = task.get("depends_on", [])
        criteria = task.get("acceptance_criteria", [])
        if not isinstance(deps, list) or any(dep not in id_set for dep in deps):
            raise ValueError(f"invalid dependency list for {task['task_id']}")
        if not isinstance(criteria, list) or not criteria:
            raise ValueError(f"task {task['task_id']} requires at least one acceptance criterion")
        if any(not isinstance(item, dict) for item in criteria):
            raise ValueError(
                f"task {task['task_id']} acceptance criteria must be objects with criterion_id; "
                "string criteria must be normalized by the domain plan adapter"
            )
        criterion_ids = [item.get("criterion_id") for item in criteria]
        if any(not isinstance(item, str) or not item for item in criterion_ids) or len(criterion_ids) != len(set(criterion_ids)):
            raise ValueError(f"criterion IDs must be unique within task {task['task_id']}")
        for field in ("role", "stage", "detail"):
            value = task.get(field)
            if value is not None and (not isinstance(value, str) or len(value) > 2000):
                raise ValueError(f"task {task['task_id']} {field} must be a string of at most 2000 characters")
        graph[task["task_id"]] = deps
    validate_graph(graph)


def initialize(plan_path: Path, state_path: Path, executor: str) -> dict[str, Any]:
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    validate_plan(plan)
    if state_path.exists():
        raise FileExistsError(f"state file already exists: {state_path}; choose another path or archive the old run")
    stamp = now()
    tasks = []
    for source in plan["tasks"]:
        deps = source.get("depends_on", [])
        tasks.append({
            "task_id": source["task_id"], "title": source.get("title", source["task_id"]),
            "stage": source.get("stage") or "", "role": source.get("role") or "",
            "detail": source.get("detail") or "", "depends_on": deps,
            "status": "就绪" if not deps else "等待依赖",
            "acceptance_criteria": source["acceptance_criteria"], "artifact_paths": [],
            "blocker_reason": None, "acceptance_result": None, "attempts": 0,
            "agent_id": None, "dispatch_id": None, "attempt_protocol_version": ATTEMPT_PROTOCOL_VERSION,
            "attempt_id": None, "lease_epoch": 0, "execution_backend": None, "thread_id": None, "turn_id": None,
            "review_receipts": [], "cancellation_requested": False, "cancellation_evidence": [],
            "infrastructure_recovery_credits": [], "updated_at": stamp,
        })
    state = {"schema_version": SCHEMA_VERSION, "revision": 0, "run_id": str(uuid.uuid4()), "objective": plan["objective"],
             "plan_version": 1,
             "limits": workflow_limits(plan.get("limits")),
             "created_at": stamp, "updated_at": stamp, "tasks": tasks, "execution_log": []}
    add_event(state, executor=executor, action="initialize", task_id=None, result="accepted", reason=str(plan_path))
    with StateLock(state_path):
        if state_path.exists():
            raise FileExistsError(f"state file already exists: {state_path}; choose another path or archive the old run")
        write_state(state_path, state)
    return state


def descendants_of(state: dict[str, Any], root_id: str) -> set[str]:
    result: set[str] = set()
    changed = True
    while changed:
        changed = False
        for task in state["tasks"]:
            if task["task_id"] != root_id and task["task_id"] not in result:
                if root_id in task["depends_on"] or any(dep in result for dep in task["depends_on"]):
                    result.add(task["task_id"])
                    changed = True
    return result


def result_file(path: Path, task: dict[str, Any], evidence_root: Path | None = None) -> tuple[dict[str, Any], list[str]]:
    result = json.loads(path.read_text(encoding="utf-8"))
    if result.get("task_id") != task["task_id"]:
        raise ValueError("acceptance result task_id does not match")
    criteria = {item["criterion_id"] for item in task["acceptance_criteria"]}
    rows = result.get("results")
    if not isinstance(rows, list):
        raise ValueError("acceptance result requires a results array")
    got = [row.get("criterion_id") for row in rows]
    if len(got) != len(set(got)) or set(got) != criteria:
        raise ValueError(f"acceptance results must cover exactly these criteria: {sorted(criteria)}")
    evidence: list[str] = []
    for row in rows:
        if row.get("passed") is not True:
            raise ValueError(f"acceptance criterion did not pass: {row.get('criterion_id')}")
        items = row.get("evidence")
        if not isinstance(items, list) or not items or any(not isinstance(item, str) or not item.strip() for item in items):
            raise ValueError(f"criterion {row.get('criterion_id')} requires evidence locators")
        for locator in items:
            kind, sep, value = locator.partition(":")
            if not sep or kind not in {"path", "url", "note"} or not value.strip():
                raise ValueError(f"unsupported evidence locator for {row.get('criterion_id')}: {locator!r}")
            if kind == "path":
                evidence_path = Path(value)
                root = evidence_root.resolve() if evidence_root is not None else None
                if not evidence_path.is_absolute():
                    evidence_path = (root or path.resolve().parent) / evidence_path
                if root is not None:
                    try:
                        evidence_path.resolve().relative_to(root)
                    except ValueError as exc:
                        raise ValueError("acceptance evidence path outside isolated run is not accepted") from exc
                if not evidence_path.exists():
                    raise ValueError(f"evidence path does not exist: {evidence_path}")
            elif kind == "url":
                parsed = urlparse(value)
                if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                    raise ValueError(f"invalid evidence URL: {locator!r}")
        evidence.extend(items)
    return result, evidence


def record_controller_receipt(state: dict[str, Any], args: argparse.Namespace, executor: str,
                              task_id: str | None) -> None:
    """Attach V5 command identity before the same atomic state replacement.

    The V4.1 helper has several early-return actions. They must follow the
    same durable receipt path as task transitions when called by Controller.
    """
    command_id = getattr(args, "command_id", None)
    if not command_id:
        return
    action_names = {"verify-deps": "verify_dependencies", "set-checkpoint": "checkpoint"}
    action_name = action_names.get(args.command, args.command.replace("-", "_"))
    event = next((item for item in reversed(state["execution_log"])
                  if item.get("executor") == executor and item.get("action") == action_name
                  and item.get("task_id") == task_id), None)
    if event is None:
        event = state["execution_log"][-1]
    task = task_map(state).get(task_id)
    receipt = {
        "run_id": state["run_id"], "revision": state["revision"] + 1,
        "plan_version": state.get("plan_version", 1), "task_id": task_id,
        "status": task.get("status") if task else None,
        "attempts": task.get("attempts", 0) if task else None,
        "dispatch_id": task.get("dispatch_id") if task else None,
        "agent_id": task.get("agent_id") if task else None,
        "attempt_protocol_version": task.get("attempt_protocol_version") if task else None,
        "attempt_id": task.get("attempt_id") if task else None,
        "lease_epoch": task.get("lease_epoch") if task else None,
        "execution_backend": task.get("execution_backend") if task else None,
        "thread_id": task.get("thread_id") if task else None,
        "turn_id": task.get("turn_id") if task else None,
        "updated_at": task.get("updated_at") if task else state.get("updated_at"),
        "command_id": command_id,
    }
    if getattr(args, "command", None) == "grant-infra-recovery" and task:
        requested = getattr(args, "execution_identity", None) or {}
        credit = next((item for item in task.get("infrastructure_recovery_credits", [])
                       if item.get("source_attempt_id") == requested.get("attempt_id")), None)
        if credit:
            receipt["credit"] = credit
    event["controller_command"] = {
        "command_id": command_id,
        "body_hash": getattr(args, "command_body_hash", None),
        "receipt": receipt,
    }


def require_controller_for_registered_run(state_path: Path, state: dict[str, Any],
                                          args: argparse.Namespace) -> None:
    """Keep the compatibility CLI from mutating a registered V5 Controller run."""
    metadata_path = state_path.parent / "v5-run.json"
    inbox_path = state_path.parent / "controller-inbox.sqlite3"
    if metadata_path.is_symlink():
        raise ValueError("V5 run metadata cannot be a symlink; refuse direct state mutation")
    if not metadata_path.exists():
        if inbox_path.exists() or inbox_path.is_symlink():
            raise ValueError("Controller inbox exists without V5 run metadata; refuse direct state mutation")
        return
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("V5 run metadata is unreadable; refuse direct state mutation") from exc
    if not isinstance(metadata, dict) or metadata.get("mode") != "isolated":
        raise ValueError("unsupported V5 run metadata; refuse direct state mutation")
    if metadata.get("run_id") != state.get("run_id"):
        raise ValueError("V5 run metadata identity mismatch; refuse direct state mutation")
    command_id = getattr(args, "command_id", None)
    run_dir = getattr(args, "run_dir", None)
    if (getattr(args, "executor", None) != "v5-controller" or not isinstance(command_id, str)
            or not command_id.strip() or not run_dir
            or Path(run_dir).resolve() != state_path.parent.resolve()):
        raise ValueError("registered V5 runs must be mutated through the authenticated Controller")


def mutate(state_path: Path, args: argparse.Namespace) -> dict[str, Any]:
    executor = args.executor
    with StateLock(state_path):
        state = read_state(state_path)
        require_controller_for_registered_run(state_path, state, args)
        original_state = json.loads(json.dumps(state, ensure_ascii=False))
        tasks = task_map(state)
        task_id = getattr(args, "task_id", None)
        try:
            if state["revision"] != args.expected_revision:
                raise ValueError(f"stale revision: expected {args.expected_revision}, current revision is {state['revision']}; reload state and retry")
            if args.command == "verify-deps":
                refresh_readiness(state, executor)
                reports = [dependency_report(state, task) for task in state["tasks"] if not task_id or task["task_id"] == task_id]
                for report in reports:
                    add_event(state, executor=executor, action="verify_dependencies", task_id=report["task_id"],
                              result="accepted" if report["passed"] else "blocked", reason=json.dumps(report, ensure_ascii=False))
                record_controller_receipt(state, args, executor, task_id)
                write_state(state_path, state)
                return {"run_id": state["run_id"], "dependencies": reports}
            if args.command == "patch-plan":
                plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
                validate_plan(plan)
                if plan["objective"].strip() != state["objective"]:
                    raise ValueError("patch-plan cannot change the run objective; initialize a new run for a new objective")
                incoming = {item["task_id"]: item for item in plan["tasks"]}
                existing = task_map(state)
                for proposed in plan["tasks"]:
                    cancelled = [dep for dep in proposed.get("depends_on", [])
                                 if dep in existing and existing[dep]["status"] == "cancelled"]
                    if cancelled:
                        raise ValueError(f"dependencies cannot target cancelled nodes: {cancelled}")
                new_limits = workflow_limits(plan.get("limits", state.get("limits")))
                limits_changed = new_limits != workflow_limits(state.get("limits"))
                if not set(existing).issubset(incoming):
                    raise ValueError("patch-plan cannot delete existing nodes; use cancel for unstarted nodes")
                changed: set[str] = set()
                for node_id, proposed in incoming.items():
                    if node_id not in existing:
                        continue
                    current = existing[node_id]
                    fields = {"title": proposed.get("title", node_id), "stage": proposed.get("stage", ""),
                              "depends_on": proposed.get("depends_on", []),
                              "acceptance_criteria": proposed["acceptance_criteria"]}
                    if any(current.get(key) != value for key, value in fields.items()):
                        if current["status"] not in {"待执行", "等待依赖", "就绪"} or current.get("attempts", 0) != 0:
                            raise ValueError(f"node {node_id} has started; its plan is immutable")
                        changed.add(node_id)
                        for key, value in fields.items(): current[key] = value
                new_ids = set(incoming) - set(existing)
                for node_id in sorted(new_ids):
                    proposed = incoming[node_id]
                    deps = proposed.get("depends_on", [])
                    state["tasks"].append({
                        "task_id": node_id, "title": proposed.get("title", node_id), "stage": proposed.get("stage", ""),
                        "depends_on": deps, "status": "就绪" if all(existing.get(dep, {}).get("status") == "已完成" for dep in deps) else "等待依赖",
                        "acceptance_criteria": proposed["acceptance_criteria"], "artifact_paths": [],
                        "blocker_reason": None, "acceptance_result": None, "attempts": 0,
                        "agent_id": None, "dispatch_id": None, "attempt_protocol_version": ATTEMPT_PROTOCOL_VERSION,
                        "attempt_id": None, "lease_epoch": 0, "execution_backend": None, "thread_id": None, "turn_id": None,
                        "review_receipts": [], "cancellation_requested": False, "cancellation_evidence": [],
                        "infrastructure_recovery_credits": [], "updated_at": now(),
                    })
                if new_ids or changed or limits_changed:
                    graph = {node["task_id"]: node["depends_on"] for node in state["tasks"]}
                    validate_graph(graph)
                    affected: set[str] = set()
                    for node_id in changed:
                        affected.update(descendants_of(state, node_id))
                    for affected_id in affected:
                        dep_task = existing.get(affected_id)
                        if dep_task and dep_task["status"] in {"进行中", "已完成"}:
                            raise ValueError(f"upstream change reaches active/completed node {affected_id}; request explicit rework first")
                    for affected_id in affected:
                        dep_task = existing.get(affected_id)
                        if dep_task:
                            old = dep_task["status"]
                            dep_task["status"] = "等待依赖"
                            dep_task["acceptance_result"] = None
                            dep_task["blocker_reason"] = f"上游计划变更，需重新验证：{sorted(changed)}"
                            add_event(state, executor=executor, action="downstream_invalidated", task_id=affected_id,
                                      result="accepted", reason=dep_task["blocker_reason"], from_status=old, to_status="等待依赖")
                    # Recompute readiness for edited nodes as well as descendants.
                    # A formerly ready node may now depend on a new, unfinished task.
                    for node_id in changed:
                        changed_task = existing[node_id]
                        if changed_task["status"] == "就绪" and not dependency_report(state, changed_task)["passed"]:
                            changed_task["status"] = "等待依赖"
                            add_event(state, executor=executor, action="dependency_relocked", task_id=node_id,
                                      result="accepted", from_status="就绪", to_status="等待依赖")
                    state["limits"] = new_limits
                    state["plan_version"] = state.get("plan_version", 1) + 1
                    add_event(state, executor=executor, action="patch_plan", task_id=None, result="accepted",
                              reason=json.dumps({"added": sorted(new_ids), "changed": sorted(changed), "plan_version": state["plan_version"]}, ensure_ascii=False))
                    refresh_readiness(state, executor)
                record_controller_receipt(state, args, executor, task_id)
                write_state(state_path, state)
                return {"run_id": state["run_id"], "plan_version": state.get("plan_version", 1),
                        "added": sorted(new_ids), "changed": sorted(changed)}
            if args.command == "cancel":
                if args.task_id not in tasks: raise ValueError(f"unknown task_id: {args.task_id}")
                task = tasks[args.task_id]
                old = task["status"]
                outcome = getattr(args, "cancel_outcome", None)
                identity = getattr(args, "execution_identity", None)
                evidence = getattr(args, "termination_evidence", None)
                if old in {"待执行", "等待依赖", "就绪"} and task.get("attempts", 0) == 0:
                    if outcome is not None or identity is not None or evidence is not None:
                        raise ValueError("never-started cancellation does not accept attempt outcome or evidence")
                    descendants = descendants_of(state, args.task_id)
                    if descendants:
                        raise ValueError(f"cannot cancel a node with downstream dependents: {sorted(descendants)}")
                    task["status"] = "cancelled"
                    task["blocker_reason"] = args.reason.strip()
                elif old in {"进行中", "cancel_requested", "unknown"}:
                    identity = validate_execution_identity(state, task, identity, require_linked=True)
                    if old in {"进行中", "unknown"} and outcome is None:
                        if outcome is not None or evidence is not None:
                            raise ValueError("running cancellation first persists intent; resolve it in a later command")
                        task["status"] = "cancel_requested"
                        task["cancellation_requested"] = True
                        task["blocker_reason"] = args.reason.strip() or "等待原生 Agent 终止证据"
                    elif old == "cancel_requested" and outcome is None:
                        pass  # idempotent repeated request for the same fenced attempt
                    elif old in {"cancel_requested", "unknown"} and outcome in {"CANCELLED", "UNKNOWN"}:
                        if not task.get("cancellation_requested"):
                            raise ValueError("terminal cancellation outcome requires a persisted cancellation request")
                        if outcome == "CANCELLED":
                            if not isinstance(evidence, list) or not evidence or any(not isinstance(x, str) or not x.strip() for x in evidence):
                                raise ValueError("CANCELLED requires non-empty native termination evidence")
                            task["status"] = "cancelled"
                            task["cancellation_requested"] = False
                            task["cancellation_evidence"] = evidence
                            task["blocker_reason"] = args.reason.strip() or "原生 Agent 已确认终止"
                        else:
                            if evidence:
                                raise ValueError("UNKNOWN does not accept terminal evidence")
                            task["status"] = "unknown"
                            task["blocker_reason"] = args.reason.strip() or "无法确认原生 Agent 终态；等待对账"
                    else:
                        raise ValueError(f"invalid cancellation outcome from status {old}")
                else:
                    raise ValueError(f"cannot cancel from status {old}")
                add_event(state, executor=executor, action="cancel", task_id=args.task_id, result="accepted",
                          reason=task["blocker_reason"], from_status=old, to_status=task["status"],
                          evidence=task.get("cancellation_evidence") or None,
                          attempt_id=identity.get("attempt_id") if identity else None,
                          lease_epoch=identity.get("lease_epoch") if identity else None,
                          agent_id=identity.get("agent_id") if identity else None)
                record_controller_receipt(state, args, executor, task_id)
                write_state(state_path, state)
                return {"run_id": state["run_id"], "task_id": args.task_id, "status": task["status"],
                        "attempt_id": task.get("attempt_id"), "lease_epoch": task.get("lease_epoch"),
                        "agent_id": task.get("agent_id"), "cancellation_requested": task.get("cancellation_requested", False)}
            if args.command == "set-checkpoint":
                summary = args.summary.strip()
                if not summary: raise ValueError("checkpoint summary must be non-empty")
                state.setdefault("checkpoint", {})["operator_summary"] = summary
                add_event(state, executor=executor, action="checkpoint", task_id=None, result="accepted", reason=summary)
                record_controller_receipt(state, args, executor, task_id)
                write_state(state_path, state)
                return {"run_id": state["run_id"], "checkpoint": state["checkpoint"]}
            if args.command == "resume":
                if args.run_id and state["run_id"] != args.run_id:
                    raise ValueError(f"run_id mismatch: requested {args.run_id}, found {state['run_id']}")
                uncertain = []
                for node in state["tasks"]:
                    if node["status"] in {"进行中", "cancel_requested"}:
                        old = node["status"]
                        node["status"] = "unknown"
                        node["blocker_reason"] = ("恢复时需核实取消中的原生 Agent 是否已终止；禁止盲目重派" if old == "cancel_requested"
                                                  else "会话恢复时需核对子 Agent 与产物；禁止盲目重派")
                        if old == "cancel_requested":
                            node["cancellation_requested"] = True
                        uncertain.append(node["task_id"])
                        add_event(state, executor=executor, action="resume_uncertain", task_id=node["task_id"],
                                  result="reconciling_required", reason=node["blocker_reason"], from_status=old, to_status="unknown")
                add_event(state, executor=executor, action="resume", task_id=None, result="accepted",
                          reason=f"uncertain={uncertain}")
                record_controller_receipt(state, args, executor, task_id)
                write_state(state_path, state)
                return {"run_id": state["run_id"], "revision": state["revision"],
                        "plan_version": state.get("plan_version", 1), "checkpoint": state.get("checkpoint"),
                        "reconciliation_required": uncertain, "next_action": "reconcile" if uncertain else "dispatch_or_finish"}
            if task_id not in tasks:
                raise ValueError(f"unknown task_id: {task_id}")
            task = tasks[task_id]
            before = task["status"]
            if args.command == "grant-infra-recovery":
                verified = verify_infrastructure_terminal_observation(
                    state, task, getattr(args, "execution_identity", None),
                    getattr(args, "evidence_path", ""), getattr(args, "evidence_sha256", ""),
                    Path(getattr(args, "run_dir", state_path.parent)))
                credits = task.setdefault("infrastructure_recovery_credits", [])
                source_attempt_id = verified["identity"]["attempt_id"]
                existing = next((item for item in credits if item["source_attempt_id"] == source_attempt_id), None)
                if existing:
                    if existing["evidence_sha256"] != verified["evidence_sha256"]:
                        raise ValueError("same source attempt was already bound to different recovery evidence")
                    credit = existing
                    event_result = "idempotent_existing"
                else:
                    allowed = workflow_limits(state.get("limits"))["max_infrastructure_recovery_credits_per_task"]
                    if len(credits) >= allowed:
                        raise ValueError("per-task infrastructure recovery credit limit reached")
                    credit = {"credit_id": str(uuid.uuid4()), "source_attempt_id": source_attempt_id,
                              "source_lease_epoch": verified["identity"]["lease_epoch"],
                              "source_dispatch_id": verified["identity"]["dispatch_id"],
                              "source_agent_id": verified["identity"]["agent_id"],
                              "reason_code": verified["failure_code"], "evidence_path": verified["evidence_path"],
                              "evidence_sha256": verified["evidence_sha256"],
                              "raw_tool_result_sha256": verified["raw_tool_result_sha256"],
                              "granted_at": now(), "status": "available"}
                    credits.append(credit)
                    event_result = "accepted"
                add_event(state, executor=executor, action="grant_infra_recovery", task_id=task_id,
                          result=event_result,
                          reason=f"credit_id={credit['credit_id']} source_attempt_id={source_attempt_id} reason_code={credit['reason_code']}",
                          from_status=before, to_status=before,
                          evidence=[f"path:{credit['evidence_path']}", f"sha256:{credit['evidence_sha256']}"],
                          attempt_id=credit["source_attempt_id"], lease_epoch=credit["source_lease_epoch"],
                          agent_id=credit["source_agent_id"])
                record_controller_receipt(state, args, executor, task_id)
                write_state(state_path, state)
                return {"run_id": state["run_id"], "revision": state["revision"], "plan_version": state.get("plan_version", 1),
                        "task_id": task_id, "status": task["status"], "credit": credit,
                        "available_credits": sum(item["status"] == "available" for item in credits)}
            elif args.command in {"start", "claim"}:
                if before not in {"就绪", "返工中"}:
                    raise ValueError(f"cannot start from status {before}; allowed: 就绪, 返工中")
                unresolved = [node["task_id"] for node in state["tasks"]
                              if node["status"] in {"unknown", "reconciling", "cancel_requested"}]
                if unresolved:
                    raise ValueError(f"reconciliation required before new claims: {sorted(unresolved)}")
                report = dependency_report(state, task)
                if not report["passed"]:
                    raise ValueError(f"dependencies are incomplete: {report['unmet']}")
                limits = workflow_limits(state.get("limits"))
                recovery_credit = None
                if task["attempts"] >= limits["max_attempts_per_task"]:
                    recovery_credit = next((item for item in task.get("infrastructure_recovery_credits", [])
                                            if item["status"] == "available"), None)
                    if recovery_credit is None:
                        effective_limit = limits["max_attempts_per_task"] + len(task.get("infrastructure_recovery_credits", []))
                        raise ValueError(f"attempt limit reached for {task_id}: {effective_limit}")
                active = sum(node["status"] in {"进行中", "cancel_requested"} for node in state["tasks"])
                if active >= limits["max_parallel_tasks"]:
                    raise ValueError(f"parallel task limit reached: {limits['max_parallel_tasks']}")
                task["status"] = "进行中"
                task["attempts"] += 1
                task["blocker_reason"] = None
                task["dispatch_id"] = str(uuid.uuid4())
                task["attempt_protocol_version"] = ATTEMPT_PROTOCOL_VERSION
                task["attempt_id"] = str(uuid.uuid4())
                task["lease_epoch"] = task["attempts"]
                if recovery_credit is not None:
                    recovery_credit["status"] = "consumed"
                    recovery_credit["consumed_by_attempt_id"] = task["attempt_id"]
                    recovery_credit["consumed_lease_epoch"] = task["lease_epoch"]
                    recovery_credit["consumed_at"] = now()
                task["agent_id"] = None
                task["execution_backend"] = None
                task["thread_id"] = None
                task["turn_id"] = None
                add_event(state, executor=executor, action=args.command, task_id=task_id, result="accepted", from_status=before, to_status="进行中",
                          reason=f"attempt_id={task['attempt_id']} lease_epoch={task['lease_epoch']} dispatch_id={task['dispatch_id']}",
                          attempt_id=task["attempt_id"], lease_epoch=task["lease_epoch"])
                if recovery_credit is not None:
                    add_event(state, executor=executor, action="infra_recovery_credit_consumed", task_id=task_id,
                              result="accepted", reason=f"credit_id={recovery_credit['credit_id']} source_attempt_id={recovery_credit['source_attempt_id']}",
                              from_status=before, to_status="进行中", attempt_id=task["attempt_id"],
                              lease_epoch=task["lease_epoch"])
            elif args.command == "complete":
                allowed = {"进行中"} if not getattr(args, "reconcile", False) else {"unknown", "reconciling"}
                if before not in allowed:
                    raise ValueError(f"cannot complete from status {before}; allowed: {', '.join(sorted(allowed))}")
                if task.get("cancellation_requested"):
                    raise ValueError("completion is fenced by a persisted cancellation request")
                identity = validate_execution_identity(state, task, getattr(args, "execution_identity", None), require_linked=True)
                result, evidence = result_file(Path(args.result_file), task, Path(getattr(args, "run_dir", state_path.parent)))
                task["acceptance_result"] = {"passed": True, "verified_by": executor, "verified_at": now(),
                                              "result_file": str(Path(args.result_file).resolve()), "results": result["results"],
                                              "execution_identity": identity}
                task["artifact_paths"] = result.get("artifact_paths", task["artifact_paths"])
                task["status"] = "已完成"
                task["blocker_reason"] = None
                add_event(state, executor=executor, action="complete", task_id=task_id, result="accepted",
                          from_status=before, to_status="已完成", evidence=evidence,
                          attempt_id=identity["attempt_id"], lease_epoch=identity["lease_epoch"], agent_id=identity["agent_id"])
                refresh_readiness(state, executor)
            elif args.command == "block":
                if before not in {"就绪", "进行中", "返工中", "需用户输入"}:
                    raise ValueError(f"cannot block from status {before}")
                if not has_current_attempt_terminal_receipt(state, task):
                    raise ValueError("an attempt without a matching terminal Controller receipt cannot be blocked; use cancel/interrupt or resume/reconcile")
                reason = args.reason.strip()
                if not reason:
                    raise ValueError("block requires a non-empty reason")
                task["status"] = "阻塞"
                task["blocker_reason"] = reason
                add_event(state, executor=executor, action="block", task_id=task_id, result="accepted", reason=reason,
                          from_status=before, to_status="阻塞")
            elif args.command == "fail":
                if before not in {"就绪", "进行中", "返工中"}:
                    raise ValueError(f"cannot fail from status {before}")
                if task.get("cancellation_requested"):
                    raise ValueError("failure transition is fenced by a persisted cancellation request")
                identity = getattr(args, "execution_identity", None)
                if before == "进行中" and task.get("attempts", 0) > 0 and not task.get("agent_id"):
                    raise ValueError("an unlinked running attempt cannot be marked failed; resume/reconcile its native dispatch state first")
                if task.get("attempts", 0) > 0 and task.get("agent_id") is not None:
                    identity = validate_execution_identity(state, task, identity, require_linked=True)
                reason = args.reason.strip()
                if not reason:
                    raise ValueError("fail requires a non-empty reason")
                task["status"] = "失败"
                task["blocker_reason"] = reason
                add_event(state, executor=executor, action="fail", task_id=task_id, result="accepted", reason=reason,
                          from_status=before, to_status="失败",
                          attempt_id=identity.get("attempt_id") if identity else None,
                          lease_epoch=identity.get("lease_epoch") if identity else None,
                          agent_id=identity.get("agent_id") if identity else None)
            elif args.command == "rework":
                if before not in {"已完成", "阻塞", "失败", "需用户输入"}:
                    raise ValueError(f"cannot request rework from status {before}")
                if not has_current_attempt_terminal_receipt(state, task):
                    raise ValueError("current attempt has no matching terminal Controller receipt; reconcile before rework")
                reason = args.reason.strip()
                if not reason:
                    raise ValueError("rework requires a non-empty reason")
                active_descendants = sorted(node_id for node_id in descendants_of(state, task_id)
                                            if tasks[node_id]["status"] in {"进行中", "unknown", "reconciling"})
                if active_descendants:
                    raise ValueError(f"reconcile active downstream nodes before upstream rework: {active_descendants}")
                task["status"] = "返工中"
                task["acceptance_result"] = None
                task["blocker_reason"] = reason
                add_event(state, executor=executor, action="rework", task_id=task_id, result="accepted", reason=reason,
                          from_status=before, to_status="返工中")
                for descendant_id in sorted(descendants_of(state, task_id)):
                    dependent = tasks[descendant_id]
                    previous = dependent["status"]
                    if previous in {"进行中", "返工中", "就绪"}:
                        dependent["status"] = "阻塞"
                        dependent["blocker_reason"] = f"依赖任务 {task_id} 正在返工"
                    elif previous != "阻塞":
                        dependent["status"] = "等待依赖"
                        dependent["acceptance_result"] = None
                        dependent["blocker_reason"] = None
                    add_event(state, executor=executor, action="dependency_invalidated", task_id=descendant_id,
                              result="accepted", reason=f"upstream task {task_id} entered rework",
                              from_status=previous, to_status=dependent["status"])
            elif args.command == "agent-link":
                if before != "进行中":
                    raise ValueError("agent-link requires a claimed in-progress task")
                identity = validate_execution_identity(state, task, getattr(args, "execution_identity", None), require_linked=False)
                if task.get("agent_id") and task.get("agent_id") != identity["agent_id"]:
                    raise ValueError("agent-link cannot replace the agent already bound to this attempt")
                if task.get("agent_id") and execution_identity(state, task) != identity:
                    raise ValueError("agent-link identity conflicts with the existing attempt binding")
                task["agent_id"] = identity["agent_id"]
                task["execution_backend"] = identity["execution_backend"]
                task["thread_id"] = identity["thread_id"]
                task["turn_id"] = identity["turn_id"]
                add_event(state, executor=executor, action="agent_link", task_id=task_id, result="accepted",
                          reason=f"attempt_id={identity['attempt_id']} lease_epoch={identity['lease_epoch']} agent_id={identity['agent_id']}",
                          from_status=before, to_status=before, attempt_id=identity["attempt_id"], lease_epoch=identity["lease_epoch"])
            elif args.command == "review":
                if before not in {"进行中", "unknown", "reconciling", "已完成"}:
                    raise ValueError(f"cannot review from status {before}")
                identity = validate_execution_identity(state, task, getattr(args, "execution_identity", None), require_linked=True)
                reviewer_id = str(getattr(args, "reviewer_id", "")).strip()
                decision = getattr(args, "decision", "")
                evidence = getattr(args, "review_evidence", None)
                if not reviewer_id or reviewer_id == identity["agent_id"]:
                    raise ValueError("review requires an independent non-empty reviewer_id")
                if decision not in {"ACCEPTED", "NEEDS_REVISION", "REJECTED"}:
                    raise ValueError("review decision must be ACCEPTED, NEEDS_REVISION, or REJECTED")
                if not isinstance(evidence, list) or not evidence or any(not isinstance(item, str) or not item.strip() for item in evidence):
                    raise ValueError("review requires non-empty evidence references")
                receipt = {"run_id": state["run_id"], "node_id": task_id, "attempt_id": identity["attempt_id"],
                           "lease_epoch": identity["lease_epoch"], "dispatch_id": identity["dispatch_id"],
                           "agent_id": identity["agent_id"], "execution_backend": identity["execution_backend"],
                           "thread_id": identity["thread_id"], "turn_id": identity["turn_id"],
                           "reviewer_id": reviewer_id, "decision": decision, "evidence": evidence,
                           "reviewed_at": now(), "command_id": getattr(args, "command_id", None)}
                task.setdefault("review_receipts", []).append(receipt)
                add_event(state, executor=executor, action="review", task_id=task_id, result="accepted",
                          reason=f"attempt_id={identity['attempt_id']} decision={decision}",
                          from_status=before, to_status=before, attempt_id=identity["attempt_id"],
                          lease_epoch=identity["lease_epoch"], agent_id=identity["agent_id"], reviewer_id=reviewer_id)
            elif args.command == "retry":
                if before not in {"失败", "阻塞", "cancelled"}:
                    raise ValueError(f"cannot retry from status {before}")
                if not has_current_attempt_terminal_receipt(state, task):
                    raise ValueError("current attempt has no matching terminal Controller receipt; reconcile before retry")
                if before == "cancelled" and (task.get("attempts", 0) == 0 or not task.get("cancellation_evidence")):
                    raise ValueError("cancelled attempt requires confirmed termination evidence before retry")
                limits = workflow_limits(state.get("limits"))
                if task["attempts"] >= limits["max_attempts_per_task"]:
                    available = any(item["status"] == "available" for item in task.get("infrastructure_recovery_credits", []))
                    if not available:
                        effective_limit = limits["max_attempts_per_task"] + len(task.get("infrastructure_recovery_credits", []))
                        raise ValueError(f"attempt limit reached for {task_id}: {effective_limit}")
                reason = args.reason.strip()
                if not reason:
                    raise ValueError("retry requires a non-empty reason")
                task["status"] = "返工中"
                task["blocker_reason"] = reason
                task["acceptance_result"] = None
                add_event(state, executor=executor, action="retry", task_id=task_id, result="accepted", reason=reason,
                          from_status=before, to_status="返工中")
            elif args.command == "reconcile":
                blocked_attempt_reconcile = (before == "阻塞" and task.get("attempts", 0) > 0
                                             and not has_current_attempt_terminal_receipt(state, task))
                unbound_failed_attempt_reconcile = (before == "失败" and task.get("attempts", 0) > 0
                                                     and not has_current_attempt_terminal_receipt(state, task))
                if (before not in {"unknown", "reconciling"}
                        and not blocked_attempt_reconcile and not unbound_failed_attempt_reconcile):
                    raise ValueError(f"cannot reconcile from status {before}")
                outcome = getattr(args, "cancel_outcome", None)
                if outcome is not None:
                    if outcome in {"CANCELLED", "UNKNOWN"} and not task.get("cancellation_requested"):
                        raise ValueError("cancellation reconciliation requires a persisted cancellation request")
                    validate_execution_identity(state, task, getattr(args, "execution_identity", None), require_linked=True)
                task["status"] = "reconciling"
                add_event(state, executor=executor, action="reconcile_begin", task_id=task_id, result="accepted",
                          from_status=before, to_status="reconciling", reason=args.reason.strip() or None)
                if task.get("cancellation_requested") and outcome == "CANCELLED":
                    identity = validate_execution_identity(state, task, getattr(args, "execution_identity", None), require_linked=True)
                    evidence = getattr(args, "termination_evidence", None)
                    if not isinstance(evidence, list) or not evidence or any(not isinstance(x, str) or not x.strip() for x in evidence):
                        raise ValueError("CANCELLED reconciliation requires native termination evidence")
                    task["status"] = "cancelled"
                    task["cancellation_requested"] = False
                    task["cancellation_evidence"] = evidence
                    task["blocker_reason"] = args.reason.strip() or "对账确认原生 Agent 已终止"
                    add_event(state, executor=executor, action="reconcile_cancelled", task_id=task_id, result="accepted",
                              from_status="reconciling", to_status="cancelled", reason=task["blocker_reason"], evidence=evidence,
                              attempt_id=identity["attempt_id"], lease_epoch=identity["lease_epoch"], agent_id=identity["agent_id"])
                elif task.get("cancellation_requested") and outcome == "UNKNOWN":
                    task["status"] = "unknown"
                    task["blocker_reason"] = args.reason.strip() or "对账无法确认 Agent 终态"
                    add_event(state, executor=executor, action="reconcile_cancel_unknown", task_id=task_id, result="needs_user",
                              from_status="reconciling", to_status="unknown", reason=task["blocker_reason"])
                elif task.get("cancellation_requested") and getattr(args, "result_file", None):
                    raise ValueError("a cancellation-requested attempt cannot reconcile to completed")
                elif outcome == "FAILED":
                    if task.get("cancellation_requested"):
                        raise ValueError("a cancellation-requested attempt cannot reconcile to failure")
                    identity = validate_execution_identity(state, task, getattr(args, "execution_identity", None), require_linked=True)
                    failure_evidence = getattr(args, "failure_evidence", None)
                    if not isinstance(failure_evidence, dict) or set(failure_evidence) != {"path", "sha256"}:
                        raise ValueError("FAILED reconciliation requires attempt-bound infrastructure terminal evidence")
                    verified = verify_infrastructure_terminal_observation(
                        state, task, identity, failure_evidence["path"], failure_evidence["sha256"],
                        Path(getattr(args, "run_dir", state_path.parent)), allowed_statuses={"reconciling"},
                        require_controller_failure_receipt=False)
                    task["status"] = "失败"
                    task["blocker_reason"] = args.reason.strip() or f"核实原生 Agent 基础设施终止：{verified['failure_code']}"
                    add_event(state, executor=executor, action="reconcile_failed", task_id=task_id, result="accepted",
                              from_status="reconciling", to_status="失败", reason=task["blocker_reason"],
                              evidence=[f"path:{verified['evidence_path']}", f"sha256:{verified['evidence_sha256']}"],
                              attempt_id=identity["attempt_id"], lease_epoch=identity["lease_epoch"],
                              agent_id=identity["agent_id"])
                elif getattr(args, "result_file", None):
                    identity = validate_execution_identity(state, task, getattr(args, "execution_identity", None), require_linked=True)
                    result, evidence = result_file(Path(args.result_file), task, Path(getattr(args, "run_dir", state_path.parent)))
                    if task.get("stage") == "v42_source_lock":
                        termination_evidence = getattr(args, "termination_evidence", None)
                        if (not isinstance(termination_evidence, list) or not termination_evidence
                                or any(not isinstance(item, str) or not item.strip() for item in termination_evidence)):
                            raise ValueError("V4.2 source reconciliation requires native terminal evidence")
                        evidence.extend("native-terminal:" + item for item in termination_evidence)
                    task["acceptance_result"] = {"passed": True, "verified_by": executor, "verified_at": now(),
                                                  "result_file": str(Path(args.result_file).resolve()), "results": result["results"],
                                                  "execution_identity": identity}
                    task["artifact_paths"] = result.get("artifact_paths", task["artifact_paths"])
                    task["status"] = "已完成"
                    task["blocker_reason"] = None
                    add_event(state, executor=executor, action="reconcile_complete", task_id=task_id, result="accepted",
                              from_status="reconciling", to_status="已完成", evidence=evidence,
                              attempt_id=identity["attempt_id"], lease_epoch=identity["lease_epoch"], agent_id=identity["agent_id"])
                    refresh_readiness(state, executor)
                elif getattr(args, "retry_unstarted", False):
                    if task.get("agent_id"):
                        raise ValueError("an agent_id is recorded; inspect the native agent before authorizing retry")
                    task["status"] = "返工中"
                    task["blocker_reason"] = args.reason.strip() or "人工确认原 Agent 未执行"
                    add_event(state, executor=executor, action="reconcile_retry_authorized", task_id=task_id, result="accepted",
                              from_status="reconciling", to_status="返工中", reason=task["blocker_reason"])
                else:
                    task["status"] = "unknown"
                    task["blocker_reason"] = args.reason.strip() or "缺少足够证据；等待人工核对"
                    add_event(state, executor=executor, action="reconcile_inconclusive", task_id=task_id, result="needs_user",
                              from_status="reconciling", to_status="unknown", reason=task["blocker_reason"])
            else:
                raise ValueError(f"unsupported mutation: {args.command}")
            record_controller_receipt(state, args, executor, task_id)
            write_state(state_path, state)
            return {"run_id": state["run_id"], "revision": state["revision"],
                    "plan_version": state.get("plan_version", 1), "task_id": task_id,
                    "status": task["status"], "attempts": task.get("attempts", 0),
                    "dispatch_id": task.get("dispatch_id"), "agent_id": task.get("agent_id"),
                    "attempt_protocol_version": task.get("attempt_protocol_version"),
                    "attempt_id": task.get("attempt_id"), "lease_epoch": task.get("lease_epoch"),
                    "execution_backend": task.get("execution_backend"), "thread_id": task.get("thread_id"),
                    "turn_id": task.get("turn_id"),
                    "updated_at": state["updated_at"]}
        except Exception as exc:
            state.clear()
            state.update(original_state)
            tasks = task_map(state)
            add_event(state, executor=executor, action=args.command, task_id=task_id, result="rejected", reason=str(exc),
                      from_status=tasks.get(task_id, {}).get("status"), to_status=None)
            command_id = getattr(args, "command_id", None)
            if command_id:
                event = state["execution_log"][-1]
                event["controller_command"] = {
                    "command_id": command_id,
                    "body_hash": getattr(args, "command_body_hash", None),
                    "receipt": {"error": str(exc), "command_id": command_id,
                                "run_id": state["run_id"], "revision": state["revision"] + 1},
                }
            try:
                write_state(state_path, state)
            except Exception as write_exc:
                raise RuntimeError(f"operation rejected: {exc}; rejection could not be persisted: {write_exc}") from exc
            raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(
        "Legacy workflow-state compatibility CLI. Registered V5 isolated runs must be mutated "
        "through the authenticated Controller."
    ))
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="initialize a run from a JSON plan")
    init.add_argument("--plan", required=True); init.add_argument("--state", required=True); init.add_argument("--executor", required=True)
    plan_cmd = sub.add_parser("plan", help="initialize a new run from a JSON plan")
    plan_cmd.add_argument("--plan", required=True); plan_cmd.add_argument("--state", required=True); plan_cmd.add_argument("--executor", required=True)
    validate_cmd = sub.add_parser("validate", help="validate a JSON plan without writing state")
    validate_cmd.add_argument("--plan", required=True)
    patch = sub.add_parser("patch-plan", help="add nodes or edit only never-started nodes")
    patch.add_argument("--state", required=True); patch.add_argument("--plan", required=True)
    patch.add_argument("--executor", required=True); patch.add_argument("--expected-revision", type=int, required=True)
    for name in ("status", "ready", "next"):
        cmd = sub.add_parser(name); cmd.add_argument("--state", required=True)
    for name in ("verify-deps", "start", "claim", "complete", "block", "fail", "rework", "retry", "agent-link", "review", "resume", "reconcile", "cancel", "set-checkpoint"):
        cmd = sub.add_parser(name); cmd.add_argument("--state", required=True); cmd.add_argument("--executor", required=True)
        cmd.add_argument("--expected-revision", type=int, required=True)
        if name not in {"verify-deps", "resume", "set-checkpoint"}: cmd.add_argument("--task-id", required=True)
        elif name == "verify-deps": cmd.add_argument("--task-id")
        if name == "complete": cmd.add_argument("--result-file", required=True)
        if name in {"complete", "agent-link", "review"}: cmd.add_argument("--execution-identity-json", required=True)
        if name == "fail": cmd.add_argument("--execution-identity-json")
        if name in {"block", "fail", "rework", "retry"}: cmd.add_argument("--reason", required=True)
        if name == "review":
            cmd.add_argument("--reviewer-id", required=True); cmd.add_argument("--decision", required=True)
            cmd.add_argument("--evidence", action="append", required=True)
        if name == "resume": cmd.add_argument("--run-id")
        if name == "reconcile":
            cmd.add_argument("--result-file"); cmd.add_argument("--reason", default="")
            cmd.add_argument("--retry-unstarted", action="store_true")
            cmd.add_argument("--execution-identity-json")
            cmd.add_argument("--cancel-outcome", choices=["CANCELLED", "UNKNOWN", "FAILED"])
            cmd.add_argument("--termination-evidence", action="append")
            cmd.add_argument("--failure-evidence-json")
        if name == "cancel":
            cmd.add_argument("--reason", required=True); cmd.add_argument("--execution-identity-json")
            cmd.add_argument("--cancel-outcome", choices=["CANCELLED", "UNKNOWN"])
            cmd.add_argument("--termination-evidence", action="append")
        if name == "set-checkpoint": cmd.add_argument("--summary", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if getattr(args, "execution_identity_json", None):
            args.execution_identity = json.loads(args.execution_identity_json)
        else:
            args.execution_identity = None
        if getattr(args, "failure_evidence_json", None):
            args.failure_evidence = json.loads(args.failure_evidence_json)
        else:
            args.failure_evidence = None
        args.review_evidence = getattr(args, "evidence", None)
        if args.command in {"init", "plan"}:
            state = initialize(Path(args.plan), Path(args.state), args.executor)
            emit({"run_id": state["run_id"], "state": str(Path(args.state).resolve()), "tasks": len(state["tasks"])})
        elif args.command == "validate":
            plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
            validate_plan(plan)
            emit({"valid": True, "tasks": len(plan["tasks"]), "limits": workflow_limits(plan.get("limits"))})
        elif args.command in {"status", "ready", "next"}:
            state = read_state(Path(args.state))
            if args.command == "status":
                emit(state)
            else:
                limits = workflow_limits(state.get("limits"))
                candidates = [task["task_id"] for task in state["tasks"]
                              if task["status"] in {"就绪", "返工中"} and dependency_report(state, task)["passed"]]
                active = sum(task["status"] in {"进行中", "cancel_requested"} for task in state["tasks"])
                slots = max(0, limits["max_parallel_tasks"] - active)
                uncertain = any(task["status"] in {"unknown", "reconciling", "cancel_requested"} for task in state["tasks"])
                has_active = any(task["status"] in {"进行中", "cancel_requested"} for task in state["tasks"])
                result = {"run_id": state["run_id"], "revision": state["revision"],
                      "plan_version": state.get("plan_version", 1), "limits": limits,
                      "ready_tasks": [] if uncertain else candidates[:slots], "queued_tasks": candidates if uncertain else candidates[slots:],
                      "active_tasks": [{"task_id": task["task_id"], "status": task["status"], "agent_id": task.get("agent_id")}
                                       for task in state["tasks"] if task["status"] in {"进行中", "cancel_requested", "unknown", "reconciling"}],
                      "available_parallel_slots": slots,
                      "action": "reconcile" if uncertain else ("dispatch" if candidates[:slots]
                                else ("wait_for_agents" if has_active else "await_or_finish")),
                      "checkpoint": state.get("checkpoint")}
                emit(result)
        else:
            if args.command == "resume" and args.run_id:
                state = read_state(Path(args.state))
                if state["run_id"] != args.run_id:
                    raise ValueError(f"run_id mismatch: requested {args.run_id}, found {state['run_id']}")
            emit(mutate(Path(args.state), args))
        return 0
    except Exception as exc:
        emit({"error": type(exc).__name__, "message": str(exc), "command": args.command}, stream=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
