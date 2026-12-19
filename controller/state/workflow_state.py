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
STATES = {"待执行", "等待依赖", "就绪", "进行中", "已完成", "阻塞", "返工中", "失败", "需用户输入", "unknown", "reconciling", "cancelled"}
DEFAULT_LIMITS = {"max_parallel_tasks": 1, "max_attempts_per_task": 2}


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
            if type(item) is not int or item < 1:
                raise ValueError(f"limits.{name} must be a positive integer")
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
        if task.get("status") not in STATES:
            raise ValueError(f"invalid status for {task['task_id']}: {task.get('status')!r}")
        if not isinstance(task.get("depends_on"), list):
            raise ValueError(f"depends_on must be a list for {task['task_id']}")
        unknown = [dep for dep in task["depends_on"] if dep not in by_id]
        if unknown:
            raise ValueError(f"unknown dependencies for {task['task_id']}: {unknown}")
    validate_graph({task["task_id"]: task["depends_on"] for task in state["tasks"]})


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


def dispatch_view(state: dict[str, Any]) -> dict[str, Any]:
    """Compute the advisory queue in plan order, indexing dependencies once."""
    tasks = state["tasks"]
    limits = workflow_limits(state.get("limits"))
    statuses = {task["task_id"]: task["status"] for task in tasks}
    uncertain = [key for key, status in statuses.items() if status in {"unknown", "reconciling"}]
    running = sum(status == "进行中" for status in statuses.values())
    slots = 0 if uncertain else max(0, limits["max_parallel_tasks"] - running)
    candidates, exhausted = [], []
    for task in tasks:
        if task["status"] not in {"就绪", "返工中"}:
            continue
        if not all(statuses[dep] == "已完成" for dep in task["depends_on"]):
            continue
        if task["attempts"] >= limits["max_attempts_per_task"]:
            exhausted.append(task["task_id"])
        else:
            candidates.append(task["task_id"])
    ready = candidates[:slots]
    action = "reconcile" if uncertain else ("dispatch" if ready else
             ("wait_for_agents" if running else "await_or_finish"))
    return {
        "limits": limits, "available_parallel_slots": slots, "action": action,
        "ready_tasks": ready, "queued_tasks": candidates[slots:],
        "exhausted_tasks": exhausted, "uncertain_tasks": uncertain,
        "active_tasks": [{"task_id": task["task_id"], "status": task["status"],
                          "agent_id": task.get("agent_id")} for task in tasks
                         if task["status"] in {"进行中", "unknown", "reconciling"}],
    }


def update_checkpoint(state: dict[str, Any]) -> None:
    """Keep a compact recovery summary beside the append-only event history."""
    tasks = state["tasks"]
    view = dispatch_view(state)
    prior_summary = state.get("checkpoint", {}).get("operator_summary") if isinstance(state.get("checkpoint"), dict) else None
    state["checkpoint"] = {
        "at": state.get("updated_at", now()), "run_id": state.get("run_id"),
        "revision": state.get("revision", 0) + 1,
        "objective": state.get("objective"),
        "plan_version": state.get("plan_version", 1),
        "completed": [task["task_id"] for task in tasks if task.get("status") == "已完成"],
        "pending": [task["task_id"] for task in tasks if task.get("status") not in {"已完成", "cancelled"}],
        "uncertain": view["uncertain_tasks"], "ready": view["ready_tasks"] + view["queued_tasks"],
        "exhausted": view["exhausted_tasks"],
        "failures": {task["task_id"]: {"status": task.get("status"), "reason": task.get("blocker_reason")}
                     for task in tasks if task.get("status") in {"失败", "阻塞", "需用户输入", "unknown", "reconciling"}},
        "artifacts": {task["task_id"]: task.get("artifact_paths", []) for task in tasks if task.get("artifact_paths")},
        "next_action": "await_user_or_finish" if view["action"] == "await_or_finish" else view["action"],
    }
    if prior_summary:
        state["checkpoint"]["operator_summary"] = prior_summary


def dependency_report(state: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    tasks = task_map(state)
    unmet = [dep for dep in task["depends_on"] if tasks[dep]["status"] != "已完成"]
    return {"task_id": task["task_id"], "dependencies": task["depends_on"], "unmet": unmet, "passed": not unmet}


def add_event(state: dict[str, Any], *, executor: str, action: str, task_id: str | None,
              result: str, reason: str | None = None, from_status: str | None = None,
              to_status: str | None = None, evidence: list[str] | None = None) -> None:
    state["execution_log"].append({
        "event_id": str(uuid.uuid4()), "at": now(), "executor": executor, "action": action,
        "task_id": task_id, "from_status": from_status, "to_status": to_status,
        "result": result, "reason": reason, "evidence": evidence or [],
    })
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
            "agent_id": None, "dispatch_id": None, "updated_at": stamp,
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


def result_file(path: Path, task: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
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
                if not evidence_path.is_absolute():
                    evidence_path = path.resolve().parent / evidence_path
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
        "updated_at": task.get("updated_at") if task else state.get("updated_at"),
        "command_id": command_id,
    }
    event["controller_command"] = {
        "command_id": command_id,
        "body_hash": getattr(args, "command_body_hash", None),
        "receipt": receipt,
    }


def mutate(state_path: Path, args: argparse.Namespace) -> dict[str, Any]:
    executor = args.executor
    with StateLock(state_path):
        state = read_state(state_path)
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
                        "agent_id": None, "dispatch_id": None, "updated_at": now(),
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
                if task["status"] not in {"待执行", "等待依赖", "就绪"} or task.get("attempts", 0) != 0:
                    raise ValueError("only never-started nodes can be cancelled")
                descendants = descendants_of(state, args.task_id)
                if descendants:
                    raise ValueError(f"cannot cancel a node with downstream dependents: {sorted(descendants)}")
                old = task["status"]
                task["status"] = "cancelled"
                task["blocker_reason"] = args.reason.strip()
                add_event(state, executor=executor, action="cancel", task_id=args.task_id, result="accepted",
                          reason=task["blocker_reason"], from_status=old, to_status="cancelled")
                record_controller_receipt(state, args, executor, task_id)
                write_state(state_path, state)
                return {"run_id": state["run_id"], "task_id": args.task_id, "status": "cancelled"}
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
                for node in state["tasks"]:
                    if node["status"] == "进行中":
                        old = node["status"]
                        node["status"] = "unknown"
                        node["blocker_reason"] = "会话恢复时需核对子 Agent 与产物；禁止盲目重派"
                        add_event(state, executor=executor, action="resume_uncertain", task_id=node["task_id"],
                                  result="reconciling_required", reason=node["blocker_reason"], from_status=old, to_status="unknown")
                uncertain = dispatch_view(state)["uncertain_tasks"]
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
            if args.command in {"start", "claim"}:
                if before not in {"就绪", "返工中"}:
                    raise ValueError(f"cannot start from status {before}; allowed: 就绪, 返工中")
                report = dependency_report(state, task)
                if not report["passed"]:
                    raise ValueError(f"dependencies are incomplete: {report['unmet']}")
                limits = workflow_limits(state.get("limits"))
                if task["attempts"] >= limits["max_attempts_per_task"]:
                    raise ValueError(f"attempt limit reached for {task_id}: {limits['max_attempts_per_task']}")
                view = dispatch_view(state)
                if view["uncertain_tasks"]:
                    raise ValueError(f"reconcile unresolved tasks before dispatch: {view['uncertain_tasks']}")
                if not view["available_parallel_slots"]:
                    raise ValueError(f"parallel task limit reached: {limits['max_parallel_tasks']}")
                task["status"] = "进行中"
                task["attempts"] += 1
                task["blocker_reason"] = None
                task["dispatch_id"] = str(uuid.uuid4())
                task["agent_id"] = None
                add_event(state, executor=executor, action=args.command, task_id=task_id, result="accepted", from_status=before, to_status="进行中",
                          reason=f"dispatch_id={task['dispatch_id']}")
            elif args.command == "complete":
                allowed = {"进行中"} if not getattr(args, "reconcile", False) else {"unknown", "reconciling"}
                if before not in allowed:
                    raise ValueError(f"cannot complete from status {before}; allowed: {', '.join(sorted(allowed))}")
                result, evidence = result_file(Path(args.result_file), task)
                task["acceptance_result"] = {"passed": True, "verified_by": executor, "verified_at": now(),
                                              "result_file": str(Path(args.result_file).resolve()), "results": result["results"]}
                task["artifact_paths"] = result.get("artifact_paths", task["artifact_paths"])
                task["status"] = "已完成"
                if getattr(args, "agent_id", None): task["agent_id"] = args.agent_id
                task["blocker_reason"] = None
                add_event(state, executor=executor, action="complete", task_id=task_id, result="accepted",
                          from_status=before, to_status="已完成", evidence=evidence)
                refresh_readiness(state, executor)
            elif args.command == "block":
                if before not in {"就绪", "进行中", "返工中", "需用户输入"}:
                    raise ValueError(f"cannot block from status {before}")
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
                reason = args.reason.strip()
                if not reason:
                    raise ValueError("fail requires a non-empty reason")
                task["status"] = "失败"
                task["blocker_reason"] = reason
                add_event(state, executor=executor, action="fail", task_id=task_id, result="accepted", reason=reason,
                          from_status=before, to_status="失败")
            elif args.command == "rework":
                if before not in {"已完成", "阻塞", "失败", "需用户输入"}:
                    raise ValueError(f"cannot request rework from status {before}")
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
                    # Re-open only work invalidated by this dependency. Keep explicit
                    # holds, failures, cancellations and pending user decisions intact.
                    if previous not in {"已完成", "就绪", "返工中"}:
                        continue
                    dependent["status"] = "等待依赖"
                    dependent["acceptance_result"] = None
                    dependent["blocker_reason"] = None
                    add_event(state, executor=executor, action="dependency_invalidated", task_id=descendant_id,
                              result="accepted", reason=f"upstream task {task_id} entered rework",
                              from_status=previous, to_status=dependent["status"])
            elif args.command == "agent-link":
                agent_id = args.agent_id.strip()
                if before != "进行中" or not agent_id:
                    raise ValueError("agent-link requires a claimed in-progress task and non-empty agent_id")
                task["agent_id"] = agent_id
                add_event(state, executor=executor, action="agent_link", task_id=task_id, result="accepted",
                          reason=f"agent_id={agent_id}", from_status=before, to_status=before)
            elif args.command == "retry":
                if before not in {"失败", "阻塞"}:
                    raise ValueError(f"cannot retry from status {before}")
                limits = workflow_limits(state.get("limits"))
                if task["attempts"] >= limits["max_attempts_per_task"]:
                    raise ValueError(f"attempt limit reached for {task_id}: {limits['max_attempts_per_task']}")
                reason = args.reason.strip()
                if not reason:
                    raise ValueError("retry requires a non-empty reason")
                task["status"] = "返工中"
                task["blocker_reason"] = reason
                task["acceptance_result"] = None
                add_event(state, executor=executor, action="retry", task_id=task_id, result="accepted", reason=reason,
                          from_status=before, to_status="返工中")
            elif args.command == "reconcile":
                if before not in {"unknown", "reconciling"}:
                    raise ValueError(f"cannot reconcile from status {before}")
                task["status"] = "reconciling"
                add_event(state, executor=executor, action="reconcile_begin", task_id=task_id, result="accepted",
                          from_status=before, to_status="reconciling", reason=args.reason.strip() or None)
                if getattr(args, "result_file", None):
                    result, evidence = result_file(Path(args.result_file), task)
                    task["acceptance_result"] = {"passed": True, "verified_by": executor, "verified_at": now(),
                                                  "result_file": str(Path(args.result_file).resolve()), "results": result["results"]}
                    task["artifact_paths"] = result.get("artifact_paths", task["artifact_paths"])
                    task["status"] = "已完成"
                    task["blocker_reason"] = None
                    add_event(state, executor=executor, action="reconcile_complete", task_id=task_id, result="accepted",
                              from_status="reconciling", to_status="已完成", evidence=evidence)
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
    parser = argparse.ArgumentParser(description="Read and mutate a learning workflow JSON state file.")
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
    for name in ("verify-deps", "start", "claim", "complete", "block", "fail", "rework", "retry", "agent-link", "resume", "reconcile", "cancel", "set-checkpoint"):
        cmd = sub.add_parser(name); cmd.add_argument("--state", required=True); cmd.add_argument("--executor", required=True)
        cmd.add_argument("--expected-revision", type=int, required=True)
        if name not in {"verify-deps", "resume", "set-checkpoint"}: cmd.add_argument("--task-id", required=True)
        elif name == "verify-deps": cmd.add_argument("--task-id")
        if name == "complete": cmd.add_argument("--result-file", required=True)
        if name == "complete": cmd.add_argument("--agent-id")
        if name in {"block", "fail", "rework", "retry"}: cmd.add_argument("--reason", required=True)
        if name == "agent-link": cmd.add_argument("--agent-id", required=True)
        if name == "resume": cmd.add_argument("--run-id")
        if name == "reconcile":
            cmd.add_argument("--result-file"); cmd.add_argument("--reason", default="")
            cmd.add_argument("--retry-unstarted", action="store_true")
        if name == "cancel": cmd.add_argument("--reason", required=True)
        if name == "set-checkpoint": cmd.add_argument("--summary", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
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
                result = {"run_id": state["run_id"], "revision": state["revision"],
                          "plan_version": state.get("plan_version", 1), **dispatch_view(state),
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
