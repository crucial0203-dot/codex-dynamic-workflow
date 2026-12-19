"""Durable dispatch protocol for the V5 controller and a native Agent host.

The Controller remains the authoritative run state owner. This module stores
an append-only execution overlay under the run directory and requires a real
host adapter to perform native Agent calls. No adapter is silently emulated.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol


EXECUTOR_SCHEMA = 1
TERMINAL = {"completed", "blocked", "failed", "cancelled", "recovery_required"}
TRANSITIONS: dict[str, set[str]] = {
    "planned": {"approved", "cancelled"},
    "approved": {"ready", "blocked", "cancelled", "recovery_required"},
    "ready": {"claimed", "blocked", "cancelled", "failed", "recovery_required"},
    "claimed": {"dispatch_pending", "failed", "blocked", "cancelled"},
    "dispatch_pending": {"spawning", "failed", "blocked", "recovery_required"},
    "spawning": {"spawned", "failed", "recovery_required"},
    "spawned": {"linked", "recovery_required", "failed"},
    "linked": {"running", "recovery_required", "failed"},
    "running": {"returned", "recovery_required", "failed", "cancelled"},
    "returned": {"validating", "recovery_required"},
    "validating": {"completed", "failed", "blocked", "recovery_required"},
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stable_key(run_id: str, plan_version: int, node_id: str, attempt: int) -> str:
    if not run_id or not node_id or plan_version < 1 or attempt < 1:
        raise ValueError("run_id/node_id are required and plan_version/attempt must be positive")
    return f"{run_id}:{plan_version}:{node_id}:{attempt}"


class NativeAgentAdapter(Protocol):
    """Host boundary. Implementations must wrap an actual native Agent API."""

    def capability(self) -> dict[str, Any]: ...
    def concurrency_limit(self) -> int: ...
    def spawn(self, contract: dict[str, Any]) -> dict[str, Any]: ...
    def wait(self, agent_id: str, timeout_seconds: float) -> dict[str, Any]: ...
    def inspect(self, agent_id: str) -> dict[str, Any]: ...
    def cancel(self, agent_id: str) -> dict[str, Any]: ...


class CapabilityUnavailable(RuntimeError):
    pass


class NoHostAdapter:
    """Default for local processes that cannot call the Codex tool host."""

    def capability(self) -> dict[str, Any]:
        return {
            "status": "capability_unavailable",
            "reason": "No native Agent host adapter is callable from this process",
            "call_surface": "conversation-layer collaboration tools are not a local Python/Node API",
        }

    def concurrency_limit(self) -> int:
        raise CapabilityUnavailable("native Agent capability_unavailable")

    def spawn(self, contract: dict[str, Any]) -> dict[str, Any]:
        raise CapabilityUnavailable("native Agent capability_unavailable")

    def wait(self, agent_id: str, timeout_seconds: float) -> dict[str, Any]:
        raise CapabilityUnavailable("native Agent capability_unavailable")

    def inspect(self, agent_id: str) -> dict[str, Any]:
        raise CapabilityUnavailable("native Agent capability_unavailable")

    def cancel(self, agent_id: str) -> dict[str, Any]:
        raise CapabilityUnavailable("native Agent capability_unavailable")


class DispatchJournal:
    """Hash-chained JSONL dispatch overlay with idempotent intent creation."""

    def __init__(self, run_dir: str | Path):
        self.run_dir = Path(run_dir).resolve()
        self.root = self.run_dir / "dispatch-executor"
        self.path = self.root / "events.jsonl"
        self._thread_lock = threading.RLock()
        self.root.mkdir(parents=True, exist_ok=True)

    def _read(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        rows = []
        prior = "0" * 64
        for line_no, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            row = json.loads(line)
            digest = row.pop("event_sha256", None)
            if row.get("previous_sha256") != prior:
                raise ValueError(f"dispatch journal chain broken at line {line_no}")
            expected = sha256_bytes(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
            if digest != expected:
                raise ValueError(f"dispatch journal hash mismatch at line {line_no}")
            row["event_sha256"] = digest
            prior = digest
            rows.append(row)
        return rows

    def records(self) -> dict[str, dict[str, Any]]:
        current: dict[str, dict[str, Any]] = {}
        for event in self._read():
            cid = event["correlation_id"]
            rec = current.setdefault(cid, {"correlation_id": cid, "idempotency_key": event["idempotency_key"]})
            if event["event"] == "intent_created":
                rec.update(event["data"])
            else:
                rec.update(event["data"])
            rec["state"] = event["state"]
            rec["last_event"] = event["event"]
            rec["updated_at"] = event["at"]
        return current

    def _append(self, *, correlation_id: str, key: str, event: str, state: str, data: dict[str, Any]) -> dict[str, Any]:
        with self._thread_lock:
            # A process-level exclusive file creation lock prevents two workers
            # from accepting the same idempotency key concurrently.
            lock = self.root / "journal.lock"
            fd = None
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.write(fd, f"pid={os.getpid()} at={utc_now()}\n".encode("utf-8"))
                os.fsync(fd)
            except FileExistsError as exc:
                raise RuntimeError("dispatch journal is busy; do not steal a possibly live lock") from exc
            try:
                rows = self._read()
                body = {
                    "schema_version": EXECUTOR_SCHEMA,
                    "sequence": len(rows) + 1,
                    "at": utc_now(),
                    "correlation_id": correlation_id,
                    "idempotency_key": key,
                    "event": event,
                    "state": state,
                    "previous_sha256": rows[-1]["event_sha256"] if rows else "0" * 64,
                    "data": data,
                }
                digest = sha256_bytes(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
                line = {**body, "event_sha256": digest}
                with self.path.open("a", encoding="utf-8", newline="\n") as out:
                    out.write(json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n")
                    out.flush()
                    os.fsync(out.fileno())
                return line
            finally:
                if fd is not None:
                    os.close(fd)
                try:
                    lock.unlink()
                except FileNotFoundError:
                    pass

    def create_intent(self, *, run_id: str, plan_version: int, node_id: str, attempt: int,
                      contract_sha256: str) -> dict[str, Any]:
        key = stable_key(run_id, plan_version, node_id, attempt)
        for record in self.records().values():
            if record.get("idempotency_key") == key:
                if record.get("contract_sha256") != contract_sha256:
                    raise ValueError("idempotency key already bound to different Agent contract")
                return record
        cid = str(uuid.uuid4())
        data = {"run_id": run_id, "plan_version": plan_version, "node_id": node_id,
                "attempt": attempt, "contract_sha256": contract_sha256, "created_at": utc_now()}
        self._append(correlation_id=cid, key=key, event="intent_created", state="planned", data=data)
        return self.records()[cid]

    def advance(self, correlation_id: str, new_state: str, *, event: str,
                data: dict[str, Any] | None = None) -> dict[str, Any]:
        current = self.records().get(correlation_id)
        if not current:
            raise KeyError(f"unknown correlation_id: {correlation_id}")
        old = current["state"]
        if new_state not in TRANSITIONS.get(old, set()):
            raise ValueError(f"invalid dispatch transition: {old} -> {new_state}")
        if new_state == "spawned" and not str((data or {}).get("agent_id", "")).strip():
            raise ValueError("spawned requires the real native Agent ID")
        if new_state == "linked" and not (data or {}).get("agent_link_receipt"):
            raise ValueError("linked requires the accepted Controller agent-link receipt")
        if new_state == "completed" and not all((data or {}).get(k) for k in ("artifact_path", "artifact_sha256", "main_review_path")):
            raise ValueError("completed requires verified artifact and independent main review locators")
        return self._append(correlation_id=correlation_id, key=current["idempotency_key"],
                            event=event, state=new_state, data=data or {})

    def recovery_candidates(self) -> list[dict[str, Any]]:
        return [r for r in self.records().values() if r["state"] in {"dispatch_pending", "spawning", "spawned", "linked", "running", "returned", "validating", "recovery_required"}]


@dataclass
class DispatchPorts:
    controller_view: Callable[[], dict[str, Any]]
    controller_claim: Callable[[str], dict[str, Any]]
    controller_agent_link: Callable[[str, str], dict[str, Any]]
    controller_complete: Callable[[str, dict[str, Any]], dict[str, Any]]


class DispatchExecutor:
    """Single node dispatch protocol; actual host integration is injected."""

    def __init__(self, run_dir: str | Path, ports: DispatchPorts,
                 native: NativeAgentAdapter | None = None):
        self.journal = DispatchJournal(run_dir)
        self.ports = ports
        self.native = native or NoHostAdapter()

    def capability(self) -> dict[str, Any]:
        try:
            result = self.native.capability()
            required = ("spawn", "wait", "inspect", "cancel")
            if result.get("status") != "available" or any(not callable(getattr(self.native, name, None)) for name in required):
                return {"status": "capability_unavailable", "reason": result.get("reason", "native adapter did not prove availability")}
            limit = self.native.concurrency_limit()
            if type(limit) is not int or limit < 1:
                return {"status": "capability_unavailable", "reason": "invalid native concurrency limit"}
            return {**result, "status": "available", "concurrency_limit": limit}
        except Exception as exc:
            return {"status": "capability_unavailable", "reason": type(exc).__name__}

    @staticmethod
    def validate_contract(contract: dict[str, Any], *, run_id: str, plan_version: int,
                          node_id: str, run_dir: str | Path) -> list[str]:
        required = {"contract_version", "package_id", "run_id", "plan_version", "assigned_role",
                    "objective", "question_ids", "input_sources", "input_hashes", "scope_in",
                    "scope_out", "dependencies", "required_evidence", "allowed_tools",
                    "acceptance_criteria", "deadline", "budget", "output_path", "status",
                    "unresolved_items"}
        issues = [f"missing:{key}" for key in sorted(required - set(contract))]
        if contract.get("contract_version") != "1.0":
            issues.append("contract_version_mismatch")
        if contract.get("run_id") != run_id or contract.get("plan_version") != plan_version:
            issues.append("run_or_plan_identity_mismatch")
        for key in ("package_id", "assigned_role", "objective"):
            if not isinstance(contract.get(key), str) or not contract[key].strip():
                issues.append(f"invalid:{key}")
        for key in ("question_ids", "input_sources", "scope_in", "required_evidence", "allowed_tools", "acceptance_criteria"):
            if not isinstance(contract.get(key), list) or not contract[key] or any(not isinstance(x, str) or not x.strip() for x in contract[key]):
                issues.append(f"invalid:{key}")
        for key in ("scope_out", "dependencies", "unresolved_items"):
            if not isinstance(contract.get(key), list) or any(not isinstance(x, str) for x in contract[key]):
                issues.append(f"invalid:{key}")
        if contract.get("status") not in {"planned", "ready"}:
            issues.append("contract_not_dispatchable")
        hashes = contract.get("input_hashes")
        if not isinstance(hashes, dict) or set(hashes) != set(contract.get("input_sources", [])):
            issues.append("input_hash_manifest_mismatch")
        else:
            for source, digest in hashes.items():
                path = Path(source)
                if not path.is_file():
                    issues.append(f"input_missing:{source}")
                elif sha256_bytes(path.read_bytes()) != digest:
                    issues.append(f"input_hash_mismatch:{source}")
        out = Path(str(contract.get("output_path", "")))
        root = Path(run_dir).resolve()
        if out.is_absolute() or ".." in out.parts or not str(out):
            issues.append("output_path_must_be_run_relative")
        else:
            try:
                (root / out).resolve().relative_to(root)
            except ValueError:
                issues.append("output_path_escapes_run")
        budget = contract.get("budget")
        if not isinstance(budget, dict) or not isinstance(budget.get("time_budget_minutes"), (int, float)) or budget.get("time_budget_minutes", 0) <= 0 or not str(budget.get("basis", "")).strip():
            issues.append("invalid:budget")
        deadline = contract.get("deadline")
        try:
            datetime.fromisoformat(str(deadline).replace("Z", "+00:00"))
        except ValueError:
            issues.append("invalid:deadline")
        return issues

    @staticmethod
    def ready_nodes(view: dict[str, Any], *, max_parallel: int, native_limit: int,
                    active_dispatches: int = 0) -> list[str]:
        """Return DAG-ready nodes, capped by both run and host concurrency."""
        if not view.get("ok") or type(max_parallel) is not int or max_parallel < 1:
            return []
        if type(native_limit) is not int or native_limit < 1:
            return []
        slots = min(max_parallel, native_limit) - max(0, active_dispatches)
        if slots <= 0:
            return []
        nodes = {node.get("id"): node for node in view.get("nodes", [])}
        ready = []
        for node in view.get("nodes", []):
            if node.get("rawStatus") not in {"就绪", "返工中"}:
                continue
            if all(nodes.get(dep, {}).get("rawStatus") == "已完成" for dep in node.get("dependsOn", [])):
                ready.append(node["id"])
        return ready[:slots]

    def dispatch(self, *, run_id: str, plan_version: int, node_id: str, attempt: int,
                 contract: dict[str, Any], timeout_seconds: float = 900) -> dict[str, Any]:
        capability = self.capability()
        if capability["status"] != "available":
            return {"status": "blocked", "reason": "capability_unavailable", "capability": capability}
        view = self.ports.controller_view()
        if not view.get("ok") or view.get("runId") != run_id or view.get("planVersion") != plan_version:
            return {"status": "blocked", "reason": "controller_identity_mismatch"}
        approval = view.get("approval", {})
        if (approval.get("status") != "consumed" or approval.get("run_id") != run_id
                or approval.get("plan_version") != plan_version
                or not approval.get("request_id") or not approval.get("plan_sha256")):
            return {"status": "blocked", "reason": "plan_approval_not_consumed"}
        node = next((x for x in view.get("nodes", []) if x.get("id") == node_id), None)
        if not node or node.get("rawStatus") != "就绪":
            return {"status": "blocked", "reason": "node_not_ready"}
        contract_issues = self.validate_contract(contract, run_id=run_id, plan_version=plan_version,
                                                 node_id=node_id, run_dir=self.journal.run_dir)
        if contract_issues:
            return {"status": "blocked", "reason": "agent_contract_invalid", "issues": contract_issues}
        unmet = [dep for dep in node.get("dependsOn", []) if not any(n.get("id") == dep and n.get("rawStatus") == "已完成" for n in view.get("nodes", []))]
        if unmet:
            return {"status": "blocked", "reason": "dependencies_unmet", "dependencies": unmet}
        contract_bytes = json.dumps(contract, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        intent = self.journal.create_intent(run_id=run_id, plan_version=plan_version, node_id=node_id,
                                            attempt=attempt, contract_sha256=sha256_bytes(contract_bytes))
        cid = intent["correlation_id"]
        try:
            if intent["state"] == "planned":
                self.journal.advance(cid, "approved", event="approval_verified", data={"approval_identity": {"run_id": run_id, "plan_version": plan_version}})
                self.journal.advance(cid, "ready", event="dependencies_verified")
            elif intent["state"] == "approved":
                self.journal.advance(cid, "ready", event="dependencies_reverified")
            elif intent["state"] not in {"ready", "approved"}:
                return {"status": "recovery_required", "reason": "existing_dispatch_must_be_reconciled", "correlation_id": cid}
            claimed = self.ports.controller_claim(node_id)
            claim_receipt = claimed.get("controller_receipt", {})
            dispatch_id = claimed.get("dispatch_id") or claim_receipt.get("dispatch_id")
            if not claimed.get("accepted_view"):
                self.journal.advance(cid, "blocked", event="claim_rejected", data={"claim_receipt": claimed})
                return {"status": "blocked", "reason": "claim_not_accepted", "correlation_id": cid}
            if not dispatch_id:
                self.journal.advance(cid, "recovery_required", event="claim_receipt_incomplete", data={"claim_receipt": claimed})
                return {"status": "recovery_required", "reason": "claim_receipt_incomplete", "correlation_id": cid}
            if (claim_receipt.get("run_id") != run_id or claim_receipt.get("plan_version") != plan_version
                    or claim_receipt.get("status") not in {"进行中", "running"}):
                self.journal.advance(cid, "recovery_required", event="claim_identity_mismatch", data={"claim_receipt": claimed})
                return {"status": "recovery_required", "reason": "claim_identity_mismatch", "correlation_id": cid}
            self.journal.advance(cid, "claimed", event="claim_accepted", data={"dispatch_id": dispatch_id, "claim_receipt": claimed})
            self.journal.advance(cid, "dispatch_pending", event="dispatch_intent_persisted")
            self.journal.advance(cid, "spawning", event="native_spawn_started")
            spawned = self.native.spawn(contract)
            agent_id = spawned.get("agent_id")
            if not isinstance(agent_id, str) or not agent_id.strip():
                self.journal.advance(cid, "recovery_required", event="spawn_outcome_ambiguous", data={"spawn_receipt": spawned})
                return {"status": "recovery_required", "reason": "spawn_outcome_ambiguous", "correlation_id": cid}
            self.journal.advance(cid, "spawned", event="native_agent_spawned", data={"agent_id": agent_id, "spawn_receipt": spawned})
            linked = self.ports.controller_agent_link(node_id, agent_id)
            linked_receipt = linked.get("controller_receipt", {})
            if (not linked.get("accepted_view") or linked_receipt.get("run_id") != run_id
                    or linked_receipt.get("plan_version") != plan_version
                    or linked_receipt.get("dispatch_id") != dispatch_id
                    or linked_receipt.get("agent_id") != agent_id):
                self.journal.advance(cid, "recovery_required", event="agent_link_failed", data={"agent_id": agent_id, "agent_link_receipt": linked})
                return {"status": "recovery_required", "reason": "agent_link_failed", "agent_id": agent_id, "correlation_id": cid}
            self.journal.advance(cid, "linked", event="agent_linked", data={"agent_link_receipt": linked})
            self.journal.advance(cid, "running", event="agent_running")
            returned = self.native.wait(agent_id, timeout_seconds)
            if returned.get("status") != "returned":
                self.journal.advance(cid, "recovery_required", event="agent_return_ambiguous", data={"return_receipt": returned})
                return {"status": "recovery_required", "reason": "agent_return_ambiguous", "agent_id": agent_id, "correlation_id": cid}
            artifact = Path(str(returned.get("artifact_path", ""))).resolve()
            if not artifact.is_file():
                self.journal.advance(cid, "recovery_required", event="artifact_missing", data={"agent_id": agent_id, "return_receipt": returned})
                return {"status": "recovery_required", "reason": "artifact_missing", "agent_id": agent_id, "correlation_id": cid}
            try:
                artifact.relative_to(self.journal.run_dir)
            except ValueError:
                self.journal.advance(cid, "recovery_required", event="artifact_outside_run", data={"agent_id": agent_id, "artifact_path": str(artifact)})
                return {"status": "recovery_required", "reason": "artifact_outside_run", "agent_id": agent_id, "correlation_id": cid}
            artifact_hash = sha256_bytes(artifact.read_bytes())
            if returned.get("artifact_sha256") != artifact_hash:
                self.journal.advance(cid, "recovery_required", event="artifact_hash_mismatch", data={"agent_id": agent_id, "artifact_path": str(artifact)})
                return {"status": "recovery_required", "reason": "artifact_hash_mismatch", "agent_id": agent_id, "correlation_id": cid}
            self.journal.advance(cid, "returned", event="agent_returned", data={"agent_id": agent_id, "artifact_path": str(artifact), "artifact_sha256": artifact_hash})
            self.journal.advance(cid, "validating", event="main_review_started")
            # The caller must run substantive review and provide the separate
            # review artifact. A successful Agent response never auto-completes.
            return {"status": "returned", "correlation_id": cid, "dispatch_id": dispatch_id,
                    "agent_id": agent_id, "artifact_path": str(artifact), "artifact_sha256": artifact_hash,
                    "review_required": True}
        except CapabilityUnavailable as exc:
            current = self.journal.records()[cid]["state"]
            if "recovery_required" in TRANSITIONS.get(current, set()):
                self.journal.advance(cid, "recovery_required", event="capability_lost", data={"error": str(exc)})
            return {"status": "recovery_required", "reason": "capability_lost", "correlation_id": cid}
        except Exception as exc:
            current = self.journal.records()[cid]["state"]
            target = "recovery_required" if current in {"approved", "ready", "claimed", "dispatch_pending", "spawning", "spawned", "linked", "running", "returned", "validating"} else "failed"
            if target in TRANSITIONS.get(current, set()):
                self.journal.advance(cid, target, event="execution_error", data={"error_type": type(exc).__name__})
            return {"status": target, "reason": type(exc).__name__, "correlation_id": cid}

    def run_until_blocked(self, *, contracts: dict[str, dict[str, Any]],
                          review: Callable[[dict[str, Any]], dict[str, Any]],
                          max_parallel: int, timeout_seconds: float = 900) -> dict[str, Any]:
        """Drive ready DAG waves until all tasks finish or evidence/resource blocks.

        The host adapter's concurrency limit and the approved V5 plan limit are
        both enforced. Review is mandatory and must return a real review file,
        a boolean `passed`, and Controller completion result data.
        """
        capability = self.capability()
        if capability["status"] != "available":
            return {"status": "blocked", "reason": "capability_unavailable", "capability": capability, "results": []}
        if type(max_parallel) is not int or max_parallel < 1:
            return {"status": "blocked", "reason": "invalid_max_parallel", "results": []}
        results: list[dict[str, Any]] = []
        limit = min(max_parallel, capability["concurrency_limit"])
        output_paths = [str(contract.get("output_path", "")).casefold() for contract in contracts.values()]
        if len(output_paths) != len(set(output_paths)):
            return {"status": "blocked", "reason": "agent_output_path_collision", "results": []}
        while True:
            view = self.ports.controller_view()
            if not view.get("ok"):
                return {"status": "blocked", "reason": "controller_view_unavailable", "results": results}
            active = sum(n.get("rawStatus") == "进行中" for n in view.get("nodes", []))
            ready = self.ready_nodes(view, max_parallel=limit, native_limit=capability["concurrency_limit"], active_dispatches=active)
            if not ready:
                statuses = [n.get("rawStatus") for n in view.get("nodes", [])]
                terminal = all(s in {"已完成", "cancelled"} for s in statuses)
                return {"status": "completed" if terminal else "blocked",
                        "reason": "all_nodes_completed" if terminal else "no_ready_node_or_reconciliation_required",
                        "results": results}
            missing = [task_id for task_id in ready if task_id not in contracts]
            if missing:
                return {"status": "blocked", "reason": "missing_work_package_contract", "nodes": missing, "results": results}
            with ThreadPoolExecutor(max_workers=min(limit, len(ready))) as pool:
                futures = {
                    pool.submit(self.dispatch, run_id=view["runId"], plan_version=view["planVersion"],
                                node_id=task_id, attempt=int(next(n for n in view["nodes"] if n["id"] == task_id).get("attempts", 0)) + 1,
                                contract=contracts[task_id], timeout_seconds=timeout_seconds): task_id
                    for task_id in ready
                }
                wave = []
                for future in as_completed(futures):
                    task_id = futures[future]
                    try:
                        dispatched = future.result()
                    except Exception as exc:
                        dispatched = {"status": "failed", "reason": type(exc).__name__}
                    if dispatched.get("status") == "returned":
                        try:
                            review_result = review(dispatched)
                            accepted = self.accept_review(dispatched["correlation_id"],
                                                          review_path=review_result.get("review_path", ""),
                                                          review_passed=review_result.get("passed") is True,
                                                          result=review_result.get("controller_result", {}))
                            dispatched["review_result"] = accepted
                            dispatched["status"] = accepted.get("status")
                        except Exception as exc:
                            current = self.journal.records().get(dispatched["correlation_id"], {})
                            if current.get("state") == "validating":
                                self.journal.advance(dispatched["correlation_id"], "recovery_required",
                                                     event="review_execution_failed", data={"error_type": type(exc).__name__})
                            dispatched = {**dispatched, "status": "recovery_required", "reason": "review_execution_failed"}
                    dispatched["node_id"] = task_id
                    wave.append(dispatched)
                results.extend(wave)
            if any(row.get("status") in {"blocked", "failed", "recovery_required"} for row in results[-len(ready):]):
                return {"status": "blocked", "reason": "wave_contains_unresolved_dispatch", "results": results}

    def accept_review(self, correlation_id: str, *, review_path: str | Path,
                      review_passed: bool, result: dict[str, Any]) -> dict[str, Any]:
        """Complete only after a distinct, existing main-Agent review artifact."""
        record = self.journal.records().get(correlation_id)
        if not record or record.get("state") != "validating":
            return {"status": "blocked", "reason": "dispatch_not_awaiting_review"}
        review = Path(review_path).resolve()
        if not review.is_file():
            self.journal.advance(correlation_id, "blocked", event="review_artifact_missing", data={"review_path": str(review)})
            return {"status": "blocked", "reason": "review_artifact_missing"}
        artifact = Path(record.get("artifact_path", "")).resolve()
        if review == artifact:
            self.journal.advance(correlation_id, "blocked", event="review_not_independent_artifact", data={"review_path": str(review)})
            return {"status": "blocked", "reason": "review_reuses_agent_artifact"}
        if not review_passed:
            self.journal.advance(correlation_id, "failed", event="main_review_rejected", data={"review_path": str(review), "review_sha256": sha256_bytes(review.read_bytes())})
            return {"status": "failed", "reason": "main_review_rejected"}
        artifact = Path(record.get("artifact_path", ""))
        if not artifact.is_file() or sha256_bytes(artifact.read_bytes()) != record.get("artifact_sha256"):
            self.journal.advance(correlation_id, "recovery_required", event="artifact_changed_after_return", data={"artifact_path": str(artifact)})
            return {"status": "recovery_required", "reason": "artifact_changed_after_return"}
        artifact_path = str(artifact.resolve())
        result_artifacts = result.get("artifact_paths", []) if isinstance(result, dict) else []
        resolved_artifacts = set()
        for item in result_artifacts if isinstance(result_artifacts, list) else []:
            candidate = Path(str(item))
            if not candidate.is_absolute():
                candidate = self.journal.run_dir / candidate
            resolved_artifacts.add(str(candidate.resolve()))
        if result.get("task_id") != record.get("node_id") or artifact_path not in resolved_artifacts:
            self.journal.advance(correlation_id, "blocked", event="controller_result_missing_verified_artifact", data={"task_id": result.get("task_id") if isinstance(result, dict) else None})
            return {"status": "blocked", "reason": "controller_result_missing_verified_artifact"}
        complete_receipt = self.ports.controller_complete(record["node_id"], result)
        committed = complete_receipt.get("controller_receipt", {})
        if (not complete_receipt.get("accepted_view") or committed.get("run_id") != record.get("run_id")
                or committed.get("plan_version") != record.get("plan_version")
                or committed.get("dispatch_id") != record.get("dispatch_id")
                or committed.get("agent_id") != record.get("agent_id")
                or committed.get("status") not in {"已完成", "completed"}):
            self.journal.advance(correlation_id, "recovery_required", event="controller_complete_failed", data={"complete_receipt": complete_receipt})
            return {"status": "recovery_required", "reason": "controller_complete_failed"}
        self.journal.advance(correlation_id, "completed", event="quality_accepted_and_controller_completed", data={
            "artifact_path": str(artifact), "artifact_sha256": record["artifact_sha256"],
            "main_review_path": str(review), "main_review_sha256": sha256_bytes(review.read_bytes()),
            "complete_receipt": complete_receipt,
        })
        return {"status": "completed", "correlation_id": correlation_id, "complete_receipt": complete_receipt}


def main(argv: list[str] | None = None) -> int:
    """Auditable CLI for capability probe and durable host-orchestrated journal steps."""
    import argparse
    parser = argparse.ArgumentParser(description="V5 native Agent dispatch overlay; never starts a host Agent itself")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("probe", help="report whether this process has a callable native host adapter")
    show = sub.add_parser("show", help="read and validate the per-run dispatch journal")
    show.add_argument("--run-dir", required=True)
    intent = sub.add_parser("intent", help="durably create or retrieve an idempotent dispatch intent")
    intent.add_argument("--run-dir", required=True)
    intent.add_argument("--run-id", required=True)
    intent.add_argument("--plan-version", required=True, type=int)
    intent.add_argument("--node-id", required=True)
    intent.add_argument("--attempt", required=True, type=int)
    intent.add_argument("--contract-file", required=True, type=Path)
    advance = sub.add_parser("advance", help="append one validated dispatch-overlay state event")
    advance.add_argument("--run-dir", required=True)
    advance.add_argument("--correlation-id", required=True)
    advance.add_argument("--state", required=True, choices=sorted({s for values in TRANSITIONS.values() for s in values}))
    advance.add_argument("--event", required=True)
    advance.add_argument("--data-file", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "probe":
            print(json.dumps(NoHostAdapter().capability(), ensure_ascii=False, indent=2))
            return 0
        journal = DispatchJournal(args.run_dir)
        if args.command == "show":
            print(json.dumps({"status": "journal_valid", "records": list(journal.records().values()),
                              "recovery_candidates": journal.recovery_candidates()}, ensure_ascii=False, indent=2))
            return 0
        if args.command == "intent":
            contract = json.loads(args.contract_file.read_text(encoding="utf-8-sig"))
            encoded = json.dumps(contract, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            result = journal.create_intent(run_id=args.run_id, plan_version=args.plan_version,
                                           node_id=args.node_id, attempt=args.attempt,
                                           contract_sha256=sha256_bytes(encoded))
        else:
            data = json.loads(args.data_file.read_text(encoding="utf-8-sig")) if args.data_file else {}
            if not isinstance(data, dict):
                raise ValueError("event data must be a JSON object")
            result = journal.advance(args.correlation_id, args.state, event=args.event, data=data)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "blocked", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
