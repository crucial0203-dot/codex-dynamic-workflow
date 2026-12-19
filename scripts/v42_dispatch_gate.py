"""Validate a run-local V4.2 dispatch evidence bundle for client and Controller use.

The CLI prepares/checks evidence but does not authorize a Controller command.
The Controller server independently reopens the referenced bundle and reruns
this validation immediately before claim. Neither check proves scan contents,
source authenticity, or semantic accuracy; independent review remains required.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from typing import Any


class DispatchGateError(ValueError):
    pass


def _optional_authority_root(variable: str) -> Path:
    value = os.environ.get(variable)
    if value and Path(value).is_absolute():
        return Path(value)
    # No implicit discovery or machine-specific default.
    return Path(__file__).resolve().parent / ".unconfigured-v42" / variable


V42_ROOT = _optional_authority_root("V54_V42_ROOT")
AUTHORITY_ROOT = _optional_authority_root("ECONOMIC_LAW_AUTHORITY_ROOT")
BASE_BOOKS = frozenset({"马工程《经济法学》第三版", "杨紫烜《经济法》第五版"})


def prepare_runtime_work_package(professional: dict[str, Any], *, view: dict[str, Any],
                                 task_id: str, run_dir: Path) -> dict[str, Any]:
    """Convert a registered V4.2 package after approval; does not claim or dispatch."""
    from jsonschema import Draft202012Validator
    registry_path = AUTHORITY_ROOT / "04-通用工作流" / "经济法V4.2工作流注册表.json"
    if not registry_path.is_file() or not V42_ROOT.is_dir():
        raise DispatchGateError("V4.2 authorities unavailable; configure V54_V42_ROOT and ECONOMIC_LAW_AUTHORITY_ROOT")
    registry = json.loads(registry_path.read_text(encoding="utf-8-sig"))
    entry = next((x for x in registry.get("conditional_modules", []) if x.get("module_id") == "agent_dispatch"), {})
    schema_ref = entry.get("contract_schemas", {}).get("work_package_schema", {})
    if schema_ref.get("path") != "templates/agent-work-package.schema.json":
        raise DispatchGateError("registered work package schema path invalid")
    raw = (V42_ROOT / schema_ref["path"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != schema_ref.get("sha256"):
        raise DispatchGateError("registered work package schema hash mismatch")
    schema = json.loads(raw.decode("utf-8-sig"))
    Draft202012Validator.check_schema(schema)
    errors = list(Draft202012Validator(schema).iter_errors(professional)) if isinstance(professional, dict) else []
    if not isinstance(professional, dict) or errors:
        raise DispatchGateError("professional work package schema rejected: " + (errors[0].message if errors else "not an object"))
    if professional.get("status") != "ready_for_v54":
        raise DispatchGateError("professional work package is not ready for V5.4")
    approval = view.get("approval") or {}
    run_id, version = view.get("runId"), view.get("planVersion")
    if (view.get("ok") is not True or view.get("freshness") != "confirmed_sync"
            or not isinstance(run_id, str) or not run_id.strip() or type(version) is not int or version < 1
            or approval.get("status") != "consumed" or approval.get("run_id") != run_id
            or approval.get("plan_version") != version
            or not isinstance(approval.get("plan_sha256"), str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", approval["plan_sha256"])):
        raise DispatchGateError("confirmed Controller view and consumed plan approval required")
    node = next((n for n in view.get("nodes", []) if n.get("id") == task_id), None)
    if not node or node.get("status") not in {"ready", "rework"}:
        raise DispatchGateError("task is not claimable")
    package_id = professional.get("package_id")
    approved_ids = [c.get("criterion_id")[len("v42-package:"):] for c in node.get("acceptanceCriteria", [])
                    if isinstance(c, dict) and isinstance(c.get("criterion_id"), str)
                    and c["criterion_id"].startswith("v42-package:")]
    if approved_ids:
        if len(approved_ids) != 1 or approved_ids[0] != package_id:
            raise DispatchGateError("professional work package differs from approved package identity")
    elif package_id != task_id:
        raise DispatchGateError("professional work package ID lacks approved Controller task mapping")
    path = Path(__file__).resolve().parents[1] / "controller" / "dispatch_executor.py"
    spec = importlib.util.spec_from_file_location("v54_contract_bridge_executor", path)
    if not spec or not spec.loader:
        raise DispatchGateError("cannot load runtime contract validator")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(spec.name, None)
        raise
    runtime = {**professional, "run_id": run_id, "plan_version": version, "status": "ready"}
    issues = module.DispatchExecutor.validate_contract(runtime, run_id=run_id, plan_version=version,
                                                       node_id=task_id, run_dir=run_dir)
    if issues:
        raise DispatchGateError("runtime work package rejected: " + ", ".join(issues))
    return runtime


def _load_current_authorities() -> tuple[dict[str, Any], Any]:
    """Reload registered implementations rather than trusting a status flag."""
    registry_path = AUTHORITY_ROOT / "04-通用工作流" / "经济法V4.2工作流注册表.json"
    if not registry_path.is_file() or not V42_ROOT.is_dir():
        raise DispatchGateError("V4.2 authorities unavailable; configure V54_V42_ROOT and ECONOMIC_LAW_AUTHORITY_ROOT")
    registry = json.loads(registry_path.read_text(encoding="utf-8-sig"))
    entries = {row.get("key"): row for row in registry.get("implementation_files", [])}
    modules = {}
    for key in ("registry_loader", "question_contract"):
        entry = entries.get(key)
        path = V42_ROOT / "scripts" / f"{key}.py"
        if not entry or entry.get("path") != f"scripts/{key}.py":
            raise DispatchGateError(f"registered {key} path missing")
        if hashlib.sha256(path.read_bytes()).hexdigest() != entry.get("sha256"):
            raise DispatchGateError(f"registered {key} SHA-256 mismatch")
        spec = importlib.util.spec_from_file_location(f"v42_gate_{key}", path)
        if not spec or not spec.loader:
            raise DispatchGateError(f"cannot load {key}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        modules[key] = module
    # Load the universally required baseline. Conditional modules depend on
    # the task and are checked against the preflight's actual receipts below.
    _, receipt = modules["registry_loader"].load_bundle(AUTHORITY_ROOT, V42_ROOT)
    case_entries = [entry for entry in registry.get("conditional_modules", [])
                    if entry.get("module_id") == "case_analysis"]
    if len(case_entries) != 1:
        raise DispatchGateError("registered case-analysis authority missing or ambiguous")
    entry = case_entries[0]
    receipt["_registered_case_authority"] = {"file_id": entry.get("file_id"),
        "path": str((AUTHORITY_ROOT / entry["path"]).resolve()), "sha256": entry.get("sha256")}
    return receipt, modules["question_contract"].extract_required_reading_materials


def _load_bound_file(run_dir: Path, ref: Any, label: str) -> bytes:
    if (not isinstance(ref, dict) or set(ref) != {"path", "sha256"}
            or not isinstance(ref.get("path"), str) or not ref["path"].strip()):
        raise DispatchGateError(f"{label}: missing path/sha256")
    path = (run_dir / ref["path"]).resolve(strict=True)
    try:
        path.relative_to(run_dir.resolve(strict=True))
    except ValueError as exc:
        raise DispatchGateError(f"{label}: path outside run") from exc
    if not path.is_file() or not isinstance(ref["sha256"], str):
        raise DispatchGateError(f"{label}: invalid file/hash")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != ref["sha256"].lower():
        raise DispatchGateError(f"{label}: SHA-256 mismatch")
    return raw


def _verify_authority_receipt(recorded: Any, current_registry: dict[str, Any]) -> None:
    if not isinstance(recorded, dict) or any(recorded.get(key) != current_registry.get(key) for key in (
            "registry_sha256", "skill_sha256", "implementation_file_receipts")):
        raise DispatchGateError("registry loading not verified for run")
    recorded_files = recorded.get("loaded_file_receipts")
    current_files = current_registry.get("loaded_file_receipts")
    if (not isinstance(recorded_files, list) or not isinstance(current_files, list)
            or any(item not in recorded_files for item in current_files)):
        raise DispatchGateError("registry loaded-file receipts differ from current authority")
    for item in recorded_files:
        if (not isinstance(item, dict) or not isinstance(item.get("path"), str)
                or not isinstance(item.get("sha256"), str) or item.get("status") != "passed"):
            raise DispatchGateError("recorded authority receipt is incomplete")
        try:
            digest = hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest()
        except OSError as exc:
            raise DispatchGateError("recorded authority is not readable") from exc
        if digest != item["sha256"].lower():
            raise DispatchGateError("recorded authority changed after preflight")


def _validate_reading_scope(preflight: dict[str, Any], all_qids: list[str], task_qids: list[str]) -> None:
    """Keep an unassigned partial question from silently blocking unrelated tasks."""
    blockers = preflight.get("reading_input_blockers")
    ready = preflight.get("reading_inputs_ready")
    if (not isinstance(blockers, list) or type(ready) is not bool
            or ready != (not blockers)):
        raise DispatchGateError("required reading readiness record inconsistent")
    for item in blockers:
        if (not isinstance(item, dict) or item.get("question_id") not in all_qids
                or not isinstance(item.get("reason"), str) or not item["reason"].strip()):
            raise DispatchGateError("required reading blocker has no valid question/reason")
        if item["question_id"] in task_qids:
            raise DispatchGateError(f"{item['question_id']}: required reading inputs not ready")


def validate_dispatch_gate(run_dir: Path, gate_file: Path, view: dict[str, Any], task_id: str) -> dict[str, Any]:
    """Fail closed on missing, stale or inconsistent run-bound evidence.

    Evidence files must live in the run and are rehashed on every invocation.
    A passed scan audit is an attestation, not proof of OCR/semantic accuracy.
    """
    run_dir = run_dir.resolve(strict=True)
    gate_file = gate_file.resolve(strict=True)
    try:
        gate_file.relative_to(run_dir)
    except ValueError as exc:
        raise DispatchGateError("gate file outside run") from exc
    gate = json.loads(gate_file.read_text(encoding="utf-8-sig"))
    if not isinstance(gate, dict) or gate.get("schema") != "v42_dispatch_gate.v1":
        raise DispatchGateError("invalid dispatch gate schema")
    if view.get("ok") is not True or view.get("freshness") != "confirmed_sync":
        raise DispatchGateError("authenticated Controller view is not current")
    approval = view.get("approval")
    if not isinstance(approval, dict) or approval.get("status") != "consumed":
        raise DispatchGateError("plan approval is not consumed")
    identity = (view.get("runId"), view.get("planVersion"), approval.get("plan_sha256"))
    if (gate.get("run_id"), gate.get("plan_version"), gate.get("plan_sha256")) != identity or not all(identity):
        raise DispatchGateError("gate run/plan identity mismatch")
    if type(view.get("revision")) is not int or gate.get("controller_revision") != view["revision"]:
        raise DispatchGateError("gate Controller revision is stale")
    if approval.get("run_id") != identity[0] or approval.get("plan_version") != identity[1]:
        raise DispatchGateError("approval identity mismatch")
    if gate.get("task_id") != task_id:
        raise DispatchGateError("gate task mismatch")
    node = next((n for n in view.get("nodes", []) if n.get("id") == task_id), None)
    if not node or node.get("status") not in {"ready", "rework"}:
        raise DispatchGateError("task is not claimable")
    refs = gate.get("evidence")
    common = {"preflight", "registry_receipt", "work_package", "source_manifest"}
    scan_keys = common | {"scan_alignment", "question_scan"}
    digital_keys = common | {"source_alignment", "question_source"}
    if not isinstance(refs, dict) or set(refs) not in (scan_keys, digital_keys):
        raise DispatchGateError("incomplete dispatch evidence")
    digital = set(refs) == digital_keys
    alignment_key, question_key = (("source_alignment", "question_source") if digital
                                   else ("scan_alignment", "question_scan"))
    loaded = {key: _load_bound_file(run_dir, ref, key) for key, ref in refs.items()}
    preflight = json.loads(loaded["preflight"].decode("utf-8-sig"))
    alignment = json.loads(loaded[alignment_key].decode("utf-8-sig"))
    registry = json.loads(loaded["registry_receipt"].decode("utf-8-sig"))
    package = json.loads(loaded["work_package"].decode("utf-8-sig"))
    professional_raw = _load_bound_file(run_dir, package.get("professional_package"), "professional work package")
    runtime_raw = _load_bound_file(run_dir, package.get("runtime_package"), "runtime work package")
    try:
        professional = json.loads(professional_raw.decode("utf-8-sig"))
        runtime = json.loads(runtime_raw.decode("utf-8-sig"))
    except (ValueError, UnicodeError) as exc:
        raise DispatchGateError("work package JSON invalid") from exc
    expected_runtime = prepare_runtime_work_package(professional, view=view, task_id=task_id, run_dir=run_dir)
    if runtime != expected_runtime or runtime.get("question_ids") != package.get("question_ids"):
        raise DispatchGateError("runtime work package differs from bound professional package or assigned questions")
    source_manifest = json.loads(loaded["source_manifest"].decode("utf-8-sig"))
    if (preflight.get("run_id"), preflight.get("plan_version")) != identity[:2]:
        raise DispatchGateError("preflight identity mismatch")
    alignment_hash = "question_source_sha256" if digital else "question_scan_sha256"
    if alignment.get("run_id") != identity[0] or alignment.get(alignment_hash) != refs[question_key]["sha256"]:
        raise DispatchGateError("scan alignment identity/hash mismatch")
    rows = alignment.get("items")
    qids = preflight.get("question_ids")
    if not isinstance(rows, list) or not isinstance(qids, list) or not qids:
        raise DispatchGateError("missing question alignment")
    if len(qids) != len(set(qids)) or len(rows) != len(qids) or {r.get("question_id") for r in rows if isinstance(r, dict)} != set(qids):
        raise DispatchGateError("question alignment coverage mismatch")
    if any(not isinstance(r, dict) or r.get("exact_original_question_match") is not True
           or r.get("subquestion_alignment") != "MATCH" for r in rows):
        raise DispatchGateError("scan/question or subquestion alignment not verified")
    if digital:
        try:
            original_source = json.loads(loaded[question_key].decode("utf-8-sig"))
        except (UnicodeError, ValueError) as exc:
            raise DispatchGateError("digital question source must be valid UTF-8 JSON") from exc
        source_questions = original_source.get("questions") if isinstance(original_source, dict) else None
        if (not isinstance(source_questions, list) or len(source_questions) != len(qids)
                or any(not isinstance(q, dict) or set(q) != {"question_id", "question_text"}
                       or not isinstance(q["question_id"], str) or not q["question_id"].strip()
                       or not isinstance(q["question_text"], str) or not q["question_text"].strip()
                       for q in source_questions)):
            raise DispatchGateError("digital question source structure or coverage invalid")
        originals = {q["question_id"]: q["question_text"] for q in source_questions}
        if (len(originals) != len(source_questions) or set(originals) != set(qids)
                or any(originals.get(r["question_id"]) != r.get("source_map_question") for r in rows)):
            raise DispatchGateError("digital source does not match question alignment")
    if (registry.get("run_id"), registry.get("plan_version")) != identity[:2]:
        raise DispatchGateError("registry receipt identity mismatch")
    current_registry, extract_readings = _load_current_authorities()
    recorded = registry.get("receipt")
    _verify_authority_receipt(recorded, current_registry)
    questions = preflight.get("questions")
    if not isinstance(questions, list) or len(questions) != len(qids):
        raise DispatchGateError("preflight question coverage mismatch")
    questions_by_id = {q.get("question_id"): q for q in questions if isinstance(q, dict)}
    if set(questions_by_id) != set(qids):
        raise DispatchGateError("preflight question identity mismatch")
    if (package.get("run_id"), package.get("plan_version"), package.get("task_id")) != (*identity[:2], task_id):
        raise DispatchGateError("work package identity mismatch")
    source_id = package.get("source_lock_task_id")
    nodes = {n.get("id"): n for n in view.get("nodes", []) if isinstance(n, dict)}
    source_node = nodes.get(source_id)
    ancestors, pending = set(), list(node.get("dependsOn") or [])
    while pending:
        dep = pending.pop()
        if dep not in ancestors:
            ancestors.add(dep)
            pending.extend((nodes.get(dep) or {}).get("dependsOn") or [])
    if (not source_node or source_id not in ancestors or source_node.get("status") != "completed"
            or not isinstance(source_node.get("acceptance"), dict)
            or source_node["acceptance"].get("passed") is not True):
        raise DispatchGateError("source lock is not an accepted dependency")
    manifest_path = (run_dir / refs["source_manifest"]["path"]).resolve(strict=True)
    if not any((run_dir / p).resolve() == manifest_path for p in (source_node.get("output") or []) if isinstance(p, str)):
        raise DispatchGateError("source manifest is not an accepted source-lock output")
    source_plan = source_manifest.get("plan_version")
    source_execution = source_node["acceptance"].get("execution_identity") or {}
    if ((source_manifest.get("run_id"), source_manifest.get("node_id")) != (identity[0], source_id)
            or type(source_plan) is not int or not 1 <= source_plan <= identity[1]
            or not isinstance(source_node.get("attemptId"), str) or not source_node["attemptId"].strip()
            or not isinstance(source_node.get("dispatchId"), str) or not source_node["dispatchId"].strip()
            or type(source_node.get("leaseEpoch")) is not int or source_node["leaseEpoch"] <= 0
            or source_manifest.get("attempt_id") != source_node.get("attemptId")
            or source_manifest.get("lease_epoch") != source_node.get("leaseEpoch")
            or source_manifest.get("dispatch_id") != source_node.get("dispatchId")
            or source_execution.get("run_id") != identity[0] or source_execution.get("node_id") != source_id
            or source_execution.get("attempt_id") != source_node.get("attemptId")
            or source_execution.get("lease_epoch") != source_node.get("leaseEpoch")
            or source_execution.get("dispatch_id") != source_node.get("dispatchId")
            or not source_node.get("agentId") or source_execution.get("agent_id") != source_node.get("agentId")
            or source_node.get("executionBackend") != "NATIVE_AGENT"
            or source_execution.get("execution_backend") != "NATIVE_AGENT"
            or source_execution.get("thread_id") is not None or source_execution.get("turn_id") is not None):
        raise DispatchGateError("source manifest attempt identity mismatch")
    # A run-local artifact path alone is mutable after node completion. Require
    # the accepted, attempt-bound review receipt to contain the exact digest.
    digest_note = "note:source-manifest-sha256:" + refs["source_manifest"]["sha256"].lower()
    reviews = source_node.get("reviewReceipts")
    if not isinstance(reviews, list) or not any(
            isinstance(r, dict) and r.get("decision") == "ACCEPTED"
            and r.get("run_id") == identity[0] and r.get("node_id") == source_id
            and r.get("attempt_id") == source_node.get("attemptId")
            and r.get("lease_epoch") == source_node.get("leaseEpoch")
            and r.get("dispatch_id") == source_node.get("dispatchId")
            and r.get("agent_id") == source_node.get("agentId")
            and isinstance(r.get("reviewer_id"), str) and r["reviewer_id"].strip()
            and r["reviewer_id"] != source_node.get("agentId")
            and digest_note in (r.get("evidence") or []) for r in reviews):
        raise DispatchGateError("source manifest digest not bound to an accepted independent review")
    source_id_name = "question_source" if digital else "question_scan"
    if digital and source_manifest.get("question_source_kind") != "born_digital":
        raise DispatchGateError("digital source must be explicitly marked born_digital")
    scan_rows = [s for s in source_manifest.get("sources", []) if isinstance(s, dict) and s.get("id") == source_id_name]
    if (len(scan_rows) != 1 or scan_rows[0].get("hash_match") is not True
            or str(scan_rows[0].get("sha256_python", "")).lower() != refs[question_key]["sha256"].lower()
            or str(scan_rows[0].get("sha256_powershell", "")).lower() != refs[question_key]["sha256"].lower()):
        raise DispatchGateError("question scan is not bound to accepted source lock")
    package_qids = package.get("question_ids")
    by_question = package.get("required_evidence_by_question")
    if (not isinstance(package_qids, list) or not package_qids or len(set(package_qids)) != len(package_qids)
            or not set(package_qids).issubset(set(qids)) or not isinstance(by_question, dict)
            or set(by_question) != set(package_qids)
            or any(not isinstance(by_question[qid], list)
                   or set(by_question[qid]) != {"argument", "law", "textbook", "case"} for qid in package_qids)):
        raise DispatchGateError("work package lacks per-question evidence requirements")
    supplemental = package.get("supplemental_books_by_question", {})
    if (not isinstance(supplemental, dict) or not set(supplemental).issubset(set(package_qids))
            or any(not isinstance(books, list) or any(not isinstance(b, str) or not b.strip() for b in books)
                   or len(books) != len(set(books)) for books in supplemental.values())):
        raise DispatchGateError("work package supplemental textbook declaration invalid")
    _validate_reading_scope(preflight, qids, package_qids)
    criteria = node.get("acceptanceCriteria")
    if (not isinstance(criteria, list) or not criteria
            or any(not isinstance(item, dict) or not item.get("criterion_id") for item in criteria)
            or set(package.get("criterion_ids", [])) != {item["criterion_id"] for item in criteria}):
        raise DispatchGateError("work package acceptance criteria mismatch")
    # Question coverage must come from the approved Controller plan, not solely
    # from a work package that an executing agent could narrow after approval.
    question_criteria = [item["criterion_id"][len("v42-question:"):]
                         for item in criteria if item["criterion_id"].startswith("v42-question:")]
    if (not question_criteria or any(not qid for qid in question_criteria)
            or len(question_criteria) != len(set(question_criteria))
            or set(question_criteria) != set(package_qids)):
        raise DispatchGateError("work package questions differ from approved plan criteria")
    runtime_criteria = runtime.get("acceptance_criteria", [])
    for criterion in criteria:
        criterion_id = criterion["criterion_id"]
        description = criterion.get("description") or criterion.get("text") or ""
        if not isinstance(description, str) or not description.strip() or not any(
                isinstance(entry, str) and (entry == criterion_id or entry.startswith(criterion_id + ": ")
                                           or entry.startswith(criterion_id + "："))
                and description in entry for entry in runtime_criteria):
            raise DispatchGateError(f"runtime work package omits approved criterion: {criterion_id}")
    manifest = preflight.get("required_reading_manifest")
    materials = manifest.get("materials") if isinstance(manifest, dict) else None
    if not isinstance(materials, list):
        raise DispatchGateError("required reading manifest missing")
    manifest_raw = _load_bound_file(run_dir, {"path": manifest.get("path"), "sha256": manifest.get("sha256")},
                                    "required reading manifest")
    if json.loads(manifest_raw.decode("utf-8-sig")).get("materials") != materials:
        raise DispatchGateError("required reading manifest content mismatch")
    for row in rows:
        qid = row["question_id"]
        question = questions_by_id[qid]
        contract = question.get("contract", {})
        child_raw = _load_bound_file(run_dir, {"path": question.get("preflight_path"),
                                              "sha256": question.get("preflight_sha256")}, f"{qid} preflight")
        child_result = json.loads(child_raw.decode("utf-8-sig"))
        # workflow_entry.preflight writes its result directly to preflight.json;
        # its Python return value wraps that object in a separate `result` key.
        if isinstance(child_result, dict) and isinstance(child_result.get("result"), dict):
            child_result = child_result["result"]
        if not isinstance(child_result, dict):
            raise DispatchGateError(f"{qid}: invalid preflight result")
        if child_result.get("contract") != contract:
            raise DispatchGateError(f"{qid}: preflight contract or registry receipt mismatch")
        child_registry = child_result.get("registry_load_receipt")
        _verify_authority_receipt(child_registry, current_registry)
        original = contract.get("original_question")
        if contract.get("question_id") != qid or not isinstance(original, str) or not original or row.get("source_map_question") != original:
            raise DispatchGateError(f"{qid}: original question mismatch")
        case_cues = ("案例", "本案", "案情", "法院认为", "是否构成", "是否违法")
        if (str(contract.get("interrogative_type", "")).startswith("B") or any(cue in original for cue in case_cues)):
            module = (child_registry.get("module_states") or {}).get("case_analysis") or {}
            authority = current_registry.get("_registered_case_authority") or {}
            if (module.get("status") != "loaded" or module.get("dependencies_satisfied") is not True
                    or not authority.get("file_id") or module.get("path") != authority.get("path")
                    or module.get("sha256") != authority.get("sha256")
                    or not any(isinstance(item, dict) and item.get("path") == module.get("path")
                               and item.get("sha256") == module.get("sha256") and item.get("file_id") == authority["file_id"]
                               for item in child_registry.get("loaded_file_receipts", []))):
                raise DispatchGateError(f"{qid}: required case-analysis module not loaded")
        if (not isinstance(row.get("source_subquestions"), list) or not row["source_subquestions"]
                or row["source_subquestions"] != contract.get("explicit_subquestions")
                or not isinstance(row.get("reviewer_id"), str) or not row["reviewer_id"].strip()
                or not isinstance(row.get("transcriber_id"), str) or not row["transcriber_id"].strip()
                or row["reviewer_id"] == row["transcriber_id"]):
            raise DispatchGateError(f"{qid}: subquestion mapping incomplete")
        for required in extract_readings(original) if qid in package_qids else []:
            matches = [m for m in materials if isinstance(m, dict) and m.get("question_id") == qid
                       and m.get("required_material") == required]
            if len(matches) != 1:
                raise DispatchGateError(f"{qid}: required reading missing: {required}")
            material = matches[0]
            _load_bound_file(run_dir, {"path": material.get("source_path"),
                                       "sha256": material.get("source_sha256")}, f"{qid} reading")
    # Report the completion contract before claim so a coordinator can detect
    # an incompatible read-only/synthetic assignment before consuming an attempt.
    # This is descriptive: it does not assert that sources exist or are valid.
    completion_contract = {
        "schema": "v42_completion_requirements.v2",
        "question_ids": list(package_qids),
        "per_question_artifacts": ["answer", "argument_plan", "evidence_manifest"],
        "required_evidence_lists": ["law_sources", "textbook_evidence", "textbook_searches", "bibliography_checks", "case_fact_sources"],
        "minimum_law_sources": 1,
        "basic_textbooks": sorted(BASE_BOOKS),
        "textbook_search_requirements": {
            "scope": "separate per question; direct page evidence does not replace a search record",
            "fields": ["unique search_id", "search_scope", "search_terms", "coverage_complete", "candidate_reviewed", "search_status", "search_result"],
            "no_direct_view_requires": "run-local candidate_review_ref with SHA-256",
            "direct_view_requires": "matching hash-bound textbook page evidence",
        },
        "law_verification_requirements": {
            "checks": ["l1_text", "l2_version", "l3_function", "l4_fit", "normative_function_matches"],
            "per_check": ["status=verified", "analysis", "hash-bound evidence_refs"],
            "current_status": ["version", "checked_on", "status_source_url", "hash-bound status_source_ref"],
        },
        "bibliography_requirements": {
            "scope": "one explicit status for each positively cited textbook",
            "verified_fields": ["content_type", "author", "title", "edition", "publisher", "publication_year", "isbn", "source_ref"],
            "unverified_status": "not_verified with reason; disclosure is explicit but not a substantive pass",
        },
        "argument_link_requirements": {
            "per_unit": ["law_basis with why_supports_claim present in answer_text",
                         "textbook_basis for each basic and assigned supplemental book",
                         "relation_to_claim present in answer_text and linked to matching evidence/search ID"],
            "scope": "structural traceability only; independent review judges whether each relationship is persuasive",
        },
        "requires_attempt_bound_manifest": True,
        "requires_native_agent_runtime_package_sha256": True,
        "supplemental_books_by_question": supplemental,
        "review_handoff_requirements": {
            "not_found": {"candidate_review_ref": "nonempty run-local review file",
                          "candidate_review_sha256": "SHA-256 of that file"},
            "scope": "Prepare or obtain candidate-review evidence for independent review; do not claim absence without adequate search."
        },
        "readiness": "NOT_VERIFIED",
        "note": "Requirements only; client checks evidence completeness and hashes, not legal authority, textbook quotations, reasoning quality, or independent review.",
    }
    return {"run_id": identity[0], "plan_version": identity[1], "plan_sha256": identity[2],
            "task_id": task_id, "gate_sha256": hashlib.sha256(gate_file.read_bytes()).hexdigest(),
            "runtime_package": dict(package["runtime_package"]), "completion_contract": completion_contract}


def create_dispatch_gate(run_dir: Path, output: Path, view: dict[str, Any], task_id: str,
                         evidence_paths: dict[str, Path]) -> dict[str, Any]:
    """Create a new gate only after validating its bound, run-local inputs."""
    run_dir = run_dir.resolve(strict=True)
    output = output.resolve()
    try:
        output.relative_to(run_dir)
    except ValueError as exc:
        raise DispatchGateError("gate output outside run") from exc
    common = {"preflight", "registry_receipt", "work_package", "source_manifest"}
    if set(evidence_paths) not in (common | {"scan_alignment", "question_scan"},
                                   common | {"source_alignment", "question_source"}):
        raise DispatchGateError("incomplete dispatch evidence paths")
    refs = {}
    for label, source in evidence_paths.items():
        source = source.resolve(strict=True)
        try:
            rel = source.relative_to(run_dir)
        except ValueError as exc:
            raise DispatchGateError(f"{label}: path outside run") from exc
        if not source.is_file():
            raise DispatchGateError(f"{label}: not a regular file")
        refs[label] = {"path": str(rel), "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
    approval = view.get("approval") or {}
    gate = {"schema": "v42_dispatch_gate.v1", "run_id": view.get("runId"),
            "plan_version": view.get("planVersion"), "plan_sha256": approval.get("plan_sha256"),
            "controller_revision": view.get("revision"), "task_id": task_id, "evidence": refs}
    # Exclusive creation prevents silently replacing an existing gate or user file.
    created = False
    try:
        with output.open("x", encoding="utf-8", newline="\n") as handle:
            created = True
            json.dump(gate, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        return validate_dispatch_gate(run_dir, output, view, task_id)
    except Exception:
        if created:
            output.unlink(missing_ok=True)
        raise


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "prepare-runtime":
        parser = argparse.ArgumentParser(description="Prepare a run-bound V4.2 runtime work package")
        for name in ("run-dir", "controller-url", "token-file", "task-id", "professional-package", "output"):
            parser.add_argument("--" + name, required=True)
        args = parser.parse_args(sys.argv[2:])
        try:
            from controller_client import local_url, request
            root = Path(args.run_dir).resolve(strict=True)
            source = Path(args.professional_package).resolve(strict=True)
            output = Path(args.output).resolve()
            source.relative_to(root)
            output.relative_to(root)
            token = Path(args.token_file).read_text(encoding="utf-8").strip()
            if not token:
                raise DispatchGateError("empty Controller token")
            view = request(local_url(args.controller_url), token, "/view")
            package = json.loads(source.read_text(encoding="utf-8-sig"))
            runtime = prepare_runtime_work_package(package, view=view, task_id=args.task_id, run_dir=root)
            with output.open("x", encoding="utf-8", newline="\n") as handle:
                json.dump(runtime, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            print(json.dumps({"ok": True, "path": str(output), "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                              "run_id": view["runId"], "plan_version": view["planVersion"], "task_id": args.task_id,
                              "note": "preparation only; claim and dispatch gates remain required"}, ensure_ascii=False))
            return 0
        except Exception as exc:
            print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
            return 2
    parser = argparse.ArgumentParser(description="Create a checked V4.2 client dispatch gate")
    for name in ("run-dir", "controller-url", "token-file", "task-id", "preflight",
                 "registry-receipt", "work-package", "source-manifest", "output"):
        parser.add_argument("--" + name, required=True)
    for name in ("scan-alignment", "question-scan", "source-alignment", "question-source"):
        parser.add_argument("--" + name)
    args = parser.parse_args()
    try:
        from controller_client import local_url, request
        url = local_url(args.controller_url)
        token = Path(args.token_file).read_text(encoding="utf-8").strip()
        if not token:
            raise DispatchGateError("empty Controller token")
        view = request(url, token, "/view")
        refs = {"preflight": Path(args.preflight), "registry_receipt": Path(args.registry_receipt),
                "work_package": Path(args.work_package), "source_manifest": Path(args.source_manifest)}
        for name in ("scan_alignment", "question_scan", "source_alignment", "question_source"):
            if getattr(args, name):
                refs[name] = Path(getattr(args, name))
        result = create_dispatch_gate(Path(args.run_dir), Path(args.output), view, args.task_id, refs)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
