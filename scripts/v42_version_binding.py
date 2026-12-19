"""Bind a reviewed V4.2 answer to its DOCX source without changing V4.2 gates.

This validates hashes, an exact line-level diff and Controller review receipts;
it cannot determine legal correctness or whether the reviewer actually read.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

from v42_dispatch_gate import BASE_BOOKS, DispatchGateError, V42_ROOT, _load_bound_file, _load_current_authorities


def _requires_v2_review(view: dict[str, Any]) -> bool:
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


def _validate_as21_textbook_bindings(source: Path, items: list[dict[str, Any]], bindings: Any) -> None:
    """Bind each source box to an explicitly identified reviewed question and evidence."""
    if not isinstance(bindings, list):
        raise DispatchGateError("bookbox review bindings must be a list")
    current, _ = _load_current_authorities()
    receipt = next((r for r in current.get("implementation_file_receipts", [])
                    if r.get("file_id") == "IMPL-DOCX-DELIVERY"), None)
    path = V42_ROOT / "scripts" / "document_delivery.py"
    if not receipt or hashlib.sha256(path.read_bytes()).hexdigest() != receipt.get("sha256"):
        raise DispatchGateError("registered V4.2 document validator changed")
    spec = importlib.util.spec_from_file_location("v42_as21_document_delivery", path)
    if not spec or not spec.loader:
        raise DispatchGateError("cannot load registered V4.2 document validator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def norm(value: Any) -> str:
        return re.sub(r"\s+", "", str(value or "").strip().strip('“”\"'))

    def page(value: Any) -> str:
        return norm(re.sub(r"\[\^[^\]]+\]|刊印页|第|页", "", str(value or "")))

    lines = source.read_text(encoding="utf-8-sig").splitlines()
    index = 0
    used_lines = set()
    while index < len(lines):
        if lines[index].strip() != ":::bookbox":
            index += 1
            continue
        end = index + 1
        while end < len(lines) and lines[end].strip() != ":::":
            end += 1
        if end == len(lines):
            raise DispatchGateError("unclosed bookbox in DOCX source")
        body = lines[index + 1:end]
        try:
            values = module._parse_required_block("bookbox", body, source.parent)
        except (ValueError, OSError) as exc:
            raise DispatchGateError("invalid bookbox") from exc
        if not all(values.get(k, "").strip() for k in ("书名", "章节路径", "页码", "原文", "观点概括", "来源SHA-256")):
            raise DispatchGateError("bookbox lacks fields needed to bind reviewed textbook evidence")
        line_number = index + 1
        rows = [row for row in bindings if isinstance(row, dict) and row.get("source_line") == line_number]
        if len(rows) != 1:
            raise DispatchGateError("bookbox lacks a unique reviewed question binding")
        binding = rows[0]
        used_lines.add(line_number)
        if not all(isinstance(binding.get(k), str) and binding[k].strip()
                   for k in ("task_id", "question_id", "evidence_id")):
            raise DispatchGateError("bookbox binding lacks reviewed evidence identity")
        matching = [item for item in items if
                        all(item.get(k) == binding[k] for k in ("task_id", "question_id", "evidence_id")) and
                        norm(item.get("book")) == norm(values.get("书名")) and
                        str(item.get("page_image_sha256", "")).lower() == values.get("来源SHA-256", "").lower() and
                        norm(item.get("quotation")) == norm(values.get("原文")) and
                        norm(item.get("view")) == norm(values.get("观点概括")) and
                        norm(item.get("chapter")) == norm(values.get("章节路径")) and
                        page(item.get("print_page")) == page(values.get("页码"))]
        if len(matching) != 1:
            raise DispatchGateError("bookbox is not bound to exactly one independently reviewed textbook evidence")
        index = end + 1
    if len(bindings) != len(used_lines):
        raise DispatchGateError("bookbox review bindings contain duplicate or nonexistent source lines")


def _validate_docx_bookboxes(source: Path, document: Any, module: Any) -> None:
    """Require a separate bordered Word table for every reviewed source box."""
    lines = source.read_text(encoding="utf-8-sig").splitlines()
    expected = []
    index = 0
    while index < len(lines):
        if lines[index].strip() != ":::bookbox":
            index += 1
            continue
        index += 1
        body = []
        while index < len(lines) and lines[index].strip() != ":::":
            line = lines[index].strip()
            if line and not line.startswith(module.BOOKBOX_META_PREFIX):
                body.append(line)
            index += 1
        if index == len(lines):
            raise DispatchGateError("unclosed bookbox in DOCX source")
        expected.append(module._norm("\n".join(body)))
        index += 1
    def visible_box(cell: Any) -> bool:
        props = cell._tc.tcPr
        if props is None:
            return False
        shade = props.find(module.qn("w:shd"))
        borders = props.find(module.qn("w:tcBorders"))
        fill = shade.get(module.qn("w:fill"), "") if shade is not None else ""
        if not re.fullmatch(r"[0-9a-fA-F]{6}", fill) or fill.upper() == "FFFFFF" or borders is None:
            return False
        for edge in ("top", "left", "bottom", "right"):
            border = borders.find(module.qn("w:" + edge))
            if border is None or border.get(module.qn("w:val"), "").lower() in {"", "nil", "none"}:
                return False
            try:
                if int(border.get(module.qn("w:sz"), "0")) <= 0:
                    return False
            except ValueError:
                return False
        return True

    tables = [module._norm(table.cell(0, 0).text) for table in document.tables
              if len(table.rows) == 1 and len(table.columns) == 1 and visible_box(table.cell(0, 0))]
    for content in expected:
        match = next((i for i, table in enumerate(tables) if content and content in table), None)
        if match is None:
            raise DispatchGateError("DOCX is missing a separate bordered table for a reviewed bookbox")
        tables.pop(match)


def build_version_diff(reviewed: bytes, source: bytes) -> dict[str, Any]:
    """Generate a deterministic line mapping bound to exact byte hashes."""
    before = reviewed.decode("utf-8-sig").splitlines(keepends=True)
    after = source.decode("utf-8-sig").splitlines(keepends=True)
    changes = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if tag != "equal":
            changes.append({"id": f"D{len(changes) + 1}", "operation": tag,
                            "reviewed_lines": [i1, i2], "source_lines": [j1, j2],
                            "before": before[i1:i2], "after": after[j1:j2]})
    return {"schema": "v42_version_diff.v1", "reviewed_sha256": hashlib.sha256(reviewed).hexdigest(),
            "source_sha256": hashlib.sha256(source).hexdigest(), "changes": changes}


def _ancestors(nodes: dict[str, dict], node: dict) -> set[str]:
    found, pending = set(), list(node.get("dependsOn") or [])
    while pending:
        item = pending.pop()
        if item not in found:
            found.add(item)
            pending.extend((nodes.get(item) or {}).get("dependsOn") or [])
    return found


def select_current_answer_nodes(nodes: dict[str, dict], review_node: dict) -> list[tuple[dict, list[str]]]:
    """Select one unambiguous latest accepted answer node per question.

    Sequential answer revisions are versions of the same logical question, not
    duplicate questions. A later node supersedes an earlier node only when the
    DAG proves the dependency. Parallel or otherwise incomparable leaves stay
    ambiguous and fail closed.
    """
    review_ancestors = _ancestors(nodes, review_node)
    candidates: dict[str, dict] = {}
    question_ids_by_node: dict[str, list[str]] = {}
    for node_id, candidate in nodes.items():
        if node_id not in review_ancestors:
            continue
        criteria = candidate.get("acceptanceCriteria") or []
        qids = [item["criterion_id"][len("v42-question:"):]
                for item in criteria if isinstance(item, dict)
                and isinstance(item.get("criterion_id"), str)
                and item["criterion_id"].startswith("v42-question:")]
        is_answer = candidate.get("stage") == "v42_answer" or bool(qids)
        if not is_answer or candidate.get("status") != "completed":
            continue
        if not qids or any(not isinstance(qid, str) or not qid.strip() for qid in qids):
            raise DispatchGateError("accepted answer ancestor has missing question identity")
        if len(qids) != len(set(qids)):
            raise DispatchGateError("accepted answer ancestor has duplicate question identity")
        candidates[node_id] = candidate
        question_ids_by_node[node_id] = qids

    if not candidates:
        raise DispatchGateError("review has no accepted answer ancestor")

    all_qids = list(dict.fromkeys(qid for qids in question_ids_by_node.values() for qid in qids))
    selected: dict[str, list[str]] = {}
    for qid in all_qids:
        versions = [node_id for node_id, qids in question_ids_by_node.items() if qid in qids]
        leaves = [node_id for node_id in versions
                  if not any(node_id in _ancestors(nodes, candidates[other_id])
                             for other_id in versions if other_id != node_id)]
        if len(leaves) != 1:
            raise DispatchGateError(f"accepted answer version for {qid} is ambiguous")
        selected.setdefault(leaves[0], []).append(qid)

    return [(candidates[node_id], selected_qids)
            for node_id, selected_qids in selected.items()]


def _accepted_native(node: dict, run_id: str) -> dict:
    accepted = node.get("acceptance") or {}
    ident = accepted.get("execution_identity") or {}
    if (node.get("status") != "completed" or accepted.get("passed") is not True
            or not node.get("agentId") or node.get("executionBackend") != "NATIVE_AGENT"
            or not isinstance(node.get("attemptId"), str) or not node["attemptId"].strip()
            or not isinstance(node.get("dispatchId"), str) or not node["dispatchId"].strip()
            or type(node.get("leaseEpoch")) is not int or node["leaseEpoch"] <= 0
            or ident.get("run_id") != run_id or ident.get("node_id") != node.get("id")
            or ident.get("attempt_id") != node.get("attemptId") or ident.get("lease_epoch") != node.get("leaseEpoch")
            or ident.get("dispatch_id") != node.get("dispatchId") or ident.get("agent_id") != node.get("agentId")
            or ident.get("execution_backend") != "NATIVE_AGENT"
            or ident.get("thread_id") is not None or ident.get("turn_id") is not None):
        raise DispatchGateError("version chain node lacks accepted native execution identity")
    return ident


def _validate_reviewed_draft_files(run_dir: Path, raw: bytes, node: dict, run_id: str,
                                   question_ids: list[str]) -> list[dict[str, Any]]:
    manifest = json.loads(raw.decode("utf-8-sig"))
    if (manifest.get("schema"), manifest.get("run_id"), manifest.get("task_id"), manifest.get("attempt_id"),
        manifest.get("lease_epoch"), manifest.get("dispatch_id")) != ("v42_answer_evidence.v1", run_id, node["id"],
            node["attemptId"], node["leaseEpoch"], node["dispatchId"]):
        raise DispatchGateError("reviewed draft evidence identity mismatch")
    rows = manifest.get("questions")
    if (not isinstance(rows, list) or len(rows) != len(question_ids)
            or {r.get("question_id") for r in rows if isinstance(r, dict)} != set(question_ids)):
        raise DispatchGateError("reviewed draft evidence question coverage mismatch")
    textbook_items = []
    for row in rows:
        for key in ("answer", "argument_plan", "evidence_manifest"):
            raw_file = _load_bound_file(run_dir, row.get(key), f"reviewed {key}")
            if key != "evidence_manifest":
                continue
            evidence = json.loads(raw_file.decode("utf-8-sig"))
            for kind, path_key, hash_key in (("law_sources", "source_path", "source_sha256"),
                                              ("textbook_evidence", "page_image_path", "page_image_sha256"),
                                              ("case_fact_sources", "source_path", "source_sha256")):
                sources = evidence.get(kind)
                if not isinstance(sources, list):
                    raise DispatchGateError(f"reviewed draft {kind} missing")
                for source in sources:
                    if not isinstance(source, dict):
                        raise DispatchGateError(f"reviewed draft {kind} invalid")
                    _load_bound_file(run_dir, {"path": source.get(path_key), "sha256": source.get(hash_key)}, f"reviewed {kind}")
                    if kind == "textbook_evidence":
                        textbook_items.append({**source, "task_id": node["id"], "question_id": row["question_id"]})
    return textbook_items


def _validate_prebuild_gate(run_dir: Path, view: dict[str, Any], refs: dict[str, Any]) -> None:
    raw = _load_bound_file(run_dir, refs["prebuild_gate"], "prebuild gate")
    state = json.loads(raw.decode("utf-8-sig"))
    payload_raw = _load_bound_file(run_dir, refs["prebuild_payload"], "prebuild acceptance payload")
    payload = json.loads(payload_raw.decode("utf-8-sig"))
    rows = payload.get("textbook_checks") if isinstance(payload, dict) else None
    if isinstance(rows, list) and any(isinstance(row, dict) and row.get("conclusion") == "not_found" for row in rows):
        root_value = payload.get("evidence_root")
        try:
            if not isinstance(root_value, str) or not Path(root_value).is_absolute() or Path(root_value).resolve(strict=True) != run_dir.resolve(strict=True):
                raise DispatchGateError("prebuild evidence_root differs from Controller run directory")
        except OSError as exc:
            raise DispatchGateError("prebuild evidence_root unavailable") from exc
    document = payload.get("document_checks") if isinstance(payload, dict) else None
    if not isinstance(document, dict) or document.get("word_requested") is not True:
        raise DispatchGateError("DOCX task requires a prebuild payload requesting Word delivery")
    source_path = (run_dir / refs["docx_source"]["path"]).resolve(strict=True)
    if (not isinstance(document.get("markdown_source_path"), str)
            or Path(document["markdown_source_path"]).resolve() != source_path
            or document.get("markdown_source_sha256") != refs["docx_source"]["sha256"]):
        raise DispatchGateError("prebuild payload does not bind the reviewed DOCX source")
    payload_digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    checkpoint = view.get("checkpoint") or {}
    try:
        persisted = json.loads(checkpoint.get("operator_summary", ""))
    except (TypeError, json.JSONDecodeError) as exc:
        raise DispatchGateError("Controller prebuild checkpoint missing or invalid") from exc
    gate_path = (run_dir / refs["prebuild_gate"]["path"]).resolve(strict=True)
    if (not isinstance(state, dict) or not isinstance(persisted, dict) or persisted.get("schema") != "v42_gate_status.v1"
            or persisted.get("run_id") != view.get("runId") or state.get("run_id") != view.get("runId")
            or persisted.get("phase") != "prebuild"
            or persisted.get("gate_status") != state.get("gate_status")
            or state.get("acceptance_payload_sha256") != payload_digest
            or persisted.get("acceptance_payload_sha256") != payload_digest
            or payload.get("run_id") != view.get("runId")
            or persisted.get("gate_status_sha256") != hashlib.sha256(raw).hexdigest()):
        raise DispatchGateError("Controller prebuild gate missing, blocked or inconsistent")
    if persisted.get("gate_status") == "BLOCKED" and persisted.get("passed") is False:
        issues = state.get("issues")
        details = [issue for issue in issues if isinstance(issue, str)] if isinstance(issues, list) else []
        detail = "; ".join(details[:5]) if details else "see bound gate record"
        raise DispatchGateError("Controller prebuild gate blocked: " + detail)
    if persisted.get("passed") is not True or persisted.get("gate_status") not in {"PASSED", "PASSED_WITH_EXCEPTION"}:
        raise DispatchGateError("Controller prebuild gate missing, blocked or inconsistent")
    current, _ = _load_current_authorities()
    _verify_prebuild_payload(payload, state, current, refs["reviewed_answer"]["sha256"], evidence_root=run_dir)
    _check_not_found_review_refs(run_dir, payload)
    registered = next((r for r in current.get("implementation_file_receipts", [])
                       if r.get("file_id") == "IMPL-DOCX-DELIVERY"), None)
    path = V42_ROOT / "scripts" / "document_delivery.py"
    if not registered or hashlib.sha256(path.read_bytes()).hexdigest() != registered.get("sha256"):
        raise DispatchGateError("registered V4.2 document validator changed")
    spec = importlib.util.spec_from_file_location("v42_prebuild_document_delivery", path)
    if not spec or not spec.loader:
        raise DispatchGateError("cannot load registered V4.2 document validator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        module._check_prebuild_gate((run_dir / refs["docx_source"]["path"]).resolve(strict=True), gate_path)
    except (ValueError, OSError) as exc:
        raise DispatchGateError("V4.2 prebuild gate rejected source") from exc


def _check_textbook_consistency(payload: dict[str, Any]) -> None:
    """Reject the explicit contradiction, without claiming semantic review."""
    layers, books = payload.get("layers"), payload.get("textbook_checks")
    l3 = layers.get("L3") if isinstance(layers, dict) else None
    if isinstance(l3, dict) and l3.get("both_textbooks_per_question_checked") is True and isinstance(books, list):
        if any(isinstance(row, dict) and isinstance(row.get("book"), str)
               and row["book"] in BASE_BOOKS and isinstance(row.get("conclusion"), str)
               and re.search(r"\b(?:not[ _-]+verified|unknown)\b|未(?:重新|再次|能|予|经)?(?:核验|验证|核实|复核)",
                             row["conclusion"], re.IGNORECASE)
               for row in books):
            raise DispatchGateError("textbook not verified conflicts with L3 checked assertion")


def _check_law_question_coverage(payload: dict[str, Any]) -> None:
    """Require each question to have a corresponding law record.

    This checks question identity only; it does not establish that a cited
    provision is current or supports the answer.
    """
    qids = payload.get("question_ids")
    rows = payload.get("law_source_checks")
    if (not isinstance(qids, list) or not qids or any(not isinstance(q, str) or not q.strip() for q in qids)
            or len(qids) != len(set(qids)) or not isinstance(rows, list)):
        raise DispatchGateError("prebuild law coverage has invalid question IDs or records")
    if any(not isinstance(row, dict) or row.get("question_id") not in qids for row in rows):
        raise DispatchGateError("prebuild law record has unknown question identity")
    covered = {row["question_id"] for row in rows}
    # The Q10 exception is for a missing specified book and does not waive
    # a legal basis for its partially answered legal question.
    missing = sorted(set(qids) - covered)
    if missing:
        raise DispatchGateError("prebuild law record missing for question(s): " + ", ".join(missing))


def _check_base_textbook_classification(payload: dict[str, Any]) -> None:
    """Require a supported machine-readable outcome before document dispatch.

    The registered V4.2 gate checks the evidence for positive and not_found;
    accepting an arbitrary third string would skip both sets of checks. This
    does not decide whether a quotation or the review is substantively sound.
    """
    rows = payload.get("textbook_checks")
    if not isinstance(rows, list):
        raise DispatchGateError("prebuild textbook records missing")
    for row in rows:
        if not isinstance(row, dict):
            raise DispatchGateError("prebuild textbook record invalid")
        book = row.get("book")
        if isinstance(book, str) and book in BASE_BOOKS:
            if row.get("conclusion") not in ("positive", "not_found"):
                raise DispatchGateError("base textbook conclusion must be positive or not_found before DOCX")


def _check_not_found_review_refs(run_dir: Path, payload: dict[str, Any]) -> None:
    """Bind a not-found candidate review to a real run-local file, not a boolean."""
    rows = payload.get("textbook_checks")
    if not isinstance(rows, list):
        raise DispatchGateError("prebuild textbook records missing")
    for row in rows:
        if not isinstance(row, dict) or row.get("conclusion") != "not_found":
            continue
        try:
            raw = _load_bound_file(run_dir, {"path": row.get("candidate_review_ref"),
                                            "sha256": row.get("candidate_review_sha256")}, "textbook candidate review")
        except OSError as exc:
            raise DispatchGateError("textbook candidate review file unavailable") from exc
        if not raw.strip():
            raise DispatchGateError("textbook candidate review is empty")


REQUIRED_PREBUILD_REVIEW_SECTIONS = frozenset({"layers", "independent_review", "traceability", "law_source_checks",
    "textbook_checks", "argumentation_bundles", "source_material_checks", "document_required_blocks"})


def _check_review_claim_binding(payload: dict[str, Any], record: dict[str, Any]) -> None:
    """Bind substantive prebuild assertions to the accepted reviewer record."""
    sections = record.get("prebuild_sections")
    optional = {"case_analysis_applicable", "case_fact_sources", "independent_review_ref", "agent_dispatch",
                "professional_result_acceptance", "q10_exception_record"}
    if not isinstance(sections, dict) or not REQUIRED_PREBUILD_REVIEW_SECTIONS.issubset(sections):
        raise DispatchGateError("accepted review lacks complete prebuild claim sections")
    document = payload.get("document_checks")
    for key in REQUIRED_PREBUILD_REVIEW_SECTIONS | (optional & (set(payload) | set(sections))):
        actual = document.get("required_blocks") if key == "document_required_blocks" and isinstance(document, dict) else payload.get(key)
        if key not in sections or actual != sections[key]:
            raise DispatchGateError("prebuild claim differs from accepted review: " + key)


def _verify_prebuild_payload(payload: dict[str, Any], state: dict[str, Any], current: dict[str, Any],
                             reviewed_answer_sha256: str, *, evidence_root: Path) -> None:
    """Recompute the registered V4.2 gate; never derive PASS from a status flag."""
    registered = next((r for r in current.get("implementation_file_receipts", [])
                       if r.get("file_id") == "IMPL-ACCEPTANCE-GATES"), None)
    path = V42_ROOT / "scripts" / "acceptance_gates.py"
    if not registered or hashlib.sha256(path.read_bytes()).hexdigest() != registered.get("sha256"):
        raise DispatchGateError("registered V4.2 acceptance validator changed")
    spec = importlib.util.spec_from_file_location("v42_prebuild_acceptance", path)
    if not spec or not spec.loader:
        raise DispatchGateError("cannot load registered V4.2 acceptance validator")
    module = importlib.util.module_from_spec(spec)
    scripts = str(V42_ROOT / "scripts")
    added = scripts not in sys.path
    if added:
        sys.path.insert(0, scripts)
    try:
        spec.loader.exec_module(module)
        issues = module.validate_final_acceptance(payload, phase="prebuild", evidence_root=evidence_root)
        exception, error = module._load_q10_exception(payload, evidence_root=evidence_root)
        exception_ok = (exception is not None and "Q10" in (payload.get("question_ids") or [])
                        and module._q10_partial_is_bound(payload, exception)
                        and module._q10_material_row_is_bound(payload.get("source_material_checks"), exception))
        expected = "PASSED_WITH_EXCEPTION" if exception_ok else "PASSED"
        if issues or error or (exception is not None and not exception_ok) or state.get("gate_status") != expected:
            raise DispatchGateError("recomputed V4.2 prebuild acceptance did not pass")
        _check_textbook_consistency(payload)
        _check_base_textbook_classification(payload)
        _check_law_question_coverage(payload)
        bundles = payload.get("argumentation_bundles") or []
        for item in bundles:
            try:
                bundle_path = Path(item["bundle_path"])
                if not bundle_path.is_absolute():
                    if ".." in bundle_path.parts:
                        raise ValueError("bundle path traversal")
                    bundle_path = (evidence_root / bundle_path).resolve(strict=True)
                    bundle_path.relative_to(evidence_root.resolve(strict=True))
                raw = bundle_path.read_bytes()
                bundle = json.loads(raw.decode("utf-8-sig"))
            except (KeyError, TypeError, OSError, ValueError, UnicodeError, json.JSONDecodeError) as exc:
                raise DispatchGateError("prebuild argumentation bundle unavailable") from exc
            if (hashlib.sha256(raw).hexdigest() != item.get("bundle_sha256")
                    or (bundle.get("answer") or {}).get("sha256") != reviewed_answer_sha256):
                raise DispatchGateError("prebuild argumentation answer differs from reviewed version")
    finally:
        if added:
            sys.path.remove(scripts)


def validate_version_binding(run_dir: Path, binding_file: Path, view: dict[str, Any], task_id: str,
                             *, claim_receipt: dict | None = None) -> dict[str, Any]:
    run_dir = run_dir.resolve(strict=True)
    binding_file = binding_file.resolve(strict=True)
    try:
        binding_file.relative_to(run_dir)
    except ValueError as exc:
        raise DispatchGateError("version binding outside run") from exc
    raw_binding = binding_file.read_bytes()
    binding = json.loads(raw_binding.decode("utf-8-sig"))
    approval = view.get("approval") or {}
    expected_revision = view.get("revision") if claim_receipt is None else claim_receipt.get("revision_before")
    if (view.get("ok") is not True or view.get("freshness") != "confirmed_sync"
            or approval.get("status") != "consumed" or approval.get("run_id") != view.get("runId")
            or approval.get("plan_version") != view.get("planVersion")
            or binding.get("schema") != "v42_version_binding.v1"
            or (binding.get("run_id"), binding.get("plan_version"), binding.get("plan_sha256"),
                binding.get("controller_revision"), binding.get("task_id"))
            != (view.get("runId"), view.get("planVersion"), approval.get("plan_sha256"),
                expected_revision, task_id)):
        raise DispatchGateError("version binding run/plan/revision mismatch")
    nodes = {n.get("id"): n for n in view.get("nodes", []) if isinstance(n, dict)}
    task = nodes.get(task_id) or {}
    author = nodes.get(binding.get("author_node_id")) or {}
    reviewer = nodes.get(binding.get("review_node_id")) or {}
    allowed_status = {"ready", "rework"} if claim_receipt is None else {"running"}
    if (task.get("status") not in allowed_status or reviewer.get("id") not in _ancestors(nodes, task)
            or author.get("id") not in _ancestors(nodes, reviewer)):
        raise DispatchGateError("author/reviewer are not approved dependencies")
    author_identity = _accepted_native(author, view["runId"])
    reviewer_identity = _accepted_native(reviewer, view["runId"])
    if author_identity["agent_id"] == reviewer_identity["agent_id"]:
        raise DispatchGateError("author and independent reviewer must differ")
    refs = binding.get("evidence")
    required = {"reviewed_answer", "docx_source", "diff_mapping", "review_record", "prebuild_gate", "prebuild_payload"}
    if not isinstance(refs, dict) or set(refs) != required:
        raise DispatchGateError("version binding evidence incomplete")
    files = {key: _load_bound_file(run_dir, ref, key) for key, ref in refs.items()}
    _validate_prebuild_gate(run_dir, view, refs)
    def in_outputs(node: dict, ref: dict) -> bool:
        candidate = (run_dir / ref["path"]).resolve(strict=True)
        return any((run_dir / p).resolve() == candidate for p in (node.get("output") or []) if isinstance(p, str))
    if not in_outputs(author, refs["reviewed_answer"]) or not in_outputs(reviewer, refs["review_record"]):
        raise DispatchGateError("reviewed answer or review record is not an accepted node output")
    mapping = json.loads(files["diff_mapping"].decode("utf-8-sig"))
    if mapping != build_version_diff(files["reviewed_answer"], files["docx_source"]):
        raise DispatchGateError("version diff does not match actual bytes")
    record = json.loads(files["review_record"].decode("utf-8-sig"))
    payload = json.loads(files["prebuild_payload"].decode("utf-8-sig"))
    _check_review_claim_binding(payload, record)
    require_v2 = _requires_v2_review(view)
    expected = {"schema": "v42_version_review.v2" if require_v2 else "v42_version_review.v1", "run_id": view["runId"],
                "author_node_id": author["id"], "review_node_id": reviewer["id"],
                "reviewer_agent_id": reviewer_identity["agent_id"], "status": "ACCEPTED",
                "reviewed_answer_sha256": refs["reviewed_answer"]["sha256"],
                "docx_source_sha256": refs["docx_source"]["sha256"],
                "diff_mapping_sha256": refs["diff_mapping"]["sha256"]}
    if require_v2:
        expected.update({"answer_quality_status": "ACCEPTED", "prebuild_gate_result": "PASSED"})
    if not isinstance(record, dict) or any(record.get(k) != v for k, v in expected.items()):
        raise DispatchGateError("review record identity or artifact hashes do not match")
    answer_nodes = select_current_answer_nodes(nodes, reviewer)
    if any(answer_node.get("id") not in _ancestors(nodes, reviewer) for answer_node, _ in answer_nodes):
        raise DispatchGateError("independent review does not depend on every selected answer version")
    all_textbook_items: list[dict[str, Any]] = []
    if answer_nodes:
        draft_refs = record.get("draft_evidence")
        if (not isinstance(draft_refs, list) or len(draft_refs) != len(answer_nodes)
                or {r.get("task_id") for r in draft_refs if isinstance(r, dict)} != {n["id"] for n, _ in answer_nodes}):
            raise DispatchGateError("review record lacks complete draft evidence bindings")
        for answer_node, active_question_ids in answer_nodes:
            all_question_ids = [item["criterion_id"][len("v42-question:"):] for item in
                                (answer_node.get("acceptanceCriteria") or []) if isinstance(item, dict)
                                and isinstance(item.get("criterion_id"), str)
                                and item["criterion_id"].startswith("v42-question:")]
            answer_identity = _accepted_native(answer_node, view["runId"])
            if answer_identity["agent_id"] == reviewer_identity["agent_id"]:
                raise DispatchGateError("answer Agent cannot independently review its own evidence")
            draft = next(r for r in draft_refs if r["task_id"] == answer_node["id"])
            ref = {"path": draft.get("path"), "sha256": draft.get("sha256")}
            draft_raw = _load_bound_file(run_dir, ref, "reviewed draft evidence")
            all_textbook_items.extend(item for item in _validate_reviewed_draft_files(
                run_dir, draft_raw, answer_node, view["runId"], all_question_ids)
                                      if item.get("question_id") in active_question_ids)
            if not in_outputs(answer_node, ref):
                raise DispatchGateError("draft evidence is not an accepted answer output")
            digest_note = "note:v42-answer-evidence-sha256:" + ref["sha256"].lower()
            results = (answer_node.get("acceptance") or {}).get("results") or []
            if any(sum(1 for row in results if isinstance(row, dict)
                       and row.get("criterion_id") == "v42-question:" + qid and row.get("passed") is True
                       and digest_note in (row.get("evidence") or [])) != 1 for qid in all_question_ids):
                raise DispatchGateError("draft evidence digest is not bound to accepted answer criteria")
        textbook_reviews = record.get("textbook_reviews", [])
        if not isinstance(textbook_reviews, list):
            raise DispatchGateError("textbook review records invalid")
        for item in all_textbook_items:
            key = (item.get("task_id"), item.get("question_id"), item.get("evidence_id"))
            matching = [row for row in textbook_reviews if isinstance(row, dict)
                        and (row.get("task_id"), row.get("question_id"), row.get("evidence_id")) == key]
            if (not item.get("evidence_id") or len(matching) != 1
                    or matching[0].get("reviewer_agent_id") != reviewer_identity["agent_id"]
                    or matching[0].get("status") != "passed" or matching[0].get("quotation_matches_page") is not True
                    or matching[0].get("page_image_sha256") != item.get("page_image_sha256")
                    or matching[0].get("quotation") != item.get("quotation")
                    or matching[0].get("view") != item.get("view")
                    or not isinstance(matching[0].get("support_explanation"), str)
                    or not matching[0]["support_explanation"].strip()):
                raise DispatchGateError("textbook evidence lacks linked independent substantive review")
    _validate_as21_textbook_bindings((run_dir / refs["docx_source"]["path"]).resolve(strict=True),
                                    all_textbook_items, record.get("bookbox_bindings", []))
    if (record.get("reviewed_change_ids") != [x["id"] for x in mapping["changes"]]
            or record.get("all_changes_reviewed") is not True
            or not isinstance(record.get("review_explanation"), str) or not record["review_explanation"].strip()):
        raise DispatchGateError("version changes lack explicit independent review")
    note = "note:version-review-sha256:" + refs["review_record"]["sha256"].lower()
    receipts = reviewer.get("reviewReceipts") or []
    if not any(isinstance(r, dict) and r.get("decision") == "ACCEPTED"
               and r.get("run_id") == view["runId"] and r.get("node_id") == reviewer["id"]
               and r.get("attempt_id") == reviewer_identity["attempt_id"]
               and r.get("lease_epoch") == reviewer_identity["lease_epoch"]
               and r.get("dispatch_id") == reviewer_identity["dispatch_id"]
               and r.get("agent_id") == reviewer_identity["agent_id"]
               and isinstance(r.get("reviewer_id"), str) and r["reviewer_id"].strip()
               and r["reviewer_id"] != reviewer_identity["agent_id"]
               and note in (r.get("evidence") or []) for r in receipts):
        raise DispatchGateError("review record hash not bound to accepted Controller review")
    return {"run_id": view["runId"], "task_id": task_id,
            "binding_sha256": hashlib.sha256(raw_binding).hexdigest(),
            "reviewed_answer_sha256": refs["reviewed_answer"]["sha256"],
            "docx_source_sha256": refs["docx_source"]["sha256"],
            "diff_mapping_sha256": refs["diff_mapping"]["sha256"]}


def validate_version_completion(run_dir: Path, binding_file: Path, view: dict[str, Any],
                                task_id: str, data: dict[str, Any], *,
                                claim_receipt: dict[str, Any] | None = None) -> dict[str, Any]:
    """Recheck the claimed version against the real DOCX before client completion.

    This verifies the registered builder's normalized text comparison only. It
    does not imply professional, statutory, visual or final-gate acceptance.
    """
    run_dir = run_dir.resolve(strict=True)
    binding_file = binding_file.resolve(strict=True)
    try:
        binding_file.relative_to(run_dir)
    except ValueError as exc:
        raise DispatchGateError("version binding outside run") from exc
    binding_sha = hashlib.sha256(binding_file.read_bytes()).hexdigest()
    node = next((n for n in view.get("nodes", []) if n.get("id") == task_id), None)
    identity = data.get("execution_identity") if isinstance(data, dict) else None
    if not node or node.get("status") != "running" or not isinstance(identity, dict):
        raise DispatchGateError("DOCX completion requires the linked running attempt")
    if (not isinstance(node.get("attemptId"), str) or not node["attemptId"].strip()
            or not isinstance(node.get("dispatchId"), str) or not node["dispatchId"].strip()
            or type(node.get("leaseEpoch")) is not int or node["leaseEpoch"] <= 0):
        raise DispatchGateError("DOCX completion requires a valid attempt identity")
    for key, field in (("run_id", None), ("node_id", "id"), ("attempt_id", "attemptId"),
                       ("lease_epoch", "leaseEpoch"), ("dispatch_id", "dispatchId"),
                       ("agent_id", "agentId"), ("execution_backend", "executionBackend")):
        expected = view.get("runId") if key == "run_id" else node.get(field)
        if identity.get(key) != expected or expected is None:
            raise DispatchGateError(f"DOCX completion identity mismatch: {key}")
    if identity.get("execution_backend") != "NATIVE_AGENT" or identity.get("thread_id") is not None or identity.get("turn_id") is not None:
        raise DispatchGateError("DOCX completion is not a native Agent attempt")
    if claim_receipt is None:
        receipts_path = run_dir / "controller-client-receipts.jsonl"
        try:
            rows = [json.loads(line) for line in receipts_path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        except (OSError, json.JSONDecodeError) as exc:
            raise DispatchGateError("claim receipts unavailable") from exc
    else:
        rows = [claim_receipt]
    matches = []
    for row in rows:
        c = row.get("controller_receipt") if isinstance(row, dict) else None
        b = row.get("v42_version_binding") if isinstance(row, dict) else None
        if (isinstance(row, dict) and row.get("action") == "claim" and row.get("run_id") == view.get("runId")
                and row.get("task_id") == task_id and row.get("accepted_view") is True
                and isinstance(c, dict) and c.get("run_id") == view.get("runId") and c.get("task_id") == task_id
                and c.get("revision") == row.get("revision_after") and c.get("attempt_id") == node.get("attemptId")
                and c.get("lease_epoch") == node.get("leaseEpoch") and c.get("dispatch_id") == node.get("dispatchId")
                and isinstance(b, dict) and b.get("binding_sha256") == binding_sha):
            matches.append(row)
    # Exact saved-command replay can append the same accepted receipt again.
    # Collapse only receipts with the same explicit command ID and identity;
    # missing IDs or conflicting evidence remain fail-closed.
    if len(matches) > 1:
        first = matches[0]
        fields = ("command_id", "revision_before", "revision_after", "controller_receipt", "v42_version_binding")
        if first.get("command_id") and all(all(row.get(k) == first.get(k) for k in fields) for row in matches[1:]):
            matches = [first]
    if len(matches) != 1:
        raise DispatchGateError("DOCX attempt lacks one hash-bound client claim receipt")
    claim = matches[0]
    if (type(claim.get("revision_before")) is not int or type(view.get("revision")) is not int
            or view["revision"] <= claim["revision_before"]):
        raise DispatchGateError("DOCX claim revision is invalid")
    checked = validate_version_binding(run_dir, binding_file, view, task_id, claim_receipt=claim)
    result = data.get("result")
    artifact = result.get("v42_document_artifact") if isinstance(result, dict) else None
    if not isinstance(artifact, dict):
        raise DispatchGateError("DOCX completion lacks v42_document_artifact")
    binding = json.loads(binding_file.read_text(encoding="utf-8-sig"))
    source_ref = binding["evidence"]["docx_source"]
    source_path = (run_dir / source_ref["path"]).resolve(strict=True)
    if (not isinstance(artifact.get("source_markdown_path"), str)
            or Path(artifact["source_markdown_path"]).resolve() != source_path
            or artifact.get("source_markdown_sha256") != checked["docx_source_sha256"]):
        raise DispatchGateError("DOCX artifact used a different reviewed source")
    docx_raw = _load_bound_file(run_dir, {"path": artifact.get("path"), "sha256": artifact.get("sha256")}, "DOCX artifact")
    docx_path = (run_dir / artifact["path"]).resolve(strict=True)
    if not any((run_dir / p).resolve() == docx_path for p in result.get("artifact_paths", []) if isinstance(p, str)):
        raise DispatchGateError("DOCX artifact not declared in completion outputs")
    # Reuse the registered V4.2 structural text comparison; this deliberately
    # does not pass its final acceptance gate or claim visual inspection.
    current, _ = _load_current_authorities()
    registered = next((r for r in current.get("implementation_file_receipts", [])
                       if r.get("file_id") == "IMPL-DOCX-DELIVERY"), None)
    module_path = V42_ROOT / "scripts" / "document_delivery.py"
    if not registered or hashlib.sha256(module_path.read_bytes()).hexdigest() != registered.get("sha256"):
        raise DispatchGateError("registered V4.2 document validator changed")
    spec = importlib.util.spec_from_file_location("v42_version_document_delivery", module_path)
    if not spec or not spec.loader:
        raise DispatchGateError("cannot load registered V4.2 document validator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    scripts_dir = str(V42_ROOT / "scripts")
    added_path = scripts_dir not in sys.path
    if added_path:
        sys.path.insert(0, scripts_dir)
    try:
        document = module.Document(docx_path)
        if module._norm(module._markdown_plain_text(source_path)) != module._norm(module._docx_text_for_comparison(document, artifact)):
            raise DispatchGateError("DOCX text differs from bound reviewed source")
        _validate_docx_bookboxes(source_path, document, module)
    except DispatchGateError:
        raise
    except Exception as exc:
        raise DispatchGateError("DOCX cannot be parsed for text comparison") from exc
    finally:
        if added_path:
            sys.path.remove(scripts_dir)
    return {**checked, "docx_sha256": hashlib.sha256(docx_raw).hexdigest(),
            "comparison": "V4.2 normalized Markdown/DOCX text; visual and professional review not implied"}


def _run_local_file(run_dir: Path, path: Path) -> tuple[Path, str]:
    path = path.resolve(strict=True)
    try:
        rel = path.relative_to(run_dir)
    except ValueError as exc:
        raise DispatchGateError("version evidence outside run") from exc
    if not path.is_file():
        raise DispatchGateError("version evidence is not a regular file")
    return path, str(rel)


def write_version_diff(run_dir: Path, reviewed: Path, source: Path, output: Path) -> dict[str, Any]:
    run_dir = run_dir.resolve(strict=True)
    reviewed, _ = _run_local_file(run_dir, reviewed)
    source, _ = _run_local_file(run_dir, source)
    output = output.resolve()
    try:
        output.relative_to(run_dir)
    except ValueError as exc:
        raise DispatchGateError("diff output outside run") from exc
    mapping = build_version_diff(reviewed.read_bytes(), source.read_bytes())
    with output.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(mapping, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return {"path": str(output), "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
            "change_count": len(mapping["changes"])}


def create_version_binding(run_dir: Path, output: Path, view: dict[str, Any], task_id: str,
                           author_id: str, reviewer_id: str, paths: dict[str, Path]) -> dict[str, Any]:
    run_dir = run_dir.resolve(strict=True)
    output = output.resolve()
    try:
        output.relative_to(run_dir)
    except ValueError as exc:
        raise DispatchGateError("binding output outside run") from exc
    if set(paths) != {"reviewed_answer", "docx_source", "diff_mapping", "review_record", "prebuild_gate", "prebuild_payload"}:
        raise DispatchGateError("version evidence paths incomplete")
    refs = {}
    for name, source in paths.items():
        source, rel = _run_local_file(run_dir, source)
        refs[name] = {"path": rel, "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
    binding = {"schema": "v42_version_binding.v1", "run_id": view.get("runId"),
               "plan_version": view.get("planVersion"), "plan_sha256": (view.get("approval") or {}).get("plan_sha256"),
               "controller_revision": view.get("revision"), "task_id": task_id,
               "author_node_id": author_id, "review_node_id": reviewer_id, "evidence": refs}
    created = False
    try:
        with output.open("x", encoding="utf-8", newline="\n") as handle:
            created = True
            json.dump(binding, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        return validate_version_binding(run_dir, output, view, task_id)
    except Exception:
        if created:
            output.unlink(missing_ok=True)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description="V4.2 reviewed answer / DOCX source binding")
    sub = parser.add_subparsers(dest="command", required=True)
    diff = sub.add_parser("diff")
    for key in ("run-dir", "reviewed-answer", "docx-source", "output"):
        diff.add_argument("--" + key, required=True)
    bind = sub.add_parser("bind")
    for key in ("run-dir", "controller-url", "token-file", "task-id", "author-node-id", "review-node-id",
                "reviewed-answer", "docx-source", "diff-mapping", "review-record", "prebuild-gate", "prebuild-payload", "output"):
        bind.add_argument("--" + key, required=True)
    args = parser.parse_args()
    try:
        if args.command == "diff":
            result = write_version_diff(Path(args.run_dir), Path(args.reviewed_answer),
                                        Path(args.docx_source), Path(args.output))
        else:
            from controller_client import local_url, request
            url = local_url(args.controller_url)
            token = Path(args.token_file).read_text(encoding="utf-8").strip()
            if not token:
                raise DispatchGateError("empty Controller token")
            view = request(url, token, "/view")
            paths = {"reviewed_answer": Path(args.reviewed_answer), "docx_source": Path(args.docx_source),
                     "diff_mapping": Path(args.diff_mapping), "review_record": Path(args.review_record),
                     "prebuild_gate": Path(args.prebuild_gate), "prebuild_payload": Path(args.prebuild_payload)}
            result = create_version_binding(Path(args.run_dir), Path(args.output), view, args.task_id,
                                            args.author_node_id, args.review_node_id, paths)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:
        import sys
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
