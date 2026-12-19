"""Submit a run-bound V5.4 plan decision after explicit user authorization."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.controller_client import append_receipt, local_url, request


EXPECTED_STATUS = {
    "approved": "decided_approved",
    "rejected": "rejected",
    "modified": "revision_requested",
    "closed": "closed",
}


def decide(*, url: str, token_file: str | Path, run_dir: str | Path,
           expected_run_id: str, outcome: str, comment: str,
           confirmed: bool, expected_plan_sha256: str = "", expected_request_id: str = "") -> dict:
    """Apply one exact pending plan decision; Controller remains authoritative."""
    if not confirmed:
        raise ValueError("explicit confirmation is required before writing a plan decision")
    if outcome not in EXPECTED_STATUS:
        raise ValueError("unsupported plan decision outcome")
    if not comment.strip():
        raise ValueError("plan decision comment must be non-empty")

    safe_url = local_url(url)
    run_path = Path(run_dir).resolve()
    try:
        run_path.relative_to(ROOT.resolve())
    except ValueError as exc:
        raise ValueError("run directory must be inside this V5 project") from exc
    token_path = Path(token_file).resolve()
    try:
        token_path.relative_to(run_path)
    except ValueError as exc:
        raise ValueError("token file must be inside the exact isolated run directory") from exc
    if not token_path.is_file():
        raise ValueError("run-bound token file does not exist")
    token = token_path.read_text(encoding="utf-8").strip()
    if not token:
        raise ValueError("run-bound token file is empty")

    view = request(safe_url, token, "/view")
    if not view.get("ok") or view.get("freshness") != "confirmed_sync" or view.get("runId") != expected_run_id:
        raise ValueError("Controller view does not match the expected run_id")
    approval = view.get("approval")
    if not isinstance(approval, dict) or approval.get("status") != "pending":
        raise ValueError("Controller has no pending plan approval to decide")
    identity = {key: approval.get(key) for key in ("request_id", "run_id", "plan_version", "plan_sha256")}
    if not all(identity.values()) or identity["run_id"] != expected_run_id:
        raise ValueError("pending approval is not bound to this run")
    if identity["plan_version"] != view.get("planVersion"):
        raise ValueError("pending approval plan_version does not match the current view")
    if outcome == "approved":
        if (not expected_request_id or not expected_plan_sha256
                or len(expected_plan_sha256) != 64
                or any(c not in "0123456789abcdef" for c in expected_plan_sha256)):
            raise ValueError("approved decision requires the explicitly confirmed request ID and lowercase plan SHA-256")
        if identity["request_id"] != expected_request_id or identity["plan_sha256"] != expected_plan_sha256:
            raise ValueError("pending approval differs from explicitly confirmed request ID or plan SHA-256")

    decision = {**identity, "outcome": outcome, "comment": comment.strip()}
    result = request(safe_url, token, "/plan-approval", decision)
    append_receipt(run_path / "controller-client-receipts.jsonl", {
        "kind": "plan_approval_decision", **result,
    })
    after = request(safe_url, token, "/view")
    if not after.get("ok") or after.get("freshness") != "confirmed_sync" or after.get("runId") != expected_run_id:
        raise RuntimeError("decision was submitted, but the post-decision Controller view is unavailable")
    actual = after.get("approval", {})
    if any(actual.get(key) != identity[key] for key in identity):
        raise RuntimeError("post-decision approval identity changed")
    if actual.get("status") != EXPECTED_STATUS[outcome]:
        raise RuntimeError("Controller did not retain the requested plan decision")
    return {"decision": result, "approval": actual, "revision": after.get("revision")}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="authenticated Controller loopback URL")
    parser.add_argument("--token-file", required=True, help="token file inside the exact run directory")
    parser.add_argument("--run-dir", required=True, help="isolated run directory inside this project")
    parser.add_argument("--expected-run-id", required=True)
    parser.add_argument("--expected-plan-sha256", default="", help="exact approved Controller plan hash")
    parser.add_argument("--expected-request-id", default="", help="exact Controller approval request ID")
    parser.add_argument("--outcome", choices=sorted(EXPECTED_STATUS), required=True)
    parser.add_argument("--comment", required=True)
    parser.add_argument("--confirmed", action="store_true", required=True,
                        help="assert that the user explicitly authorized this exact plan decision")
    args = parser.parse_args(argv)
    try:
        result = decide(url=args.url, token_file=args.token_file, run_dir=args.run_dir,
                        expected_run_id=args.expected_run_id, outcome=args.outcome,
                        comment=args.comment, confirmed=args.confirmed,
                        expected_plan_sha256=args.expected_plan_sha256, expected_request_id=args.expected_request_id)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
