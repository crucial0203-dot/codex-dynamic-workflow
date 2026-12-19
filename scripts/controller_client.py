from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ControllerHttpError(RuntimeError):
    def __init__(self, status: int, detail: str):
        super().__init__(f"Controller HTTP {status}: {detail[:500]}")
        self.status = status
        self.detail = detail


def local_url(value: str) -> str:
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or not parsed.port:
        raise ValueError("controller URL must be explicit HTTP loopback with a port")
    return value.rstrip("/")


def verify_build_fingerprint(view: dict) -> None:
    loaded = view.get("controllerBuild") if isinstance(view, dict) else None
    source = view.get("sourceBuild") if isinstance(view, dict) else None
    required = {"service_sha256", "workflow_state_sha256", "v42_admission_sha256",
                "v42_plan_checks_sha256", "v42_gate_files_sha256"}
    if (not isinstance(loaded, dict) or not isinstance(source, dict)
            or not required.issubset(loaded) or not required.issubset(source)):
        raise RuntimeError("Controller build fingerprint is incomplete; mutation is NOT_VERIFIED")
    if loaded != source:
        raise RuntimeError("Controller loaded build does not match current source; mutation is NOT_VERIFIED")


def request(url: str, token: str, path: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url + path, data=data, method="GET" if body is None else "POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json",
        "Origin": url,
    })
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise ControllerHttpError(exc.code, detail) from exc


def append_receipt(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n")


def _command_digest(command: dict) -> str:
    return hashlib.sha256(json.dumps(command, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _verified_commit_view(after: dict, result: dict, command: dict) -> bool:
    """A successful HTTP response alone does not verify the committed snapshot."""
    valid = (isinstance(after, dict) and isinstance(result, dict)
            and after.get("ok") is True and after.get("freshness") == "confirmed_sync"
            and after.get("runId") == command.get("run_id")
            and result.get("run_id") == command.get("run_id")
            and type(after.get("revision")) is int and type(result.get("revision")) is int
            and after["revision"] >= result["revision"])
    if not valid:
        return False
    if command.get("action") in {"claim", "start", "agent-link"}:
        matches = [n for n in after.get("nodes", []) if n.get("id") == command.get("task_id")]
        if len(matches) != 1 or result.get("task_id") != command.get("task_id"):
            return False
        node = matches[0]
        if (not isinstance(result.get("attempt_id"), str) or not result["attempt_id"]
                or not isinstance(result.get("dispatch_id"), str) or not result["dispatch_id"]
                or type(result.get("lease_epoch")) is not int or result["lease_epoch"] <= 0
                or result["attempt_id"] != node.get("attemptId")
                or result["dispatch_id"] != node.get("dispatchId")
                or result["lease_epoch"] != node.get("leaseEpoch")):
            return False
        if command["action"] == "agent-link":
            ident = (command.get("data") or {}).get("execution_identity") or {}
            if (not result.get("agent_id") or result["agent_id"] != node.get("agentId")
                    or result["agent_id"] != ident.get("agent_id")
                    or any(result.get(key) != ident.get(key) for key in ("attempt_id", "dispatch_id", "lease_epoch"))):
                return False
    return True


def _recover_preflight(path: Path, command: dict) -> dict | None:
    try:
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    except (OSError, json.JSONDecodeError):
        return None
    matches = [r.get("gate") for r in rows if isinstance(r, dict) and r.get("kind") == "v42_claim_preflight"
               and r.get("command_sha256") == _command_digest(command) and isinstance(r.get("gate"), dict)]
    return matches[0] if matches and all(m == matches[0] for m in matches) else None


def enforce_v42_claim(view: dict, run_dir: Path, task_id: str, gate_path: str,
                      version_binding_path: str = "") -> dict | None:
    """Enforce the opt-in V4.2 client boundary for marked answer nodes."""
    nodes = [n for n in view.get("nodes", []) if n.get("id") == task_id]
    if len(nodes) != 1:
        raise ValueError("claim task not found uniquely in authenticated view")
    if nodes[0].get("stage") == "v42_docx":
        if not version_binding_path:
            raise ValueError("V4.2 DOCX claim requires --v42-version-binding")
        from v42_version_binding import validate_version_binding
        return validate_version_binding(run_dir, Path(version_binding_path), view, task_id)
    criteria = nodes[0].get("acceptanceCriteria") or []
    marked = (nodes[0].get("stage") == "v42_answer" or any(
        isinstance(item, dict) and isinstance(item.get("criterion_id"), str)
        and item["criterion_id"].startswith("v42-question:") for item in criteria))
    if not marked and not gate_path:
        return None
    if not gate_path:
        raise ValueError("V4.2 answer claim requires --v42-dispatch-gate")
    from v42_dispatch_gate import validate_dispatch_gate
    return validate_dispatch_gate(run_dir, Path(gate_path), view, task_id)


def main() -> int:
    parser = argparse.ArgumentParser(description="V5.0.1 isolated Workflow Controller client")
    parser.add_argument("--url", default=os.environ.get("V5_CONTROLLER_URL", ""))
    parser.add_argument("--token", default=os.environ.get("V5_CONTROLLER_TOKEN", ""))
    parser.add_argument("--token-file", default=os.environ.get("V5_CONTROLLER_TOKEN_FILE", ""))
    parser.add_argument("--run-dir", default=os.environ.get("V5_RUN_DIR", ""))
    parser.add_argument("--expected-run-id", default=os.environ.get("V5_RUN_ID", ""))
    parser.add_argument("--view", action="store_true")
    parser.add_argument("--consume-plan-approval", action="store_true", help="main Agent consumes the exact approved plan request")
    parser.add_argument("--action", choices=["start", "claim", "complete", "agent-link", "review", "verify-deps", "block", "fail", "retry", "resume", "reconcile", "cancel", "set-checkpoint", "patch-plan", "grant-infra-recovery"])
    parser.add_argument("--task-id", default="")
    parser.add_argument("--data", default="{}", help="JSON object for the allowlisted action")
    parser.add_argument("--data-file", default="", help="read action data from a JSON file inside the isolated run directory")
    parser.add_argument("--command-file", default="", help="submit an exact saved command from the isolated run directory")
    parser.add_argument("--command-id", default="")
    parser.add_argument("--v42-dispatch-gate", default="", help="run-local, plan-bound V4.2 dispatch evidence")
    parser.add_argument("--v42-version-binding", default="", help="run-local reviewed-answer to DOCX-source binding")
    args = parser.parse_args()
    try:
        url = local_url(args.url)
        token = args.token or (Path(args.token_file).read_text(encoding="utf-8").strip() if args.token_file else "")
        if not token:
            raise ValueError("V5_CONTROLLER_TOKEN is required")
        view = request(url, token, "/view")
        if not view.get("ok"):
            raise RuntimeError("Controller returned no valid view")
        if args.expected_run_id and view.get("runId") != args.expected_run_id:
            raise RuntimeError("Controller run_id did not match the bound run")
        if args.view:
            print(json.dumps(view, ensure_ascii=False, indent=2))
            return 0
        if args.action or args.consume_plan_approval or args.command_file:
            verify_build_fingerprint(view)
        if not args.run_dir:
            raise ValueError("V5_RUN_DIR is required for an auditable command")
        run_dir = Path(args.run_dir).resolve()
        try:
            run_dir.relative_to(ROOT.resolve())
        except ValueError as exc:
            raise ValueError("run directory must be inside this isolated V5 project") from exc
        if args.consume_plan_approval:
            approval = view.get("approval", {})
            identity = {key: approval.get(key) for key in ("request_id", "run_id", "plan_version", "plan_sha256")}
            if not all(identity.values()) or identity["run_id"] != view.get("runId"):
                raise ValueError("view has no valid run-bound plan approval request")
            result = request(url, token, "/plan-approval/consume", identity)
            append_receipt(run_dir / "controller-client-receipts.jsonl", {"kind": "plan_approval_consumed", **result})
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if not args.action and not args.command_file:
            raise ValueError("select --view, --consume-plan-approval or --action")
        if args.command_file:
            command_path = Path(args.command_file).resolve()
            try:
                command_path.relative_to(run_dir)
            except ValueError as exc:
                raise ValueError("command file must be inside the isolated run directory") from exc
            command = json.loads(command_path.read_text(encoding="utf-8"))
            allowed = {"start", "claim", "complete", "agent-link", "review", "verify-deps", "block", "fail", "rework", "retry", "resume", "reconcile", "cancel", "set-checkpoint", "patch-plan", "grant-infra-recovery"}
            if not isinstance(command, dict) or command.get("run_id") != view.get("runId") or command.get("schema_version") != 1 or command.get("action") not in allowed:
                raise ValueError("saved command is not valid for the current run")
            command_action = command["action"]
            command_task_id = command.get("task_id", "")
            data = command.get("data", {})
        elif args.data_file:
            data_path = Path(args.data_file).resolve()
            try:
                data_path.relative_to(run_dir)
            except ValueError as exc:
                raise ValueError("data file must be inside the isolated run directory") from exc
            data = json.loads(data_path.read_text(encoding="utf-8"))
        else:
            data = json.loads(args.data)
        if not isinstance(data, dict):
            raise ValueError("--data must decode to a JSON object")
        claim_action = command_action if args.command_file else args.action
        claim_task = command_task_id if args.command_file else args.task_id
        is_claim_action = claim_action in {"claim", "start"}
        gate_receipt = None
        replay_only = False
        if claim_action == "patch-plan":
            expected = command.get("expected_revision") if args.command_file else view.get("revision")
            revision = view.get("revision")
            is_exact_old_replay = (bool(args.command_file) and type(expected) is int and type(revision) is int
                                   and expected < revision and view.get("freshness") == "confirmed_sync")
            if not is_exact_old_replay:
                from v42_plan_checks import validate_patch_document_plan
                validate_patch_document_plan(data.get("plan"), view)
        if is_claim_action:
            if args.command_file:
                expected = command.get("expected_revision")
                revision = view.get("revision")
                # The Controller deduplicates exact command IDs before revision
                # checks. With a strictly advanced, synchronized view this can
                # only return the prior receipt or reject; it cannot create a
                # new claim. This preserves recovery after a lost response.
                replay_only = (type(expected) is int and type(revision) is int and expected < revision
                               and view.get("freshness") == "confirmed_sync")
                if not replay_only and (command.get("plan_version") != view.get("planVersion")
                                        or expected != revision):
                    raise ValueError("saved claim command plan/revision is stale")
            if not replay_only:
                gate_receipt = enforce_v42_claim(view, run_dir, claim_task, args.v42_dispatch_gate,
                                                 args.v42_version_binding)
        if is_claim_action and gate_receipt is not None:
            proof_source = args.v42_version_binding if "binding_sha256" in gate_receipt else args.v42_dispatch_gate
            proof_path = Path(proof_source).resolve(strict=True)
            try:
                relative_proof = proof_path.relative_to(run_dir)
            except ValueError as exc:
                raise ValueError("V4.2 claim proof must be inside the isolated run directory") from exc
            claim_proof = {"path": relative_proof.as_posix(), "sha256": hashlib.sha256(proof_path.read_bytes()).hexdigest()}
            target_data = (command.get("data") or {}) if args.command_file else data
            prior_proof = target_data.get("v42_claim_evidence")
            if prior_proof is not None and prior_proof != claim_proof:
                raise ValueError("saved V4.2 claim proof differs from the proof validated by this client")
            if args.command_file:
                command.setdefault("data", {})["v42_claim_evidence"] = claim_proof
                # The exact persisted command must include the proof that the
                # Controller server will independently re-open and hash.
                command_path.write_text(json.dumps(command, ensure_ascii=False, indent=2), encoding="utf-8")
            else:
                # Fresh commands have not been assembled yet. Add the proof to
                # action data so the subsequently persisted command is complete.
                data["v42_claim_evidence"] = claim_proof
        completion_receipt = None
        if claim_action == "complete":
            result_data = data.get("result")
            if not isinstance(result_data, dict) or result_data.get("task_id") != claim_task:
                raise ValueError("completion result.task_id must match the selected task; command was not sent")
            matches = [n for n in view.get("nodes", []) if n.get("id") == claim_task]
            if len(matches) != 1:
                raise ValueError("completion task not found uniquely in authenticated view")
            if matches[0].get("stage") == "v42_source_lock":
                expected = command.get("expected_revision") if args.command_file else view.get("revision")
                revision = view.get("revision")
                replay_only = (bool(args.command_file) and type(expected) is int and type(revision) is int
                               and expected < revision and view.get("freshness") == "confirmed_sync")
                if not replay_only:
                    from v42_source_evidence import validate_source_completion
                    completion_receipt = validate_source_completion(run_dir, view, claim_task, data)
            if matches[0].get("stage") == "v42_argumentation_review":
                expected = command.get("expected_revision") if args.command_file else view.get("revision")
                revision = view.get("revision")
                replay_only = (bool(args.command_file) and type(expected) is int and type(revision) is int
                               and expected < revision and view.get("freshness") == "confirmed_sync")
                if not replay_only:
                    from v42_argumentation_review import validate_argumentation_review_completion
                    completion_receipt = validate_argumentation_review_completion(run_dir, view, claim_task, data)
            if matches[0].get("stage") == "v42_version_review":
                expected = command.get("expected_revision") if args.command_file else view.get("revision")
                revision = view.get("revision")
                replay_only = (bool(args.command_file) and type(expected) is int and type(revision) is int
                               and expected < revision and view.get("freshness") == "confirmed_sync")
                if not replay_only:
                    from v42_prebuild_assemble import validate_review_completion
                    completion_receipt = validate_review_completion(run_dir, view, claim_task, data)
            if matches[0].get("stage") == "v42_docx":
                expected = command.get("expected_revision") if args.command_file else view.get("revision")
                revision = view.get("revision")
                replay_only = (bool(args.command_file) and type(expected) is int and type(revision) is int
                               and expected < revision and view.get("freshness") == "confirmed_sync")
                if not replay_only:
                    if not args.v42_version_binding:
                        raise ValueError("V4.2 DOCX completion requires --v42-version-binding")
                    from v42_version_binding import validate_version_completion
                    completion_receipt = validate_version_completion(run_dir, Path(args.v42_version_binding),
                                                                      view, claim_task, data)
            criteria = matches[0].get("acceptanceCriteria") or []
            answer_node = matches[0].get("stage") == "v42_answer" or any(
                isinstance(c, dict) and isinstance(c.get("criterion_id"), str)
                and c["criterion_id"].startswith("v42-question:") for c in criteria)
            if answer_node:
                expected = command.get("expected_revision") if args.command_file else view.get("revision")
                revision = view.get("revision")
                replay_only = (bool(args.command_file) and type(expected) is int and type(revision) is int
                               and expected < revision and view.get("freshness") == "confirmed_sync")
                if not replay_only:
                    if not args.v42_dispatch_gate:
                        raise ValueError("V4.2 answer completion requires --v42-dispatch-gate")
                    from v42_answer_evidence import validate_answer_completion
                    completion_receipt = validate_answer_completion(run_dir, Path(args.v42_dispatch_gate),
                                                                     view, claim_task, data)
        if not args.command_file:
            task_id = None if args.action == "patch-plan" and not args.task_id else args.task_id
            command = {
                "schema_version": 1,
                "command_id": args.command_id or str(uuid.uuid4()),
                "run_id": view["runId"],
                "plan_version": view["planVersion"],
                "task_id": task_id,
                "action": args.action,
                "expected_revision": view["revision"],
                "issued_at": datetime.now(timezone.utc).isoformat(),
                "data": data,
            }
            command_action = args.action
            command_task_id = task_id
            commands_dir = run_dir / "commands"
            commands_dir.mkdir(parents=True, exist_ok=True)
            command_path = commands_dir / f"{command['command_id']}.json"
            if command_path.exists():
                raise FileExistsError("command ID already has a saved request")
            command_path.write_text(json.dumps(command, ensure_ascii=False, indent=2), encoding="utf-8")
        if is_claim_action and gate_receipt is not None:
            append_receipt(run_dir / "controller-client-receipts.jsonl", {"kind": "v42_claim_preflight",
                           "command_sha256": _command_digest(command), "gate": gate_receipt})
        try:
            result = request(url, token, "/command", command)
        except ControllerHttpError as exc:
            try:
                after = request(url, token, "/view")
                readback_error = None
            except Exception as read_exc:
                after = {}
                readback_error = f"{type(read_exc).__name__}: {read_exc}"
            append_receipt(run_dir / "controller-client-receipts.jsonl", {
                "command_id": command["command_id"], "run_id": command["run_id"], "task_id": command["task_id"],
                "action": command["action"], "revision_before": view["revision"],
                "revision_after": after.get("revision"), "accepted_view": False,
                "controller_status": "rejected", "http_status": exc.status, "error": exc.detail[:500],
                "readback_error": readback_error,
            })
            raise
        try:
            after = request(url, token, "/view")
            readback_error = None
        except Exception as exc:
            # The POST returned a receipt: preserve it even when the follow-up
            # read fails. This is an unverified outcome, not permission to
            # issue another command or dispatch an Agent.
            after = {}
            readback_error = f"{type(exc).__name__}: {exc}"
        gate_type = None
        if replay_only and is_claim_action and after.get("freshness") == "confirmed_sync":
            recovered = _recover_preflight(run_dir / "controller-client-receipts.jsonl", command)
            nodes = [n for n in after.get("nodes", []) if n.get("id") == claim_task]
            node = nodes[0] if len(nodes) == 1 else {}
            node_criteria = node.get("acceptanceCriteria") or []
            gate_type = ("v42_version_binding" if node.get("stage") == "v42_docx" else
                         "v42_dispatch_gate" if node.get("stage") == "v42_answer" or any(
                             isinstance(c, dict) and isinstance(c.get("criterion_id"), str)
                             and c["criterion_id"].startswith("v42-question:") for c in node_criteria) else None)
            recovered_matches = (isinstance(recovered, dict)
                                 and recovered.get("run_id") == command.get("run_id")
                                 and recovered.get("task_id") == claim_task
                                 and ((gate_type == "v42_version_binding" and bool(recovered.get("binding_sha256")))
                                      or (gate_type == "v42_dispatch_gate" and bool(recovered.get("gate_sha256"))
                                          and recovered.get("plan_version") == command.get("plan_version"))
                                      or (gate_type is None and (bool(recovered.get("binding_sha256")) or
                                          (bool(recovered.get("gate_sha256")) and
                                           recovered.get("plan_version") == command.get("plan_version"))))))
            if (recovered_matches and isinstance(result, dict) and after.get("ok") is True
                    and after.get("runId") == command.get("run_id")
                    and result.get("run_id") == command.get("run_id") and result.get("task_id") == claim_task
                    and isinstance(result.get("attempt_id"), str) and bool(result["attempt_id"])
                    and isinstance(result.get("dispatch_id"), str) and bool(result["dispatch_id"])
                    and type(result.get("lease_epoch")) is int and result["lease_epoch"] > 0
                    and result.get("attempt_id") == node.get("attemptId") and result.get("lease_epoch") == node.get("leaseEpoch")
                    and result.get("dispatch_id") == node.get("dispatchId") and type(result.get("revision")) is int
                    and command["expected_revision"] < result["revision"] <= after.get("revision", -1)):
                gate_receipt = recovered
        receipt = {
            "command_id": command["command_id"], "run_id": command["run_id"], "task_id": command["task_id"],
            "action": command["action"], "revision_before": view["revision"],
            "revision_after": after.get("revision"), "controller_receipt": result,
            "accepted_view": _verified_commit_view(after, result, command),
        }
        if readback_error:
            receipt["readback_error"] = readback_error
        if gate_receipt is not None:
            key = "v42_version_binding" if "binding_sha256" in gate_receipt else "v42_dispatch_gate"
            receipt[key] = gate_receipt
            if replay_only and is_claim_action:
                receipt["revision_before"] = command["expected_revision"]
                receipt["revision_after"] = result["revision"]
        if replay_only:
            receipt["claim_replay_only" if is_claim_action else "complete_replay_only"] = True
        missing_recovered_gate = bool(replay_only and is_claim_action and gate_type and gate_receipt is None)
        if missing_recovered_gate:
            receipt["gate_recovery"] = "NOT_VERIFIED"
        if completion_receipt is not None:
            key = ("v42_source_completion" if matches[0].get("stage") == "v42_source_lock" else
                   "v42_version_completion" if matches[0].get("stage") == "v42_docx" else
                   "v42_review_completion" if matches[0].get("stage") == "v42_version_review" else "v42_answer_completion")
            if matches[0].get("stage") == "v42_argumentation_review":
                key = "v42_argumentation_review_completion"
            receipt[key] = completion_receipt
        if command_action == "agent-link":
            receipt["execution_identity"] = data.get("execution_identity")
        if command_action == "complete":
            receipt["evidence_refs"] = [item for row in data.get("result", {}).get("results", []) for item in row.get("evidence", [])]
        append_receipt(run_dir / "controller-client-receipts.jsonl", receipt)
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        if not receipt["accepted_view"] or missing_recovered_gate:
            print(json.dumps({"ok": False, "error": "Controller receipt or required claim preflight is not verified; reconcile the same command before continuing"}), file=sys.stderr)
            return 2
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    # V4.2 captures JSON using UTF-8. On Windows a redirected Python child may
    # otherwise inherit a GBK code page and fail on Controller UI symbols.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
