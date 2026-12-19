from __future__ import annotations

import argparse
import contextlib
import ctypes
import errno
import hashlib
import importlib.util
import json
import mimetypes
import os
import queue
import secrets
import socket
import sqlite3
import sys
import threading
import time
import traceback
import urllib.parse
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
HELPER_PATH = ROOT / "controller" / "state" / "workflow_state.py"
SNAPSHOT_PATH = ROOT / "controller" / "snapshots" / "snapshot_channel.py"
V42_ADMISSION_PATH = ROOT / "controller" / "v42_admission.py"
V42_PLAN_CHECKS_PATH = ROOT / "scripts" / "v42_plan_checks.py"
V42_GATE_PATHS = {
    "dispatch_gate": ROOT / "scripts" / "v42_dispatch_gate.py",
    "source_evidence": ROOT / "scripts" / "v42_source_evidence.py",
    "answer_evidence": ROOT / "scripts" / "v42_answer_evidence.py",
    "version_binding": ROOT / "scripts" / "v42_version_binding.py",
    "prebuild_assemble": ROOT / "scripts" / "v42_prebuild_assemble.py",
    "argumentation_review": ROOT / "scripts" / "v42_argumentation_review.py",
    "repair_handoff": ROOT / "scripts" / "v42_repair_handoff.py",
}
PLAN = ROOT / "controller" / "demo-plan.json"
ALLOWED_ACTIONS = {"verify-deps", "start", "claim", "complete", "block", "fail", "rework", "retry", "agent-link", "review", "resume", "reconcile", "cancel", "set-checkpoint", "patch-plan", "grant-infra-recovery"}
COMMAND_FIELDS = {"schema_version", "command_id", "run_id", "plan_version", "task_id", "action", "expected_revision", "issued_at", "data"}


class PrecommitRevisionConflict(ValueError):
    """The serialized worker rejected an obsolete revision before mutation."""


def _is_precommit_revision_rejection(raw: str | None) -> bool:
    try:
        parsed = json.loads(raw) if raw else None
    except (ValueError, TypeError):
        return False
    return isinstance(parsed, dict) and parsed.get("precommit_revision_conflict") is True


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"module unavailable: {name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


helper = load_module(HELPER_PATH, "v5_isolated_workflow_state")
snapshot = load_module(SNAPSHOT_PATH, "v5_snapshot_channel")
v42_admission = load_module(V42_ADMISSION_PATH, "v5_server_v42_admission")


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# Captured at process import so /view reports the code loaded by this process,
# not merely the current files on disk after a later edit.
RUNTIME_BUILD_FINGERPRINT = {
    "service_sha256": _file_sha256(Path(__file__).resolve()),
    "workflow_state_sha256": _file_sha256(HELPER_PATH.resolve()),
    "v42_admission_sha256": _file_sha256(V42_ADMISSION_PATH.resolve()),
    "v42_plan_checks_sha256": _file_sha256(V42_PLAN_CHECKS_PATH.resolve()),
    "v42_gate_files_sha256": {key: _file_sha256(path.resolve()) for key, path in V42_GATE_PATHS.items()},
}


def current_source_fingerprint() -> dict[str, Any]:
    """Hash the current files so the launcher can detect a stale loaded process."""
    return {
        "service_sha256": _file_sha256(Path(__file__).resolve()),
        "workflow_state_sha256": _file_sha256(HELPER_PATH.resolve()),
        "v42_admission_sha256": _file_sha256(V42_ADMISSION_PATH.resolve()),
        "v42_plan_checks_sha256": _file_sha256(V42_PLAN_CHECKS_PATH.resolve()),
        "v42_gate_files_sha256": {key: _file_sha256(path.resolve()) for key, path in V42_GATE_PATHS.items()},
    }


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def run_mutex_key(run_dir: Path) -> str:
    identity = os.path.normcase(str(run_dir.resolve())).encode("utf-8")
    return "Local\\CodexDynamicWorkflowV5-" + hashlib.sha256(identity).hexdigest()[:40]


class RunMutex:
    """Per-run process mutex; Windows kernel releases ownership on process exit."""

    def __init__(self, run_dir: Path):
        self.name = run_mutex_key(run_dir)
        self.handle = None
        self.abandoned = False

    def acquire(self) -> None:
        if os.name != "nt":
            raise RuntimeError("V5 controller currently requires Windows named mutex support")
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        self.handle = kernel32.CreateMutexW(None, False, self.name)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        result = kernel32.WaitForSingleObject(self.handle, 0)
        if result == 0x00000000:
            return
        if result == 0x00000080:
            self.abandoned = True
            return
        kernel32.CloseHandle(self.handle)
        self.handle = None
        if result == 0x00000102:
            raise RuntimeError("another V5 controller already owns this run")
        raise ctypes.WinError(ctypes.get_last_error())

    def release(self) -> None:
        if self.handle:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.ReleaseMutex(self.handle)
            kernel32.CloseHandle(self.handle)
            self.handle = None


class Controller:
    @staticmethod
    def _canonical_plan(state_or_plan: dict[str, Any]) -> dict[str, Any]:
        """Stable digest of the actual DAG fields, independent of task order."""
        return {
            "objective": state_or_plan["objective"],
            "limits": helper.workflow_limits(state_or_plan.get("limits")),
            "tasks": sorted(({
                "task_id": task["task_id"], "title": task.get("title", task["task_id"]),
                "stage": task.get("stage", ""), "role": task.get("role") or "",
                "detail": task.get("detail") or "", "depends_on": task.get("depends_on", []),
                "acceptance_criteria": task["acceptance_criteria"],
            } for task in state_or_plan["tasks"]), key=lambda item: item["task_id"]),
        }

    @classmethod
    def _state_plan_digest(cls, state: dict[str, Any]) -> str:
        return hashlib.sha256(canonical_json(cls._canonical_plan(state))).hexdigest()

    def __init__(self, run_dir: Path, token: str, plan_path: Path | None = None):
        self.run_dir = run_dir.resolve()
        self.state_path = self.run_dir / "state.json"
        self.snapshot_dir = self.state_path.with_name(self.state_path.name + ".snapshots")
        self.meta_path = self.run_dir / "v5-run.json"
        self.db_path = self.run_dir / "controller-inbox.sqlite3"
        self.token = token
        self.plan_path = (plan_path or PLAN).resolve()
        try:
            self.plan_path.relative_to(ROOT.resolve())
        except ValueError as exc:
            raise ValueError("plan file must be inside the isolated V5 project") from exc
        if not self.plan_path.is_file():
            raise FileNotFoundError(f"plan file does not exist: {self.plan_path.name}")
        self.mutex = RunMutex(self.run_dir)
        self.queue: queue.Queue[tuple[dict[str, Any], threading.Event, dict[str, Any]]] = queue.Queue()
        self._pending_lock = threading.Lock()
        self._inflight: dict[str, tuple[threading.Event, dict[str, Any]]] = {}
        self.stop = threading.Event()
        self.snapshot_status = "not_published"
        self._fault_hook = None  # deterministic crash-window injection used only by tests
        self.run_id = ""
        self.authoritative_revision = 0
        self._db_lock = threading.Lock()
        # Preflight a new run before _init_db creates its directory and inbox.
        # A malformed plan must not leave durable files that look like a run.
        if not self.state_path.exists():
            initial_plan = json.loads(self.plan_path.read_text(encoding="utf-8"))
            helper.validate_plan(initial_plan)
            v42_admission.validate_new_plan(initial_plan)
        self._init_db()
        self._initialize_or_validate_run()
        self.run_id = helper.read_state(self.state_path)["run_id"]
        self._ensure_plan_approval()
        self._recover_inflight()
        payload = self.state_path.read_bytes()
        state = helper.read_state(self.state_path)
        self.run_id = state["run_id"]
        self.authoritative_revision = state["revision"]
        self.current_plan_version = state.get("plan_version", 1)
        self.approval_sync_error = None
        self._publish(payload, state["revision"])
        self.worker = threading.Thread(target=self._worker, name="v5-command-serial", daemon=True)
        self.worker.start()

    @contextlib.contextmanager
    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _init_db(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS commands (command_id TEXT PRIMARY KEY, body_hash TEXT NOT NULL, body_json TEXT NOT NULL, status TEXT NOT NULL, expected_revision INTEGER NOT NULL, result_json TEXT, received_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS interactions (request_id TEXT PRIMARY KEY, kind TEXT NOT NULL, outcome TEXT NOT NULL, payload_hash TEXT NOT NULL, created_at TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS plan_approvals (request_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, plan_version INTEGER NOT NULL, plan_sha256 TEXT NOT NULL, summary TEXT NOT NULL, status TEXT NOT NULL, decision_hash TEXT, decision_json TEXT, consume_json TEXT, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, updated_at TEXT NOT NULL)")

    def _initialize_or_validate_run(self) -> None:
        if self.state_path.exists():
            state = helper.read_state(self.state_path)
            if self.meta_path.exists():
                meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
                if meta.get("mode") == "isolated" and meta.get("run_id") == state.get("run_id"):
                    if not isinstance(meta.get("plan_sha256"), str):
                        raise RuntimeError("isolated run has no bound plan digest; refuse approval/dispatch")
                    plan_version = state.get("plan_version", 1)
                    if plan_version > 1:
                        # The approved plan digest identifies the submitted plan
                        # representation. State migration may preserve fields
                        # omitted by a patch (for example task detail), so a
                        # digest recomputed from the merged state is a different
                        # object and can strand an otherwise valid run on restart.
                        # Recover the exact digest from this run/version's durable
                        # Controller approval record, after validating its summary
                        # against the authoritative DAG identity.
                        with self._db() as db:
                            rows = db.execute(
                                "SELECT plan_sha256, summary FROM plan_approvals WHERE run_id=? AND plan_version=?",
                                (state["run_id"], plan_version),
                            ).fetchall()
                        if not rows:
                            patched = any(
                                event.get("action") == "patch_plan"
                                and event.get("result") == "accepted"
                                and (event.get("controller_command") or {}).get("receipt", {}).get("plan_version") == plan_version
                                for event in state.get("execution_log", [])
                            )
                            if not patched:
                                raise RuntimeError("current plan has no accepted patch receipt; refuse approval recovery")
                            # A crash may occur after the DAG commit but before
                            # the new approval row is inserted. Reconstruct only
                            # a pending request from the committed DAG. Dispatch
                            # remains blocked until a user approves and consumes it.
                            self.plan_sha256 = self._state_plan_digest(state)
                            return
                        if len(rows) != 1:
                            raise RuntimeError("current plan approval record is ambiguous; refuse recovery")
                        row = rows[0]
                        try:
                            summary = json.loads(row["summary"])
                        except (TypeError, json.JSONDecodeError) as exc:
                            raise RuntimeError("current plan approval summary is invalid; refuse recovery") from exc
                        task_ids = [task["task_id"] for task in state["tasks"]]
                        if (summary.get("plan_version") != plan_version
                                or summary.get("objective") != state.get("objective")
                                or summary.get("nodes") != task_ids):
                            raise RuntimeError("current plan approval summary does not match authoritative DAG; refuse recovery")
                        digest = row["plan_sha256"]
                        if (not isinstance(digest, str) or len(digest) != 64
                                or any(char not in "0123456789abcdef" for char in digest)):
                            raise RuntimeError("current plan approval digest is invalid; refuse recovery")
                        self.plan_sha256 = digest
                    else:
                        self.plan_sha256 = meta["plan_sha256"]
                    return
            if not self.meta_path.exists() and self._recover_pristine_unregistered_run(state):
                return
            # Do not attach controller mode to any pre-existing V4.1 run.
            raise RuntimeError("run folder contains a state file not marked as a V5 isolated run")
        state = helper.initialize(self.plan_path, self.state_path, "v5-controller")
        self.plan_sha256 = hashlib.sha256(self.plan_path.read_bytes()).hexdigest()
        self.meta_path.write_text(json.dumps({"mode": "isolated", "run_id": state["run_id"], "plan_sha256": self.plan_sha256, "created_at": utc_now()}, indent=2), encoding="utf-8")

    def _recover_pristine_unregistered_run(self, state: dict[str, Any]) -> bool:
        """Finish registration only after a crash between initial state and run metadata.

        This intentionally excludes any run with a command, approval, plan patch,
        claimed attempt, non-initial task state, or a plan/state identity mismatch.
        """
        if (state.get("revision") != 1 or state.get("plan_version") != 1
                or len(state.get("execution_log", [])) != 1
                or self.meta_path.exists()
                or (self.run_dir / "controller-process.json").exists()
                or (self.run_dir / "controller-startup-status.json").exists()):
            return False
        try:
            plan = json.loads(self.plan_path.read_text(encoding="utf-8-sig"))
            helper.validate_plan(plan)
            v42_admission.validate_new_plan(plan)
            helper.validate_state(state)
        except (OSError, ValueError, KeyError, TypeError):
            return False
        if canonical_json(self._canonical_plan(plan)) != canonical_json(self._canonical_plan(state)):
            return False
        event = state["execution_log"][0]
        if (event.get("action") != "initialize" or event.get("result") != "accepted"
                or event.get("reason") != str(self.plan_path)):
            return False
        for task in state["tasks"]:
            expected_status = "就绪" if not task.get("depends_on") else "等待依赖"
            if (task.get("status") != expected_status or task.get("attempts") != 0
                    or task.get("agent_id") is not None or task.get("dispatch_id") is not None
                    or task.get("attempt_id") is not None or task.get("lease_epoch") != 0
                    or task.get("artifact_paths") or task.get("review_receipts")
                    or task.get("infrastructure_recovery_credits")):
                return False
        with self._db() as db:
            for table in ("commands", "interactions", "plan_approvals"):
                if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    return False
        lock_path = self.state_path.with_name(self.state_path.name + ".lock")
        if lock_path.exists():
            try:
                contents = lock_path.read_text(encoding="utf-8")
                first = contents.splitlines()[0]
                if not first.startswith("pid="):
                    return False
                owner_pid = int(first[4:].split()[0])
            except (OSError, ValueError, IndexError):
                return False
            try:
                os.kill(owner_pid, 0)
            except OSError as exc:
                dead = (isinstance(exc, ProcessLookupError) or exc.errno == errno.ESRCH
                        or getattr(exc, "winerror", None) in {87, 1168})
                if not dead:
                    return False
            else:
                return False
            # Remove only the exact stale bootstrap lock after proving its PID is gone.
            try:
                if lock_path.read_text(encoding="utf-8") != contents:
                    return False
                os.unlink(lock_path)
            except OSError:
                return False
        self.plan_sha256 = hashlib.sha256(self.plan_path.read_bytes()).hexdigest()
        metadata = {"mode": "isolated", "run_id": state["run_id"],
                    "plan_sha256": self.plan_sha256, "created_at": utc_now(),
                    "recovered_initialization": True}
        temp_path = self.meta_path.with_suffix(".json.tmp")
        try:
            temp_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
            os.replace(temp_path, self.meta_path)
        except OSError:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            return False
        return True

    def _ensure_plan_approval(self) -> None:
        state = helper.read_state(self.state_path)
        with self._db() as db:
            old = db.execute("SELECT request_id FROM plan_approvals WHERE run_id=? AND plan_version=? AND plan_sha256=?", (state["run_id"], state.get("plan_version", 1), self.plan_sha256)).fetchone()
            if old:
                return
            conflicting = db.execute("SELECT request_id FROM plan_approvals WHERE run_id=? AND plan_version=?", (state["run_id"], state.get("plan_version", 1))).fetchone()
            if conflicting:
                raise RuntimeError("plan approval digest conflicts with the current authoritative plan")
            created = datetime.now(timezone.utc)
            expires = created.replace(microsecond=0) + __import__("datetime").timedelta(hours=24)
            ids = [task["task_id"] for task in state["tasks"]]
            summary = json.dumps({"objective": state["objective"], "nodes": ids, "plan_version": state.get("plan_version", 1)}, ensure_ascii=False, sort_keys=True)
            db.execute("INSERT INTO plan_approvals(request_id,run_id,plan_version,plan_sha256,summary,status,created_at,expires_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)", (str(uuid.uuid4()), state["run_id"], state.get("plan_version", 1), self.plan_sha256, summary, "pending", created.isoformat(), expires.isoformat(), created.isoformat()))

    @staticmethod
    def _assert_source_build_current() -> None:
        """Refuse lifecycle writes when this process has stale loaded code."""
        if RUNTIME_BUILD_FINGERPRINT != current_source_fingerprint():
            raise RuntimeError("Controller source build mismatch; lifecycle writes fail closed")

    def plan_approval(self) -> dict[str, Any]:
        with self._db() as db:
            row = db.execute("SELECT * FROM plan_approvals WHERE run_id=? ORDER BY plan_version DESC, created_at DESC LIMIT 1", (self.run_id,)).fetchone()
        if not row:
            return {"state": "unavailable", "status": "unavailable"}
        if row["plan_version"] != self.current_plan_version or row["plan_sha256"] != self.plan_sha256:
            return {"state": "unavailable", "status": "unavailable", "reason": "approval_request_not_published"}
        decision = json.loads(row["decision_json"]) if row["decision_json"] else None
        return {"label": "计划确认", "state": row["status"], "status": row["status"], "request_id": row["request_id"],
                "run_id": row["run_id"], "plan_version": row["plan_version"],
                "plan_sha256": row["plan_sha256"], "summary": json.loads(row["summary"]),
                "expires_at": row["expires_at"], "comment": (decision or {}).get("comment", "")}

    def submit_plan_decision(self, body: dict[str, Any]) -> dict[str, Any]:
        self._assert_source_build_current()
        required = {"request_id", "run_id", "plan_version", "plan_sha256", "outcome", "comment"}
        if set(body) != required or body["outcome"] not in {"approved", "rejected", "modified", "closed"} or not isinstance(body["comment"], str):
            raise ValueError("invalid plan decision schema")
        digest = hashlib.sha256(canonical_json(body)).hexdigest()
        with self._db() as db:
            row = db.execute("SELECT * FROM plan_approvals WHERE request_id=?", (body["request_id"],)).fetchone()
            if not row:
                raise ValueError("unknown plan approval request")
            if (body["run_id"], body["plan_version"], body["plan_sha256"]) != (row["run_id"], row["plan_version"], row["plan_sha256"]):
                raise ValueError("plan approval identity or digest mismatch")
            if row["plan_version"] != self._state().get("plan_version", 1) or row["plan_sha256"] != self.plan_sha256:
                raise ValueError("plan approval is obsolete")
            if row["decision_hash"]:
                if row["decision_hash"] != digest:
                    raise ValueError("request_id already used with a different decision")
                return json.loads(row["decision_json"])
            if datetime.fromisoformat(row["expires_at"]) <= datetime.now(timezone.utc):
                db.execute("UPDATE plan_approvals SET status='expired',updated_at=? WHERE request_id=?", (utc_now(), body["request_id"]))
                db.commit()
                raise ValueError("plan approval request expired")
            if row["status"] != "pending":
                raise ValueError("plan approval is no longer pending")
            status = {"approved": "decided_approved", "rejected": "rejected", "modified": "revision_requested", "closed": "closed"}[body["outcome"]]
            receipt = {"request_id": body["request_id"], "run_id": body["run_id"], "plan_version": body["plan_version"], "plan_sha256": body["plan_sha256"], "status": status, "outcome": body["outcome"], "comment": body["comment"], "decision_hash": digest}
            db.execute("UPDATE plan_approvals SET status=?,decision_hash=?,decision_json=?,updated_at=? WHERE request_id=?", (status, digest, json.dumps(receipt, ensure_ascii=False), utc_now(), body["request_id"]))
            return receipt

    def consume_plan_approval(self, identity: dict[str, Any]) -> dict[str, Any]:
        self._assert_source_build_current()
        required = {"request_id", "run_id", "plan_version", "plan_sha256"}
        if set(identity) != required:
            raise ValueError("invalid approval consumption identity")
        with self._db() as db:
            row = db.execute("SELECT * FROM plan_approvals WHERE request_id=?", (identity["request_id"],)).fetchone()
            if not row:
                raise ValueError("unknown plan approval request")
            if (identity["run_id"], identity["plan_version"], identity["plan_sha256"]) != (row["run_id"], row["plan_version"], row["plan_sha256"]):
                raise ValueError("plan approval identity mismatch")
            if row["plan_version"] != self._state().get("plan_version", 1) or row["plan_sha256"] != self.plan_sha256:
                raise ValueError("plan approval is obsolete")
            if row["status"] == "consumed" and row["consume_json"]:
                return json.loads(row["consume_json"])
            if row["status"] != "decided_approved":
                raise ValueError("plan approval is not approved and pending consumption")
            if datetime.fromisoformat(row["expires_at"]) <= datetime.now(timezone.utc):
                db.execute("UPDATE plan_approvals SET status='expired',updated_at=? WHERE request_id=?", (utc_now(), identity["request_id"]))
                db.commit()
                raise ValueError("plan approval request expired before consumption")
            decision = json.loads(row["decision_json"] or "{}")
            receipt = {**identity, "status": "consumed", "consumed_at": utc_now(), "decision_hash": row["decision_hash"], "comment": decision.get("comment", "")}
            db.execute("UPDATE plan_approvals SET status='consumed',consume_json=?,updated_at=? WHERE request_id=?", (json.dumps(receipt, ensure_ascii=False), utc_now(), identity["request_id"]))
            return receipt

    def _state(self) -> dict[str, Any]:
        state = helper.read_state(self.state_path)
        if state.get("run_id") != self.run_id and self.run_id:
            raise RuntimeError("run_id changed outside the V5 controller")
        return state

    def _publish(self, payload: bytes, revision: int) -> None:
        try:
            result = snapshot.publish_snapshot(self.state_path, payload, revision)
            self.snapshot_status = "published" if result.get("published") else "idempotent"
        except Exception as exc:
            self.snapshot_status = "lagging: " + type(exc).__name__

    def _recover_inflight(self) -> None:
        state = self._state()
        with self._db() as db:
            rows = db.execute("SELECT * FROM commands WHERE status IN ('processing', 'rejected', 'unknown')").fetchall()
            for row in rows:
                expected = int(row["expected_revision"])
                command = json.loads(row["body_json"])
                record = self._command_record(state, row["command_id"])
                if record is not None:
                    if record.get("body_hash") != row["body_hash"]:
                        db.execute("UPDATE commands SET status='unknown', updated_at=? WHERE command_id=?", (utc_now(), row["command_id"]))
                        continue
                    receipt = record.get("receipt")
                    if not isinstance(receipt, dict) or receipt.get("run_id") != state["run_id"]:
                        db.execute("UPDATE commands SET status='unknown', updated_at=? WHERE command_id=?", (utc_now(), row["command_id"]))
                    elif "error" in receipt:
                        db.execute("UPDATE commands SET status='rejected', result_json=?, updated_at=? WHERE command_id=?", (json.dumps(receipt, ensure_ascii=False), utc_now(), row["command_id"]))
                    elif receipt.get("command_id") == row["command_id"] and receipt.get("revision") == expected + 1 and receipt.get("revision", state["revision"] + 1) <= state["revision"]:
                        db.execute("UPDATE commands SET status='committed', result_json=?, updated_at=? WHERE command_id=?", (json.dumps(receipt, ensure_ascii=False), utc_now(), row["command_id"]))
                    else:
                        db.execute("UPDATE commands SET status='unknown', updated_at=? WHERE command_id=?", (utc_now(), row["command_id"]))
                elif row["status"] == "rejected" and _is_precommit_revision_rejection(row["result_json"]):
                    # _process rejected before entering the state mutation; preserve
                    # the durable rejection when no state receipt exists.
                    continue
                elif row["status"] == "processing" and state["revision"] == expected:
                    db.execute("UPDATE commands SET status='retryable', updated_at=? WHERE command_id=?", (utc_now(), row["command_id"]))
                else:
                    db.execute("UPDATE commands SET status='unknown', updated_at=? WHERE command_id=?", (utc_now(), row["command_id"]))

    @staticmethod
    def _command_record(state: dict[str, Any], command_id: str) -> dict[str, Any] | None:
        matches = []
        for event in state.get("execution_log", []):
            record = event.get("controller_command")
            if isinstance(record, dict) and record.get("command_id") == command_id:
                matches.append(record)
        if len(matches) > 1:
            return {"duplicate_records": True}
        return matches[0] if matches else None

    def view(self) -> dict[str, Any]:
        rows = snapshot.list_snapshots(self.snapshot_dir)
        if not rows:
            return {"ok": False, "error": {"kind": "snapshot_missing", "message": "No published snapshot"}, "runId": None}
        revision, path = rows[-1]
        try:
            payload = path.read_bytes()
            state = json.loads(payload.decode("utf-8"))
            helper.validate_state(state)
            if state.get("run_id") != self.run_id:
                return {"ok": False, "error": {"kind": "run_mismatch", "message": "Snapshot run mismatch"}, "runId": None}
            if state.get("revision") != revision:
                raise ValueError("snapshot filename/revision mismatch")
            nodes = []
            status_map = {"已完成": "completed", "进行中": "running", "cancel_requested": "cancel_requested", "返工中": "rework", "待执行": "pending", "等待依赖": "waiting_dependencies", "就绪": "ready", "失败": "failed", "阻塞": "blocked", "需用户输入": "needs_user_input", "unknown": "unknown", "reconciling": "reconciling", "cancelled": "cancelled"}
            events_by_task: dict[str, list[dict[str, Any]]] = {task["task_id"]: [] for task in state["tasks"]}
            public_events: list[dict[str, Any]] = []
            for event in state.get("execution_log", []):
                # Keep the UI log narrow: source events can contain local paths,
                # free-form answers and Controller internals in their reason.
                public = {key: event.get(key) for key in ("event_id", "at", "action", "task_id", "from_status", "to_status", "result") if event.get(key) is not None}
                public_events.append(public)
                if event.get("task_id") in events_by_task:
                    events_by_task[event["task_id"]].append(public)
            for task in state["tasks"]:
                acceptance = task.get("acceptance_result")
                nodes.append({"id": task["task_id"], "title": task["title"], "stage": task.get("stage") or None, "role": task.get("role") or None, "status": status_map.get(task["status"], "unknown"), "rawStatus": task["status"], "detail": task.get("detail") or None, "blockingReason": task.get("blocker_reason"), "input": None, "output": task.get("artifact_paths", []), "time": task.get("updated_at"), "icon": "◈", "agentId": task.get("agent_id"), "dispatchId": task.get("dispatch_id"), "attempts": task.get("attempts", 0), "attemptProtocolVersion": task.get("attempt_protocol_version"), "attemptId": task.get("attempt_id"), "leaseEpoch": task.get("lease_epoch"), "executionBackend": task.get("execution_backend"), "threadId": task.get("thread_id"), "turnId": task.get("turn_id"), "cancellationRequested": task.get("cancellation_requested", False), "cancellationEvidence": task.get("cancellation_evidence", []), "reviewReceipts": task.get("review_receipts", []), "infrastructureRecoveryCredits": task.get("infrastructure_recovery_credits", []), "dependsOn": task.get("depends_on", []), "acceptanceCriteria": task.get("acceptance_criteria", []), "events": events_by_task[task["task_id"]], "acceptance": acceptance, "acceptanceEvidence": acceptance.get("results", []) if isinstance(acceptance, dict) else None})
            done = sum(t["status"] == "已完成" for t in state["tasks"])
            freshness = "confirmed_sync" if revision == self.authoritative_revision else "snapshot_lagging"
            source_build = current_source_fingerprint()
            build_status = "confirmed_match" if RUNTIME_BUILD_FINGERPRINT == source_build else "mismatch"
            return {"ok": True, "runId": state["run_id"], "title": state["objective"], "subtitle": "V5 隔离 run · Controller 提交快照", "summary": f"revision {revision} · {done}/{len(nodes)} nodes accepted", "mode": "隔离状态 · 真实提交", "updated": state.get("updated_at"), "revision": revision, "planVersion": state.get("plan_version", 1), "snapshotStatus": self.snapshot_status, "freshness": freshness, "buildStatus": build_status, "executionReady": freshness == "confirmed_sync" and build_status == "confirmed_match", "source": "isolated", "controllerBuild": dict(RUNTIME_BUILD_FINGERPRINT), "sourceBuild": source_build, "nodes": nodes, "edges": [[t["task_id"], child["task_id"]] for child in state["tasks"] for t in state["tasks"] if t["task_id"] in child.get("depends_on", [])], "approval": self.plan_approval(), "checkpoint": state.get("checkpoint"), "events": public_events[-30:]}
        except Exception as exc:
            return {"ok": False, "error": {"kind": "snapshot_invalid", "message": type(exc).__name__}, "runId": None}

    def submit(self, command: dict[str, Any]) -> dict[str, Any]:
        self._assert_source_build_current()
        if set(command) - COMMAND_FIELDS or not COMMAND_FIELDS.issubset(command):
            raise ValueError("command fields do not match schema")
        if command["schema_version"] != 1 or command["action"] not in ALLOWED_ACTIONS:
            raise ValueError("unsupported command schema or action")
        if not isinstance(command["command_id"], str) or not isinstance(command["data"], dict):
            raise ValueError("invalid command_id or data")
        try:
            uuid.UUID(command["command_id"])
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("command_id must be a UUID") from exc
        if type(command["plan_version"]) is not int or type(command["expected_revision"]) is not int or command["expected_revision"] < 0:
            raise ValueError("plan_version and expected_revision must be non-negative integers")
        try:
            datetime.fromisoformat(command["issued_at"].replace("Z", "+00:00"))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("issued_at must be an ISO-8601 timestamp") from exc
        allowed_data = {"start": {"v42_claim_evidence"}, "claim": {"v42_claim_evidence"}, "verify-deps": set(), "complete": {"result", "execution_identity"}, "agent-link": {"execution_identity"}, "review": {"execution_identity", "reviewer_id", "decision", "evidence"}, "block": {"reason"}, "fail": {"reason", "execution_identity"}, "rework": {"reason"}, "retry": {"reason"}, "resume": set(), "reconcile": {"reason", "retry_unstarted", "result", "execution_identity", "outcome", "termination_evidence", "failure_evidence"}, "cancel": {"reason", "execution_identity", "outcome", "termination_evidence"}, "set-checkpoint": {"summary"}, "patch-plan": {"plan"}, "grant-infra-recovery": {"execution_identity", "evidence_path", "evidence_sha256"}}
        if set(command["data"]) - allowed_data[command["action"]]:
            raise ValueError("command data contains unsupported fields")
        if command["action"] in {"complete", "agent-link", "review"} and "execution_identity" not in command["data"]:
            raise ValueError(f"{command['action']} requires execution_identity")
        if command["action"] == "reconcile" and command["data"].get("outcome") == "FAILED" and "execution_identity" not in command["data"]:
            raise ValueError("FAILED reconciliation requires execution_identity")
        if command["action"] == "reconcile" and command["data"].get("result") is not None and "execution_identity" not in command["data"]:
            raise ValueError("reconcile with a result requires execution_identity")
        body = canonical_json(command)
        digest = hashlib.sha256(body).hexdigest()
        owner = False
        with self._pending_lock:
            with self._db() as db:
                old = db.execute("SELECT * FROM commands WHERE command_id=?", (command["command_id"],)).fetchone()
                if old:
                    if old["body_hash"] != digest:
                        raise ValueError("command_id already used with different content")
                    if old["status"] == "committed":
                        return json.loads(old["result_json"])
                    if old["status"] == "unknown":
                        raise RuntimeError("command outcome unknown; run requires reconciliation")
                    if old["status"] == "rejected":
                        raise RuntimeError(json.loads(old["result_json"])["error"])
                    pending = self._inflight.get(command["command_id"])
                    if pending:
                        done, result = pending
                    else:
                        db.execute("UPDATE commands SET status='processing', updated_at=? WHERE command_id=?", (utc_now(), command["command_id"]))
                        done, result = threading.Event(), {}
                        self._inflight[command["command_id"]] = (done, result)
                        owner = True
                else:
                    db.execute("INSERT INTO commands(command_id,body_hash,body_json,status,expected_revision,received_at,updated_at) VALUES(?,?,?,?,?,?,?)", (command["command_id"], digest, body.decode("utf-8"), "processing", command["expected_revision"], utc_now(), utc_now()))
                    done, result = threading.Event(), {}
                    self._inflight[command["command_id"]] = (done, result)
                    owner = True
        if owner:
            self.queue.put((command, done, result))
        if not done.wait(30):
            raise TimeoutError("controller command timed out; query the same command_id before retrying")
        if "error" in result:
            raise RuntimeError(result["error"])
        return result["value"]

    def _worker(self) -> None:
        while not self.stop.is_set():
            try:
                command, done, output = self.queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                output["value"] = self._process(command)
            except Exception as exc:
                # State commit precedes SQLite acknowledgement. If the latter
                # fails, never misclassify a durable mutation as rejected.
                try:
                    state = self._state()
                    record = self._command_record(state, command["command_id"])
                    digest = hashlib.sha256(canonical_json(command)).hexdigest()
                    receipt = record.get("receipt") if isinstance(record, dict) and record.get("body_hash") == digest else None
                    expected = command["expected_revision"] + 1
                    committed = isinstance(receipt, dict) and receipt.get("command_id") == command["command_id"] and receipt.get("run_id") == state["run_id"] and receipt.get("revision") == expected and state["revision"] >= expected and "error" not in receipt
                    with self._db() as db:
                        if committed:
                            db.execute("UPDATE commands SET status='committed',result_json=?,updated_at=? WHERE command_id=?", (json.dumps(receipt, ensure_ascii=False), utc_now(), command["command_id"]))
                        else:
                            # No proven receipt: retain unknown on an advanced
                            # revision; only definitively pre-commit failures reject.
                            precommit_conflict = isinstance(exc, PrecommitRevisionConflict)
                            status = "rejected" if precommit_conflict or state["revision"] == command["expected_revision"] else "unknown"
                            error_result = {"error": str(exc)}
                            if precommit_conflict:
                                error_result["precommit_revision_conflict"] = True
                            db.execute("UPDATE commands SET status=?,result_json=?,updated_at=? WHERE command_id=? AND status!='committed'", (status, json.dumps(error_result, ensure_ascii=False), utc_now(), command["command_id"]))
                    if committed:
                        output["value"] = receipt
                    else:
                        output["error"] = str(exc)
                except Exception:
                    output["error"] = "command outcome unknown; inspect authoritative state before retrying"
            finally:
                done.set()
                self.queue.task_done()

    def _stored_claim_context(self, task_id: str, task: dict[str, Any]) -> dict[str, Any]:
        """Read the exact committed claim and V4.2 proof ref from Controller SQLite."""
        matches = []
        with self._db() as db:
            rows = db.execute("SELECT body_json,result_json,status FROM commands WHERE status='committed' ORDER BY received_at").fetchall()
        for row in rows:
            try:
                command = json.loads(row["body_json"])
                receipt = json.loads(row["result_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            if (command.get("action") not in {"claim", "start"} or command.get("task_id") != task_id
                    or receipt.get("run_id") != self.run_id
                    or receipt.get("task_id") != task_id
                    or receipt.get("attempt_id") != task.get("attempt_id")
                    or receipt.get("lease_epoch") != task.get("lease_epoch")
                    or receipt.get("dispatch_id") != task.get("dispatch_id")):
                continue
            reference = (command.get("data") or {}).get("v42_claim_evidence")
            if isinstance(reference, dict):
                matches.append({"command": command, "receipt": receipt, "reference": reference})
        if len(matches) != 1:
            raise ValueError("current V4.2 attempt lacks one unambiguous durable Controller claim proof")
        entry = matches[0]
        view = self.view()
        node = next((item for item in view.get("nodes", []) if item.get("id") == task_id), {})
        if node.get("stage") == "v42_docx":
            kind = "version_binding"
        else:
            kind = "dispatch_gate"
        return {**entry, "kind": kind}

    def _process(self, command: dict[str, Any]) -> dict[str, Any]:
        self._assert_source_build_current()
        state = self._state()
        if command["run_id"] != state["run_id"]:
            raise ValueError("run_id mismatch")
        if command["plan_version"] != state.get("plan_version", 1):
            raise ValueError("plan_version mismatch")
        if command["expected_revision"] != state["revision"]:
            raise PrecommitRevisionConflict(f"revision conflict; current={state['revision']}")
        action = command["action"]
        if action in {"claim", "start"}:
            v42_admission.validate_dispatch_plan(v42_admission.plan_from_state(state))
        if action in {"claim", "start", "patch-plan", "grant-infra-recovery"}:
            approval = self.plan_approval()
            if approval.get("status") != "consumed" or approval.get("plan_version") != state.get("plan_version", 1) or approval.get("plan_sha256") != self.plan_sha256:
                raise ValueError("plan approval is not consumed for this run and plan version")
        data = command["data"]
        body_hash = hashlib.sha256(canonical_json(command)).hexdigest()
        args = argparse.Namespace(command=action, state=self.state_path, executor="v5-controller", expected_revision=command["expected_revision"], task_id=command.get("task_id"), reason=data.get("reason", ""), agent_id=data.get("agent_id"), execution_identity=data.get("execution_identity"), reviewer_id=data.get("reviewer_id"), decision=data.get("decision"), review_evidence=data.get("evidence"), result_file=None, reconcile=False, summary=data.get("summary", ""), cancel_outcome=data.get("outcome"), termination_evidence=data.get("termination_evidence"), failure_evidence=data.get("failure_evidence"), run_id=command["run_id"], retry_unstarted=False, command_id=command["command_id"], command_body_hash=body_hash, run_dir=self.run_dir, evidence_path=None, evidence_sha256=data.get("evidence_sha256", ""))
        if action in {"claim", "start"}:
            gate_view = self.view()
            node = next((item for item in gate_view.get("nodes", []) if item.get("id") == command.get("task_id")), {})
            if v42_admission.is_answer_task(node) or v42_admission.is_document_task(node):
                v42_admission.validate_claim_evidence(
                    self.run_dir, gate_view, command.get("task_id"), data.get("v42_claim_evidence"))
        if action in {"complete", "reconcile"} and data.get("result") is not None:
            node_state = next((item for item in state["tasks"] if item.get("task_id") == command.get("task_id")), {})
            v42_marked = (node_state.get("stage") in v42_admission.V42_STAGES
                          or v42_admission.is_answer_task(node_state))
            if action == "reconcile" and v42_marked:
                if node_state.get("stage") != "v42_source_lock":
                    raise ValueError("V4.2 result reconciliation is limited to terminal source-lock attempts")
                terminal_evidence = data.get("termination_evidence")
                if (not isinstance(terminal_evidence, list) or not terminal_evidence
                        or any(not isinstance(item, str) or not item.strip() for item in terminal_evidence)):
                    raise ValueError("V4.2 source reconciliation requires native terminal evidence")
                gate_view = self.view()
                v42_admission.validate_completion_evidence(
                    self.run_dir, gate_view, command.get("task_id"), data, None,
                    allow_source_reconcile=True)
            if v42_marked and action != "reconcile":
                gate_view = self.view()
                claim_context = None
                if (v42_admission.is_answer_task(node_state)
                        or v42_admission.is_document_task(node_state)):
                    claim_context = self._stored_claim_context(command.get("task_id"), node_state)
                v42_admission.validate_completion_evidence(
                    self.run_dir, gate_view, command.get("task_id"), data, claim_context)
        if action == "grant-infra-recovery":
            if set(data) != {"execution_identity", "evidence_path", "evidence_sha256"}:
                raise ValueError("grant-infra-recovery requires execution_identity, evidence_path and evidence_sha256 only")
            candidate = Path(data["evidence_path"])
            if not candidate.is_absolute():
                candidate = self.run_dir / candidate
            if candidate.is_symlink():
                raise ValueError("infrastructure recovery evidence cannot be a symlink")
            candidate = candidate.resolve()
            try:
                candidate.relative_to(self.run_dir.resolve())
            except ValueError as exc:
                raise ValueError("infrastructure recovery evidence must be inside this run") from exc
            args.evidence_path = str(candidate)
        if action == "reconcile" and data.get("outcome") == "FAILED":
            failure_evidence = data.get("failure_evidence")
            if not isinstance(failure_evidence, dict) or set(failure_evidence) != {"path", "sha256"}:
                raise ValueError("FAILED reconciliation requires failure_evidence {path, sha256}")
            candidate = Path(failure_evidence["path"])
            if not candidate.is_absolute():
                candidate = self.run_dir / candidate
            if candidate.is_symlink():
                raise ValueError("infrastructure recovery evidence cannot be a symlink")
            candidate = candidate.resolve()
            try:
                candidate.relative_to(self.run_dir.resolve())
            except ValueError as exc:
                raise ValueError("infrastructure recovery evidence must be inside this run") from exc
            args.failure_evidence = {"path": str(candidate), "sha256": failure_evidence["sha256"]}
        if action == "patch-plan":
            if command.get("task_id") is not None:
                raise ValueError("patch-plan must not target an individual task")
            plan = data.get("plan")
            if not isinstance(plan, dict) or set(plan) != {"objective", "limits", "tasks"}:
                raise ValueError("patch-plan requires objective, limits and tasks only")
            helper.validate_plan(plan)
            current_view = self.view()
            v42_admission.validate_plan_patch(plan, current_view, v42_admission.plan_from_state(state))
            if any(set(task) - {"task_id", "title", "stage", "depends_on", "acceptance_criteria"} for task in plan["tasks"]):
                raise ValueError("patch-plan contains unsupported task fields")
            if self._canonical_plan(plan) == self._canonical_plan(state):
                raise ValueError("patch-plan has no DAG or limit changes")
            plan_file = self.run_dir / "results" / f"patch-{command['command_id']}.json"
            plan_file.parent.mkdir(parents=True, exist_ok=True)
            plan_file.write_bytes(canonical_json(plan))
            args.plan = plan_file
        if action in {"complete", "reconcile"} and (action == "complete" or data.get("result") is not None):
            if action == "reconcile" and data.get("retry_unstarted") is True:
                raise ValueError("reconcile cannot accept both verified result and retry_unstarted")
            result = data.get("result")
            if not isinstance(result, dict):
                raise ValueError("complete requires a result object")
            if result.get("task_id") != command.get("task_id"):
                raise ValueError("completion result task_id mismatch")
            for artifact in result.get("artifact_paths", []):
                if not isinstance(artifact, str):
                    raise ValueError("artifact paths must be strings")
                candidate = Path(artifact)
                if not candidate.is_absolute():
                    candidate = self.run_dir / candidate
                try:
                    candidate.resolve().relative_to(self.run_dir)
                except ValueError as exc:
                    raise ValueError("artifact path outside isolated run is not accepted") from exc
            for row in result.get("results", []):
                for locator in row.get("evidence", []):
                    kind, sep, value = locator.partition(":")
                    if not sep or kind not in {"path", "url", "note"}:
                        raise ValueError("unsupported acceptance evidence locator")
                    if kind == "path":
                        candidate = Path(value)
                        if not candidate.is_absolute():
                            candidate = self.run_dir / candidate
                        try:
                            candidate.resolve().relative_to(self.run_dir)
                        except ValueError as exc:
                            raise ValueError("acceptance evidence path outside isolated run is not accepted") from exc
            tmp = self.run_dir / "results" / f"{command['command_id']}.json"
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            args.result_file = tmp
        if action == "reconcile":
            # Keep the validated result_file above when verified evidence is supplied;
            # the state helper alone decides whether an unknown task can complete.
            args.retry_unstarted = data.get("retry_unstarted") is True
        if action == "verify-deps":
            args.task_id = command.get("task_id")
        try:
            result = helper.mutate(self.state_path, args)
        except Exception:
            # The V4.1 helper durably records rejected transitions as events.
            # Publish that exact committed rejection revision before returning
            # the original error, otherwise the UI remains stale and clients
            # will keep submitting against an obsolete revision.
            rejected_payload = helper.LAST_COMMITTED_STATE_BYTES
            if isinstance(rejected_payload, bytes):
                rejected_state = json.loads(rejected_payload.decode("utf-8"))
                self.authoritative_revision = rejected_state["revision"]
                self._publish(rejected_payload, rejected_state["revision"])
            raise
        payload = helper.LAST_COMMITTED_STATE_BYTES
        if not isinstance(payload, bytes):
            raise RuntimeError("state helper committed without returning its exact serialized payload")
        new_state = json.loads(payload.decode("utf-8"))
        self.authoritative_revision = new_state["revision"]
        if action == "patch-plan":
            self.plan_sha256 = self._state_plan_digest(new_state)
            self.current_plan_version = new_state["plan_version"]
        self._publish(payload, new_state["revision"])
        record = self._command_record(new_state, command["command_id"])
        if not record or record.get("body_hash") != body_hash or not isinstance(record.get("receipt"), dict):
            raise RuntimeError("committed state is missing the exact command receipt")
        result = record["receipt"]
        if self._fault_hook:
            self._fault_hook("after_state_commit_before_sqlite_receipt")
        with self._db() as db:
            db.execute("UPDATE commands SET status='committed',result_json=?,updated_at=? WHERE command_id=?", (json.dumps(result, ensure_ascii=False), utc_now(), command["command_id"]))
        if action == "patch-plan":
            try:
                self._ensure_plan_approval()
                self.approval_sync_error = None
            except Exception as exc:
                # The state and command receipt are already committed. Never
                # misreport this as a rejected patch; dispatch remains gated
                # until a restart repairs the missing approval request.
                self.approval_sync_error = type(exc).__name__
        return result

    def interaction(self, body: dict[str, Any]) -> dict[str, Any]:
        self._assert_source_build_current()
        required = {"request_id", "kind", "outcome", "payload"}
        if set(body) != required or body["kind"] not in {"plan", "node_input"} or body["outcome"] not in {"approved", "rejected", "modified", "cancelled", "closed"}:
            raise ValueError("invalid isolated interaction")
        digest = hashlib.sha256(canonical_json(body["payload"])).hexdigest()
        with self._db() as db:
            old = db.execute("SELECT * FROM interactions WHERE request_id=?", (body["request_id"],)).fetchone()
            if old:
                if old["payload_hash"] != digest or old["outcome"] != body["outcome"]:
                    raise ValueError("request_id already used with different result")
                return {"request_id": body["request_id"], "status": "idempotent", "outcome": old["outcome"]}
            db.execute("INSERT INTO interactions VALUES(?,?,?,?,?)", (body["request_id"], body["kind"], body["outcome"], digest, utc_now()))
        return {"request_id": body["request_id"], "status": "recorded_isolated_demo", "outcome": body["outcome"]}


class Handler(BaseHTTPRequestHandler):
    server_version = "V5WorkflowController/0.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _auth(self) -> bool:
        token = self.server.controller.token
        auth = secrets.compare_digest(self.headers.get("Authorization", "").encode("utf-8"), f"Bearer {token}".encode("utf-8"))
        name = f"v5_session_{self.server.server_address[1]}"
        cookie_auth = any(
            key == name and secrets.compare_digest(value.encode("utf-8"), token.encode("utf-8"))
            for part in self.headers.get("Cookie", "").split(";")
            for key, sep, value in [part.strip().partition("=")]
            if sep
        )
        return auth or cookie_auth

    def _send(self, code: int, value: Any) -> None:
        payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        host = self.headers.get("Host", "")
        if getattr(self.server, "serve_ui", False) and not host.startswith("127.0.0.1:"):
            self._send(403, {"error": "loopback_host_required"}); return
        if getattr(self.server, "serve_ui", False) and (path == "/" or path.startswith("/assets/")):
            dist = ROOT / "apps" / "desktop" / "renderer" / "dist"
            relative = "index.html" if path == "/" else urllib.parse.unquote(path).lstrip("/")
            target = (dist / relative).resolve()
            try:
                target.relative_to(dist.resolve())
            except ValueError:
                self._send(404, {"error": "not_found"}); return
            if not target.is_file():
                self._send(404, {"error": "not_found"}); return
            payload = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            if path == "/":
                self.send_header("Set-Cookie", f"v5_session_{self.server.server_address[1]}={self.server.controller.token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=3600")
            self.end_headers(); self.wfile.write(payload); return
        if not self._auth():
            self._send(401, {"error": "unauthorized"}); return
        if path == "/health":
            controller = self.server.controller
            self._send(200, {"ok": True, "run_id": controller.run_id, "revision": controller.authoritative_revision, "pid": os.getpid(), "mutex": "owned", "snapshot_status": controller.snapshot_status, "controller_build": dict(RUNTIME_BUILD_FINGERPRINT), "source_build": current_source_fingerprint()}); return
        if path == "/view":
            view = self.server.controller.view()
            self._send(200 if view.get("ok") else 503, view); return
        if path == "/plan-approval":
            self._send(200, self.server.controller.plan_approval()); return
        self._send(404, {"error": "not_found"})

    def do_POST(self) -> None:
        if getattr(self.server, "serve_ui", False) and not self.headers.get("Host", "").startswith("127.0.0.1:"):
            self._send(403, {"error": "loopback_host_required"}); return
        if not self._auth():
            self._send(401, {"error": "unauthorized"}); return
        if getattr(self.server, "serve_ui", False) and self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_address[1]}":
            self._send(403, {"error": "same_origin_required"}); return
        path = urllib.parse.urlparse(self.path).path
        if path not in {"/command", "/interaction", "/plan-approval", "/plan-approval/consume", "/shutdown"}:
            self._send(404, {"error": "not_found"}); return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 256 * 1024:
                raise ValueError("request body size invalid")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if path == "/command":
                result = self.server.controller.submit(body)
            elif path == "/plan-approval":
                result = self.server.controller.submit_plan_decision(body)
            elif path == "/plan-approval/consume":
                result = self.server.controller.consume_plan_approval(body)
            elif path == "/shutdown":
                if body != {"run_id": self.server.controller.run_id, "pid": os.getpid()}:
                    raise ValueError("shutdown identity mismatch")
                result = {"ok": True, "status": "shutdown_accepted", "run_id": self.server.controller.run_id}
                self._send(202, result)
                threading.Thread(target=self.server.shutdown, name="v5-controller-shutdown", daemon=True).start()
                return
            else:
                result = self.server.controller.interaction(body)
            self._send(200, result)
        except TimeoutError as exc:
            self._send(504, {"error": str(exc)})
        except (ValueError, RuntimeError) as exc:
            self._send(409, {"error": str(exc)})
        except Exception as exc:
            self._send(500, {"error": type(exc).__name__})


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--token", default="")
    parser.add_argument("--token-file", default="", help="ephemeral bearer token file stored inside the isolated run directory")
    parser.add_argument("--plan", default=str(PLAN), help="plan JSON inside this isolated V5 project")
    parser.add_argument("--serve-ui", action="store_true")
    args = parser.parse_args()
    run_dir = Path(args.run_dir).resolve()
    try:
        run_dir.relative_to(ROOT.resolve())
    except ValueError:
        parser.error("run directory must be inside the isolated V5 project")
    token = args.token or os.environ.get("V5_CONTROLLER_TOKEN") or ""
    if args.token_file:
        token_file = Path(args.token_file).resolve()
        try:
            token_file.relative_to(run_dir)
        except ValueError:
            parser.error("--token-file must be inside --run-dir")
        token = token_file.read_text(encoding="utf-8").strip()
    mutex = RunMutex(run_dir)
    try:
        mutex.acquire()
        controller = Controller(run_dir, token or secrets.token_urlsafe(32), Path(args.plan))
        server = LocalServer(("127.0.0.1", args.port), Handler)
        server.controller = controller
        server.serve_ui = args.serve_ui
        port = server.server_address[1]
        print(json.dumps({"event": "READY", "port": port, "token": controller.token if not args.serve_ui else None, "url": f"http://127.0.0.1:{port}/" if args.serve_ui else None, "run_id": controller.run_id, "pid": os.getpid(), "mutex": mutex.name, "abandoned_mutex": mutex.abandoned}), flush=True)
        try:
            server.serve_forever(poll_interval=0.2)
        finally:
            controller.stop.set()
            server.server_close()
    except Exception as exc:
        print(json.dumps({"event": "ERROR", "message": str(exc), "trace": traceback.format_exc()}), file=sys.stderr, flush=True)
        return 2
    finally:
        mutex.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
