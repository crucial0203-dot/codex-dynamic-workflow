"""Server-side V4.2 plan admission checks for the V5.4 Controller.

These checks validate enforceable DAG contracts. They do not establish answer
quality, source authenticity, or professional review; those remain separate
evidence and review responsibilities.
"""
from __future__ import annotations

import importlib.util
import hashlib
import re
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = ROOT / "scripts"
CHECKS_PATH = ROOT / "scripts" / "v42_plan_checks.py"
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))


def _load_checks():
    spec = importlib.util.spec_from_file_location("v54_server_v42_plan_checks", CHECKS_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("V4.2 plan admission checks are unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_checks = _load_checks()
V42_STAGES = frozenset({"v42_source_lock", "v42_answer", "v42_answer_revision",
                        "v42_answer_review", "v42_argumentation_review", "v42_version_review", "v42_docx"})
V42_CRITERIA = frozenset({
    "answer-evidence-complete", "review-integrity", "prebuild-gate-pass",
    "v42-document-contract:v1", "v42-document-contract:v2", "v42-document-contract:v3",
})
V42_REVIEW_CRITERION_PREFIX = "v42-prebuild-section:"


def _is_v42_plan(plan: dict[str, Any]) -> bool:
    for task in plan.get("tasks", []):
        if task.get("stage") in V42_STAGES:
            return True
        for criterion in task.get("acceptance_criteria", []):
            if isinstance(criterion, dict):
                criterion_id = criterion.get("criterion_id", "")
                if criterion_id in V42_CRITERIA or (
                        isinstance(criterion_id, str) and (
                            criterion_id.startswith("v42-question:")
                            or criterion_id.startswith(V42_REVIEW_CRITERION_PREFIX)
                            or criterion_id.startswith("v42-argumentation-review:")
                        )):
                    return True
    return False


def _validate_full_v42_plan(plan: dict[str, Any], *, require_revision_cycle: bool = True) -> None:
    _checks.validate_new_source_plan(plan)
    _checks.validate_new_document_plan(plan, require_revision_cycle=require_revision_cycle)


def validate_new_plan(plan: dict[str, Any]) -> None:
    """Reject malformed V4.2 DAGs before the Controller creates run files."""
    if _is_v42_plan(plan):
        _validate_full_v42_plan(plan)


def validate_dispatch_plan(plan: dict[str, Any]) -> None:
    """Recheck a V4.2 DAG at claim/start while retaining approved legacy plans."""
    if _is_v42_plan(plan):
        # New plans and patches must include the bounded quality cycle.
        # Already approved historical plans retain their original contract.
        _validate_full_v42_plan(plan, require_revision_cycle=False)


def validate_plan_patch(plan: dict[str, Any], current_view: dict[str, Any],
                        previous_plan: dict[str, Any]) -> None:
    """Validate V4.2 requirements for a proposed plan revision server-side."""
    if _is_v42_plan(plan) or _is_v42_plan(previous_plan):
        # Keep untouched approved legacy branches under their original contract.
        # The patch validator below applies strict v2 recovery checks only to
        # new or changed document branches.
        _validate_full_v42_plan(plan, require_revision_cycle=False)
        _checks.validate_patch_document_plan(plan, current_view)


def plan_from_state(state: dict[str, Any]) -> dict[str, Any]:
    """Project only the immutable plan fields from authoritative Controller state."""
    return {
        "objective": state["objective"],
        "limits": state.get("limits"),
        "tasks": [{key: task[key] for key in (
            "task_id", "title", "stage", "role", "detail", "depends_on", "acceptance_criteria"
        ) if key in task} for task in state["tasks"]],
    }


def is_answer_task(task: dict[str, Any]) -> bool:
    return task.get("stage") in {"v42_answer", "v42_answer_revision"} or any(
        isinstance(item, dict) and isinstance(item.get("criterion_id"), str)
        and item["criterion_id"].startswith("v42-question:")
        for item in task.get("acceptance_criteria", []))


def is_document_task(task: dict[str, Any]) -> bool:
    return task.get("stage") == "v42_docx" or any(
        isinstance(item, dict) and item.get("criterion_id") == "v42-document-contract:v2"
        for item in task.get("acceptance_criteria", []))


def resolve_bound_file(run_dir: Path, reference: Any, label: str) -> tuple[Path, str]:
    """Resolve and rehash a strict run-local evidence reference."""
    if (not isinstance(reference, dict) or set(reference) != {"path", "sha256"}
            or not isinstance(reference.get("path"), str) or not reference["path"].strip()
            or not isinstance(reference.get("sha256"), str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", reference["sha256"])):
        raise ValueError(f"{label} must be a run-local path and SHA-256 reference")
    relative = Path(reference["path"])
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"{label} path must be relative and cannot traverse directories")
    root = run_dir.resolve(strict=True)
    lexical = root / relative
    cursor = root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"{label} path cannot traverse symlinks")
    path = lexical.resolve(strict=True)
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"{label} path is outside this run") from exc
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest.lower() != reference["sha256"].lower():
        raise ValueError(f"{label} SHA-256 mismatch")
    return path, digest


def validate_claim_evidence(run_dir: Path, view: dict[str, Any], task_id: str,
                            reference: Any) -> dict[str, Any] | None:
    """Server-side equivalent of the V4.2 claim preflight for marked nodes."""
    matches = [node for node in view.get("nodes", []) if isinstance(node, dict) and node.get("id") == task_id]
    if len(matches) != 1:
        raise ValueError("V4.2 claim task is not uniquely present in Controller view")
    node = matches[0]
    if is_answer_task(node):
        gate_path, digest = resolve_bound_file(run_dir, reference, "V4.2 dispatch gate")
        from v42_dispatch_gate import validate_dispatch_gate
        result = validate_dispatch_gate(run_dir, gate_path, view, task_id)
        return {"kind": "dispatch_gate", "path": reference["path"], "sha256": digest,
                "validation": result}
    if is_document_task(node):
        binding_path, digest = resolve_bound_file(run_dir, reference, "V4.2 version binding")
        from v42_version_binding import validate_version_binding
        result = validate_version_binding(run_dir, binding_path, view, task_id)
        return {"kind": "version_binding", "path": reference["path"], "sha256": digest,
                "validation": result}
    return None


def claim_receipt_for_server(task_id: str, command: dict[str, Any], receipt: dict[str, Any],
                             evidence: dict[str, Any]) -> dict[str, Any]:
    """Shape the durable Controller claim receipt for existing V4.2 validators."""
    if evidence.get("kind") == "dispatch_gate":
        binding = {"v42_dispatch_gate": {"gate_sha256": evidence["sha256"]}}
    elif evidence.get("kind") == "version_binding":
        binding = {"v42_version_binding": {"binding_sha256": evidence["sha256"]}}
    else:
        raise ValueError("durable V4.2 claim receipt has unsupported evidence kind")
    return {"action": "claim", "accepted_view": True, "run_id": receipt.get("run_id"),
            "task_id": task_id, "command_id": command.get("command_id"),
            "revision_before": command.get("expected_revision"),
            "revision_after": receipt.get("revision"), "controller_receipt": receipt, **binding}


def validate_completion_evidence(run_dir: Path, view: dict[str, Any], task_id: str,
                                 data: dict[str, Any], claim_context: dict[str, Any] | None,
                                 *, allow_source_reconcile: bool = False) -> dict[str, Any] | None:
    """Re-run V4.2 completion checks inside the Controller before state mutation."""
    matches = [node for node in view.get("nodes", []) if isinstance(node, dict) and node.get("id") == task_id]
    if len(matches) != 1:
        raise ValueError("V4.2 completion task is not uniquely present in Controller view")
    node = matches[0]
    stage = node.get("stage")
    if stage == "v42_source_lock":
        from v42_source_evidence import validate_source_completion
        return validate_source_completion(
            run_dir, view, task_id, data, allow_terminal_reconcile=allow_source_reconcile)
    if allow_source_reconcile:
        raise ValueError("terminal reconciliation is only enabled for V4.2 source-lock nodes")
    if is_answer_task(node):
        if not claim_context or claim_context.get("kind") != "dispatch_gate":
            raise ValueError("V4.2 answer completion requires the server-verified claim gate receipt")
        gate_path, digest = resolve_bound_file(run_dir, claim_context.get("reference"), "V4.2 dispatch gate")
        claim_receipt = claim_receipt_for_server(task_id, claim_context["command"],
                                                 claim_context["receipt"],
                                                 {"kind": "dispatch_gate", "sha256": digest})
        from v42_answer_evidence import validate_answer_completion
        return validate_answer_completion(run_dir, gate_path, view, task_id, data,
                                          claim_receipt=claim_receipt)
    if stage == "v42_argumentation_review":
        from v42_argumentation_review import validate_argumentation_review_completion
        return validate_argumentation_review_completion(run_dir, view, task_id, data)
    if stage == "v42_version_review":
        from v42_prebuild_assemble import validate_review_completion
        return validate_review_completion(run_dir, view, task_id, data)
    if is_document_task(node):
        if not claim_context or claim_context.get("kind") != "version_binding":
            raise ValueError("V4.2 DOCX completion requires the server-verified claim binding")
        binding_path, digest = resolve_bound_file(run_dir, claim_context.get("reference"), "V4.2 version binding")
        claim_receipt = claim_receipt_for_server(task_id, claim_context["command"],
                                                 claim_context["receipt"],
                                                 {"kind": "version_binding", "sha256": digest})
        from v42_version_binding import validate_version_completion
        return validate_version_completion(run_dir, binding_path, view, task_id, data,
                                           claim_receipt=claim_receipt)
    return None
