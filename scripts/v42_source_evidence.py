"""Check source-lock output before client completion; not substantive review."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from v42_dispatch_gate import DispatchGateError, _load_bound_file


def validate_source_completion(run_dir: Path, view: dict[str, Any], task_id: str, data: dict[str, Any],
                               *, allow_terminal_reconcile: bool = False) -> dict[str, Any]:
    root = run_dir.resolve(strict=True)
    if view.get("ok") is not True or view.get("freshness") != "confirmed_sync" or type(view.get("revision")) is not int:
        raise DispatchGateError("source completion requires synchronized Controller view")
    nodes = [n for n in view.get("nodes", []) if isinstance(n, dict) and n.get("id") == task_id]
    allowed_statuses = {"running"} if not allow_terminal_reconcile else {"unknown", "reconciling"}
    if len(nodes) != 1 or nodes[0].get("status") not in allowed_statuses or nodes[0].get("stage") != "v42_source_lock":
        raise DispatchGateError("source completion requires a running node or a terminally reconciled source-lock node")
    if allow_terminal_reconcile:
        terminal_evidence = data.get("termination_evidence") if isinstance(data, dict) else None
        if (not isinstance(terminal_evidence, list) or not terminal_evidence
                or any(not isinstance(item, str) or not item.strip() for item in terminal_evidence)):
            raise DispatchGateError("source reconciliation requires native terminal evidence")
    node = nodes[0]
    ident = data.get("execution_identity") if isinstance(data, dict) else None
    expected = {"protocol_version": node.get("attemptProtocolVersion"), "run_id": view.get("runId"),
                "node_id": task_id, "attempt_id": node.get("attemptId"), "lease_epoch": node.get("leaseEpoch"),
                "dispatch_id": node.get("dispatchId"), "agent_id": node.get("agentId"),
                "execution_backend": "NATIVE_AGENT", "thread_id": None, "turn_id": None}
    if (not isinstance(ident, dict) or ident != expected or node.get("executionBackend") != "NATIVE_AGENT"
            or any(not isinstance(expected[k], str) or not expected[k].strip()
                   for k in ("run_id", "node_id", "attempt_id", "dispatch_id", "agent_id"))
            or type(expected["lease_epoch"]) is not int or expected["lease_epoch"] <= 0
            or type(expected["protocol_version"]) is not int or expected["protocol_version"] <= 0):
        raise DispatchGateError("source completion attempt identity mismatch")
    result = data.get("result")
    if not isinstance(result, dict) or result.get("task_id") != task_id:
        raise DispatchGateError("source completion result mismatch")
    ref = result.get("v42_source_manifest")
    raw = _load_bound_file(root, ref, "source manifest")
    digest = hashlib.sha256(raw).hexdigest()
    outputs = result.get("artifact_paths")
    if not isinstance(outputs, list) or (root / ref["path"]).resolve() not in {
            (root / path).resolve() for path in outputs if isinstance(path, str)}:
        raise DispatchGateError("source manifest not declared as an output")
    try:
        manifest = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeError) as exc:
        raise DispatchGateError("source manifest invalid JSON") from exc
    if (not isinstance(manifest, dict) or manifest.get("run_id") != expected["run_id"]
            or manifest.get("node_id") != task_id or manifest.get("attempt_id") != expected["attempt_id"]
            or manifest.get("lease_epoch") != expected["lease_epoch"]
            or manifest.get("dispatch_id") != expected["dispatch_id"]
            or manifest.get("plan_version") != view.get("planVersion")):
        raise DispatchGateError("source manifest identity mismatch")
    kind = manifest.get("question_source_kind", "scanned")
    if kind not in {"scanned", "born_digital"}:
        raise DispatchGateError("unsupported question source kind")
    key = "question_source" if kind == "born_digital" else "question_scan"
    sources = manifest.get("sources")
    rows = [row for row in sources if isinstance(row, dict) and row.get("id") == key] if isinstance(sources, list) else []
    if len(rows) != 1 or rows[0].get("hash_match") is not True:
        raise DispatchGateError("question source missing or ambiguous")
    row = rows[0]
    digest_python, digest_ps = row.get("sha256_python"), row.get("sha256_powershell")
    if not isinstance(digest_python, str) or not isinstance(digest_ps, str) or digest_python.lower() != digest_ps.lower():
        raise DispatchGateError("question source hashes disagree")
    source_raw = _load_bound_file(root, {"path": row.get("path"), "sha256": digest_python}, "question source")
    if (root / row["path"]).resolve() not in {(root / path).resolve() for path in outputs if isinstance(path, str)}:
        raise DispatchGateError("question source not declared as an output")
    if not source_raw.strip():
        raise DispatchGateError("question source is empty")
    if kind == "born_digital":
        try:
            source = json.loads(source_raw.decode("utf-8-sig"))
        except (ValueError, UnicodeError) as exc:
            raise DispatchGateError("digital source invalid JSON") from exc
        questions = source.get("questions") if isinstance(source, dict) else None
        if (not isinstance(questions, list) or not questions
                or any(not isinstance(q, dict) or set(q) != {"question_id", "question_text"}
                       or not isinstance(q["question_id"], str) or not q["question_id"].strip()
                       or not isinstance(q["question_text"], str) or not q["question_text"].strip() for q in questions)
                or len({q["question_id"] for q in questions}) != len(questions)):
            raise DispatchGateError("digital source question structure invalid")
    note = "note:source-manifest-sha256:" + digest
    if not any(isinstance(r, dict) and r.get("decision") == "ACCEPTED"
               and all(r.get(k) == expected[k] for k in ("run_id", "node_id", "attempt_id", "lease_epoch", "dispatch_id", "agent_id"))
               and isinstance(r.get("reviewer_id"), str) and r["reviewer_id"].strip()
               and r["reviewer_id"] != expected["agent_id"] and note in (r.get("evidence") or [])
               for r in (node.get("reviewReceipts") or [])):
        raise DispatchGateError("source manifest lacks independent Controller review")
    return {"source_manifest_sha256": digest, "question_source_kind": kind,
            "question_source_sha256": digest_python.lower(), "status": "BINDING_ONLY_NOT_SEMANTIC_ACCEPTANCE"}
