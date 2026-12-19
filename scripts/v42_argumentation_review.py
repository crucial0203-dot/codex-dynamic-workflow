"""Controller-bound independent review of V4.2 argumentation bundles."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
from typing import Any
from v42_prebuild_assemble import collect_accepted_drafts
from v42_version_binding import _ancestors
from v42_version_binding import select_current_answer_nodes
from v42_answer_evidence import DispatchGateError
from v42_dispatch_gate import V42_ROOT


def _bound(root: Path, ref: Any, label: str) -> tuple[Path, bytes, str]:
    if not isinstance(ref, dict) or set(ref) != {"path", "sha256"}:
        raise DispatchGateError(f"{label} must bind a path and SHA-256")
    rel = Path(ref["path"])
    if rel.is_absolute() or ".." in rel.parts:
        raise DispatchGateError(f"{label} must be run-local")
    path = (root / rel).resolve(strict=True)
    try: path.relative_to(root.resolve(strict=True))
    except ValueError as exc: raise DispatchGateError(f"{label} outside run") from exc
    raw = path.read_bytes(); digest = hashlib.sha256(raw).hexdigest()
    if digest.lower() != str(ref["sha256"]).lower(): raise DispatchGateError(f"{label} hash mismatch")
    return path, raw, digest



def accepted_reviewed_bundles(root: Path, view: dict, node: dict) -> list[dict]:
    """Re-open an accepted review artifact for downstream prebuild assembly."""
    root = root.resolve(strict=True)
    run_id = view.get("runId")
    if (node.get("stage") != "v42_argumentation_review" or node.get("status") != "completed"
            or not node.get("agentId") or not node.get("attemptId")):
        raise DispatchGateError("downstream review requires a completed argumentation-review node")
    results = ((node.get("acceptance") or {}).get("results") or [])
    hashes = {value.removeprefix("note:v42-argumentation-review-sha256:")
              for row in results if isinstance(row, dict) and row.get("criterion_id", "").startswith("v42-argumentation-review:")
              for value in (row.get("evidence") or []) if isinstance(value, str)
              and value.startswith("note:v42-argumentation-review-sha256:")}
    if len(hashes) != 1:
        raise DispatchGateError("accepted argumentation review hash is missing or ambiguous")
    digest = next(iter(hashes))
    note = "note:v42-argumentation-review-sha256:" + digest
    if not any(isinstance(r, dict) and r.get("decision") == "ACCEPTED" and r.get("run_id") == run_id
               and r.get("node_id") == node.get("id") and r.get("attempt_id") == node.get("attemptId")
               and r.get("agent_id") == node.get("agentId") and r.get("reviewer_id")
               and r.get("reviewer_id") != node.get("agentId") and note in (r.get("evidence") or [])
               for r in (node.get("reviewReceipts") or [])):
        raise DispatchGateError("accepted argumentation review lacks independent Controller review receipt")
    candidates = []
    for relative in node.get("output") or []:
        if not isinstance(relative, str): continue
        try:
            path = (root / relative).resolve(strict=True); path.relative_to(root)
            raw = path.read_bytes()
        except (OSError, ValueError): continue
        if hashlib.sha256(raw).hexdigest() == digest: candidates.append((path, raw))
    if len(candidates) != 1:
        raise DispatchGateError("accepted argumentation review artifact is missing or ambiguous")
    path, raw = candidates[0]
    record = json.loads(raw.decode("utf-8-sig"))
    if (record.get("schema") != "v42_argumentation_review.v1" or record.get("run_id") != run_id
            or record.get("task_id") != node.get("id") or record.get("reviewer_agent_id") != node.get("agentId")
            or record.get("attempt_id") != node.get("attemptId") or record.get("status") != "ACCEPTED"):
        raise DispatchGateError("accepted argumentation review artifact identity mismatch")
    entries = record.get("questions")
    if not isinstance(entries, list) or not entries:
        raise DispatchGateError("accepted argumentation review has no question entries")
    result = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("question_id"), str):
            raise DispatchGateError("accepted argumentation review question entry invalid")
        bundle_path, _, bundle_hash = _bound(root, entry.get("reviewed_bundle"), "reviewed bundle")
        if bundle_path not in {(root / item).resolve() for item in (node.get("output") or []) if isinstance(item, str)}:
            raise DispatchGateError("reviewed bundle is not a declared Controller output")
        result.append({"question_id": entry["question_id"], "bundle_path": str(bundle_path),
                       "bundle_sha256": bundle_hash})
    if len({x["question_id"] for x in result}) != len(result):
        raise DispatchGateError("accepted argumentation review repeats question IDs")
    return result

def validate_argumentation_review_completion(root: Path, view: dict, task_id: str, data: dict) -> dict:
    root = root.resolve(strict=True)
    if view.get("ok") is not True or view.get("freshness") != "confirmed_sync" or not view.get("runId"):
        raise DispatchGateError("argumentation review requires synchronized Controller view")
    nodes = {n.get("id"): n for n in view.get("nodes", []) if isinstance(n, dict)}
    node = nodes.get(task_id) or {}; run_id = view["runId"]
    ident = data.get("execution_identity") or {}
    if (node.get("stage") != "v42_argumentation_review" or node.get("status") != "running"
            or node.get("executionBackend") != "NATIVE_AGENT" or not isinstance(node.get("agentId"), str)
            or not node["agentId"].strip() or not isinstance(node.get("attemptId"), str)
            or not node["attemptId"].strip() or not isinstance(node.get("dispatchId"), str)
            or not node["dispatchId"].strip() or type(node.get("leaseEpoch")) is not int
            or node["leaseEpoch"] <= 0 or type(node.get("attemptProtocolVersion")) is not int
            or node["attemptProtocolVersion"] <= 0
            or ident.get("protocol_version") != node.get("attemptProtocolVersion")
            or ident.get("run_id") != run_id or ident.get("node_id") != task_id
            or ident.get("agent_id") != node.get("agentId") or ident.get("attempt_id") != node.get("attemptId")
            or ident.get("lease_epoch") != node.get("leaseEpoch") or ident.get("dispatch_id") != node.get("dispatchId")
            or ident.get("execution_backend") != "NATIVE_AGENT" or ident.get("thread_id") is not None
            or ident.get("turn_id") is not None):
        raise DispatchGateError("argumentation review attempt identity mismatch")
    answer_nodes = select_current_answer_nodes(nodes, node)
    qids = list(dict.fromkeys(q for _, ids in answer_nodes for q in ids))
    mapping = {n["id"]: ids for n, ids in answer_nodes}
    drafts = collect_accepted_drafts(root, view, run_id=run_id, question_ids=qids,
                                     selected_nodes=list(mapping), selected_question_ids=mapping)
    authors = {qid: next(d["agent_id"] for d in drafts if qid in d["question_ids"]) for qid in qids}
    if node["agentId"] in set(authors.values()):
        raise DispatchGateError("answer Agent cannot review its own argumentation bundle")
    results = (data.get("result") or {}).get("results") or []
    out = (data.get("result") or {}).get("v42_argumentation_review")
    path, raw, digest = _bound(root, out, "argumentation review record")
    declared = {(root / x).resolve() for x in (node.get("output") or []) if isinstance(x, str)}
    if path not in declared:
        raise DispatchGateError("argumentation review record is not a declared Controller output")
    receipt_note = "note:v42-argumentation-review-sha256:" + digest
    if not any(isinstance(r, dict) and r.get("criterion_id", "").startswith("v42-argumentation-review:")
               and r.get("passed") is True and receipt_note in (r.get("evidence") or []) for r in results):
        raise DispatchGateError("each argumentation review criterion must bind the review record hash")
    record = json.loads(raw.decode("utf-8-sig"))
    if (record.get("schema") != "v42_argumentation_review.v1" or record.get("run_id") != run_id
            or record.get("plan_version") != view.get("planVersion") or record.get("task_id") != task_id
            or record.get("reviewer_agent_id") != node.get("agentId")
            or record.get("attempt_id") != node.get("attemptId")
            or record.get("lease_epoch") != node.get("leaseEpoch")
            or record.get("dispatch_id") != node.get("dispatchId") or record.get("status") != "ACCEPTED"):
        raise DispatchGateError("argumentation review record identity/status mismatch")
    if not any(isinstance(r, dict) and r.get("decision") == "ACCEPTED"
               and r.get("run_id") == run_id and r.get("node_id") == task_id
               and r.get("attempt_id") == node.get("attemptId") and r.get("lease_epoch") == node.get("leaseEpoch")
               and r.get("dispatch_id") == node.get("dispatchId") and r.get("agent_id") == node.get("agentId")
               and isinstance(r.get("reviewer_id"), str) and r["reviewer_id"] != node.get("agentId")
               and receipt_note in (r.get("evidence") or []) for r in (node.get("reviewReceipts") or [])):
        raise DispatchGateError("argumentation review record lacks an accepted independent Controller review receipt")
    entries = record.get("questions")
    if not isinstance(entries, list) or {x.get("question_id") for x in entries if isinstance(x, dict)} != set(qids) or len(entries) != len(qids):
        raise DispatchGateError("argumentation review must cover each question exactly once")
    engine_path = V42_ROOT / "scripts" / "argumentation_engine.py"
    if not engine_path.is_file(): raise DispatchGateError("registered V4.2 argumentation engine unavailable")
    import importlib.util, sys
    spec = importlib.util.spec_from_file_location("v54_bound_argumentation_engine", engine_path)
    if not spec or not spec.loader: raise DispatchGateError("cannot load V4.2 argumentation validator")
    engine = importlib.util.module_from_spec(spec); sys.modules[spec.name] = engine; spec.loader.exec_module(engine)
    by_qid = {x["question_id"]: x for x in entries}
    for draft in drafts:
        for row in draft["question_files"]:
            qid = row["question_id"]; entry = by_qid.get(qid)
            if (not entry or entry.get("answer_agent_id") != authors[qid]
                    or entry.get("reviewer_agent_id") != node["agentId"]
                    or entry.get("answer_sha256") != row["files"]["answer"]["sha256"]):
                raise DispatchGateError(f"{qid}: answer/reviewer identities or locked answer hash mismatch")
            answer = row["files"]["answer"]
            source_path, _, _ = _bound(root, entry.get("source_bundle"), f"{qid} source bundle")
            reviewed_path, _, _ = _bound(root, entry.get("reviewed_bundle"), f"{qid} reviewed bundle")
            source_node = nodes[draft["task_id"]]
            source_outputs = {(root / x).resolve() for x in (source_node.get("output") or []) if isinstance(x, str)}
            if source_path not in source_outputs:
                raise DispatchGateError(f"{qid}: source bundle is not a declared answer output")
            source_digest = hashlib.sha256(source_path.read_bytes()).hexdigest()
            source_note = "note:v42-argumentation-bundle-sha256:" + source_digest
            if not any(isinstance(r, dict) and r.get("decision") == "ACCEPTED"
                       and r.get("run_id") == run_id and r.get("node_id") == draft["task_id"]
                       and r.get("attempt_id") == draft["attempt_id"] and r.get("agent_id") == authors[qid]
                       and r.get("reviewer_id") and r.get("reviewer_id") != authors[qid]
                       and source_note in (r.get("evidence") or []) for r in (source_node.get("reviewReceipts") or [])):
                raise DispatchGateError(f"{qid}: original bundle hash lacks accepted answer-node review receipt")
            if reviewed_path not in declared:
                raise DispatchGateError(f"{qid}: reviewed bundle is not a declared Controller output")
            for bundle_path in (source_path, reviewed_path):
                bundle = json.loads(bundle_path.read_text(encoding="utf-8-sig"))
                if bundle.get("question_id") != qid or bundle.get("answer", {}).get("sha256") != answer["sha256"]:
                    raise DispatchGateError(f"{qid}: bundle does not bind the accepted answer bytes")
            source = json.loads(source_path.read_text(encoding="utf-8-sig")); reviewed = json.loads(reviewed_path.read_text(encoding="utf-8-sig"))
            source_locked = {key: value for key, value in source.items() if key != "review"}
            reviewed_locked = {key: value for key, value in reviewed.items() if key != "review"}
            if source_locked != reviewed_locked:
                raise DispatchGateError(f"{qid}: review changed locked bundle identity or evidence references")
            issues = engine.validate_bundle_file(reviewed_path, qid, evidence_root=root)
            if issues: raise DispatchGateError(f"{qid}: V4.2 argumentation Gate failed: " + "; ".join(issues))
            review_path, review_raw, _ = _bound(root, reviewed.get("review"), f"{qid} reviewed bundle review")
            if review_path not in declared:
                raise DispatchGateError(f"{qid}: reviewed bundle review file is not a declared Controller output")
            review = json.loads(review_raw.decode("utf-8-sig"))
            if (review.get("review_mode") != "independent_agent" or review.get("author_id") != authors[qid]
                    or review.get("reviewer_id") != node["agentId"] or review.get("author_id") == review.get("reviewer_id")):
                raise DispatchGateError(f"{qid}: bundle review identities are not independent and Controller-bound")
    return {"schema": "v42_argumentation_review_receipt.v1", "record_sha256": digest,
            "reviewed_questions": qids, "reviewer_agent_id": node["agentId"], "status": "PASSED"}
