from __future__ import annotations

import argparse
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


def main() -> int:
    parser = argparse.ArgumentParser(description="V5.0.1 isolated Workflow Controller client")
    parser.add_argument("--url", default=os.environ.get("V5_CONTROLLER_URL", ""))
    parser.add_argument("--token", default=os.environ.get("V5_CONTROLLER_TOKEN", ""))
    parser.add_argument("--token-file", default=os.environ.get("V5_CONTROLLER_TOKEN_FILE", ""))
    parser.add_argument("--run-dir", default=os.environ.get("V5_RUN_DIR", ""))
    parser.add_argument("--expected-run-id", default=os.environ.get("V5_RUN_ID", ""))
    parser.add_argument("--view", action="store_true")
    parser.add_argument("--consume-plan-approval", action="store_true", help="main Agent consumes the exact approved plan request")
    parser.add_argument("--action", choices=["start", "claim", "complete", "agent-link", "verify-deps", "block", "fail", "retry", "resume", "reconcile", "cancel", "set-checkpoint"])
    parser.add_argument("--task-id", default="")
    parser.add_argument("--data", default="{}", help="JSON object for the allowlisted action")
    parser.add_argument("--data-file", default="", help="read action data from a JSON file inside the isolated run directory")
    parser.add_argument("--command-file", default="", help="submit an exact saved command from the isolated run directory")
    parser.add_argument("--command-id", default="")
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
            allowed = {"start", "claim", "complete", "agent-link", "verify-deps", "block", "fail", "rework", "retry", "resume", "reconcile", "cancel", "set-checkpoint"}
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
        if not args.command_file:
            command = {
                "schema_version": 1,
                "command_id": args.command_id or str(uuid.uuid4()),
                "run_id": view["runId"],
                "plan_version": view["planVersion"],
                "task_id": args.task_id,
                "action": args.action,
                "expected_revision": view["revision"],
                "issued_at": datetime.now(timezone.utc).isoformat(),
                "data": data,
            }
            command_action = args.action
            command_task_id = args.task_id
            commands_dir = run_dir / "commands"
            commands_dir.mkdir(parents=True, exist_ok=True)
            command_path = commands_dir / f"{command['command_id']}.json"
            if command_path.exists():
                raise FileExistsError("command ID already has a saved request")
            command_path.write_text(json.dumps(command, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            result = request(url, token, "/command", command)
        except ControllerHttpError as exc:
            after = request(url, token, "/view")
            append_receipt(run_dir / "controller-client-receipts.jsonl", {
                "command_id": command["command_id"], "run_id": command["run_id"], "task_id": command["task_id"],
                "action": command["action"], "revision_before": view["revision"],
                "revision_after": after.get("revision"), "accepted_view": after.get("ok") is True,
                "controller_status": "rejected", "http_status": exc.status, "error": exc.detail[:500],
            })
            raise
        after = request(url, token, "/view")
        receipt = {
            "command_id": command["command_id"], "run_id": command["run_id"], "task_id": command["task_id"],
            "action": command["action"], "revision_before": view["revision"],
            "revision_after": after.get("revision"), "controller_receipt": result,
            "accepted_view": after.get("ok") is True,
        }
        if args.expected_run_id and after.get("runId") != args.expected_run_id:
            raise RuntimeError("post-commit view run_id did not match the bound run")
        if command_action == "agent-link":
            receipt["agent_id"] = data.get("agent_id")
        if command_action == "complete":
            receipt["evidence_refs"] = [item for row in data.get("result", {}).get("results", []) for item in row.get("evidence", [])]
        append_receipt(run_dir / "controller-client-receipts.jsonl", receipt)
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
