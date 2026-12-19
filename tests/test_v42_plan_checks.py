import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from v42_plan_checks import (DIAGNOSTIC_REVIEW_POLICY, DIAGNOSTIC_REVIEW_CRITERION,
                             DOCUMENT_RECOVERY_POLICY, DOCUMENT_CONTRACT_CRITERION,
                             DOCUMENT_CONTRACT_V3_CRITERION, ARGUMENTATION_REVIEW_POLICY,
                             REVISION_POLICY, REVISION_POLICY_CRITERION,
                             LEGACY_VERSION_REVIEW_RECORD_CONTRACT,
                             VERSION_REVIEW_RECORD_CONTRACT, VERSION_REVIEW_RECORD_CRITERION,
                             required_review_criteria, validate_new_document_plan,
                             validate_patch_document_plan, validate_new_source_plan)


class V42PlanChecksTests(unittest.TestCase):
    def test_new_answer_requires_source_lock_without_changing_generic_tasks(self):
        plan = {"tasks": [{"task_id": "WRITE", "stage": "v42_answer", "depends_on": []}]}
        with self.assertRaisesRegex(ValueError, "upstream v42_source_lock"):
            validate_new_source_plan(plan)
        plan["tasks"].insert(0, {"task_id": "SOURCE", "stage": "v42_source_lock", "depends_on": []})
        plan["tasks"][1]["depends_on"] = ["SOURCE"]
        validate_new_source_plan(plan)
        validate_new_source_plan({"tasks": [{"task_id": "GENERIC", "stage": "generic", "depends_on": []}]})

    def test_source_plan_rejects_missing_dependencies(self):
        plan = {"tasks": [{"task_id": "WRITE", "stage": "v42_answer", "depends_on": ["missing"]}]}
        with self.assertRaisesRegex(ValueError, "missing dependency"):
            validate_new_source_plan(plan)

    def setUp(self):
        contract = {
            "schema": "v42_document_contract.v2",
            "required_blocks": ["bookbox"],
            "prebuild_review_sections": [
                "layers", "independent_review", "traceability", "law_source_checks",
                "textbook_checks", "argumentation_bundles", "source_material_checks",
                "document_required_blocks",
            ],
            "gate_phase": "prebuild_before_review_complete",
            "recovery_policy": DOCUMENT_RECOVERY_POLICY,
        }
        document_contract_criterion = {
            "criterion_id": DOCUMENT_CONTRACT_CRITERION,
            "description": json.dumps(contract, separators=(",", ":")),
            "required": True,
        }
        self.plan = {"tasks": [
            {"task_id": "WRITE", "stage": "v42_answer", "depends_on": [],
             "acceptance_criteria": [{"criterion_id": "v42-question:SAMPLE"},
                                      {"criterion_id": "answer-evidence-complete"}]},
            {"task_id": "REVIEW", "stage": "v42_answer_review", "depends_on": ["WRITE"],
             "acceptance_criteria": [{"criterion_id": "review-integrity"},
                                      {"criterion_id": DIAGNOSTIC_REVIEW_CRITERION,
                                       "description": json.dumps(DIAGNOSTIC_REVIEW_POLICY, separators=(",", ":"))}]},
            {"task_id": "DOCX", "stage": "v42_docx", "depends_on": ["REVIEW_RECHECK"],
             "acceptance_criteria": [{"criterion_id": "document-integrity"}, document_contract_criterion]},
            {"task_id": "SOURCE", "stage": "v42_source_lock", "depends_on": []},
            {"task_id": "REVISION", "stage": "v42_answer_revision", "depends_on": ["REVIEW"],
             "acceptance_criteria": [{"criterion_id": "v42-question:SAMPLE"},
                                      {"criterion_id": "answer-evidence-complete"},
                                      {"criterion_id": REVISION_POLICY_CRITERION,
                                       "description": json.dumps(REVISION_POLICY, separators=(",", ":"))}]},
            {"task_id": "REVIEW_FINAL", "stage": "v42_version_review", "depends_on": ["REVISION"],
             "acceptance_criteria": ([{"criterion_id": "review-integrity"},
                                      {"criterion_id": "prebuild-gate-pass"},
                                      {"criterion_id": VERSION_REVIEW_RECORD_CRITERION,
                                       "description": json.dumps(VERSION_REVIEW_RECORD_CONTRACT, separators=(",", ":"))}]
                                     + [{"criterion_id": criterion} for criterion in sorted(required_review_criteria())])},
            {"task_id": "REVISION_RECOVERY", "stage": "v42_answer_revision", "depends_on": ["REVIEW_FINAL"],
             "acceptance_criteria": [{"criterion_id": "v42-question:SAMPLE"},
                                      {"criterion_id": "answer-evidence-complete"},
                                      {"criterion_id": REVISION_POLICY_CRITERION,
                                       "description": json.dumps(REVISION_POLICY, separators=(",", ":"))}]},
            {"task_id": "REVIEW_RECHECK", "stage": "v42_version_review", "depends_on": ["REVISION_RECOVERY"],
             "acceptance_criteria": ([{"criterion_id": "review-integrity"},
                                      {"criterion_id": "prebuild-gate-pass"},
                                      {"criterion_id": VERSION_REVIEW_RECORD_CRITERION,
                                       "description": json.dumps(VERSION_REVIEW_RECORD_CONTRACT, separators=(",", ":"))}]
                                     + [{"criterion_id": criterion} for criterion in sorted(required_review_criteria())])},
        ]}
        self.plan["tasks"][0]["depends_on"] = ["SOURCE"]
        self.plan["tasks"][4]["depends_on"] = ["REVIEW"]
        self.plan["tasks"][5]["depends_on"] = ["REVISION"]

    def test_answer_review_document_chain_passes(self):
        validate_new_document_plan(self.plan)

    def test_v3_requires_controller_bound_argumentation_review_between_repair_and_final_rereview(self):
        import copy
        plan = copy.deepcopy(self.plan)
        docx = next(t for t in plan["tasks"] if t["task_id"] == "DOCX")
        marker = next(c for c in docx["acceptance_criteria"] if c.get("criterion_id") == DOCUMENT_CONTRACT_CRITERION)
        contract = json.loads(marker["description"])
        contract["schema"] = "v42_document_contract.v3"
        contract["argumentation_review_policy"] = ARGUMENTATION_REVIEW_POLICY
        marker["criterion_id"] = DOCUMENT_CONTRACT_V3_CRITERION
        marker["description"] = json.dumps(contract, separators=(",", ":"))
        review = {"task_id": "ARGUMENTATION_REVIEW", "stage": "v42_argumentation_review",
                  "depends_on": ["REVISION_RECOVERY"],
                  "acceptance_criteria": [{"criterion_id": "v42-argumentation-review:SAMPLE"}]}
        plan["tasks"].append(review)
        next(t for t in plan["tasks"] if t["task_id"] == "REVIEW_RECHECK")["depends_on"] = ["ARGUMENTATION_REVIEW"]
        validate_new_document_plan(plan)
        review["acceptance_criteria"] = [{"criterion_id": "v42-question:SAMPLE"}]
        with self.assertRaisesRegex(ValueError, "argumentation review must enumerate"):
            validate_new_document_plan(plan)

    def test_approved_legacy_document_contract_remains_dispatchable(self):
        self.plan["tasks"] = [task for task in self.plan["tasks"]
                              if task["task_id"] not in {"REVISION_RECOVERY", "REVIEW_RECHECK"}]
        docx = next(task for task in self.plan["tasks"] if task["task_id"] == "DOCX")
        docx["depends_on"] = ["REVIEW_FINAL"]
        marker = next(c for c in docx["acceptance_criteria"] if c.get("criterion_id") == DOCUMENT_CONTRACT_CRITERION)
        legacy_contract = {key: value for key, value in json.loads(marker["description"]).items()
                           if key != "recovery_policy"}
        legacy_contract["schema"] = "v42_document_contract.v1"
        marker["criterion_id"] = "v42-document-contract:v1"
        marker["description"] = json.dumps(legacy_contract, separators=(",", ":"))
        final_review = next(task for task in self.plan["tasks"] if task["task_id"] == "REVIEW_FINAL")
        record = next(c for c in final_review["acceptance_criteria"]
                      if c.get("criterion_id") == VERSION_REVIEW_RECORD_CRITERION)
        record["description"] = json.dumps(LEGACY_VERSION_REVIEW_RECORD_CONTRACT, separators=(",", ":"))
        validate_new_document_plan(self.plan, require_revision_cycle=False)

    def test_new_document_requires_bounded_revision_and_final_review(self):
        self.plan["tasks"] = [task for task in self.plan["tasks"] if task["task_id"] != "REVISION"]
        next(task for task in self.plan["tasks"] if task["task_id"] == "REVIEW_FINAL")["depends_on"] = ["REVIEW"]
        with self.assertRaisesRegex(ValueError, "bounded v42_answer_revision"):
            validate_new_document_plan(self.plan)

    def test_revision_node_must_follow_a_review_of_its_answer(self):
        next(task for task in self.plan["tasks"] if task["task_id"] == "REVISION")["depends_on"] = ["SOURCE"]
        next(task for task in self.plan["tasks"] if task["task_id"] == "REVIEW_FINAL")["depends_on"] = ["REVISION", "REVIEW"]
        with self.assertRaisesRegex(ValueError, "revision must follow an upstream v42_answer_review"):
            validate_new_document_plan(self.plan)

    def test_revision_policy_is_bounded_and_rejects_unapproved_scope(self):
        revision = next(task for task in self.plan["tasks"] if task["task_id"] == "REVISION")
        marker = next(c for c in revision["acceptance_criteria"] if c.get("criterion_id") == REVISION_POLICY_CRITERION)
        policy = json.loads(marker["description"])
        policy["max_rework_rounds"] = 3
        marker["description"] = json.dumps(policy)
        with self.assertRaisesRegex(ValueError, "bounded registered contract"):
            validate_new_document_plan(self.plan)

    def test_plan_cannot_chain_multiple_revision_nodes(self):
        revision = json.loads(json.dumps(next(task for task in self.plan["tasks"]
                                              if task["task_id"] == "REVISION")))
        revision["task_id"] = "REVISION_2"
        revision["depends_on"] = ["REVISION"]
        self.plan["tasks"].append(revision)
        next(task for task in self.plan["tasks"] if task["task_id"] == "REVIEW_FINAL")["depends_on"] = ["REVISION_2"]
        with self.assertRaisesRegex(ValueError, "bounded v42_answer_revision"):
            validate_new_document_plan(self.plan)

    def test_revision_scope_must_cover_every_initial_question(self):
        revision = next(task for task in self.plan["tasks"] if task["task_id"] == "REVISION")
        next(c for c in revision["acceptance_criteria"]
             if c.get("criterion_id", "").startswith("v42-question:"))["criterion_id"] = "v42-question:OTHER"
        with self.assertRaisesRegex(ValueError, "revision scope must exactly cover"):
            validate_new_document_plan(self.plan)

    def test_legacy_review_label_in_new_document_plan_is_rejected(self):
        self.plan["tasks"][1]["stage"] = "independent_review"
        with self.assertRaisesRegex(ValueError, "revision must follow an upstream v42_answer_review"):
            validate_new_document_plan(self.plan)

    def test_review_must_depend_on_answer(self):
        self.plan["tasks"][1]["depends_on"] = []
        self.plan["tasks"][2]["depends_on"].append("WRITE")
        with self.assertRaisesRegex(ValueError, "revision must follow an upstream v42_answer_review"):
            validate_new_document_plan(self.plan)

    def test_all_parallel_answer_nodes_require_review(self):
        self.plan["tasks"].insert(1, {"task_id": "WRITE2", "stage": "v42_answer", "depends_on": [],
            "acceptance_criteria": [{"criterion_id": "v42-question:SAMPLE2"},
                                     {"criterion_id": "answer-evidence-complete"}]})
        next(task for task in self.plan["tasks"] if task["task_id"] == "DOCX")["depends_on"].append("WRITE2")
        with self.assertRaisesRegex(ValueError, "revision scope must exactly cover"):
            validate_new_document_plan(self.plan)
        revision = next(task for task in self.plan["tasks"] if task["task_id"] == "REVISION")
        revision["acceptance_criteria"].append({"criterion_id": "v42-question:SAMPLE2"})
        next(task for task in self.plan["tasks"] if task["task_id"] == "REVISION_RECOVERY")["acceptance_criteria"].append(
            {"criterion_id": "v42-question:SAMPLE2"})
        with self.assertRaisesRegex(ValueError, "revision must follow an upstream v42_answer_review"):
            validate_new_document_plan(self.plan)
        next(task for task in self.plan["tasks"] if task["task_id"] == "REVIEW")["depends_on"].append("WRITE2")
        validate_new_document_plan(self.plan)

    def test_diagnostic_review_scope_must_cover_parallel_answers_before_revision(self):
        self.plan["tasks"].insert(1, {"task_id": "WRITE2", "stage": "v42_answer", "depends_on": [],
            "acceptance_criteria": [{"criterion_id": "v42-question:SAMPLE2"},
                                     {"criterion_id": "answer-evidence-complete"}]})
        self.plan["tasks"].insert(3, {"task_id": "REVIEW2", "stage": "generic", "depends_on": ["WRITE2"],
            "acceptance_criteria": [{"criterion_id": "review-integrity"},
                                     {"criterion_id": "prebuild-gate-pass"}]})
        next(task for task in self.plan["tasks"] if task["task_id"] == "DOCX")["depends_on"].append("REVIEW2")
        next(task for task in self.plan["tasks"] if task["task_id"] == "REVISION")["acceptance_criteria"].append(
            {"criterion_id": "v42-question:SAMPLE2"})
        next(task for task in self.plan["tasks"] if task["task_id"] == "REVISION_RECOVERY")["acceptance_criteria"].append(
            {"criterion_id": "v42-question:SAMPLE2"})
        with self.assertRaisesRegex(ValueError, "revision must follow an upstream v42_answer_review"):
            validate_new_document_plan(self.plan)
        next(task for task in self.plan["tasks"] if task["task_id"] == "REVIEW")["depends_on"].append("WRITE2")
        validate_new_document_plan(self.plan)

    def test_non_v42_document_is_unchanged(self):
        self.plan["tasks"][2]["stage"] = "generic_document"
        self.plan["tasks"][1]["stage"] = "independent_review"
        self.plan["tasks"][2]["acceptance_criteria"] = [
            item for item in self.plan["tasks"][2]["acceptance_criteria"]
            if item.get("criterion_id") != DOCUMENT_CONTRACT_CRITERION
        ]
        validate_new_document_plan(self.plan)

    def test_document_contract_marker_cannot_be_hidden_by_relabeling_stage(self):
        self.plan["tasks"][2]["stage"] = "generic_document"
        with self.assertRaisesRegex(ValueError, "requires stage v42_docx"):
            validate_new_document_plan(self.plan)

    def test_patch_checks_new_documents_but_preserves_unchanged_legacy(self):
        legacy = json.loads(json.dumps(self.plan))
        legacy["tasks"] = [t for t in legacy["tasks"] if t["task_id"] not in
                           {"REVISION", "REVIEW_FINAL", "REVISION_RECOVERY", "REVIEW_RECHECK"}]
        next(t for t in legacy["tasks"] if t["task_id"] == "DOCX")["depends_on"] = ["REVIEW"]
        view = {"ok": True, "freshness": "confirmed_sync", "nodes": [
            {"id": t["task_id"], "title": t.get("title", t["task_id"]), "stage": t.get("stage", ""),
             "dependsOn": list(t.get("depends_on", [])),
             "acceptanceCriteria": json.loads(json.dumps(t.get("acceptance_criteria", [])))}
            for t in legacy["tasks"]]}
        legacy["tasks"].append({"task_id": "UNRELATED", "stage": "generic", "depends_on": [], "acceptance_criteria": []})
        validate_patch_document_plan(legacy, view)
        next(t for t in legacy["tasks"] if t["task_id"] == "DOCX")["depends_on"].append("SOURCE")
        with self.assertRaisesRegex(ValueError, "upstream v42_version_review"):
            validate_patch_document_plan(legacy, view)
        with self.assertRaisesRegex(ValueError, "synchronized"):
            validate_patch_document_plan(self.plan, {**view, "freshness": "snapshot_lagging"})

    def test_patch_rechecks_unchanged_document_when_upstream_review_changes(self):
        view = {"ok": True, "freshness": "confirmed_sync", "nodes": [
            {"id": t["task_id"], "title": t.get("title", t["task_id"]), "stage": t.get("stage", ""),
             "dependsOn": list(t.get("depends_on", [])),
             "acceptanceCriteria": json.loads(json.dumps(t.get("acceptance_criteria", [])))}
            for t in self.plan["tasks"]]}
        self.plan["tasks"][2]["depends_on"].append("WRITE")
        validate_patch_document_plan(self.plan, view)
        self.plan["tasks"][1]["depends_on"] = []
        with self.assertRaisesRegex(ValueError, "revision must follow an upstream v42_answer_review"):
            validate_patch_document_plan(self.plan, view)

    def test_new_document_requires_structured_gate_contract_before_run_creation(self):
        self.plan["tasks"][2]["acceptance_criteria"].pop()
        with self.assertRaisesRegex(ValueError, "requires v42-document-contract:v2"):
            validate_new_document_plan(self.plan)

    def test_new_document_rejects_incomplete_review_schema_contract(self):
        criterion = self.plan["tasks"][2]["acceptance_criteria"][-1]
        contract = json.loads(criterion["description"])
        contract["prebuild_review_sections"].remove("law_source_checks")
        criterion["description"] = json.dumps(contract)
        with self.assertRaisesRegex(ValueError, "enumerate every registered V4.2 prebuild review section"):
            validate_new_document_plan(self.plan)

    def test_new_document_requires_explicit_prebuild_gate_review_criterion(self):
        final = next(task for task in self.plan["tasks"] if task["task_id"] == "REVIEW_FINAL")
        final["acceptance_criteria"] = [{"criterion_id": "review-integrity"}]
        with self.assertRaisesRegex(ValueError, "review-integrity, prebuild-gate-pass"):
            validate_new_document_plan(self.plan)

    def test_new_document_review_must_list_every_prebuild_section(self):
        criteria = next(task for task in self.plan["tasks"] if task["task_id"] == "REVIEW_FINAL")["acceptance_criteria"]
        criteria.remove({"criterion_id": "v42-prebuild-section:law_source_checks"})
        with self.assertRaisesRegex(ValueError, "every registered review section"):
            validate_new_document_plan(self.plan)

    def test_new_document_review_requires_exact_version_review_record_contract(self):
        final = next(task for task in self.plan["tasks"] if task["task_id"] == "REVIEW_FINAL")
        final["acceptance_criteria"] = [criterion for criterion in final["acceptance_criteria"]
                                       if criterion.get("criterion_id") != VERSION_REVIEW_RECORD_CRITERION]
        with self.assertRaisesRegex(ValueError, "version-review-record contract"):
            validate_new_document_plan(self.plan)
        final["acceptance_criteria"].append({"criterion_id": VERSION_REVIEW_RECORD_CRITERION,
            "description": json.dumps({**VERSION_REVIEW_RECORD_CONTRACT, "output_schema": "wrong"})})
        with self.assertRaisesRegex(ValueError, "version-review-record contract"):
            validate_new_document_plan(self.plan)

    def test_answer_missing_gate_evidence_contract_is_rejected(self):
        self.plan["tasks"][0]["acceptance_criteria"] = [{"criterion_id": "v42-question:SAMPLE"}]
        with self.assertRaisesRegex(ValueError, "must bind the V4.2 answer evidence contract"):
            validate_new_document_plan(self.plan)


if __name__ == "__main__":
    unittest.main()
