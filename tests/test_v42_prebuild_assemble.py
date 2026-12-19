import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import v42_prebuild_assemble as assembler
from v42_dispatch_gate import DispatchGateError


def _v2_docx_node():
    return {"id": "DOCX", "stage": "v42_docx", "acceptanceCriteria": [{
        "criterion_id": "v42-document-contract:v2",
        "description": json.dumps({"schema": "v42_document_contract.v2"})}]}


class PrebuildAssemblerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.answer = self.write("answer.md", b"synthetic answer")
        self.source = self.root / "source.md"
        self.source.write_text("synthetic source", encoding="utf-8")
        self.reading = self.write("readings.json", {"materials": []})
        self.contract = {"question_id": "Q1", "original_question": "Synthetic question?"}
        self.registry = {"loaded_file_receipts": []}
        trace = [{"requirement_id": "Q1", "original_requirement": "Synthetic question?"}]
        self.child = self.write("child.json", {"contract": self.contract, "registry_load_receipt": self.registry,
                                               "traceability_rows": trace})
        pre = {"schema_version": "3.2", "workflow_version": "4.2", "run_id": "run-1", "plan_version": 1,
               "state": "task_preflight_only", "completion_allowed": False, "answer_source": self.answer,
               "question_ids": ["Q1"], "required_reading_manifest": {**self.reading, "materials": []},
               "questions": [{"question_id": "Q1", "contract": self.contract,
                              "preflight_path": self.child["path"], "preflight_sha256": self.child["sha256"],
                              "traceability_rows": trace}]}
        self.preflight = self.root / "preflight.json"
        self.preflight.write_text(json.dumps(pre), encoding="utf-8")
        self.patches = [patch.object(assembler, "_load_current_authorities", return_value=({}, None)),
                        patch.object(assembler, "_verify_authority_receipt")]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def write(self, name, data):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        (self.root / name).write_bytes(raw)
        return {"path": str(self.root / name), "sha256": hashlib.sha256(raw).hexdigest()}

    def test_draft_preserves_pending_and_does_not_claim_acceptance(self):
        result = assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1")
        self.assertEqual(result["assembly_status"], "DRAFT_NOT_ACCEPTED")
        self.assertEqual(result["traceability"][0]["status"], "pending")
        self.assertFalse(result["traceability"][0]["directly_answered"])
        self.assertIsNone(result["document_checks"]["required_blocks"])
        self.assertNotIn("independent_review", result)
        self.assertNotIn("law_source_checks", result)

    def test_changed_answer_or_child_is_rejected(self):
        (self.root / "answer.md").write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(DispatchGateError, "SHA-256 mismatch"):
            assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1")
        (self.root / "answer.md").write_bytes(b"synthetic answer")
        (self.root / "child.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(DispatchGateError, "SHA-256 mismatch"):
            assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1")

    def test_wrong_run_and_outside_source_are_rejected(self):
        with self.assertRaisesRegex(DispatchGateError, "identity/state"):
            assembler.assemble(self.root, self.preflight, self.source, expected_run_id="other")
        with self.assertRaisesRegex(DispatchGateError, "inside the run"):
            assembler.assemble(self.root, self.preflight, ROOT / "README.md", expected_run_id="run-1")

    def test_aggregate_cannot_rewrite_bound_traceability(self):
        pre = json.loads(self.preflight.read_text(encoding="utf-8"))
        pre["questions"][0]["traceability_rows"][0]["original_requirement"] = "altered"
        self.preflight.write_text(json.dumps(pre), encoding="utf-8")
        with self.assertRaisesRegex(DispatchGateError, "traceability rows differ"):
            assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1")

    def test_only_hash_bound_accepted_draft_is_collected(self):
        argument = self.write("argument.json", {})
        evidence = self.write("evidence.json", {})
        manifest = self.write("draft-manifest.json", {"questions": [{"question_id": "Q1", "answer": self.answer,
                               "argument_plan": argument, "evidence_manifest": evidence}]})
        node = {"id": "WRITE", "status": "completed", "agentId": "/root/writer", "attemptId": "a1",
                "acceptanceCriteria": [{"criterion_id": "v42-question:Q1"}],
                "acceptance": {"results": [{"criterion_id": "v42-question:Q1", "passed": True,
                                             "evidence": ["note:v42-answer-evidence-sha256:" + manifest["sha256"]]}]},
                "output": [manifest["path"], self.answer["path"], argument["path"], evidence["path"]]}
        view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1, "nodes": [node]}
        with patch.object(assembler, "_accepted_native"), patch.object(assembler, "_validate_reviewed_draft_files"):
            result = assembler.assemble(self.root, self.preflight, self.source,
                                        expected_run_id="run-1", controller_view=view)
            self.assertEqual(result["accepted_draft_evidence"][0]["sha256"], manifest["sha256"])
            self.assertEqual(result["accepted_draft_evidence"][0]["status"], "ACCEPTED_DRAFT_NOT_PROFESSIONALLY_VERIFIED")
            self.assertEqual(result["accepted_draft_evidence"][0]["question_files"][0]["preflight_answer_relation"], "SAME_BYTES")
            changed = assembler.collect_accepted_drafts(self.root, view, run_id="run-1", question_ids=["Q1"],
                                                        preflight_answer_sha256="0" * 64)
            self.assertEqual(changed[0]["question_files"][0]["preflight_answer_relation"], "DIFFERENT_VERSION_REVIEW_REQUIRED")
            node["output"].remove(argument["path"])
            with self.assertRaisesRegex(DispatchGateError, "not declared as Controller output"):
                assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1", controller_view=view)
            node["output"].append(argument["path"])
            (self.root / "draft-manifest.json").write_text("changed", encoding="utf-8")
            with self.assertRaisesRegex(DispatchGateError, "unavailable or ambiguous"):
                assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1", controller_view=view)
        with self.assertRaisesRegex(DispatchGateError, "synchronized"):
            assembler.collect_accepted_drafts(self.root, {**view, "freshness": "snapshot_lagging"},
                                              run_id="run-1", question_ids=["Q1"])
        with patch.object(assembler, "_accepted_native"), patch.object(assembler, "_validate_reviewed_draft_files"):
            node["status"] = "blocked"
            with self.assertRaisesRegex(DispatchGateError, "not an accepted completed draft"):
                assembler.collect_accepted_drafts(self.root, view, run_id="run-1", question_ids=["Q1"],
                                                  selected_nodes=["WRITE"])

    def test_review_must_bind_real_draft_and_matching_controller_receipt(self):
        draft = self.write("answer-evidence.json", {"example": True})
        drafts = [{"task_id": "WRITE", "path": draft["path"], "sha256": draft["sha256"], "agent_id": "/root/writer"}]
        record = {"schema": "v42_version_review.v2", "run_id": "run-1", "review_node_id": "REVIEW",
                  "reviewer_agent_id": "/root/reviewer", "status": "ACCEPTED", "answer_quality_status": "ACCEPTED",
                  "reported_issues": [], "prebuild_gate_result": "PASSED", "reviewed_answer_sha256": "a",
                  "docx_source_sha256": "b", "draft_evidence": [{"task_id": "WRITE", **draft}]}
        ref = self.write("review.json", record)
        ident = {"agent_id": "/root/reviewer", "attempt_id": "a1", "lease_epoch": 1, "dispatch_id": "d1"}
        receipt = {"decision": "ACCEPTED", "run_id": "run-1", "node_id": "REVIEW", **ident,
                   "reviewer_id": "/root", "evidence": ["note:version-review-sha256:" + ref["sha256"]]}
        node = {"id": "REVIEW", "dependsOn": ["WRITE"], "output": [ref["path"]], "reviewReceipts": [receipt]}
        view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "nodes": [{"id": "WRITE"}, node, _v2_docx_node()]}
        args = {"run_id": "run-1", "review_node_id": "REVIEW", "review_record": Path(ref["path"]),
                "answer_sha256": "a", "source_sha256": "b", "drafts": drafts}
        with patch.object(assembler, "_accepted_native", return_value=ident):
            self.assertIn("NOT_FULL_VERSION", assembler.validate_review_record(self.root, view, **args)["status"])
            record.pop("draft_evidence")
            self.write("review.json", record)
            with self.assertRaisesRegex(DispatchGateError, "lacks complete draft"):
                assembler.validate_review_record(self.root, view, **args)
            record["draft_evidence"] = [{"task_id": "WRITE", **draft}]
            self.write("review.json", record)
            receipt["evidence"] = ["note:wrong"]
            with self.assertRaisesRegex(DispatchGateError, "lacks independent Controller"):
                assembler.validate_review_record(self.root, view, **args)
            node["dependsOn"] = []
            with self.assertRaisesRegex(DispatchGateError, "does not depend"):
                assembler.validate_review_record(self.root, view, **args)

    def test_review_completion_rejects_missing_draft_bindings_before_complete(self):
        draft = self.write("draft.json", {"fixture": True})
        entry = {"task_id": "WRITE", "path": draft["path"], "sha256": draft["sha256"], "agent_id": "/root/writer"}
        identity = {"protocol_version": 1, "run_id": "run-1", "node_id": "REVIEW", "agent_id": "/root/reviewer", "attempt_id": "a1",
                    "lease_epoch": 1, "dispatch_id": "d1", "execution_backend": "NATIVE_AGENT", "thread_id": None, "turn_id": None}
        record = {"schema": "v42_version_review.v2", "run_id": "run-1", "review_node_id": "REVIEW",
                  "reviewer_agent_id": "/root/reviewer", "status": "ACCEPTED", "answer_quality_status": "ACCEPTED",
                  "reported_issues": [], "prebuild_gate_result": "PASSED",
                  "docx_source_sha256": hashlib.sha256(self.source.read_bytes()).hexdigest(),
                  "prebuild_context": {
                      "preflight": {"path": self.preflight.relative_to(self.root).as_posix(),
                                     "sha256": hashlib.sha256(self.preflight.read_bytes()).hexdigest()},
                      "markdown_source": {"path": self.source.relative_to(self.root).as_posix(),
                                          "sha256": hashlib.sha256(self.source.read_bytes()).hexdigest()}}}
        review = self.write("review-before.json", record)
        receipt = {"decision": "ACCEPTED", **identity, "reviewer_id": "/root",
                   "evidence": ["note:version-review-sha256:" + review["sha256"]]}
        writer = {"id": "WRITE", "status": "completed", "acceptanceCriteria": [{"criterion_id": "v42-question:Q1"}]}
        node = {"id": "REVIEW", "status": "running", "dependsOn": ["WRITE"], "executionBackend": "NATIVE_AGENT",
                "agentId": "/root/reviewer", "attemptId": "a1", "leaseEpoch": 1, "dispatchId": "d1", "attemptProtocolVersion": 1,
                "reviewReceipts": [receipt]}
        view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1, "nodes": [writer, node, _v2_docx_node()]}
        data = {"execution_identity": identity, "result": {"task_id": "REVIEW", "artifact_paths": [review["path"]]}}
        with patch.object(assembler, "collect_accepted_drafts", return_value=[entry]):
            with patch.object(assembler, "_validate_current_prebuild_gate", return_value=("PASSED", "a" * 64)) as gate_check:
                with self.assertRaisesRegex(DispatchGateError, "lacks complete draft"):
                    assembler.validate_review_completion(self.root, view, "REVIEW", data)
                record["draft_evidence"] = [{"task_id": "WRITE", **draft}]
                review = self.write("review-before.json", record)
                receipt["evidence"] = ["note:version-review-sha256:" + review["sha256"]]
                with self.assertRaisesRegex(DispatchGateError, "missing prebuild_sections"):
                    assembler.validate_review_completion(self.root, view, "REVIEW", data)
                record["prebuild_sections"] = {"layers": {}, "independent_review": {}, "traceability": [],
                    "law_source_checks": [], "textbook_checks": [], "argumentation_bundles": [],
                    "source_material_checks": [], "document_required_blocks": []}
                record["prebuild_sections"]["traceability"] = [{"question_id": "Q1", "requirement_id": "Q1",
                    "original_requirement": "Synthetic question?"}]
                record["prebuild_sections"]["textbook_checks"] = [{"conclusion": "not_found",
                    "candidate_review_ref": "missing-review.txt", "candidate_review_sha256": "0" * 64}]
                review = self.write("review-before.json", record)
                receipt["evidence"] = ["note:version-review-sha256:" + review["sha256"]]
                with self.assertRaisesRegex(DispatchGateError, "candidate review file unavailable"):
                    assembler.validate_review_completion(self.root, view, "REVIEW", data)
                record["prebuild_sections"]["textbook_checks"] = []
                review = self.write("review-before.json", record)
                receipt["evidence"] = ["note:version-review-sha256:" + review["sha256"]]
                self.assertEqual(assembler.validate_review_completion(self.root, view, "REVIEW", data)["reviewed_answer_nodes"], ["WRITE"])
                self.assertEqual(gate_check.call_count, 1)
                self.assertEqual(gate_check.call_args.kwargs.get("evidence_root"), self.root.resolve())
                record["answer_quality_status"] = "NEEDS_REVISION"
                record["reported_issues"] = ["补正一项论证缺口"]
                review = self.write("review-before.json", record)
                receipt["evidence"] = ["note:version-review-sha256:" + review["sha256"]]
                recoverable = assembler.validate_review_completion(self.root, view, "REVIEW", data)
                self.assertEqual(recoverable["answer_quality_status"], "NEEDS_REVISION")
                record["prebuild_gate_result"] = "BLOCKED"
                review = self.write("review-before.json", record)
                receipt["evidence"] = ["note:version-review-sha256:" + review["sha256"]]
                with patch.object(assembler, "_validate_current_prebuild_gate",
                                  side_effect=DispatchGateError("V4.2 prebuild acceptance blocked")):
                    blocked = assembler.validate_review_completion(self.root, view, "REVIEW", data)
                self.assertEqual(blocked["prebuild_gate_status"], "BLOCKED")
                record["answer_quality_status"] = "REJECTED"
                review = self.write("review-before.json", record)
                receipt["evidence"] = ["note:version-review-sha256:" + review["sha256"]]
                with self.assertRaisesRegex(DispatchGateError, "REJECTED is a hard stop"):
                    assembler.validate_review_completion(self.root, view, "REVIEW", data)
                record["answer_quality_status"] = "ACCEPTED"
                record["reported_issues"] = []
                record["prebuild_gate_result"] = "PASSED"
                review = self.write("review-before.json", record)
                receipt["evidence"] = ["note:version-review-sha256:" + review["sha256"]]
                with patch.object(assembler, "_validate_current_prebuild_gate",
                                  side_effect=DispatchGateError("V4.2 prebuild acceptance blocked")):
                    with self.assertRaisesRegex(DispatchGateError, "prebuild acceptance blocked"):
                        assembler.validate_review_completion(self.root, view, "REVIEW", data)
                record["prebuild_sections"]["document_required_blocks"] = [{"status": "PENDING_DOCX_NODE"}]
                review = self.write("review-before.json", record)
                receipt["evidence"] = ["note:version-review-sha256:" + review["sha256"]]
                with self.assertRaisesRegex(DispatchGateError, "array of block-name strings"):
                    assembler.validate_review_completion(self.root, view, "REVIEW", data)
                record["prebuild_sections"]["document_required_blocks"] = []
                record["prebuild_sections"]["traceability"] = [{"question_id": "Q1", "requirement_id": "Q1",
                    "original_requirement": "Synthetic question?"}, {"question_id": "Q1", "requirement_id": "Q1",
                    "original_requirement": "Synthetic question?"}]
                review = self.write("review-before.json", record)
                receipt["evidence"] = ["note:version-review-sha256:" + review["sha256"]]
                with self.assertRaisesRegex(DispatchGateError, "duplicate requirements"):
                    assembler.validate_review_completion(self.root, view, "REVIEW", data)
                record["prebuild_sections"]["traceability"] = [{"question_id": "Q1", "requirement_id": "Q1",
                    "original_requirement": "Synthetic question?"}]
                record["draft_evidence"][0]["sha256"] = "0" * 64
                review = self.write("review-before.json", record)
                receipt["evidence"] = ["note:version-review-sha256:" + review["sha256"]]
                with self.assertRaisesRegex(DispatchGateError, "draft binding mismatch"):
                    assembler.validate_review_completion(self.root, view, "REVIEW", data)

    def test_review_completion_uses_latest_sequential_answer_for_same_question(self):
        identity = {"protocol_version": 1, "run_id": "run-1", "node_id": "REVIEW",
                    "agent_id": "/root/reviewer", "attempt_id": "review-a1", "lease_epoch": 1,
                    "dispatch_id": "review-d1", "execution_backend": "NATIVE_AGENT",
                    "thread_id": None, "turn_id": None}
        first = {"id": "ANSWER_V1", "status": "completed", "stage": "v42_answer",
                 "acceptanceCriteria": [{"criterion_id": "v42-question:Q1"}], "dependsOn": []}
        latest = {"id": "ANSWER_V2", "status": "completed", "stage": "v42_answer_revision",
                  "acceptanceCriteria": [{"criterion_id": "v42-question:Q1"}], "dependsOn": ["ANSWER_V1"]}
        draft = self.write("latest-draft.json", {"latest": True})
        review_record = {"schema": "v42_version_review.v2", "run_id": "run-1", "review_node_id": "REVIEW",
                         "reviewer_agent_id": "/root/reviewer", "status": "ACCEPTED", "answer_quality_status": "ACCEPTED",
                         "reported_issues": [], "prebuild_gate_result": "PASSED",
                         "docx_source_sha256": hashlib.sha256(self.source.read_bytes()).hexdigest(),
                         "draft_evidence": [{"task_id": "ANSWER_V2", **draft}],
                         "prebuild_sections": {key: [] for key in assembler.REQUIRED_PREBUILD_REVIEW_SECTIONS},
                         "prebuild_context": {
                             "preflight": {"path": self.preflight.relative_to(self.root).as_posix(),
                                           "sha256": hashlib.sha256(self.preflight.read_bytes()).hexdigest()},
                             "markdown_source": {"path": self.source.relative_to(self.root).as_posix(),
                                                 "sha256": hashlib.sha256(self.source.read_bytes()).hexdigest()}}}
        review_ref = self.write("version-review.json", review_record)
        prior_review = {"id": "PRIOR_REVIEW", "status": "completed", "stage": "v42_version_review",
                        "agentId": "/root/prior-reviewer", "dependsOn": ["ANSWER_V2"]}
        review = {"id": "REVIEW", "status": "running", "stage": "v42_version_review",
                  "dependsOn": ["ANSWER_V2", "PRIOR_REVIEW"],
                  "output": [review_ref["path"]], "executionBackend": "NATIVE_AGENT",
                  "agentId": identity["agent_id"], "attemptId": identity["attempt_id"],
                  "leaseEpoch": identity["lease_epoch"], "dispatchId": identity["dispatch_id"],
                  "attemptProtocolVersion": 1,
                  "reviewReceipts": [{"decision": "ACCEPTED", "run_id": "run-1", "node_id": "REVIEW",
                                      "agent_id": identity["agent_id"], "attempt_id": identity["attempt_id"],
                                      "lease_epoch": 1, "dispatch_id": identity["dispatch_id"],
                                      "reviewer_id": "/root", "evidence": [
                                          "note:version-review-sha256:" + review_ref["sha256"]]}]}
        view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1,
                "nodes": [first, latest, prior_review, review, _v2_docx_node()]}
        data = {"execution_identity": identity,
                "result": {"task_id": "REVIEW", "artifact_paths": [review_ref["path"]]}}
        captured = {}

        def collect(*args, **kwargs):
            captured.update(kwargs)
            return [{"task_id": "ANSWER_V2", "agent_id": "/root/writer-v2", "sha256": draft["sha256"],
                     "path": draft["path"], "question_ids": ["Q1"]}]

        with patch.object(assembler, "collect_accepted_drafts", side_effect=collect), \
             patch.object(assembler, "assemble", return_value={"evidence_artifacts": []}), \
             patch.object(assembler, "import_review_sections"), \
             patch.object(assembler, "_validate_current_prebuild_gate", return_value=("PASSED", "a" * 64)), \
             patch.object(assembler, "_validate_review_sections_before_complete"), \
             patch.object(assembler, "_check_textbook_consistency"), \
             patch.object(assembler, "_check_not_found_review_refs"):
            result = assembler.validate_review_completion(self.root, view, "REVIEW", data)

        self.assertEqual(captured["selected_nodes"], ["ANSWER_V2"])
        self.assertEqual(captured["selected_question_ids"], {"ANSWER_V2": ["Q1"]})
        self.assertEqual(result["reviewed_answer_nodes"], ["ANSWER_V2"])
        prior_review["agentId"] = identity["agent_id"]
        with patch.object(assembler, "collect_accepted_drafts", side_effect=collect), \
             patch.object(assembler, "assemble", return_value={"evidence_artifacts": []}), \
             patch.object(assembler, "import_review_sections"), \
             patch.object(assembler, "_validate_current_prebuild_gate", return_value=("PASSED", "a" * 64)), \
             patch.object(assembler, "_validate_review_sections_before_complete"), \
             patch.object(assembler, "_check_textbook_consistency"), \
             patch.object(assembler, "_check_not_found_review_refs"):
            with self.assertRaisesRegex(DispatchGateError, "independent Agent from the prior final reviewer"):
                assembler.validate_review_completion(self.root, view, "REVIEW", data)

    def test_review_sections_preserve_locked_requirements_and_never_create_gate_pass(self):
        payload = assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1")
        trace = [{**payload["traceability"][0], "status": "passed", "directly_answered": True, "answer_location": "p1"}]
        assembler.import_review_sections(payload, {"prebuild_sections": {"traceability": trace, "document_required_blocks": []}})
        self.assertEqual(payload["traceability"], trace)
        self.assertEqual(payload["document_checks"]["required_blocks"], [])
        self.assertEqual(payload["assembly_status"], "DRAFT_NOT_ACCEPTED")
        self.assertEqual(payload["review_sections_status"], "REVIEWER_CLAIMS_NOT_GATE_VERIFIED")
        for bad in ({"run_id": "other"}, {"question_contracts": []}, {"document_checks": {"markdown_source_path": "other"}}):
            with self.subTest(bad=bad), self.assertRaisesRegex(DispatchGateError, "forbidden"):
                assembler.import_review_sections(payload, {"prebuild_sections": bad})
        trace[0]["original_requirement"] = "changed"
        payload = assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1")
        with self.assertRaisesRegex(DispatchGateError, "changes original"):
            assembler.import_review_sections(payload, {"prebuild_sections": {"traceability": trace}})

    def test_required_blocks_schema_rejects_objects_before_gate(self):
        payload = assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1")
        with self.assertRaisesRegex(DispatchGateError, "array of block-name strings"):
            assembler.import_review_sections(payload, {"prebuild_sections": {
                "document_required_blocks": [{"status": "PENDING_DOCX_NODE"}]}})
        with self.assertRaisesRegex(DispatchGateError, "duplicate or unsupported"):
            assembler.import_review_sections(payload, {"prebuild_sections": {
                "document_required_blocks": ["bookbox", "bookbox"]}})

    def test_review_completion_reuses_prebuild_schema_and_question_coverage(self):
        sections = {"traceability": [{"question_id": "Q1", "requirement_id": "R1",
                     "original_requirement": "Synthetic question?"}],
                    "document_required_blocks": ["bookbox"]}
        assembler._validate_review_sections_before_complete(sections, ["Q1"])
        with self.assertRaisesRegex(DispatchGateError, "cover every locked question"):
            assembler._validate_review_sections_before_complete(sections, ["Q1", "Q2"])
        malformed = {**sections, "document_required_blocks": [{"status": "PENDING_DOCX_NODE"}]}
        with self.assertRaisesRegex(DispatchGateError, "array of block-name strings"):
            assembler._validate_review_sections_before_complete(malformed, ["Q1"])
        q10_placeholder = {**sections, "q10_exception_record": {
            "status": "NOT_APPLICABLE", "reason": "This sample does not contain Q10."}}
        q10_placeholder["traceability"] = [*sections["traceability"], {"question_id": "Q10",
            "requirement_id": "R10", "original_requirement": "Synthetic Q10 question?"}]
        with self.assertRaisesRegex(DispatchGateError, "when Q10 is in the locked question set"):
            assembler._validate_review_sections_before_complete(q10_placeholder, ["Q1", "Q10"])

    def test_prebuild_gate_reloads_registered_validator_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            authority = root / "authority"
            registry_path = authority / "04-通用工作流" / "经济法V4.2工作流注册表.json"
            registry_path.parent.mkdir(parents=True)
            scripts = root / "v42" / "scripts"
            scripts.mkdir(parents=True)
            gate_path = scripts / "acceptance_gates.py"

            def install_gate(issues):
                code = ("def validate_final_acceptance(payload, phase='final', evidence_root=None):\n"
                        f"    return {issues!r}\n"
                        "def _load_q10_exception(payload, *, evidence_root=None):\n"
                        "    return None, None\n")
                raw = code.encode("utf-8")
                gate_path.write_bytes(raw)
                registry_path.write_text(json.dumps({"implementation_files": [{
                    "key": "acceptance_gates", "path": "scripts/acceptance_gates.py",
                    "sha256": hashlib.sha256(raw).hexdigest()}]}), encoding="utf-8")

            payload = {"run_id": "run-1", "question_ids": ["Q1"]}
            install_gate(["missing law evidence"])
            with patch.object(assembler, "AUTHORITY_ROOT", authority), patch.object(assembler, "V42_ROOT", root / "v42"):
                with self.assertRaisesRegex(DispatchGateError, "missing law evidence"):
                    assembler._validate_current_prebuild_gate(payload)
                install_gate([])
                status, digest = assembler._validate_current_prebuild_gate(payload)
                self.assertEqual(status, "PASSED")
                self.assertEqual(digest, hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest())

    def test_non_applicable_q10_placeholder_is_canonicalized_only_when_q10_absent(self):
        payload = assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1")
        assembler.import_review_sections(payload, {"prebuild_sections": {
            "q10_exception_record": {"status": "NOT_APPLICABLE", "reason": "Synthetic sample has no Q10."}}})
        self.assertIsNone(payload["q10_exception_record"])

        payload = assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1")
        payload["question_ids"] = ["Q10"]
        with self.assertRaisesRegex(DispatchGateError, "when Q10 is in the locked question set"):
            assembler.import_review_sections(payload, {"prebuild_sections": {
                "q10_exception_record": {"status": "NOT_APPLICABLE", "reason": "No Q10 exception."}}})

    def test_cannot_import_review_sections_without_bound_review(self):
        with self.assertRaisesRegex(DispatchGateError, "Controller-bound"):
            assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1", include_review_sections=True)

    def test_unverified_textbook_cannot_be_claimed_checked(self):
        payload = assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1")
        sections = {"layers": {"L3": {"both_textbooks_per_question_checked": True}},
                    "textbook_checks": [{"question_id": "Q1", "book": "马工程《经济法学》第三版", "conclusion": "NOT_VERIFIED — no claim whether relevant views exist"}]}
        with self.assertRaisesRegex(DispatchGateError, "textbook not verified conflicts"):
            assembler.import_review_sections(payload, {"prebuild_sections": sections})
        sections["layers"]["L3"]["both_textbooks_per_question_checked"] = False
        assembler.import_review_sections(payload, {"prebuild_sections": sections})
        self.assertFalse(payload["layers"]["L3"]["both_textbooks_per_question_checked"])

    def test_unverified_textbook_status_variants_are_blocked(self):
        for conclusion in ("未重新核验", "尚未复核", "NOT VERIFIED", "not-verified"):
            with self.subTest(conclusion=conclusion):
                payload = assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1")
                sections = {"layers": {"L3": {"both_textbooks_per_question_checked": True}},
                            "textbook_checks": [{"question_id": "Q1", "book": "马工程《经济法学》第三版", "conclusion": conclusion}]}
                with self.assertRaisesRegex(DispatchGateError, "textbook not verified conflicts"):
                    assembler.import_review_sections(payload, {"prebuild_sections": sections})

    def test_supplemental_unverified_does_not_contradict_base_books_checked(self):
        payload = assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1")
        sections = {"layers": {"L3": {"both_textbooks_per_question_checked": True}},
                    "textbook_checks": [{"question_id": "Q1", "book": "补充教材", "conclusion": "NOT_VERIFIED"}]}
        assembler.import_review_sections(payload, {"prebuild_sections": sections})
        self.assertTrue(payload["layers"]["L3"]["both_textbooks_per_question_checked"])

    def test_partial_review_import_checks_merged_state_without_partial_mutation(self):
        from copy import deepcopy
        book = {"question_id": "Q1", "book": "马工程《经济法学》第三版", "conclusion": "NOT_VERIFIED"}
        layers = {"L3": {"both_textbooks_per_question_checked": True}}
        for first, second in (({"textbook_checks": [book]}, {"layers": layers}),
                              ({"layers": layers}, {"textbook_checks": [book]})):
            with self.subTest(first=list(first)):
                payload = assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1")
                assembler.import_review_sections(payload, {"prebuild_sections": first})
                before = deepcopy(payload)
                with self.assertRaisesRegex(DispatchGateError, "textbook not verified conflicts"):
                    assembler.import_review_sections(payload, {"prebuild_sections": second})
                self.assertEqual(payload, before)

    def test_bound_reviewer_sections_are_imported_as_unverified_claims(self):
        review = self.write("review-claims.json", {"prebuild_sections": {"law_source_checks": [{"question_id": "Q1", "l1_text": False}]}})
        view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1, "nodes": []}
        with patch.object(assembler, "collect_accepted_drafts", return_value=[{"task_id": "WRITE"}]), \
                patch.object(assembler, "validate_review_record", return_value={"sha256": review["sha256"]}):
            result = assembler.assemble(self.root, self.preflight, self.source, expected_run_id="run-1",
                                        controller_view=view, review_node="REVIEW", review_record=Path(review["path"]),
                                        include_review_sections=True)
        self.assertFalse(result["law_source_checks"][0]["l1_text"])
        self.assertEqual(result["assembly_status"], "DRAFT_NOT_ACCEPTED")
        self.assertEqual(result["review_sections_status"], "REVIEWER_CLAIMS_NOT_GATE_VERIFIED")


if __name__ == "__main__":
    unittest.main()
