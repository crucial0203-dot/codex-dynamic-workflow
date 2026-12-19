"""Build a non-passing draft acceptance payload from bound preflight files.

This is an adapter to the existing V4.2 gate, not a gate or an approval.
It never invents answer coverage, review, law or textbook findings.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

from v42_dispatch_gate import (AUTHORITY_ROOT, V42_ROOT, DispatchGateError, _load_bound_file,
    _load_current_authorities, _verify_authority_receipt)
from v42_version_binding import (_accepted_native, _ancestors, _validate_reviewed_draft_files,
    _check_textbook_consistency, _check_not_found_review_refs, REQUIRED_PREBUILD_REVIEW_SECTIONS)
from v42_version_binding import select_current_answer_nodes

REVIEW_SECTION_FIELDS = frozenset({"layers", "independent_review", "traceability", "law_source_checks",
    "textbook_checks", "argumentation_bundles", "source_material_checks", "case_analysis_applicable",
    "case_fact_sources", "independent_review_ref", "agent_dispatch", "professional_result_acceptance",
    "q10_exception_record", "document_required_blocks"})


def _requires_v2_review(view: dict) -> bool:
    for node in view.get("nodes", []):
        if not isinstance(node, dict) or node.get("stage") != "v42_docx":
            continue
        for criterion in node.get("acceptanceCriteria", []):
            if not isinstance(criterion, dict) or criterion.get("criterion_id") not in {"v42-document-contract:v2", "v42-document-contract:v3"}:
                continue
            try:
                return json.loads(criterion.get("description", "{}")).get("schema") in {"v42_document_contract.v2", "v42_document_contract.v3"}
            except (TypeError, json.JSONDecodeError):
                return True
    return False

def _requires_v3_argumentation_review(view: dict) -> bool:
    for node in view.get("nodes", []):
        if not isinstance(node, dict) or node.get("stage") != "v42_docx":
            continue
        for criterion in node.get("acceptanceCriteria", []):
            if isinstance(criterion, dict) and criterion.get("criterion_id") == "v42-document-contract:v3":
                try:
                    if json.loads(criterion.get("description", "{}")).get("schema") == "v42_document_contract.v3":
                        return True
                except (TypeError, json.JSONDecodeError):
                    return False
    return False



def import_review_sections(payload: dict, record: dict) -> None:
    """Copy reviewer-authored claims, without treating them as validated facts."""
    sections = record.get("prebuild_sections")
    if not isinstance(sections, dict) or not sections:
        raise DispatchGateError("review record has no prebuild_sections")
    unknown = set(sections) - REVIEW_SECTION_FIELDS
    if unknown:
        raise DispatchGateError("review sections contain forbidden fields: " + ", ".join(sorted(unknown)))
    if "traceability" in sections:
        rows = sections["traceability"]
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise DispatchGateError("review traceability is invalid")
        old = {(row["question_id"], row["requirement_id"]): row for row in payload["traceability"]}
        new = {(row.get("question_id"), row.get("requirement_id")): row for row in rows}
        if len(old) != len(payload["traceability"]) or len(new) != len(rows) or set(old) != set(new):
            raise DispatchGateError("review traceability differs from locked question requirements")
        if any(new[key].get("original_requirement") != old[key].get("original_requirement") for key in old):
            raise DispatchGateError("review traceability changes original requirement text")
    normalized_sections = dict(sections)
    if "document_required_blocks" in normalized_sections:
        blocks = normalized_sections["document_required_blocks"]
        if not isinstance(blocks, list) or any(not isinstance(item, str) for item in blocks):
            raise DispatchGateError("review document_required_blocks must be an array of block-name strings")
        if len(blocks) != len(set(blocks)) or any(item not in {"bookbox", "statute"} for item in blocks):
            raise DispatchGateError("review document_required_blocks contains duplicate or unsupported block names")
    if "q10_exception_record" in normalized_sections:
        exception = normalized_sections["q10_exception_record"]
        question_ids = payload.get("question_ids", [])
        if isinstance(exception, dict) and exception.get("status") == "NOT_APPLICABLE":
            if "Q10" in question_ids:
                raise DispatchGateError("Q10 exception cannot be NOT_APPLICABLE when Q10 is in the locked question set")
            if set(exception) != {"status", "reason"} or not isinstance(exception.get("reason"), str) or not exception["reason"].strip():
                raise DispatchGateError("NOT_APPLICABLE Q10 exception requires only status and a non-empty reason")
            # Canonical absence is null. Never serialize a placeholder object
            # as if it were a hash-bound user exception record.
            normalized_sections["q10_exception_record"] = None
        elif exception is not None and not isinstance(exception, dict):
            raise DispatchGateError("review q10_exception_record must be a hash-bound reference or null")
    # Review sections can arrive separately. Validate the prospective merged
    # state before mutating the draft so neither import order hides a conflict.
    _check_textbook_consistency({**payload, **normalized_sections})
    for key, value in normalized_sections.items():
        if key == "document_required_blocks":
            payload["document_checks"]["required_blocks"] = value
        else:
            payload[key] = value
    payload["review_sections_status"] = "REVIEWER_CLAIMS_NOT_GATE_VERIFIED"


def _validate_review_sections_before_complete(sections: dict, question_ids: list[str]) -> None:
    """Apply the same structural checks before a review node can be completed.

    The version-binding check proves identity and provenance; this check keeps
    malformed reviewer claims from becoming a completed node and only failing
    later when the DOCX prebuild payload is assembled.
    """
    traceability = sections.get("traceability")
    if not isinstance(traceability, list) or not traceability or any(not isinstance(row, dict) for row in traceability):
        raise DispatchGateError("review traceability is invalid")
    baseline = []
    seen = set()
    covered_questions = set()
    for row in traceability:
        qid, requirement_id = row.get("question_id"), row.get("requirement_id")
        original = row.get("original_requirement")
        if (not isinstance(qid, str) or qid not in question_ids
                or not isinstance(requirement_id, str) or not requirement_id.strip()
                or not isinstance(original, str) or not original.strip()):
            raise DispatchGateError("review traceability row identity or original requirement is invalid")
        key = (qid, requirement_id)
        if key in seen:
            raise DispatchGateError("review traceability contains duplicate requirements")
        seen.add(key)
        covered_questions.add(qid)
        baseline.append({"question_id": qid, "requirement_id": requirement_id,
                         "original_requirement": original})
    if covered_questions != set(question_ids):
        raise DispatchGateError("review traceability does not cover every locked question")
    # Reuse the ingestion validator instead of maintaining a second schema.
    # The baseline binds identities to the review's own rows here; the later
    # prebuild assembly still compares those rows with the locked Question Contract.
    draft = {"question_ids": question_ids, "traceability": baseline,
             "document_checks": {"required_blocks": None}}
    import_review_sections(draft, {"prebuild_sections": sections})


def _validate_current_prebuild_gate(payload: dict, *, evidence_root: Path | None = None) -> tuple[str, str]:
    """Run the registered V4.2 prebuild gate before accepting review completion."""
    registry_path = AUTHORITY_ROOT / "04-通用工作流" / "经济法V4.2工作流注册表.json"
    try:
        registry = json.loads(registry_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DispatchGateError("cannot load current V4.2 implementation registry") from exc
    entries = registry.get("implementation_files")
    matches = [item for item in entries if isinstance(item, dict)
               and item.get("key") == "acceptance_gates"] if isinstance(entries, list) else []
    if len(matches) != 1 or matches[0].get("path") != "scripts/acceptance_gates.py":
        raise DispatchGateError("registered V4.2 acceptance gate is missing or ambiguous")
    path = V42_ROOT / matches[0]["path"]
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise DispatchGateError("registered V4.2 acceptance gate is unavailable") from exc
    digest = hashlib.sha256(raw).hexdigest()
    if digest != matches[0].get("sha256"):
        raise DispatchGateError("registered V4.2 acceptance gate SHA-256 mismatch")
    spec = importlib.util.spec_from_file_location("v42_review_completion_acceptance", path)
    if not spec or not spec.loader:
        raise DispatchGateError("cannot load registered V4.2 acceptance gate")
    module = importlib.util.module_from_spec(spec)
    scripts = str(V42_ROOT / "scripts")
    added = scripts not in sys.path
    if added:
        sys.path.insert(0, scripts)
    try:
        spec.loader.exec_module(module)
        issues = module.validate_final_acceptance(payload, phase="prebuild", evidence_root=evidence_root)
        if issues:
            raise DispatchGateError("V4.2 prebuild acceptance blocked before review completion: "
                                    + "; ".join(issues[:8]))
        exception, error = module._load_q10_exception(payload, evidence_root=evidence_root)
        if error or (exception is not None and "Q10" not in payload.get("question_ids", [])):
            raise DispatchGateError("V4.2 Q10 exception binding invalid before review completion")
        status = "PASSED_WITH_EXCEPTION" if exception is not None else "PASSED"
        payload_digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        return status, payload_digest
    finally:
        if added:
            sys.path.remove(scripts)


def _bind_not_found_artifacts(root: Path, payload: dict) -> None:
    """Bind search review files to the existing artifact inventory."""
    for item in payload.get("textbook_checks", []):
        if not isinstance(item, dict) or item.get("conclusion") != "not_found":
            continue
        ref = {"path": item.get("candidate_review_ref"), "sha256": item.get("candidate_review_sha256")}
        raw_review = _load_bound_file(root, ref, "textbook candidate review")
        if not raw_review.strip():
            raise DispatchGateError("textbook candidate review is empty")
        review_path = (root / ref["path"]).resolve(strict=True)
        existing = [a for a in payload["evidence_artifacts"]
                    if (root / a["path"]).resolve() == review_path]
        if existing and any(a["sha256"].lower() != ref["sha256"].lower() for a in existing):
            raise DispatchGateError("textbook candidate review artifact hash conflict")
        if not existing:
            payload["evidence_artifacts"].append({"path": str(review_path), "sha256": ref["sha256"]})


def _read_ref(root: Path, ref: dict, label: str) -> tuple[bytes, dict]:
    raw = _load_bound_file(root, ref, label)
    try:
        obj = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise DispatchGateError(f"{label}: invalid JSON") from exc
    if not isinstance(obj, dict):
        raise DispatchGateError(f"{label}: expected object")
    return raw, obj


def collect_accepted_drafts(root: Path, view: dict, *, run_id: str, question_ids: list[str],
                            selected_nodes: list[str] | None = None,
                            selected_question_ids: dict[str, list[str]] | None = None,
                            preflight_answer_sha256: str | None = None) -> list[dict]:
    """Collect hash-bound native draft manifests; this is not substantive review."""
    if view.get("ok") is not True or view.get("freshness") != "confirmed_sync" or view.get("runId") != run_id:
        raise DispatchGateError("draft collection requires a synchronized matching Controller view")
    if selected_nodes is not None and (not selected_nodes or len(set(selected_nodes)) != len(selected_nodes)):
        raise DispatchGateError("selected answer nodes must be non-empty and unique")
    if selected_question_ids is not None:
        if (selected_nodes is None or set(selected_question_ids) != set(selected_nodes)
                or any(not isinstance(qids, list) or not qids or len(qids) != len(set(qids))
                       for qids in selected_question_ids.values())
                or set(q for qids in selected_question_ids.values() for q in qids) != set(question_ids)):
            raise DispatchGateError("selected answer question mapping is invalid")
    collected, seen, found_nodes = [], set(), set()
    for node in view.get("nodes", []):
        if selected_nodes is not None and node.get("id") not in selected_nodes:
            continue
        criteria = node.get("acceptanceCriteria") or []
        qids = [c["criterion_id"][len("v42-question:"):] for c in criteria if isinstance(c, dict)
                and isinstance(c.get("criterion_id"), str) and c["criterion_id"].startswith("v42-question:")]
        if not qids or node.get("status") != "completed":
            continue
        active_qids = selected_question_ids.get(node["id"], []) if selected_question_ids is not None else qids
        if (len(qids) != len(set(qids)) or not set(qids).issubset(set(question_ids))
                or not set(active_qids).issubset(set(qids)) or seen.intersection(active_qids)):
            raise DispatchGateError("accepted draft question identity is missing, duplicate or out of scope")
        _accepted_native(node, run_id)
        results = (node.get("acceptance") or {}).get("results") or []
        note_sets = []
        for qid in qids:
            rows = [row for row in results if isinstance(row, dict) and row.get("criterion_id") == "v42-question:" + qid
                    and row.get("passed") is True]
            if len(rows) != 1:
                raise DispatchGateError("accepted draft has no unique passed question receipt")
            note_sets.append({s.removeprefix("note:v42-answer-evidence-sha256:") for s in rows[0].get("evidence", [])
                              if isinstance(s, str) and s.startswith("note:v42-answer-evidence-sha256:")})
        common = set.intersection(*note_sets) if note_sets else set()
        if len(common) != 1:
            raise DispatchGateError("accepted draft manifest hash is missing or ambiguous")
        digest = next(iter(common))
        candidates = []
        for output in node.get("output") or []:
            if not isinstance(output, str):
                continue
            path = (root / output).resolve()
            try:
                path.relative_to(root.resolve())
                raw = path.read_bytes()
            except (ValueError, OSError):
                continue
            if hashlib.sha256(raw).hexdigest() == digest:
                candidates.append((path, raw))
        if len(candidates) != 1:
            raise DispatchGateError("accepted draft manifest is unavailable or ambiguous")
        path, raw = candidates[0]
        textbook_items = _validate_reviewed_draft_files(root, raw, node, run_id, qids)
        textbook_items = [item for item in textbook_items if item.get("question_id") in active_qids]
        manifest = json.loads(raw.decode("utf-8-sig"))
        declared = {(root / output).resolve() for output in (node.get("output") or []) if isinstance(output, str)}
        question_files = []
        for row in manifest["questions"]:
            files = {}
            for key in ("answer", "argument_plan", "evidence_manifest"):
                ref = row[key]
                file_path = (root / ref["path"]).resolve(strict=True)
                if file_path not in declared:
                    raise DispatchGateError(f"accepted draft {key} not declared as Controller output")
                files[key] = {"path": str(file_path), "sha256": ref["sha256"]}
            answer_digest = files["answer"]["sha256"]
            relation = ("NOT_COMPARED" if preflight_answer_sha256 is None else
                        "SAME_BYTES" if answer_digest == preflight_answer_sha256 else "DIFFERENT_VERSION_REVIEW_REQUIRED")
            if row["question_id"] in active_qids:
                question_files.append({"question_id": row["question_id"], "files": files,
                                       "preflight_answer_relation": relation})
        if {row["question_id"] for row in question_files} != set(active_qids):
            raise DispatchGateError("selected answer version lacks complete question evidence")
        collected.append({"task_id": node["id"], "agent_id": node["agentId"], "attempt_id": node["attemptId"],
                          "question_ids": active_qids, "path": str(path), "sha256": digest,
                          "question_files": question_files, "textbook_items": textbook_items,
                          "status": "ACCEPTED_DRAFT_NOT_PROFESSIONALLY_VERIFIED"})
        seen.update(active_qids)
        found_nodes.add(node["id"])
    if selected_nodes is not None and found_nodes != set(selected_nodes):
        raise DispatchGateError("selected answer node is not an accepted completed draft")
    return collected


def validate_review_record(root: Path, view: dict, *, run_id: str, review_node_id: str,
                           review_record: Path, answer_sha256: str, source_sha256: str,
                           drafts: list[dict]) -> dict:
    """Check accepted review provenance early; not a professional gate decision."""
    if view.get("ok") is not True or view.get("freshness") != "confirmed_sync" or view.get("runId") != run_id:
        raise DispatchGateError("review check requires a synchronized matching Controller view")
    nodes = [n for n in view.get("nodes", []) if n.get("id") == review_node_id]
    if len(nodes) != 1:
        raise DispatchGateError("review node missing or ambiguous")
    node = nodes[0]
    ident = _accepted_native(node, run_id)
    nodes_by_id = {n.get("id"): n for n in view.get("nodes", []) if isinstance(n, dict)}
    if not {draft.get("task_id") for draft in drafts}.issubset(_ancestors(nodes_by_id, node)):
        raise DispatchGateError("review node does not depend on every selected answer node")
    path = review_record.resolve(strict=True)
    try:
        path.relative_to(root.resolve(strict=True))
    except ValueError as exc:
        raise DispatchGateError("review record outside run") from exc
    if path not in {(root / p).resolve() for p in (node.get("output") or []) if isinstance(p, str)}:
        raise DispatchGateError("review record is not an accepted Controller output")
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    record = json.loads(raw.decode("utf-8-sig"))
    require_v2 = _requires_v2_review(view)
    if (record.get("schema") != ("v42_version_review.v2" if require_v2 else "v42_version_review.v1") or record.get("run_id") != run_id
            or record.get("review_node_id") != review_node_id or record.get("reviewer_agent_id") != ident["agent_id"]
            or record.get("status") != "ACCEPTED" or record.get("reviewed_answer_sha256") != answer_sha256
            or (require_v2 and (record.get("answer_quality_status") != "ACCEPTED"
                                or record.get("prebuild_gate_result") != "PASSED"))
            or record.get("docx_source_sha256") != source_sha256):
        raise DispatchGateError("review record identity, status or version mismatch")
    refs = record.get("draft_evidence")
    if not drafts or not isinstance(refs, list) or len(refs) != len(drafts):
        raise DispatchGateError("review record lacks complete draft evidence bindings")
    if len({r.get("task_id") for r in refs if isinstance(r, dict)}) != len(refs):
        raise DispatchGateError("review record draft bindings are duplicate or invalid")
    for draft in drafts:
        matches = [r for r in refs if isinstance(r, dict) and r.get("task_id") == draft["task_id"]]
        if (len(matches) != 1 or matches[0].get("sha256") != draft["sha256"]
                or (root / str(matches[0].get("path", ""))).resolve() != Path(draft["path"]).resolve()
                or draft["agent_id"] == ident["agent_id"]):
            raise DispatchGateError("review record draft binding or independent reviewer mismatch")
    note = "note:version-review-sha256:" + digest
    if not any(isinstance(r, dict) and r.get("decision") == "ACCEPTED"
               and r.get("run_id") == run_id and r.get("node_id") == review_node_id
               and r.get("attempt_id") == ident["attempt_id"] and r.get("lease_epoch") == ident["lease_epoch"]
               and r.get("dispatch_id") == ident["dispatch_id"] and r.get("agent_id") == ident["agent_id"]
               and r.get("reviewer_id") and r["reviewer_id"] != ident["agent_id"] and note in (r.get("evidence") or [])
               for r in (node.get("reviewReceipts") or [])):
        raise DispatchGateError("review record hash lacks independent Controller review receipt")
    return {"path": str(path), "sha256": digest, "review_node_id": review_node_id,
            "reviewer_agent_id": ident["agent_id"], "status": "REVIEW_PROVENANCE_ONLY_NOT_FULL_VERSION_OR_PROFESSIONAL_ACCEPTANCE"}


def validate_review_completion(root: Path, view: dict, task_id: str, data: dict) -> dict:
    """Check draft bindings before completing an explicitly marked review node."""
    root = root.resolve(strict=True)
    run_id = view.get("runId")
    if view.get("ok") is not True or view.get("freshness") != "confirmed_sync" or not run_id:
        raise DispatchGateError("review completion requires synchronized Controller view")
    nodes = {n.get("id"): n for n in view.get("nodes", []) if isinstance(n, dict)}
    node = nodes.get(task_id) or {}
    if _requires_v3_argumentation_review(view):
        ancestor_ids = _ancestors(nodes, node)
        reviews = [n for n in view.get("nodes", []) if isinstance(n, dict)
                   and n.get("stage") == "v42_argumentation_review" and n.get("id") in ancestor_ids
                   and n.get("status") == "completed"]
        if len(reviews) != 1:
            raise DispatchGateError("v3 final review requires one completed argumentation review ancestor")
    ident = data.get("execution_identity") or {}
    if (node.get("status") != "running" or node.get("executionBackend") != "NATIVE_AGENT"
            or not node.get("agentId") or not isinstance(node.get("attemptId"), str) or not node["attemptId"].strip()
            or not isinstance(node.get("dispatchId"), str) or not node["dispatchId"].strip()
            or type(node.get("leaseEpoch")) is not int or node["leaseEpoch"] <= 0
            or type(node.get("attemptProtocolVersion")) is not int or node["attemptProtocolVersion"] <= 0
            or ident.get("protocol_version") != node["attemptProtocolVersion"]
            or ident.get("run_id") != run_id or ident.get("node_id") != task_id
            or ident.get("agent_id") != node.get("agentId") or ident.get("attempt_id") != node.get("attemptId")
            or ident.get("lease_epoch") != node.get("leaseEpoch") or ident.get("dispatch_id") != node.get("dispatchId")
            or ident.get("execution_backend") != "NATIVE_AGENT" or ident.get("thread_id") is not None
            or ident.get("turn_id") is not None):
        raise DispatchGateError("review completion attempt identity mismatch")
    ancestors = _ancestors(nodes, node)
    prior_review_agents = {nodes[ref].get("agentId") for ref in ancestors
                           if nodes[ref].get("stage") == "v42_version_review" and nodes[ref].get("agentId")}
    if ident.get("agent_id") in prior_review_agents:
        raise DispatchGateError("final re-review must use an independent Agent from the prior final reviewer")
    answer_nodes = select_current_answer_nodes(nodes, node)
    qids = list(dict.fromkeys(qid for _, active_qids in answer_nodes for qid in active_qids))
    selected_question_ids = {answer_node["id"]: active_qids for answer_node, active_qids in answer_nodes}
    drafts = collect_accepted_drafts(root, view, run_id=run_id, question_ids=qids,
                                     selected_nodes=[n["id"] for n, _ in answer_nodes],
                                     selected_question_ids=selected_question_ids)
    if any(d["agent_id"] == ident["agent_id"] for d in drafts):
        raise DispatchGateError("answer Agent cannot independently review its own evidence")
    receipts = [r for r in (node.get("reviewReceipts") or []) if isinstance(r, dict)
                and r.get("decision") == "ACCEPTED" and r.get("run_id") == run_id and r.get("node_id") == task_id
                and r.get("agent_id") == ident["agent_id"] and r.get("attempt_id") == ident["attempt_id"]
                and r.get("lease_epoch") == ident["lease_epoch"] and r.get("dispatch_id") == ident["dispatch_id"]
                and r.get("reviewer_id") and r["reviewer_id"] != ident["agent_id"]]
    hashes = {s.removeprefix("note:version-review-sha256:") for r in receipts for s in (r.get("evidence") or [])
              if isinstance(s, str) and s.startswith("note:version-review-sha256:")}
    candidates = []
    for output in (data.get("result") or {}).get("artifact_paths", []):
        if not isinstance(output, str):
            continue
        path = (root / output).resolve()
        try:
            path.relative_to(root)
            raw = path.read_bytes()
        except (ValueError, OSError):
            continue
        if hashlib.sha256(raw).hexdigest() in hashes:
            candidates.append((path, raw))
    if len(candidates) != 1:
        raise DispatchGateError("review completion requires one hash-bound review output")
    path, raw = candidates[0]
    record = json.loads(raw.decode("utf-8-sig"))
    require_v2 = _requires_v2_review(view)
    if (record.get("schema") != ("v42_version_review.v2" if require_v2 else "v42_version_review.v1") or record.get("run_id") != run_id
            or record.get("review_node_id") != task_id or record.get("reviewer_agent_id") != ident["agent_id"]
            or record.get("status") != "ACCEPTED"
            or (require_v2 and (record.get("answer_quality_status") not in {"ACCEPTED", "NEEDS_REVISION", "REJECTED"}
                                or not isinstance(record.get("reported_issues"), list)
                                or record.get("prebuild_gate_result") not in {"PASSED", "BLOCKED"}))):
        raise DispatchGateError("review output identity or status mismatch")
    if require_v2 and record["answer_quality_status"] == "REJECTED":
        raise DispatchGateError("V4.2 REJECTED is a hard stop")
    refs = record.get("draft_evidence")
    if not isinstance(refs, list) or len(refs) != len(drafts):
        raise DispatchGateError("review output lacks complete draft evidence bindings")
    for draft in drafts:
        matching = [r for r in refs if isinstance(r, dict) and r.get("task_id") == draft["task_id"]]
        if (len(matching) != 1 or matching[0].get("sha256") != draft["sha256"]
                or (root / str(matching[0].get("path", ""))).resolve() != Path(draft["path"]).resolve()):
            raise DispatchGateError("review output draft binding mismatch")
    sections = record.get("prebuild_sections")
    if not isinstance(sections, dict):
        raise DispatchGateError("review output missing prebuild_sections")
    missing = REQUIRED_PREBUILD_REVIEW_SECTIONS - sections.keys()
    if missing:
        raise DispatchGateError("review output missing prebuild sections: " + ", ".join(sorted(missing)))
    if any(not isinstance(qid, str) or not qid.strip() for qid in qids):
        raise DispatchGateError("reviewed answer question identity is invalid")
    _validate_review_sections_before_complete(sections, qids)
    _check_textbook_consistency(sections)
    _check_not_found_review_refs(root, sections)
    context = record.get("prebuild_context")
    if not isinstance(context, dict) or set(context) != {"preflight", "markdown_source"}:
        raise DispatchGateError("review output requires hash-bound preflight and Markdown source context")
    for ref, label in ((context["preflight"], "review preflight"),
                       (context["markdown_source"], "review Markdown source")):
        _load_bound_file(root, ref, label)
    preflight_path = (root / context["preflight"]["path"]).resolve(strict=True)
    source_path = (root / context["markdown_source"]["path"]).resolve(strict=True)
    if record.get("docx_source_sha256") != context["markdown_source"]["sha256"]:
        raise DispatchGateError("review Markdown source differs from the reviewed DOCX source binding")
    payload = assemble(root, preflight_path, source_path, expected_run_id=run_id, controller_view=view,
                       answer_nodes=[draft["task_id"] for draft in drafts])
    import_review_sections(payload, record)
    if _requires_v3_argumentation_review(view):
        from v42_argumentation_review import accepted_reviewed_bundles
        ancestor_ids = _ancestors(nodes, node)
        argument_review_node = next(n for n in view.get("nodes", []) if isinstance(n, dict)
                                    and n.get("stage") == "v42_argumentation_review" and n.get("id") in ancestor_ids
                                    and n.get("status") == "completed")
        payload["argumentation_bundles"] = accepted_reviewed_bundles(root, view, argument_review_node)
    review_digest = hashlib.sha256(raw).hexdigest()
    payload["evidence_artifacts"].append({"path": str(path), "sha256": review_digest})
    try:
        prebuild_status, prebuild_payload_digest = _validate_current_prebuild_gate(payload, evidence_root=root)
    except DispatchGateError:
        if (not require_v2 or record["answer_quality_status"] != "NEEDS_REVISION"
                or record["prebuild_gate_result"] != "BLOCKED"):
            raise
        prebuild_status, prebuild_payload_digest = "BLOCKED", None
    if (require_v2 and (prebuild_status == "PASSED") != (record["prebuild_gate_result"] == "PASSED")):
        raise DispatchGateError("review record prebuild gate result does not match the registered validator")
    return {"review_record_sha256": hashlib.sha256(raw).hexdigest(), "reviewed_answer_nodes": [d["task_id"] for d in drafts],
            "prebuild_gate_status": prebuild_status, "prebuild_payload_sha256": prebuild_payload_digest,
            "answer_quality_status": record.get("answer_quality_status", "ACCEPTED"),
            "reported_issues": record.get("reported_issues", []),
            "scope": ("registered V4.2 prebuild gate passed; final document review and delivery gate remain required"
                      if prebuild_status == "PASSED" else
                      "prebuild gate blocked; bounded repair and independent re-review required before DOCX")}


def assemble(root: Path, preflight_path: Path, docx_source: Path, *, expected_run_id: str,
             controller_view: dict | None = None, answer_nodes: list[str] | None = None,
             review_node: str | None = None, review_record: Path | None = None,
             include_review_sections: bool = False) -> dict:
    root = root.resolve(strict=True)
    preflight_path = preflight_path.resolve(strict=True)
    docx_source = docx_source.resolve(strict=True)
    for path in (preflight_path, docx_source):
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise DispatchGateError("preflight and document source must be inside the run") from exc
    raw = preflight_path.read_bytes()
    pre = json.loads(raw.decode("utf-8-sig"))
    if (not isinstance(pre, dict) or pre.get("run_id") != expected_run_id
            or pre.get("schema_version") != "3.2" or pre.get("workflow_version") != "4.2"
            or pre.get("state") != "task_preflight_only" or pre.get("completion_allowed") is not False):
        raise DispatchGateError("final task preflight identity/state invalid")
    answer_ref = pre.get("answer_source")
    answer = _load_bound_file(root, answer_ref, "reviewed answer")
    if not answer.strip() or not docx_source.read_bytes().strip():
        raise DispatchGateError("answer and document source must not be empty")
    qids, questions = pre.get("question_ids"), pre.get("questions")
    if (not isinstance(qids, list) or not qids or any(not isinstance(q, str) or not q for q in qids)
            or len(set(qids)) != len(qids) or not isinstance(questions, list)
            or len(questions) != len(qids) or {q.get("question_id") for q in questions if isinstance(q, dict)} != set(qids)):
        raise DispatchGateError("preflight question coverage invalid")
    manifest = pre.get("required_reading_manifest")
    _, reading = _read_ref(root, {"path": manifest.get("path"), "sha256": manifest.get("sha256")}
                           if isinstance(manifest, dict) else {}, "reading manifest")
    if reading.get("materials") != manifest.get("materials") or not isinstance(reading.get("materials"), list):
        raise DispatchGateError("reading manifest content mismatch")
    current, _ = _load_current_authorities()
    receipts, contracts, traceability = [], [], []
    for item in questions:
        _, child = _read_ref(root, {"path": item.get("preflight_path"), "sha256": item.get("preflight_sha256")}, "question preflight")
        contract = item.get("contract")
        if child.get("contract") != contract or not isinstance(contract, dict) or contract.get("question_id") != item["question_id"]:
            raise DispatchGateError("question contract differs from bound preflight")
        if child.get("traceability_rows") != item.get("traceability_rows") or not isinstance(item.get("traceability_rows"), list):
            raise DispatchGateError("traceability rows differ from bound preflight")
        receipt = child.get("registry_load_receipt")
        _verify_authority_receipt(receipt, current)
        receipts.append(receipt)
        contracts.append({"question_id": item["question_id"], "original_question": contract.get("original_question")})
        for row in item.get("traceability_rows", []):
            if not isinstance(row, dict) or not row.get("requirement_id"):
                raise DispatchGateError("invalid traceability row")
            traceability.append({"question_id": item["question_id"], "requirement_id": row["requirement_id"],
                                 "original_requirement": row.get("original_requirement"),
                                 "answer_location": "", "directly_answered": False, "status": "pending"})
    # Select an existing receipt covering all other receipts; do not synthesize
    # a union of conditional module load claims.
    registry = next((candidate for candidate in receipts if all(
        all(row in candidate.get("loaded_file_receipts", []) for row in other.get("loaded_file_receipts", []))
        for other in receipts)), None)
    source_raw = docx_source.read_bytes()
    if answer_nodes is not None and controller_view is None:
        raise DispatchGateError("selecting answer nodes requires a Controller view")
    if controller_view is not None and (type(pre.get("plan_version")) is not int
                                        or pre["plan_version"] != controller_view.get("planVersion")):
        raise DispatchGateError("preflight plan version differs from Controller view")
    accepted_drafts = (collect_accepted_drafts(root, controller_view, run_id=expected_run_id, question_ids=qids,
                                                selected_nodes=answer_nodes,
                                                preflight_answer_sha256=answer_ref["sha256"])
                       if controller_view is not None else [])
    if bool(review_node) != bool(review_record) or (review_node and controller_view is None):
        raise DispatchGateError("review node and record require each other and a Controller view")
    review_binding = (validate_review_record(root, controller_view, run_id=expected_run_id, review_node_id=review_node,
                       review_record=review_record, answer_sha256=answer_ref["sha256"],
                       source_sha256=hashlib.sha256(source_raw).hexdigest(), drafts=accepted_drafts)
                      if review_node else None)
    payload = {"schema_version": "3.2", "workflow_version": "4.2", "run_id": expected_run_id,
            "evidence_root": str(root),
            "question_ids": qids, "question_contracts": contracts, "traceability": traceability,
            "required_reading_manifest": reading["materials"], "source_material_checks": [],
            "registry_load_receipt": registry,
            "evidence_artifacts": [{"path": str(preflight_path), "sha256": hashlib.sha256(raw).hexdigest()},
                                   {"path": answer_ref["path"], "sha256": answer_ref["sha256"]}],
            "document_checks": {"word_requested": True, "markdown_source_path": str(docx_source),
                                "markdown_source_sha256": hashlib.sha256(source_raw).hexdigest(), "required_blocks": None},
            "accepted_draft_evidence": accepted_drafts,
            "version_review_binding": review_binding,
            "assembly_status": "DRAFT_NOT_ACCEPTED",
            "assembly_note": "No substantive coverage, independent review, law, textbook or document checks are asserted."}
    if include_review_sections:
        if review_binding is None:
            raise DispatchGateError("review sections require a Controller-bound review record")
        review_raw = review_record.read_bytes()
        # Parse the same bytes that were rehashed after provenance verification.
        if hashlib.sha256(review_raw).hexdigest() != review_binding["sha256"]:
            raise DispatchGateError("review record changed during assembly")
        record = json.loads(review_raw.decode("utf-8-sig"))
        import_review_sections(payload, record)
        # Carry the review evidence into the already existing V4.2 artifact
        # inventory; no second material store or life cycle is introduced.
        _bind_not_found_artifacts(root, payload)
        payload["assembly_note"] = "Reviewer-authored claims are copied, not independently verified; V4.2 gate remains mandatory."
    if _requires_v2_review(controller_view or {}):
        payload["gate_preflight_required"] = True
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("run-dir", "preflight", "docx-source", "run-id", "output"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--controller-url", default="")
    parser.add_argument("--token-file", default="")
    parser.add_argument("--answer-node", action="append", default=None,
                        help="explicitly select accepted answer node; repeat for multiple nodes")
    parser.add_argument("--review-node", default="")
    parser.add_argument("--review-record", default="")
    parser.add_argument("--include-review-sections", action="store_true",
                        help="copy explicitly supplied reviewer claims into the draft; does not pass the gate")
    args = parser.parse_args()
    root = Path(args.run_dir).resolve(strict=True)
    output = Path(args.output).resolve()
    output.relative_to(root)
    if bool(args.controller_url) != bool(args.token_file):
        raise ValueError("controller URL and token file must be supplied together")
    view = None
    if args.controller_url:
        from controller_client import local_url, request
        token_path = Path(args.token_file).resolve(strict=True)
        token_path.relative_to(root)
        view = request(local_url(args.controller_url), token_path.read_text(encoding="utf-8").strip(), "/view")
    draft = assemble(root, Path(args.preflight), Path(args.docx_source), expected_run_id=args.run_id,
                     controller_view=view, answer_nodes=args.answer_node,
                     review_node=args.review_node or None,
                     review_record=Path(args.review_record) if args.review_record else None,
                     include_review_sections=args.include_review_sections)
    with output.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(draft, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(json.dumps({"path": str(output), "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                      "status": draft["assembly_status"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
