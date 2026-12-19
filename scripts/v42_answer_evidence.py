"""Bind draft answer evidence to the claimed attempt; not a professional review."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
from datetime import date
from urllib.parse import urlparse
from pathlib import Path
from typing import Any

from v42_dispatch_gate import (BASE_BOOKS, DispatchGateError, V42_ROOT,
                               _load_bound_file, _load_current_authorities)


LAW_CHECKS = ("l1_text", "l2_version", "l3_function", "l4_fit", "normative_function_matches")
TEXTBOOK_SEARCH_STATUSES = {"direct_view_found", "no_direct_view"}


def _normalize_law_text(value: str) -> str:
    """Normalize whitespace and Markdown blockquote prefixes, preserving text."""
    lines = [re.sub(r"^\s*>\s?", "", line) for line in
             value.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return re.sub(r"\s+", "", "\n".join(lines))


def _load_bound_output(run_dir: Path, ref: Any, label: str, outputs: set[Path]) -> bytes:
    raw = _load_bound_file(run_dir, ref, label)
    resolved = (run_dir / ref["path"]).resolve()
    if resolved not in outputs:
        raise DispatchGateError(f"{label}: evidence file not declared as output")
    return raw


def _validate_law_verification(run_dir: Path, law: dict[str, Any], qid: str,
                               outputs: set[Path]) -> None:
    """Require a complete, hash-bound L1-L4 evidence record before answer completion.

    This is a completeness gate only. It cannot establish that a source is legally
    authoritative or that the analysis is correct; V4.2 review remains responsible.
    """
    verification = law.get("verification")
    if not isinstance(verification, dict):
        raise DispatchGateError(f"{qid}: law L1-L4 verification record missing")
    for check_name in LAW_CHECKS:
        check = verification.get(check_name)
        if (not isinstance(check, dict) or check.get("status") != "verified"
                or not isinstance(check.get("analysis"), str) or not check["analysis"].strip()
                or not isinstance(check.get("evidence_refs"), list) or not check["evidence_refs"]):
            raise DispatchGateError(f"{qid}: law check {check_name} is missing or not verified")
        for index, ref in enumerate(check["evidence_refs"], 1):
            _load_bound_output(run_dir, ref, f"{qid} {check_name} evidence {index}", outputs)
    version = law.get("version_check")
    if (not isinstance(version, dict) or not isinstance(version.get("version"), str)
            or not version["version"].strip() or not isinstance(version.get("checked_on"), str)
            or not version["checked_on"].strip() or not isinstance(version.get("status_source_url"), str)
            or not version["status_source_url"].strip()):
        raise DispatchGateError(f"{qid}: current-law version/status verification metadata missing")
    try:
        date.fromisoformat(version["checked_on"])
    except ValueError as exc:
        raise DispatchGateError(f"{qid}: current-law checked_on must be an ISO date") from exc
    status_url = urlparse(version["status_source_url"])
    if status_url.scheme not in {"http", "https"} or not status_url.netloc:
        raise DispatchGateError(f"{qid}: current-law status source URL invalid")
    status_ref = version.get("status_source_ref")
    _load_bound_output(run_dir, status_ref, f"{qid} current-law status source", outputs)


def _validate_full_law_text(run_dir: Path, law: dict[str, Any], answer_span: str,
                            qid: str, outputs: set[Path]) -> None:
    """Require the complete cited provision in its answer span and bound source.

    Presence and identity are machine-checkable; legal completeness, currency,
    function, and application remain V4.2 professional-review responsibilities.
    """
    full_text = law.get("full_text")
    if not isinstance(full_text, str) or not full_text.strip():
        raise DispatchGateError(f"{qid}: cited current-law provision full text missing")
    source_ref = {"path": law.get("source_path"), "sha256": law.get("source_sha256")}
    raw = _load_bound_output(run_dir, source_ref, f"{qid} full-law-text source", outputs)
    try:
        source_text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DispatchGateError(f"{qid}: full-law-text source must be readable UTF-8 text") from exc
    normalized = _normalize_law_text(full_text)
    if not normalized or normalized not in _normalize_law_text(source_text):
        raise DispatchGateError(f"{qid}: declared full law text differs from its hash-bound source")
    if normalized not in _normalize_law_text(answer_span):
        raise DispatchGateError(f"{qid}: answer span omits cited current-law full text")


def _validate_textbook_search(run_dir: Path, search: Any, qid: str, outputs: set[Path]) -> str:
    if (not isinstance(search, dict) or not all(isinstance(search.get(k), str) and search[k].strip()
            for k in ("book", "search_scope", "search_result"))
            or not isinstance(search.get("search_id"), str) or not search["search_id"].strip()
            or not isinstance(search.get("search_terms"), list)
            or not search["search_terms"]
            or any(not isinstance(term, str) or not term.strip() for term in search["search_terms"])
            or search.get("coverage_complete") is not True
            or search.get("candidate_reviewed") is not True
            or search.get("search_status") not in TEXTBOOK_SEARCH_STATUSES):
        raise DispatchGateError(f"{qid}: textbook search must record complete scope, terms, candidates and result")
    status = search["search_status"]
    if status == "no_direct_view":
        _load_bound_output(run_dir, search.get("candidate_review_ref"), f"{qid} textbook candidate review", outputs)
    return search["book"]


def _validate_bibliography(run_dir: Path, evidence: dict[str, Any], qid: str,
                           outputs: set[Path]) -> None:
    direct_books = {row.get("book") for row in evidence["textbook_evidence"] if isinstance(row, dict)}
    rows = evidence.get("bibliography_checks")
    if not isinstance(rows, list):
        raise DispatchGateError(f"{qid}: bibliography verification status missing")
    by_book: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("book"), str) or not row["book"].strip():
            raise DispatchGateError(f"{qid}: invalid bibliography check record")
        by_book.setdefault(row["book"], []).append(row)
        status = row.get("status")
        if status == "verified":
            required = ("content_type", "author", "title", "edition", "publisher", "publication_year", "isbn")
            if any(not isinstance(row.get(field), str) or not row[field].strip() for field in required):
                raise DispatchGateError(f"{qid}: verified bibliography metadata incomplete for {row['book']}")
            source_ref = row.get("source_ref")
            _load_bound_output(run_dir, source_ref, f"{qid} bibliography source {row['book']}", outputs)
        elif status == "not_verified":
            if not isinstance(row.get("reason"), str) or not row["reason"].strip():
                raise DispatchGateError(f"{qid}: unverified bibliography must state why for {row['book']}")
        else:
            raise DispatchGateError(f"{qid}: bibliography status invalid for {row['book']}")
    for book in direct_books:
        if not isinstance(book, str) or len(by_book.get(book, [])) != 1:
            raise DispatchGateError(f"{qid}: direct textbook citation needs one bibliography status: {book}")
    if any(len(entries) != 1 for entries in by_book.values()):
        raise DispatchGateError(f"{qid}: duplicate bibliography status record")


def _normal_text(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "").strip().strip('“”\"'))


def _normal_page(value: Any) -> str:
    return _normal_text(re.sub(r"刊印页|第|页", "", str(value or "")))


def _validate_answer_bookboxes(answer_path: Path, answer_text: str, evidence: dict[str, Any],
                               run_dir: Path, outputs: set[Path], qid: str) -> None:
    """Fail answer completion early on malformed or unbound positive textbook boxes.

    This is structural/provenance validation only. It does not determine whether
    a quotation supports the stated proposition; that remains an independent
    V4.2 professional-review decision.
    """
    positive = [row for row in evidence.get("textbook_evidence", []) if isinstance(row, dict)]
    has_blocks = ":::bookbox" in answer_text
    if not has_blocks and not positive:
        return
    if positive and not has_blocks:
        raise DispatchGateError(f"{qid}: positive textbook page evidence requires a matching AS-21 bookbox")
    receipt, _ = _load_current_authorities()
    registered = next((row for row in receipt.get("implementation_file_receipts", [])
                       if isinstance(row, dict) and row.get("file_id") == "IMPL-DOCX-DELIVERY"
                       and row.get("status") == "passed"), None)
    validator_path = V42_ROOT / "scripts" / "document_delivery.py"
    if not registered or registered.get("path") != str(validator_path.resolve()) or not validator_path.is_file():
        raise DispatchGateError(f"{qid}: registered V4.2 bookbox validator is unavailable")
    try:
        validator_raw = validator_path.read_bytes()
    except OSError as exc:
        raise DispatchGateError(f"{qid}: registered V4.2 bookbox validator cannot be read") from exc
    if hashlib.sha256(validator_raw).hexdigest() != registered.get("sha256"):
        raise DispatchGateError(f"{qid}: registered V4.2 bookbox validator hash mismatch")
    spec = importlib.util.spec_from_file_location("v54_answer_bookbox_validator", validator_path)
    if not spec or not spec.loader:
        raise DispatchGateError(f"{qid}: cannot load registered V4.2 bookbox validator")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        issues = module.validate_markdown_required_blocks(
            answer_path, hashlib.sha256(answer_path.read_bytes()).hexdigest(), ["bookbox"])
        if issues:
            raise DispatchGateError(f"{qid}: bookbox structure rejected before answer completion: {issues[0]}")

        lines = answer_text.splitlines()
        blocks: list[dict[str, str]] = []
        index = 0
        while index < len(lines):
            if lines[index].strip() != ":::bookbox":
                index += 1
                continue
            end = index + 1
            while end < len(lines) and lines[end].strip() != ":::":
                end += 1
            if end == len(lines):
                raise DispatchGateError(f"{qid}: unclosed bookbox")
            try:
                blocks.append(module._parse_required_block("bookbox", lines[index + 1:end], answer_path.parent))
            except (OSError, ValueError) as exc:
                raise DispatchGateError(f"{qid}: bookbox structure rejected before answer completion: {exc}") from exc
            index = end + 1
    finally:
        sys.modules.pop(spec.name, None)

    if len(blocks) != len(positive):
        raise DispatchGateError(f"{qid}: each positive textbook page citation must have exactly one bookbox")
    used: set[str] = set()
    for values in blocks:
        matches = []
        source_path = Path(values.get("来源文件", ""))
        if not source_path.is_absolute():
            source_path = (answer_path.parent / source_path).resolve()
        for row in positive:
            image_ref = Path(str(row.get("page_image_path", "")))
            if not image_ref.is_absolute():
                image_ref = (run_dir / image_ref).resolve()
            evidence_id = row.get("evidence_id")
            if (isinstance(evidence_id, str) and evidence_id not in used
                    and values.get("引用编号") == evidence_id
                    and _normal_text(values.get("书名")) == _normal_text(row.get("book"))
                    and _normal_text(values.get("章节路径")) == _normal_text(row.get("chapter"))
                    and _normal_page(values.get("页码")) == _normal_page(row.get("print_page"))
                    and _normal_text(values.get("原文")) == _normal_text(row.get("quotation"))
                    and _normal_text(values.get("观点概括")) == _normal_text(row.get("view"))
                    and source_path == image_ref
                    and values.get("来源SHA-256", "").lower() == str(row.get("page_image_sha256", "")).lower()
                    and source_path in outputs):
                matches.append(evidence_id)
        if len(matches) != 1:
            raise DispatchGateError(f"{qid}: bookbox is not uniquely bound to its registered page quotation/view evidence")
        used.add(matches[0])
    if used != {row.get("evidence_id") for row in positive}:
        raise DispatchGateError(f"{qid}: positive textbook evidence and bookboxes do not match one-to-one")


def _validate_draft_argument_structure(plan: dict[str, Any], contract: dict[str, Any],
                                       answer_text: str, qid: str) -> None:
    """Fail early on incomplete V4.2 argument plans before accepting an answer node.

    This is a structural/traceability check only. It does not certify legal or
    textbook substance; the independent V4.2 review and final Gate remain required.
    """
    if (plan.get("argumentation_version") != "1.1" or plan.get("schema_version") != "3.2"
            or plan.get("workflow_version") != "4.2"):
        raise DispatchGateError(f"{qid}: argument plan version/schema markers missing or incompatible")
    if plan.get("question_id") != qid or plan.get("contract_sha256") != hashlib.sha256(
            json.dumps(contract, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest():
        raise DispatchGateError(f"{qid}: argument plan is not bound to the exact Question Contract")
    routes = {"A", "B", "C", "D", "E"}
    if plan.get("primary_route") not in routes:
        raise DispatchGateError(f"{qid}: argument plan primary_route missing or unregistered")

    def task_route(task_type: str) -> str:
        if task_type.startswith("B"):
            return "C"
        if task_type == "A2":
            return "B"
        if task_type in ("A5", "C2"):
            return "D"
        return "A"

    subtasks = contract.get("subtasks")
    requirements = plan.get("requirements")
    if not isinstance(subtasks, list) or not subtasks or not isinstance(requirements, list):
        raise DispatchGateError(f"{qid}: argument plan requirements missing")
    expected_ids = [row.get("subquestion_id") for row in subtasks if isinstance(row, dict)]
    if (len(expected_ids) != len(subtasks) or any(not isinstance(value, str) or not value.strip() for value in expected_ids)
            or len(set(expected_ids)) != len(expected_ids) or len(requirements) != len(expected_ids)):
        raise DispatchGateError(f"{qid}: Question Contract subquestion identities are invalid")
    expected_routes = [task_route(str(row.get("interrogative_type", "A7"))) for row in subtasks]
    expected_primary = "E" if len(expected_routes) > 1 else (expected_routes[0] if expected_routes[0] in {"B", "C", "D"} else "A")
    if plan.get("primary_route") != expected_primary:
        raise DispatchGateError(f"{qid}: primary_route differs from the Question Contract routing")

    claim_owner: dict[str, str] = {}
    for requirement, task in zip(requirements, subtasks):
        rid = task["subquestion_id"]
        if (not isinstance(requirement, dict) or requirement.get("requirement_id") != rid
                or requirement.get("original_requirement") != task.get("text")
                or requirement.get("task_type") != task.get("interrogative_type")
                or requirement.get("route") not in routes
                or requirement.get("route") != task_route(str(task.get("interrogative_type", "A7")))):
            raise DispatchGateError(f"{qid}: requirement {rid} is missing or differs from the Question Contract")
        claims = requirement.get("required_claims")
        if not isinstance(claims, list) or not claims:
            raise DispatchGateError(f"{qid}: requirement {rid} lacks required_claims decomposition")
        for claim in claims:
            if (not isinstance(claim, dict) or not isinstance(claim.get("claim_id"), str)
                    or not claim["claim_id"].strip() or not isinstance(claim.get("question_demand"), str)
                    or not claim["question_demand"].strip() or claim["claim_id"] in claim_owner):
                raise DispatchGateError(f"{qid}: requirement {rid} has invalid or duplicate claim identity")
            claim_owner[claim["claim_id"]] = rid

    units = plan.get("argument_units")
    if not isinstance(units, list) or not units:
        raise DispatchGateError(f"{qid}: argument plan has no argument_units")
    seen_arguments: set[str] = set()
    covered_claims: list[str] = []
    normalized_answer = answer_text.replace("\r\n", "\n").replace("\r", "\n")
    for unit in units:
        required_fields = ("argument_id", "claim_id", "claim", "analysis", "conclusion", "answer_location", "answer_text")
        if (not isinstance(unit, dict) or any(not isinstance(unit.get(key), str) or not unit[key].strip()
                                              for key in required_fields)):
            raise DispatchGateError(f"{qid}: argument unit missing claim_id/analysis/conclusion/answer_location")
        aid = unit["argument_id"]
        if aid in seen_arguments:
            raise DispatchGateError(f"{qid}: duplicate argument_id {aid}")
        seen_arguments.add(aid)
        cid = unit["claim_id"]
        if cid not in claim_owner:
            raise DispatchGateError(f"{qid}: argument unit references undeclared claim_id {cid}")
        covered_claims.append(cid)
        if unit.get("requirement_ids") != [claim_owner[cid]]:
            raise DispatchGateError(f"{qid}: argument unit must bind exactly to its claim's requirement")
        span = unit["answer_text"].replace("\r\n", "\n").replace("\r", "\n")
        start = normalized_answer.find(span)
        if not span or start < 0 or normalized_answer.find(span, start + 1) >= 0:
            raise DispatchGateError(f"{qid}: argument answer_text must be a unique exact span in the answer")
        if unit["answer_location"] != f"chars:{start}-{start + len(span)}":
            raise DispatchGateError(f"{qid}: argument answer_location does not point to the exact answer span")
        if any(unit[key] not in span for key in ("claim", "analysis", "conclusion")):
            raise DispatchGateError(f"{qid}: claim, analysis, and conclusion must be present in the bound answer span")
    if len(covered_claims) != len(set(covered_claims)) or set(covered_claims) != set(claim_owner):
        raise DispatchGateError(f"{qid}: argument units do not cover each required_claim exactly once")


def validate_answer_completion(run_dir: Path, gate_file: Path, view: dict[str, Any],
                               task_id: str, data: dict[str, Any], *,
                               claim_receipt: dict[str, Any] | None = None) -> dict[str, Any]:
    run_dir = run_dir.resolve(strict=True)
    gate_file = gate_file.resolve(strict=True)
    try:
        gate_file.relative_to(run_dir)
    except ValueError as exc:
        raise DispatchGateError("answer gate outside run") from exc
    if (view.get("ok") is not True or view.get("freshness") != "confirmed_sync"
            or type(view.get("revision")) is not int):
        raise DispatchGateError("answer completion requires a synchronized Controller view")
    node_matches = [n for n in view.get("nodes", []) if n.get("id") == task_id]
    if len(node_matches) != 1 or node_matches[0].get("status") != "running":
        raise DispatchGateError("answer completion requires one running node")
    node = node_matches[0]
    ident = data.get("execution_identity") if isinstance(data, dict) else None
    if not isinstance(ident, dict) or not isinstance(node.get("attemptId"), str) or not node["attemptId"].strip() \
            or not isinstance(node.get("dispatchId"), str) or not node["dispatchId"].strip() \
            or not isinstance(node.get("agentId"), str) or not node["agentId"].strip() \
            or type(node.get("leaseEpoch")) is not int or node["leaseEpoch"] <= 0:
        raise DispatchGateError("answer completion requires a valid attempt identity")
    for key, expected in (("run_id", view.get("runId")), ("node_id", task_id),
                          ("attempt_id", node["attemptId"]), ("lease_epoch", node["leaseEpoch"]),
                          ("dispatch_id", node["dispatchId"]), ("agent_id", node.get("agentId")),
                          ("execution_backend", "NATIVE_AGENT")):
        if expected is None or ident.get(key) != expected:
            raise DispatchGateError(f"answer completion identity mismatch: {key}")
    if node.get("executionBackend") != "NATIVE_AGENT" or ident.get("thread_id") is not None or ident.get("turn_id") is not None:
        raise DispatchGateError("answer completion requires linked native Agent")
    gate_raw = gate_file.read_bytes()
    gate_hash = hashlib.sha256(gate_raw).hexdigest()
    gate = json.loads(gate_raw.decode("utf-8-sig"))
    if claim_receipt is None:
        try:
            rows = [json.loads(line) for line in (run_dir / "controller-client-receipts.jsonl").read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        except (OSError, json.JSONDecodeError) as exc:
            raise DispatchGateError("answer claim receipts unavailable") from exc
    else:
        rows = [claim_receipt]
    matches = [r for r in rows if isinstance(r, dict) and r.get("action") == "claim" and r.get("accepted_view") is True
               and r.get("run_id") == view.get("runId") and r.get("task_id") == task_id
               and (r.get("v42_dispatch_gate") or {}).get("gate_sha256") == gate_hash
               and (r.get("controller_receipt") or {}).get("attempt_id") == node["attemptId"]
               and (r.get("controller_receipt") or {}).get("lease_epoch") == node["leaseEpoch"]
               and (r.get("controller_receipt") or {}).get("dispatch_id") == node["dispatchId"]]
    if not matches or len({r.get("command_id") for r in matches}) != 1 or not matches[0].get("command_id"):
        raise DispatchGateError("answer attempt lacks its hash-bound claim receipt")
    if (gate.get("run_id"), gate.get("plan_version"), gate.get("task_id")) != (view.get("runId"), view.get("planVersion"), task_id):
        raise DispatchGateError("answer gate run/plan/task mismatch")
    approval = view.get("approval") or {}
    if (approval.get("status") != "consumed" or approval.get("run_id") != view.get("runId")
            or approval.get("plan_version") != view.get("planVersion")
            or gate.get("plan_sha256") != approval.get("plan_sha256")):
        raise DispatchGateError("answer plan approval changed")
    preflight = json.loads(_load_bound_file(run_dir, gate["evidence"]["preflight"], "preflight").decode("utf-8-sig"))
    package = json.loads(_load_bound_file(run_dir, gate["evidence"]["work_package"], "work package").decode("utf-8-sig"))
    # The claim-time gate bound these nested files through the work-package
    # digest. Rehash them again before accepting the attempt's result.
    for key in ("professional_package", "runtime_package"):
        _load_bound_file(run_dir, package.get(key), key)
    contracts = {row["question_id"]: row["contract"] for row in preflight.get("questions", [])}
    criteria = node.get("acceptanceCriteria") or []
    qids = [item["criterion_id"][len("v42-question:"):] for item in criteria if isinstance(item, dict)
            and isinstance(item.get("criterion_id"), str) and item["criterion_id"].startswith("v42-question:")]
    result = data.get("result") or {}
    ref = result.get("v42_answer_evidence")
    raw = _load_bound_file(run_dir, ref, "answer evidence manifest")
    digest_note = "note:v42-answer-evidence-sha256:" + hashlib.sha256(raw).hexdigest()
    result_rows = result.get("results")
    package_criteria = [c["criterion_id"] for c in criteria if isinstance(c, dict)
                        and isinstance(c.get("criterion_id"), str) and c["criterion_id"].startswith("v42-package:")]
    package_note = "note:v42-runtime-package-sha256:" + package["runtime_package"]["sha256"].lower()
    if package_criteria and (not isinstance(result_rows, list) or any(
            sum(1 for row in result_rows if isinstance(row, dict) and row.get("criterion_id") == criterion
                and row.get("passed") is True and package_note in (row.get("evidence") or [])) != 1
            for criterion in package_criteria)):
        raise DispatchGateError("approved package criterion lacks runtime package hash evidence")
    if not isinstance(result_rows, list) or any(
            sum(1 for row in result_rows if isinstance(row, dict) and row.get("criterion_id") == "v42-question:" + qid
                and row.get("passed") is True and digest_note in (row.get("evidence") or [])) != 1 for qid in qids):
        raise DispatchGateError("answer evidence digest must be bound to every question criterion")
    manifest = json.loads(raw.decode("utf-8-sig"))
    if manifest.get("runtime_package_sha256") != package["runtime_package"]["sha256"]:
        raise DispatchGateError("answer evidence runtime work package hash mismatch")
    if (manifest.get("schema"), manifest.get("run_id"), manifest.get("task_id"), manifest.get("attempt_id"),
        manifest.get("lease_epoch"), manifest.get("dispatch_id")) != ("v42_answer_evidence.v1", view.get("runId"),
            task_id, node["attemptId"], node["leaseEpoch"], node["dispatchId"]):
        raise DispatchGateError("answer evidence attempt identity mismatch")
    evidence_rows = manifest.get("questions")
    if (not qids or len(qids) != len(set(qids)) or not isinstance(evidence_rows, list)
            or len(evidence_rows) != len(qids) or {r.get("question_id") for r in evidence_rows if isinstance(r, dict)} != set(qids)):
        raise DispatchGateError("answer evidence question coverage mismatch")
    outputs = {(run_dir / p).resolve() for p in result.get("artifact_paths", []) if isinstance(p, str)}
    if (run_dir / ref["path"]).resolve() not in outputs:
        raise DispatchGateError("answer evidence manifest not declared as output")
    for row in evidence_rows:
        qid = row["question_id"]
        if qid not in contracts:
            raise DispatchGateError(f"{qid}: question contract missing from preflight")
        files = {k: _load_bound_file(run_dir, row.get(k), f"{qid} {k}") for k in ("answer", "argument_plan", "evidence_manifest")}
        if any((run_dir / row[k]["path"]).resolve() not in outputs for k in files):
            raise DispatchGateError(f"{qid}: evidence artifact not declared as output")
        answer_text = files["answer"].decode("utf-8-sig")
        if not answer_text.strip():
            raise DispatchGateError(f"{qid}: draft answer is empty")
        plan = json.loads(files["argument_plan"].decode("utf-8-sig"))
        evidence = json.loads(files["evidence_manifest"].decode("utf-8-sig"))
        contract_hash = hashlib.sha256(json.dumps(contracts[qid], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        if plan.get("question_id") != qid or plan.get("contract_sha256") != contract_hash:
            raise DispatchGateError(f"{qid}: argument plan not bound to preflight contract")
        if not isinstance(evidence, dict) or not all(isinstance(evidence.get(k), list) for k in
                  ("law_sources", "textbook_evidence", "textbook_searches", "case_fact_sources", "bibliography_checks")):
            raise DispatchGateError(f"{qid}: missing law/textbook/case evidence lists")
        raw_search_ids = [item.get("search_id") for item in evidence["textbook_searches"] if isinstance(item, dict)]
        if (len(raw_search_ids) != len(evidence["textbook_searches"])
                or any(not isinstance(value, str) or not value.strip() for value in raw_search_ids)
                or len(set(raw_search_ids)) != len(raw_search_ids)):
            raise DispatchGateError(f"{qid}: duplicate or missing textbook search_id")
        if not isinstance(plan.get("argument_units"), list) or not plan["argument_units"]:
            raise DispatchGateError(f"{qid}: argument plan has no draft argument units")
        _validate_draft_argument_structure(plan, contracts[qid], answer_text, qid)
        laws = evidence["law_sources"]
        if not laws or any(not isinstance(law, dict) or not isinstance(law.get("evidence_id"), str)
                           or not law["evidence_id"].strip() for law in laws):
            raise DispatchGateError(f"{qid}: law evidence records missing")
        if len({law["evidence_id"] for law in laws}) != len(laws):
            raise DispatchGateError(f"{qid}: duplicate law evidence_id")
        law_ids = {law["evidence_id"] for law in laws}
        law_by_id = {law["evidence_id"]: law for law in laws}
        supplemental = (package.get("supplemental_books_by_question") or {}).get(qid, [])
        if not isinstance(supplemental, list) or any(not isinstance(book, str) or not book.strip() for book in supplemental):
            raise DispatchGateError(f"{qid}: supplemental textbook assignment invalid")
        expected_books = set(BASE_BOOKS) | set(supplemental)
        subtasks = contracts[qid].get("subtasks")
        if (not isinstance(subtasks, list) or not subtasks or any(not isinstance(x, dict)
                or not isinstance(x.get("subquestion_id"), str) or not x["subquestion_id"].strip() for x in subtasks)):
            raise DispatchGateError(f"{qid}: contract subquestions invalid")
        required = {x["subquestion_id"] for x in subtasks}
        covered_requirements = set()
        for unit in plan["argument_units"]:
            if not isinstance(unit, dict) or not all(isinstance(unit.get(k), str) and unit[k].strip()
                    for k in ("argument_id", "claim", "answer_text")):
                raise DispatchGateError(f"{qid}: draft argument identity/claim/span missing")
            requirements = unit.get("requirement_ids")
            if (not isinstance(requirements, list) or not requirements or any(not isinstance(x, str) for x in requirements)
                    or not set(requirements).issubset(required)):
                raise DispatchGateError(f"{qid}: draft argument subquestion binding invalid")
            if unit["claim"] not in unit["answer_text"] or unit["answer_text"] not in answer_text:
                raise DispatchGateError(f"{qid}: draft argument not present in answer")
            links = unit.get("law_basis")
            if (not isinstance(links, list) or not links or any(not isinstance(link, dict)
                    or link.get("evidence_id") not in law_ids for link in links)):
                raise DispatchGateError(f"{qid}: draft argument law links missing")
            else:
                for link in links:
                    reason = link.get("why_supports_claim")
                    if not isinstance(reason, str) or not reason.strip() or reason not in unit["answer_text"]:
                        raise DispatchGateError(f"{qid}: law-to-claim support explanation missing from answer span")
                    if link["evidence_id"] not in law_by_id:
                        raise DispatchGateError(f"{qid}: law link does not resolve to a source")
                    else:
                        _validate_full_law_text(run_dir, law_by_id[link["evidence_id"]],
                                                unit["answer_text"], qid, outputs)
            textbook_links = unit.get("textbook_basis")
            if not isinstance(textbook_links, list) or not textbook_links:
                raise DispatchGateError(f"{qid}: argument lacks textbook-to-claim links")
            linked_books: set[str] = set()
            evidence_by_id = {row.get("evidence_id"): row for row in evidence["textbook_evidence"]
                              if isinstance(row, dict) and isinstance(row.get("evidence_id"), str)}
            search_by_id = {row.get("search_id"): row for row in evidence["textbook_searches"]
                            if isinstance(row, dict) and isinstance(row.get("search_id"), str)}
            for link in textbook_links:
                if (not isinstance(link, dict) or not isinstance(link.get("book"), str)
                        or link["book"] not in expected_books or not isinstance(link.get("relation_to_claim"), str)
                        or not link["relation_to_claim"].strip() or link["relation_to_claim"] not in unit["answer_text"]):
                    raise DispatchGateError(f"{qid}: textbook claim-support explanation missing or invalid")
                book_name = link["book"]
                if book_name in linked_books:
                    raise DispatchGateError(f"{qid}: duplicate textbook link in one argument unit: {book_name}")
                linked_books.add(book_name)
                if link.get("status") == "direct":
                    page = evidence_by_id.get(link.get("evidence_id"))
                    if not page or page.get("book") != book_name:
                        raise DispatchGateError(f"{qid}: direct textbook link does not resolve to matching page evidence")
                elif link.get("status") == "no_direct_view":
                    search = search_by_id.get(link.get("search_id"))
                    if not search or search.get("book") != book_name or search.get("search_status") != "no_direct_view":
                        raise DispatchGateError(f"{qid}: no-direct-view link does not resolve to its completed search")
                else:
                    raise DispatchGateError(f"{qid}: textbook link status must be direct or no_direct_view")
            if not expected_books.issubset(linked_books):
                raise DispatchGateError(f"{qid}: each argument unit must map both basic and assigned supplemental textbooks")
            covered_requirements.update(requirements)
        if covered_requirements != required:
            raise DispatchGateError(f"{qid}: draft arguments do not cover contract subquestions")
        for law in laws:
            if not all(isinstance(law.get(k), str) and law[k].strip() for k in ("law_name", "article", "source_url")):
                raise DispatchGateError(f"{qid}: law source name/article/URL missing")
            url = urlparse(law["source_url"])
            if url.scheme not in {"http", "https"} or not url.netloc:
                raise DispatchGateError(f"{qid}: law source URL invalid")
            source_ref = {"path": law.get("source_path"), "sha256": law.get("source_sha256")}
            _load_bound_output(run_dir, source_ref, f"{qid} law source", outputs)
            _validate_law_verification(run_dir, law, qid, outputs)
        searches_by_book: dict[str, list[dict[str, Any]]] = {}
        for search in evidence["textbook_searches"]:
            book_name = _validate_textbook_search(run_dir, search, qid, outputs)
            searches_by_book.setdefault(book_name, []).append(search)
        search_ids = [search["search_id"] for search in evidence["textbook_searches"]]
        if len(set(search_ids)) != len(search_ids):
            raise DispatchGateError(f"{qid}: duplicate textbook search_id")
        if not BASE_BOOKS.issubset(searches_by_book):
            missing = sorted(BASE_BOOKS - set(searches_by_book))
            raise DispatchGateError(f"{qid}: per-question searches missing for basic textbooks: {', '.join(missing)}")
        for book_name, rows in searches_by_book.items():
            if book_name in BASE_BOOKS and len(rows) != 1:
                raise DispatchGateError(f"{qid}: exactly one consolidated search record required per basic textbook")
            for search in rows:
                found_direct = search["search_status"] == "direct_view_found"
                has_direct = any(isinstance(row, dict) and row.get("book") == book_name
                                 for row in evidence["textbook_evidence"])
                if found_direct != has_direct:
                    raise DispatchGateError(f"{qid}: textbook search outcome conflicts with cited page evidence for {book_name}")
        declared = evidence.get("supplemental_books", [])
        if (not isinstance(declared, list)
                or any(not isinstance(book, str) or not book.strip() for book in supplemental + declared)
                or not set(supplemental).issubset(set(declared)) or not set(supplemental).issubset(set(searches_by_book))):
            raise DispatchGateError(f"{qid}: declared supplemental textbook evidence/search missing")
        for book in evidence["textbook_evidence"]:
            if (not isinstance(book, dict) or not isinstance(book.get("evidence_id"), str)
                    or not book["evidence_id"].strip() or book.get("page_image_reviewed") is not True
                    or not all(isinstance(book.get(k), str) and book[k].strip() for k in
                    ("book", "chapter", "print_page", "quotation", "view"))):
                raise DispatchGateError(f"{qid}: textbook evidence metadata missing")
            _load_bound_output(run_dir, {"path": book.get("page_image_path"), "sha256": book.get("page_image_sha256")},
                               f"{qid} textbook page", outputs)
        textbook_evidence_ids = [book["evidence_id"] for book in evidence["textbook_evidence"]]
        if len(set(textbook_evidence_ids)) != len(textbook_evidence_ids):
            raise DispatchGateError(f"{qid}: duplicate textbook evidence_id")
        _validate_bibliography(run_dir, evidence, qid, outputs)
        question = contracts[qid].get("original_question", "")
        case_cues = ("案例", "本案", "案情", "法院认为", "是否构成", "是否违法")
        is_case = str(contracts[qid].get("interrogative_type", "")).startswith("B") or any(cue in question for cue in case_cues)
        if is_case and (not evidence["case_fact_sources"] or any(
                not isinstance(source, dict) or not isinstance(source.get("evidence_id"), str)
                or not source["evidence_id"].strip() for source in evidence["case_fact_sources"])):
            raise DispatchGateError(f"{qid}: case source records missing")
        for source in evidence["case_fact_sources"]:
            if not isinstance(source, dict):
                raise DispatchGateError(f"{qid}: invalid case source record")
            _load_bound_output(run_dir, {"path": source.get("source_path"), "sha256": source.get("source_sha256")},
                               f"{qid} case source", outputs)
        _validate_answer_bookboxes((run_dir / row["answer"]["path"]).resolve(), answer_text,
                                   evidence, run_dir, outputs, qid)
    return {"manifest_sha256": hashlib.sha256(raw).hexdigest(), "question_ids": qids,
            "scope": "artifact integrity, evidence completeness, and V4.2 argument-plan structure; no legal/textbook substance is certified; independent V4.2 professional review required"}
