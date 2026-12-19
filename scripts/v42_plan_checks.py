"""V4.2 plan admission checks shared by clients and the Controller server."""
from __future__ import annotations

import json


PREBUILD_REVIEW_SECTIONS = {
    "layers", "independent_review", "traceability", "law_source_checks",
    "textbook_checks", "argumentation_bundles", "source_material_checks",
    "document_required_blocks",
}
DOCUMENT_CONTRACT_CRITERION = "v42-document-contract:v2"
DOCUMENT_CONTRACT_V3_CRITERION = "v42-document-contract:v3"
ARGUMENTATION_REVIEW_STAGE = "v42_argumentation_review"
ARGUMENTATION_REVIEW_CRITERION_PREFIX = "v42-argumentation-review:"
ARGUMENTATION_REVIEW_POLICY = {
    "schema": "v42_argumentation_review_policy.v1",
    "stage": ARGUMENTATION_REVIEW_STAGE,
    "criterion_prefix": ARGUMENTATION_REVIEW_CRITERION_PREFIX,
    "output_schema": "v42_argumentation_review.v1",
    "reviewer_must_differ_from_answer_agents": True,
    "final_review_must_depend_on_argumentation_review": True,
}
PREBUILD_REVIEW_CRITERION_PREFIX = "v42-prebuild-section:"
ANSWER_REVISION_STAGE = "v42_answer_revision"
DIAGNOSTIC_REVIEW_STAGE = "v42_answer_review"
REVISION_POLICY_CRITERION = "v42-revision-policy:v1"
DIAGNOSTIC_REVIEW_CRITERION = "v42-diagnostic-review:v1"
VERSION_REVIEW_RECORD_CRITERION = "v42-version-review-record:v1"
VERSION_REVIEW_RECORD_CONTRACT = {
    "schema": "v42_version_review_contract.v2",
    "output_schema": "v42_version_review.v2",
    "required_record_fields": [
        "schema", "run_id", "author_node_id", "review_node_id", "reviewer_agent_id", "status",
        "answer_quality_status", "reported_issues", "prebuild_gate_result",
        "reviewed_answer_sha256", "docx_source_sha256", "diff_mapping_sha256", "draft_evidence",
        "textbook_reviews", "bookbox_bindings", "reviewed_change_ids", "all_changes_reviewed",
        "review_explanation", "prebuild_sections", "prebuild_context",
    ],
    "required_prebuild_sections": sorted(PREBUILD_REVIEW_SECTIONS),
    "draft_evidence_policy": "one hash-bound row per unique latest completed answer leaf per question; sequential ancestors are superseded; parallel leaves are ambiguous and block",
    "review_record_must_be_native_agent_authored": True,
    "missing_or_incomplete_record": "block_before_DOCX",
}
LEGACY_VERSION_REVIEW_RECORD_CONTRACT = {
    "schema": "v42_version_review_contract.v1",
    "output_schema": "v42_version_review.v1",
    "required_record_fields": [
        "schema", "run_id", "author_node_id", "review_node_id", "reviewer_agent_id", "status",
        "reviewed_answer_sha256", "docx_source_sha256", "diff_mapping_sha256", "draft_evidence",
        "textbook_reviews", "bookbox_bindings", "reviewed_change_ids", "all_changes_reviewed",
        "review_explanation", "prebuild_sections", "prebuild_context",
    ],
    "required_prebuild_sections": sorted(PREBUILD_REVIEW_SECTIONS),
    "draft_evidence_policy": "one hash-bound row per unique latest completed answer leaf per question; sequential ancestors are superseded; parallel leaves are ambiguous and block",
    "review_record_must_be_native_agent_authored": True,
    "missing_or_incomplete_record": "block_before_DOCX",
}
DOCUMENT_RECOVERY_POLICY = {
    "schema": "v42_document_recovery_policy.v1",
    "initial_answer_repair_rounds": 1,
    "post_review_repair_rounds": 1,
    "post_review_repair_triggers": ["NEEDS_REVISION", "PREBUILD_GATE_BLOCKED"],
    "re_review_required_after_repair": True,
    "rejected_action": "stop",
    "exhausted_action": "stop_preserve_evidence",
    "docx_correction_rounds": 1,
    "docx_correction_scope": "document_and_evidence_only; locked_answers_unchanged",
    "gate_preflight": "same_registered_validator_sha256_non_persistent_no_controller_sync; passing_receipt_bound_to_validator_run_phase_and_payload_required_before_persistence_or_controller_sync",
}
REVISION_POLICY = {
    "schema": "v42_revision_policy.v1",
    "max_rework_rounds": 1,
    "on_review_accepted": "copy_forward_no_change",
    "on_needs_revision": "fix_only_reported_items",
    "on_rejected": "stop",
    "final_review_required": True,
}
DIAGNOSTIC_REVIEW_POLICY = {
    "schema": "v42_diagnostic_review.v1",
    "verdict_field": "answer_quality_status",
    "node_completion_means": "diagnostic_report_accepted",
    "requires_prebuild_gate_pass": False,
    "final_review_required": True,
}


def _question_ids(task: dict) -> set[str]:
    return {item["criterion_id"][len("v42-question:"):]
            for item in (task.get("acceptance_criteria") or [])
            if isinstance(item, dict) and isinstance(item.get("criterion_id"), str)
            and item["criterion_id"].startswith("v42-question:")}


def required_review_criteria() -> set[str]:
    return {PREBUILD_REVIEW_CRITERION_PREFIX + section for section in PREBUILD_REVIEW_SECTIONS}


def _document_contract(task: dict) -> dict | None:
    criteria = task.get("acceptance_criteria") or []
    matches = [item for item in criteria if isinstance(item, dict)
               and item.get("criterion_id") in {"v42-document-contract:v1", DOCUMENT_CONTRACT_CRITERION, DOCUMENT_CONTRACT_V3_CRITERION}]
    if len(matches) != 1 or not isinstance(matches[0].get("description"), str):
        return None
    try:
        contract = json.loads(matches[0]["description"])
    except (TypeError, json.JSONDecodeError):
        return None
    return contract if isinstance(contract, dict) else None


def validate_new_source_plan(plan: dict, *, only_answers: set[str] | None = None) -> None:
    """Require new answer nodes to have an enforceable source-lock ancestor."""
    tasks = plan.get("tasks") or []
    nodes = {task["task_id"]: task for task in tasks}
    for task in tasks:
        criteria = task.get("acceptance_criteria") or []
        is_answer = task.get("stage") in {"v42_answer", ANSWER_REVISION_STAGE} or any(
            isinstance(c, dict) and isinstance(c.get("criterion_id"), str)
            and c["criterion_id"].startswith("v42-question:") for c in criteria)
        has_question_marker = any(isinstance(c, dict) and isinstance(c.get("criterion_id"), str)
                                  and c["criterion_id"].startswith("v42-question:") for c in criteria)
        if has_question_marker and task.get("stage") not in {"v42_answer", ANSWER_REVISION_STAGE}:
            raise ValueError(f"{task['task_id']}: V4.2 question contract requires an answer or answer-revision stage")
        if not is_answer or (only_answers is not None and task["task_id"] not in only_answers):
            continue
        found, pending = set(), list(task.get("depends_on") or [])
        while pending:
            ref = pending.pop()
            if ref not in nodes:
                raise ValueError(f"plan references missing dependency: {ref}")
            if ref not in found:
                found.add(ref)
                pending.extend(nodes[ref].get("depends_on") or [])
        if not any(nodes[ref].get("stage") == "v42_source_lock" for ref in found):
            raise ValueError(f"{task['task_id']}: V4.2 answer requires upstream v42_source_lock")


def validate_new_document_plan(plan: dict, *, only_documents: set[str] | None = None,
                               require_revision_cycle: bool = True) -> None:
    tasks = plan.get("tasks") or []
    nodes = {task["task_id"]: task for task in tasks}

    def ancestors(task: dict) -> set[str]:
        found, pending = set(), list(task.get("depends_on") or [])
        while pending:
            item = pending.pop()
            if item not in nodes:
                raise ValueError(f"plan references missing dependency: {item}")
            if item not in found:
                found.add(item)
                pending.extend(nodes[item].get("depends_on") or [])
        return found

    for task in tasks:
        criteria = task.get("acceptance_criteria") or []
        has_contract_marker = any(isinstance(c, dict) and c.get("criterion_id") in {
                                     "v42-document-contract:v1", DOCUMENT_CONTRACT_CRITERION, DOCUMENT_CONTRACT_V3_CRITERION}
                                 for c in criteria)
        is_document = task.get("stage") == "v42_docx" or has_contract_marker
        if not is_document or (only_documents is not None and task["task_id"] not in only_documents):
            continue
        if task.get("stage") != "v42_docx":
            raise ValueError(f"{task['task_id']}: V4.2 document contract requires stage v42_docx")
        contract = _document_contract(task)
        if not isinstance(contract, dict) or contract.get("schema") not in {
                "v42_document_contract.v1", "v42_document_contract.v2", "v42_document_contract.v3"}:
            raise ValueError(f"{task['task_id']}: V4.2 DOCX plan requires {DOCUMENT_CONTRACT_CRITERION} with a JSON contract")
        contract_v2 = contract.get("schema") in {"v42_document_contract.v2", "v42_document_contract.v3"}
        contract_v3 = contract.get("schema") == "v42_document_contract.v3"
        if require_revision_cycle and not contract_v2:
            raise ValueError(f"{task['task_id']}: new V4.2 DOCX plans require v42_document_contract.v2 or v3")
        expected_contract_keys = {"schema", "required_blocks", "prebuild_review_sections", "gate_phase"}
        if contract_v2:
            expected_contract_keys.add("recovery_policy")
        if contract_v3:
            expected_contract_keys.add("argumentation_review_policy")
        if set(contract) != expected_contract_keys:
            raise ValueError(f"{task['task_id']}: document contract has unsupported or missing fields")
        if contract_v2 and contract.get("recovery_policy") != DOCUMENT_RECOVERY_POLICY:
            raise ValueError(f"{task['task_id']}: document recovery policy must use the bounded registered contract")
        if contract_v3 and contract.get("argumentation_review_policy") != ARGUMENTATION_REVIEW_POLICY:
            raise ValueError(f"{task['task_id']}: argumentation review policy must use the registered independent review contract")
        blocks = contract.get("required_blocks")
        if (not isinstance(blocks, list) or any(not isinstance(block, str) for block in blocks)
                or len(blocks) != len(set(blocks))
                or any(block not in {"bookbox", "statute"} for block in blocks)):
            raise ValueError(f"{task['task_id']}: document contract requires a unique supported required_blocks array")
        sections = contract.get("prebuild_review_sections")
        if (not isinstance(sections, list) or any(not isinstance(section, str) for section in sections)
                or set(sections) != PREBUILD_REVIEW_SECTIONS or len(sections) != len(PREBUILD_REVIEW_SECTIONS)):
            raise ValueError(f"{task['task_id']}: document contract must enumerate every registered V4.2 prebuild review section")
        if contract.get("gate_phase") != "prebuild_before_review_complete":
            raise ValueError(f"{task['task_id']}: document contract must require the registered prebuild gate before review completion")
        reviews = [nodes[ref] for ref in ancestors(task) if nodes[ref].get("stage") == "v42_version_review"]
        if not reviews:
            raise ValueError(f"{task['task_id']}: V4.2 DOCX requires an upstream v42_version_review node")
        def is_answer(ref: str) -> bool:
            return nodes[ref].get("stage") in {"v42_answer", ANSWER_REVISION_STAGE} or any(
                isinstance(c, dict) and isinstance(c.get("criterion_id"), str)
                and c["criterion_id"].startswith("v42-question:")
                for c in (nodes[ref].get("acceptance_criteria") or []))
        answers = {ref for ref in ancestors(task) if is_answer(ref)}
        if not answers:
            raise ValueError(f"{task['task_id']}: version review requires an upstream V4.2 answer node")
        if contract_v3:
            qids = set().union(*(_question_ids(nodes[answer_id]) for answer_id in answers))
            dedicated = [n for n in tasks if n.get("stage") == ARGUMENTATION_REVIEW_STAGE]
            if len(dedicated) != 1:
                raise ValueError(f"{task['task_id']}: v3 requires exactly one dedicated v42_argumentation_review node")
            argument_review = dedicated[0]
            criteria = argument_review.get("acceptance_criteria") or []
            criterion_ids = [c.get("criterion_id") for c in criteria if isinstance(c, dict)]
            expected_ids = {ARGUMENTATION_REVIEW_CRITERION_PREFIX + qid for qid in qids}
            if (not qids or len(criterion_ids) != len(set(criterion_ids))
                    or set(criterion_ids) != expected_ids
                    or any(x.startswith("v42-question:") for x in criterion_ids if isinstance(x, str))):
                raise ValueError(f"{argument_review['task_id']}: argumentation review must enumerate each question exactly once and cannot edit answers")
            if not answers.issubset(ancestors(argument_review)):
                raise ValueError(f"{argument_review['task_id']}: argumentation review must depend on every answer version")
            final_review_nodes = [review for review in reviews if answers.issubset(ancestors(review))]
            if not final_review_nodes or any(argument_review["task_id"] not in ancestors(review) for review in final_review_nodes):
                raise ValueError(f"{task['task_id']}: every covering version review must depend on argumentation review")
        elif any(n.get("stage") == ARGUMENTATION_REVIEW_STAGE for n in tasks):
            raise ValueError(f"{task['task_id']}: dedicated argumentation review requires document contract v3")
        initial_answers = {ref for ref in answers if nodes[ref].get("stage") == "v42_answer"}
        revisions = {ref for ref in answers if nodes[ref].get("stage") == ANSWER_REVISION_STAGE}
        if require_revision_cycle:
            if not initial_answers:
                raise ValueError(f"{task['task_id']}: V4.2 document plan requires an initial v42_answer node")
            if len(revisions) != 2:
                raise ValueError(f"{task['task_id']}: V4.2 document plan requires two bounded v42_answer_revision nodes (initial and post-review)")
            initial_question_ids = set().union(*(_question_ids(nodes[answer_id]) for answer_id in initial_answers))
            for revision_id in revisions:
                revision = nodes[revision_id]
                revision_criteria = revision.get("acceptance_criteria") or []
                criterion_ids = {c.get("criterion_id") for c in revision_criteria if isinstance(c, dict)}
                if "answer-evidence-complete" not in criterion_ids:
                    raise ValueError(f"{revision_id}: answer revision must bind answer-evidence-complete")
                if not _question_ids(revision):
                    raise ValueError(f"{revision_id}: answer revision must enumerate its v42-question scope")
                policies = [c for c in revision_criteria if isinstance(c, dict)
                            and c.get("criterion_id") == REVISION_POLICY_CRITERION]
                if len(policies) != 1 or not isinstance(policies[0].get("description"), str):
                    raise ValueError(f"{revision_id}: answer revision requires one {REVISION_POLICY_CRITERION} contract")
                try:
                    policy = json.loads(policies[0]["description"])
                except json.JSONDecodeError as exc:
                    raise ValueError(f"{revision_id}: answer revision policy must be JSON") from exc
                if policy != REVISION_POLICY:
                    raise ValueError(f"{revision_id}: answer revision policy must use the bounded registered contract")
                revision_ancestors = ancestors(revision)
                prior_reviews = [ref for ref in revision_ancestors
                                 if nodes[ref].get("stage") in {DIAGNOSTIC_REVIEW_STAGE, "v42_version_review"}]
                revision_qids = _question_ids(revision)
                if revision_qids != initial_question_ids:
                    raise ValueError(
                        f"{revision_id}: revision scope must exactly cover the initial answer question scope"
                    )
                covered_before_rework: set[str] = set()
                for review_id in prior_reviews:
                    review_criteria = [c for c in (nodes[review_id].get("acceptance_criteria") or [])
                                       if isinstance(c, dict) and c.get("criterion_id") == DIAGNOSTIC_REVIEW_CRITERION]
                    if len(review_criteria) != 1 or not isinstance(review_criteria[0].get("description"), str):
                        continue
                    try:
                        diagnostic_policy = json.loads(review_criteria[0]["description"])
                    except json.JSONDecodeError:
                        continue
                    if diagnostic_policy != DIAGNOSTIC_REVIEW_POLICY:
                        continue
                    review_ancestors = ancestors(nodes[review_id])
                    covered_before_rework.update(set().union(*(_question_ids(nodes[a]) for a in initial_answers
                                                              if a in review_ancestors)) if initial_answers else set())
                if not prior_reviews or not revision_qids.issubset(covered_before_rework):
                    raise ValueError(f"{revision_id}: revision must follow an upstream v42_answer_review or final review covering its question scope")
            post_review_revisions = [ref for ref in revisions if any(
                nodes[parent].get("stage") == "v42_version_review" for parent in ancestors(nodes[ref]))]
            if len(post_review_revisions) != 1:
                raise ValueError(f"{task['task_id']}: bounded post-review repair must follow one final review")
            first_review_ids = ancestors(nodes[post_review_revisions[0]])
            first_review_nodes = [review for review in reviews if review["task_id"] in first_review_ids]
            final_review_nodes = [review for review in reviews
                                  if answers.issubset(ancestors(review))
                                  and post_review_revisions[0] in ancestors(review)]
            review_chain = first_review_nodes + [review for review in final_review_nodes
                                                 if review not in first_review_nodes]
            if len(review_chain) != 2:
                raise ValueError(f"{task['task_id']}: recovery requires an independent final re-review after post-review repair")
            if len(first_review_nodes) != 1 or len(final_review_nodes) != 1:
                raise ValueError(f"{task['task_id']}: final re-review must depend on the bounded post-review repair")
        for answer_id in answers:
            criteria = {c.get("criterion_id") for c in (nodes[answer_id].get("acceptance_criteria") or []) if isinstance(c, dict)}
            if "answer-evidence-complete" not in criteria:
                raise ValueError(f"{task['task_id']}: answer node {answer_id} must bind the V4.2 answer evidence contract")
        # The existing document binder takes one review_node_id, so a set of
        # separate partial reviewers cannot substitute for one final reviewer
        # whose dependencies include the entire document's answer set.
        coverages = [answers.intersection(ancestors(review)) for review in reviews]
        if not any(coverage == answers for coverage in coverages):
            best = max(coverages, key=len)
            missing = sorted(answers - best)
            raise ValueError(f"{task['task_id']}: answer node(s) not covered by version review: {', '.join(missing)}")
        complete_reviews = [review for review in reviews if answers.issubset(ancestors(review))]
        required_review = {"review-integrity", "prebuild-gate-pass", VERSION_REVIEW_RECORD_CRITERION} | required_review_criteria()
        valid_review_contracts = 0
        for review in reviews:
            criteria = [c for c in (review.get("acceptance_criteria") or []) if isinstance(c, dict)]
            ids = {c.get("criterion_id") for c in criteria}
            marker = [c for c in criteria if c.get("criterion_id") == VERSION_REVIEW_RECORD_CRITERION]
            if not required_review.issubset(ids) or len(marker) != 1 or not isinstance(marker[0].get("description"), str):
                continue
            try:
                contract = json.loads(marker[0]["description"])
            except (TypeError, json.JSONDecodeError):
                continue
            if (contract == VERSION_REVIEW_RECORD_CONTRACT
                    or (not require_revision_cycle and contract == LEGACY_VERSION_REVIEW_RECORD_CONTRACT)):
                valid_review_contracts += 1
        if valid_review_contracts != len(reviews):
            raise ValueError(
                f"{task['task_id']}: covering review must require review-integrity, prebuild-gate-pass, "
                "the v42-version-review-record contract, and one v42-prebuild-section criterion "
                "for every registered review section"
            )


def validate_patch_document_plan(plan: dict, view: dict) -> None:
    """Check document nodes affected by plan edits, retaining untouched legacy plans."""
    if view.get("ok") is not True or view.get("freshness") != "confirmed_sync":
        raise ValueError("plan revision requires a synchronized Controller view")
    tasks = plan.get("tasks") if isinstance(plan, dict) else None
    if not isinstance(tasks, list) or any(not isinstance(t, dict) or not isinstance(t.get("task_id"), str) for t in tasks):
        raise ValueError("plan revision has invalid tasks")
    existing = {n.get("id"): n for n in view.get("nodes", []) if isinstance(n, dict)}
    proposed = {task["task_id"]: task for task in tasks}
    changed_nodes = set()
    for task in tasks:
        old = existing.get(task["task_id"])
        if old is None or any((task.get("title", task["task_id"]) != old.get("title"),
                               task.get("stage", "") != old.get("stage", ""),
                               task.get("depends_on", []) != old.get("dependsOn", []),
                               task.get("acceptance_criteria", []) != old.get("acceptanceCriteria", []))):
            changed_nodes.add(task["task_id"])

    def ancestors(task: dict) -> set[str]:
        found, pending = set(), list(task.get("depends_on") or [])
        while pending:
            ref = pending.pop()
            if ref not in proposed:
                raise ValueError(f"plan revision references missing dependency: {ref}")
            if ref not in found:
                found.add(ref)
                pending.extend(proposed[ref].get("depends_on") or [])
        return found

    affected = {task["task_id"] for task in tasks if task.get("stage") == "v42_docx"
                and (task["task_id"] in changed_nodes or bool(ancestors(task) & changed_nodes))}
    if affected:
        validate_new_document_plan(plan, only_documents=affected)
    affected_answers = {task["task_id"] for task in tasks
                        if (task["task_id"] in changed_nodes or bool(ancestors(task) & changed_nodes))}
    validate_new_source_plan(plan, only_answers=affected_answers)
