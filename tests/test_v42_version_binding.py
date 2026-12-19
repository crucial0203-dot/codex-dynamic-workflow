import hashlib
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from v42_dispatch_gate import DispatchGateError, V42_ROOT, AUTHORITY_ROOT
from v42_version_binding import (build_version_diff, validate_version_binding, validate_version_completion,
                                 write_version_diff, create_version_binding, _validate_as21_textbook_bindings,
                                 _validate_docx_bookboxes, _check_law_question_coverage, _check_base_textbook_classification,
                                 _check_review_claim_binding, _check_not_found_review_refs,
                                 select_current_answer_nodes)
import controller_client
from controller_client import enforce_v42_claim


class VersionBindingTests(unittest.TestCase):
    def test_select_current_answer_version_for_sequential_revision(self):
        first = {"id": "ANSWER_V1", "stage": "v42_answer", "status": "completed",
                 "acceptanceCriteria": [{"criterion_id": "v42-question:SAMPLE"}], "dependsOn": []}
        revision = {"id": "ANSWER_V2", "stage": "v42_answer_revision", "status": "completed",
                    "acceptanceCriteria": [{"criterion_id": "v42-question:SAMPLE"}], "dependsOn": ["ANSWER_V1"]}
        review = {"id": "REVIEW", "dependsOn": ["ANSWER_V2"]}
        nodes = {node["id"]: node for node in (first, revision, review)}

        selected = select_current_answer_nodes(nodes, review)

        self.assertEqual([(node["id"], qids) for node, qids in selected], [("ANSWER_V2", ["SAMPLE"])])

    def test_select_current_answer_versions_rejects_parallel_leaves(self):
        first = {"id": "ANSWER_V1", "stage": "v42_answer", "status": "completed",
                 "acceptanceCriteria": [{"criterion_id": "v42-question:SAMPLE"}], "dependsOn": []}
        left = {"id": "ANSWER_LEFT", "stage": "v42_answer_revision", "status": "completed",
                "acceptanceCriteria": [{"criterion_id": "v42-question:SAMPLE"}], "dependsOn": ["ANSWER_V1"]}
        right = {"id": "ANSWER_RIGHT", "stage": "v42_answer_revision", "status": "completed",
                 "acceptanceCriteria": [{"criterion_id": "v42-question:SAMPLE"}], "dependsOn": ["ANSWER_V1"]}
        review = {"id": "REVIEW", "dependsOn": ["ANSWER_LEFT", "ANSWER_RIGHT"]}
        nodes = {node["id"]: node for node in (first, left, right, review)}

        with self.assertRaisesRegex(DispatchGateError, "SAMPLE is ambiguous"):
            select_current_answer_nodes(nodes, review)

    def test_select_current_answer_versions_handles_partial_question_revision(self):
        first = {"id": "ANSWER_V1", "stage": "v42_answer", "status": "completed",
                 "acceptanceCriteria": [{"criterion_id": "v42-question:Q1"},
                                        {"criterion_id": "v42-question:Q2"}], "dependsOn": []}
        revision = {"id": "ANSWER_Q1_V2", "stage": "v42_answer_revision", "status": "completed",
                    "acceptanceCriteria": [{"criterion_id": "v42-question:Q1"}], "dependsOn": ["ANSWER_V1"]}
        review = {"id": "REVIEW", "dependsOn": ["ANSWER_Q1_V2"]}
        nodes = {node["id"]: node for node in (first, revision, review)}

        selected = select_current_answer_nodes(nodes, review)

        self.assertEqual({node["id"]: qids for node, qids in selected},
                         {"ANSWER_V1": ["Q2"], "ANSWER_Q1_V2": ["Q1"]})

    def test_not_found_requires_existing_hash_bound_run_local_review(self):
        ref = self.ref("search-review.txt", b"synthetic candidate review")
        row = {"conclusion": "not_found", "candidate_review_ref": ref["path"], "candidate_review_sha256": ref["sha256"]}
        _check_not_found_review_refs(self.run, {"textbook_checks": [row]})
        for changed in ({**row, "candidate_review_ref": "missing.txt"},
                        {**row, "candidate_review_sha256": "0" * 64},
                        {**row, "candidate_review_ref": "../outside.txt"}):
            with self.subTest(ref=changed), self.assertRaises(DispatchGateError):
                _check_not_found_review_refs(self.run, {"textbook_checks": [changed]})
        (self.run / ref["path"]).write_bytes(b"changed after review")
        with self.assertRaises(DispatchGateError):
            _check_not_found_review_refs(self.run, {"textbook_checks": [row]})

    def test_base_textbook_outcome_requires_supported_structured_value(self):
        book = "马工程《经济法学》第三版"
        for value in ("positive", "not_found"):
            _check_base_textbook_classification({"textbook_checks": [{"book": book, "conclusion": value}]})
        for value in ("已核验", "未重新核验", "NOT VERIFIED", "unknown", "", None, []):
            with self.subTest(value=value), self.assertRaises(DispatchGateError):
                _check_base_textbook_classification({"textbook_checks": [{"book": book, "conclusion": value}]})
        _check_base_textbook_classification({"textbook_checks": [{"book": "补充教材", "conclusion": "NOT_VERIFIED"}]})

    def test_every_question_needs_a_law_record(self):
        payload = {"question_ids": ["Q6", "Q7"], "law_source_checks": [{"question_id": "Q6"}]}
        with self.assertRaisesRegex(DispatchGateError, "Q7"):
            _check_law_question_coverage(payload)
        payload["law_source_checks"].append({"question_id": "Q7"})
        _check_law_question_coverage(payload)
        payload["law_source_checks"].append({"question_id": "OTHER"})
        with self.assertRaisesRegex(DispatchGateError, "unknown question"):
            _check_law_question_coverage(payload)
        payload = {"question_ids": ["Q6", "Q10"], "law_source_checks": [{"question_id": "Q6"}]}
        with self.assertRaisesRegex(DispatchGateError, "Q10"):
            _check_law_question_coverage(payload)

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file(), "requires the separately installed V4.2 domain adapter")
    def test_docx_requires_one_actual_bordered_table_per_source_bookbox(self):
        path = V42_ROOT / "scripts" / "document_delivery.py"
        spec = importlib.util.spec_from_file_location("v42_document_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        source = self.run / "boxed.md"
        source.write_text(":::bookbox\n原文：例句\n观点：例子\n:::\n" * 2, encoding="utf-8")
        doc = module.Document()
        doc.add_paragraph("原文：例句\n观点：例子")
        with self.assertRaisesRegex(DispatchGateError, "bordered table"):
            _validate_docx_bookboxes(source, doc, module)
        table = doc.add_table(rows=1, cols=1)
        table.cell(0, 0).text = "原文：例句\n观点：例子"
        with self.assertRaisesRegex(DispatchGateError, "bordered table"):
            _validate_docx_bookboxes(source, doc, module)
        module._set_cell_box(table.cell(0, 0))
        with self.assertRaisesRegex(DispatchGateError, "bordered table"):
            _validate_docx_bookboxes(source, doc, module)
        module._render_box(doc, ["原文：例句", "观点：例子"])
        _validate_docx_bookboxes(source, doc, module)
        props = table.cell(0, 0)._tc.tcPr
        border = props.find(module.qn("w:tcBorders")).find(module.qn("w:top"))
        border.set(module.qn("w:val"), "nil")
        with self.assertRaisesRegex(DispatchGateError, "bordered table"):
            _validate_docx_bookboxes(source, doc, module)
        border.set(module.qn("w:val"), "single")
        props.find(module.qn("w:shd")).set(module.qn("w:fill"), "auto")
        with self.assertRaisesRegex(DispatchGateError, "bordered table"):
            _validate_docx_bookboxes(source, doc, module)

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_as21_box_must_match_reviewed_page_quote_view_and_location(self):
        page = self.run / "scan.png"
        page.write_bytes(b"\x89PNG\xfffixture")
        digest = hashlib.sha256(page.read_bytes()).hexdigest()
        meta = {"author": "作者", "book": "教材", "reference_id": "ref-1",
                "source_file": str(page), "source_sha256": digest}
        source = self.run / "box.md"
        source.write_text(":::bookbox\n章节：第一章\n页码：刊印页 78\n原文：\"原文句子\"\n"
                          "观点：对应观点\n学理边界：学理参考\n<!-- v42-book-source: "
                          + json.dumps(meta, ensure_ascii=False) + " -->\n:::\n", encoding="utf-8")
        item = {"book": "教材", "chapter": "第一章", "print_page": "78", "quotation": "原文句子",
                "view": "对应观点", "page_image_sha256": digest, "task_id": "WRITE",
                "question_id": "Q7.1", "evidence_id": "book-1"}
        binding = {"source_line": 1, "task_id": "WRITE", "question_id": "Q7.1", "evidence_id": "book-1"}
        _validate_as21_textbook_bindings(source, [item], [binding])
        for key in ("book", "chapter", "print_page", "quotation", "view", "page_image_sha256", "question_id"):
            with self.subTest(field=key), self.assertRaises(DispatchGateError):
                _validate_as21_textbook_bindings(source, [{**item, key: "wrong"}], [binding])
        with self.assertRaises(DispatchGateError):
            _validate_as21_textbook_bindings(source, [], [binding])
        for bindings in ([], [binding, binding], [{**binding, "source_line": 2}]):
            with self.assertRaises(DispatchGateError):
                _validate_as21_textbook_bindings(source, [item], bindings)
        source.write_text(f":::bookbox\n作者：作者\n书名：教材\n章节路径：第一章\n页码：78\n"
                          f"原文：原文句子\n观点概括：对应观点\n来源文件：{page}\n"
                          f"来源SHA-256：{digest}\n:::\n", encoding="utf-8")
        _validate_as21_textbook_bindings(source, [item], [binding])
        with self.assertRaises(DispatchGateError):
            _validate_as21_textbook_bindings(source, [{**item, "quotation": "其他原文"}], [binding])

    def setUp(self):
        synthetic = patch("v42_version_binding._verify_prebuild_payload")
        synthetic.start()
        self.addCleanup(synthetic.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.run = Path(self.temp.name)
        self.reviewed = self.ref("answer.md", "原题答案。\n".encode())
        self.source = self.ref("source.md", "原题答案。\n观点\n".encode())
        diff = build_version_diff((self.run / "answer.md").read_bytes(), (self.run / "source.md").read_bytes())
        self.mapping = self.jsonref("diff.json", diff)
        self.claims = {"layers": {}, "independent_review": {}, "traceability": [], "law_source_checks": [],
                       "textbook_checks": [], "argumentation_bundles": [], "source_material_checks": [],
                       "document_required_blocks": []}
        self.record = self.jsonref("review.json", {"schema": "v42_version_review.v2", "run_id": "run-1",
            "author_node_id": "WRITE", "review_node_id": "REVIEW", "reviewer_agent_id": "/root/reviewer",
            "status": "ACCEPTED", "answer_quality_status": "ACCEPTED", "reported_issues": [],
            "prebuild_gate_result": "PASSED", "reviewed_answer_sha256": self.reviewed["sha256"],
            "docx_source_sha256": self.source["sha256"], "diff_mapping_sha256": self.mapping["sha256"],
            "reviewed_change_ids": [item["id"] for item in diff["changes"]], "all_changes_reviewed": True,
            "review_explanation": "核对该示例新增块与原稿。", "prebuild_sections": self.claims})
        author = self.node("WRITE", "/root/writer", [], [self.run / "answer.md"])
        author["stage"] = "v42_answer"
        author["acceptanceCriteria"] = [{"criterion_id": "v42-question:Q1"},
                                        {"criterion_id": "answer-evidence-complete"}]
        argument_plan = self.jsonref("argument-plan.json", {"question_id": "Q1"})
        evidence_manifest = self.jsonref("evidence-manifest.json", {
            "law_sources": [], "textbook_evidence": [], "case_fact_sources": []})
        draft_manifest = self.jsonref("draft-evidence.json", {
            "schema": "v42_answer_evidence.v1", "run_id": "run-1", "task_id": "WRITE",
            "attempt_id": author["attemptId"], "lease_epoch": author["leaseEpoch"],
            "dispatch_id": author["dispatchId"],
            "questions": [{"question_id": "Q1", "answer": self.reviewed,
                           "argument_plan": argument_plan, "evidence_manifest": evidence_manifest}]})
        author["output"] = [str(self.run / name) for name in
                            ("answer.md", "argument-plan.json", "evidence-manifest.json", "draft-evidence.json")]
        author["acceptance"]["results"] = [{"criterion_id": "v42-question:Q1", "passed": True,
            "evidence": ["note:v42-answer-evidence-sha256:" + draft_manifest["sha256"]]}]
        record_data = json.loads((self.run / "review.json").read_text(encoding="utf-8"))
        record_data["draft_evidence"] = [{"task_id": "WRITE", **draft_manifest}]
        self.record = self.jsonref("review.json", record_data)
        reviewer = self.node("REVIEW", "/root/reviewer", ["WRITE"], [self.run / "review.json"])
        reviewer["stage"] = "v42_version_review"
        reviewer["reviewReceipts"] = [{**reviewer["acceptance"]["execution_identity"], "decision": "ACCEPTED",
            "reviewer_id": "/root", "evidence": ["note:version-review-sha256:" + self.record["sha256"]]}]
        self.view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1,
                     "revision": 8, "approval": {"status": "consumed", "run_id": "run-1", "plan_version": 1,
                     "plan_sha256": "a" * 64}, "nodes": [author, reviewer,
                     {"id": "DOCX", "stage": "v42_docx", "status": "ready", "dependsOn": ["REVIEW"],
                      "acceptanceCriteria": [{"criterion_id": "v42-document-contract:v2",
                          "description": json.dumps({"schema": "v42_document_contract.v2"})}]}]}
        # Modern Controller clients require a complete, matching loaded/source
        # fingerprint before any mutation. Keep this synthetic fixture explicit.
        build = {key: hashlib.sha256(key.encode("ascii")).hexdigest() for key in (
            "service_sha256", "workflow_state_sha256", "v42_admission_sha256",
            "v42_plan_checks_sha256", "v42_gate_files_sha256")}
        self.view["controllerBuild"] = dict(build)
        self.view["sourceBuild"] = dict(build)
        prebuild, payload = self.make_prebuild()
        self.binding = {"schema": "v42_version_binding.v1", "run_id": "run-1", "plan_version": 1,
            "plan_sha256": "a" * 64, "controller_revision": 8, "task_id": "DOCX",
            "author_node_id": "WRITE", "review_node_id": "REVIEW", "evidence": {
                "reviewed_answer": self.reviewed, "docx_source": self.source,
                "diff_mapping": self.mapping, "review_record": self.record, "prebuild_gate": prebuild, "prebuild_payload": payload}}
        self.path = self.run / "binding.json"

    def ref(self, name, raw):
        (self.run / name).write_bytes(raw)
        return {"path": name, "sha256": hashlib.sha256(raw).hexdigest()}

    def jsonref(self, name, value):
        return self.ref(name, json.dumps(value, ensure_ascii=False).encode("utf-8"))

    def make_prebuild(self):
        payload = {"run_id": "run-1", "fixture": "synthetic acceptance", **{k: v for k, v in self.claims.items()
                   if k != "document_required_blocks"}, "document_checks": {"word_requested": True,
                   "markdown_source_path": str(self.run / "source.md"), "markdown_source_sha256": self.source["sha256"],
                   "required_blocks": self.claims["document_required_blocks"]}}
        payload_ref = self.jsonref("prebuild-payload.json", payload)
        digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        state = {"run_id": "run-1", "phase": "prebuild", "passed": True, "gate_status": "PASSED",
                 "source_markdown_path": str(self.run / "source.md"), "source_markdown_sha256": self.source["sha256"],
                 "required_blocks": [], "acceptance_payload_sha256": digest}
        ref = self.jsonref("prebuild.json", state)
        self.view["checkpoint"] = {"operator_summary": json.dumps({"schema": "v42_gate_status.v1", "run_id": "run-1",
            "phase": "prebuild", "passed": True, "gate_status": "PASSED", "gate_status_sha256": ref["sha256"],
            "acceptance_payload_sha256": digest})}
        return ref, payload_ref

    def node(self, name, agent, deps, outputs):
        ident = {"run_id": "run-1", "node_id": name, "attempt_id": name + "-attempt",
                 "lease_epoch": 1, "dispatch_id": name + "-dispatch", "agent_id": agent,
                 "execution_backend": "NATIVE_AGENT", "thread_id": None, "turn_id": None}
        return {"id": name, "status": "completed", "agentId": agent, "executionBackend": "NATIVE_AGENT",
                "attemptId": ident["attempt_id"], "leaseEpoch": 1, "dispatchId": ident["dispatch_id"],
                "dependsOn": deps, "output": [str(p) for p in outputs],
                "acceptance": {"passed": True, "execution_identity": ident}}

    def check(self):
        self.path.write_text(json.dumps(self.binding), encoding="utf-8")
        return validate_version_binding(self.run, self.path, self.view, "DOCX")

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_reviewed_source_and_diff_are_bound(self):
        self.assertEqual(self.check()["docx_source_sha256"], self.source["sha256"])

    def test_prebuild_claims_must_match_independent_review(self):
        from copy import deepcopy
        payload = json.loads((self.run / "prebuild-payload.json").read_text(encoding="utf-8"))
        record = json.loads((self.run / "review.json").read_text(encoding="utf-8"))
        _check_review_claim_binding(payload, record)
        for field in ("law_source_checks", "textbook_checks", "traceability"):
            changed = deepcopy(payload)
            changed[field] = [{"tampered": True}]
            with self.subTest(field=field), self.assertRaisesRegex(DispatchGateError, field):
                _check_review_claim_binding(changed, record)
        changed = deepcopy(payload)
        changed["document_checks"]["required_blocks"] = [{"tampered": True}]
        with self.assertRaisesRegex(DispatchGateError, "document_required_blocks"):
            _check_review_claim_binding(changed, record)
        record["prebuild_sections"].pop("textbook_checks")
        with self.assertRaisesRegex(DispatchGateError, "lacks complete"):
            _check_review_claim_binding(payload, record)

    def test_version_binding_rejects_changed_claim_even_if_payload_hash_is_updated(self):
        payload = json.loads((self.run / "prebuild-payload.json").read_text(encoding="utf-8"))
        payload["textbook_checks"] = [{"question_id": "Q1", "conclusion": "positive"}]
        self.binding["evidence"]["prebuild_payload"] = self.jsonref("prebuild-payload.json", payload)
        with patch("v42_version_binding._validate_prebuild_gate"):
            with self.assertRaisesRegex(DispatchGateError, "prebuild claim differs from accepted review: textbook_checks"):
                self.check()

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_run_relative_outputs_match_controller_semantics(self):
        self.view["nodes"][0]["output"] = ["answer.md", "argument-plan.json", "evidence-manifest.json", "draft-evidence.json"]
        self.view["nodes"][1]["output"] = ["review.json"]
        self.assertEqual(self.check()["docx_source_sha256"], self.source["sha256"])

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_review_record_binds_accepted_answer_evidence(self):
        answer_node = self.view["nodes"][0]
        answer_node["stage"] = "v42_answer"
        answer_node["acceptanceCriteria"] = [{"criterion_id": "v42-question:Q1"}]
        law = self.ref("draft-law.txt", b"synthetic law")
        page = self.ref("page.png", b"\x89PNG\xffsynthetic page")
        evidence = self.jsonref("draft-sources.json", {"law_sources": [{"source_path": law["path"], "source_sha256": law["sha256"]}],
            "textbook_evidence": [{"evidence_id": "book-1", "page_image_path": page["path"], "page_image_sha256": page["sha256"],
                                   "book": "Fixture book", "chapter": "Chapter 1", "print_page": "78",
                                   "quotation": "fixture quotation", "view": "fixture view"}], "case_fact_sources": []})
        plan = self.jsonref("draft-plan.json", {"synthetic": True})
        draft = self.jsonref("draft-evidence.json", {"schema": "v42_answer_evidence.v1", "run_id": "run-1", "task_id": "WRITE",
            "attempt_id": "WRITE-attempt", "lease_epoch": 1, "dispatch_id": "WRITE-dispatch", "questions": [
                {"question_id": "Q1", "answer": self.reviewed, "argument_plan": plan, "evidence_manifest": evidence}]})
        answer_node["output"].extend([str(self.run / "draft-evidence.json"),
                                       str(self.run / "draft-plan.json"),
                                       str(self.run / "draft-sources.json")])
        answer_node["acceptance"]["results"] = [{"criterion_id": "v42-question:Q1", "passed": True,
            "evidence": ["note:v42-answer-evidence-sha256:" + draft["sha256"]]}]
        record = json.loads((self.run / "review.json").read_text(encoding="utf-8"))
        record.pop("draft_evidence", None)
        self.record = self.jsonref("review.json", record)
        self.binding["evidence"]["review_record"] = self.record
        self.view["nodes"][1]["reviewReceipts"][0]["evidence"] = ["note:version-review-sha256:" + self.record["sha256"]]
        with self.assertRaisesRegex(DispatchGateError, "lacks complete draft evidence"):
            self.check()
        record = json.loads((self.run / "review.json").read_text(encoding="utf-8"))
        record["draft_evidence"] = [{"task_id": "WRITE", **draft}]
        record["textbook_reviews"] = [{"task_id": "WRITE", "question_id": "Q1", "evidence_id": "book-1",
            "reviewer_agent_id": "/root/reviewer", "status": "passed", "quotation_matches_page": True,
            "page_image_sha256": page["sha256"], "quotation": "fixture quotation", "view": "fixture view",
            "support_explanation": "synthetic review explanation"}]
        self.record = self.jsonref("review.json", record)
        self.binding["evidence"]["review_record"] = self.record
        self.view["nodes"][1]["reviewReceipts"][0]["evidence"] = ["note:version-review-sha256:" + self.record["sha256"]]
        self.assertEqual(self.check()["task_id"], "DOCX")
        meta = {"author": "Author", "book": "Fixture book", "reference_id": "ref-1",
                "source_file": str(self.run / page["path"]), "source_sha256": page["sha256"]}
        source = (":::bookbox\n章节：Chapter 1\n页码：78\n原文：fixture quotation\n"
                  "观点：fixture view\n学理边界：fixture\n<!-- v42-book-source: "
                  + json.dumps(meta) + " -->\n:::\n").encode("utf-8")
        self.source = self.ref("source.md", source)
        mapping = build_version_diff((self.run / "answer.md").read_bytes(), source)
        self.mapping = self.jsonref("diff.json", mapping)
        self.binding["evidence"].update({"docx_source": self.source, "diff_mapping": self.mapping})
        record.update({"docx_source_sha256": self.source["sha256"], "diff_mapping_sha256": self.mapping["sha256"],
                       "reviewed_change_ids": [x["id"] for x in mapping["changes"]], "bookbox_bindings": [
                           {"source_line": 1, "task_id": "WRITE", "question_id": "Q1", "evidence_id": "book-1"}]})
        def update_review():
            self.record = self.jsonref("review.json", record)
            self.binding["evidence"]["review_record"] = self.record
            self.view["nodes"][1]["reviewReceipts"][0]["evidence"] = ["note:version-review-sha256:" + self.record["sha256"]]
        update_review()
        with patch("v42_version_binding._validate_prebuild_gate"):
            self.assertEqual(self.check()["task_id"], "DOCX")
            record["bookbox_bindings"][0]["question_id"] = "other-question"
            update_review()
            with self.assertRaisesRegex(DispatchGateError, "exactly one independently reviewed"):
                self.check()
            record["bookbox_bindings"][0]["question_id"] = "Q1"
            update_review()
        self.source = self.ref("source.md", "原题答案。\n观点\n".encode())
        self.mapping = self.jsonref("diff.json", build_version_diff((self.run / "answer.md").read_bytes(), (self.run / "source.md").read_bytes()))
        self.binding["evidence"].update({"docx_source": self.source, "diff_mapping": self.mapping})
        record.update({"docx_source_sha256": self.source["sha256"], "diff_mapping_sha256": self.mapping["sha256"],
                       "reviewed_change_ids": [x["id"] for x in json.loads((self.run / "diff.json").read_text(encoding="utf-8"))["changes"]],
                       "bookbox_bindings": []})
        record["textbook_reviews"][0]["reviewer_agent_id"] = "/root/writer"
        wrong = self.jsonref("review.json", record)
        self.binding["evidence"]["review_record"] = wrong
        self.view["nodes"][1]["reviewReceipts"][0]["evidence"] = ["note:version-review-sha256:" + wrong["sha256"]]
        with self.assertRaisesRegex(DispatchGateError, "independent substantive review"):
            self.check()
        record["textbook_reviews"][0]["reviewer_agent_id"] = "/root/reviewer"
        record["textbook_reviews"][0]["status"] = "needs_revision"
        record["textbook_reviews"][0]["support_explanation"] = "The quoted passage does not establish every part of the claimed view."
        revised = self.jsonref("review.json", record)
        self.binding["evidence"]["review_record"] = revised
        self.view["nodes"][1]["reviewReceipts"][0]["evidence"] = ["note:version-review-sha256:" + revised["sha256"]]
        with self.assertRaisesRegex(DispatchGateError, "independent substantive review"):
            self.check()
        record["textbook_reviews"][0]["status"] = "passed"
        record["textbook_reviews"][0]["support_explanation"] = "synthetic review explanation"
        self.record = self.jsonref("review.json", record)
        self.binding["evidence"]["review_record"] = self.record
        self.view["nodes"][1]["reviewReceipts"][0]["evidence"] = ["note:version-review-sha256:" + self.record["sha256"]]
        (self.run / "draft-law.txt").write_bytes(b"changed after review")
        with self.assertRaisesRegex(DispatchGateError, "SHA-256 mismatch"):
            self.check()
        (self.run / "draft-law.txt").write_bytes(b"synthetic law")
        answer_node["acceptance"]["results"][0]["evidence"] = ["note:unbound"]
        with self.assertRaisesRegex(DispatchGateError, "digest is not bound"):
            self.check()

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_docx_claim_requires_version_binding(self):
        with self.assertRaisesRegex(ValueError, "requires --v42-version-binding"):
            enforce_v42_claim(self.view, self.run, "DOCX", "")
        self.check()
        self.assertEqual(enforce_v42_claim(self.view, self.run, "DOCX", "", str(self.path))["docx_source_sha256"],
                         self.source["sha256"])

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_docx_claim_rejects_missing_blocked_or_mismatched_controller_prebuild(self):
        original = self.view["checkpoint"]
        for checkpoint in (None, {"operator_summary": "{}"}, {"operator_summary": json.dumps({
                "schema": "v42_gate_status.v1", "run_id": "run-1", "phase": "prebuild", "passed": False,
                "gate_status": "BLOCKED", "gate_status_sha256": self.binding["evidence"]["prebuild_gate"]["sha256"]})}):
            self.view["checkpoint"] = checkpoint
            with self.assertRaises(DispatchGateError): self.check()
        self.view["checkpoint"] = original
        self.assertEqual(self.check()["task_id"], "DOCX")

    def test_docx_claim_rejects_prebuild_without_word_delivery(self):
        payload = json.loads((self.run / "prebuild-payload.json").read_text(encoding="utf-8"))
        payload["document_checks"]["word_requested"] = False
        self.binding["evidence"]["prebuild_payload"] = self.jsonref("prebuild-payload.json", payload)
        with self.assertRaisesRegex(DispatchGateError, "requesting Word"):
            self.check()

    def test_source_edit_or_diff_tamper_is_rejected(self):
        (self.run / "source.md").write_text("未经复审的新结论。", encoding="utf-8")
        with self.assertRaises(DispatchGateError): self.check()

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_same_agent_and_unbound_review_record_are_rejected(self):
        reviewer = self.view["nodes"][1]
        reviewer["agentId"] = "/root/writer"
        reviewer["acceptance"]["execution_identity"]["agent_id"] = "/root/writer"
        with self.assertRaisesRegex(DispatchGateError, "must differ"): self.check()
        reviewer["agentId"] = "/root/reviewer"
        reviewer["acceptance"]["execution_identity"]["agent_id"] = "/root/reviewer"
        reviewer["reviewReceipts"][0]["evidence"] = ["note:other"]
        with self.assertRaisesRegex(DispatchGateError, "hash not bound"): self.check()

    def test_completed_author_and_reviewer_require_real_attempt_identity(self):
        for index in (0, 1):
            for node_field, identity_field, invalid in (("attemptId", "attempt_id", None),
                                                        ("dispatchId", "dispatch_id", ""),
                                                        ("leaseEpoch", "lease_epoch", 0),
                                                        ("leaseEpoch", "lease_epoch", True)):
                node = self.view["nodes"][index]
                original_node = node[node_field]
                original_identity = node["acceptance"]["execution_identity"][identity_field]
                node[node_field] = node["acceptance"]["execution_identity"][identity_field] = invalid
                with self.subTest(index=index, field=node_field, invalid=invalid), \
                        self.assertRaisesRegex(DispatchGateError, "execution identity"):
                    self.check()
                node[node_field] = original_node
                node["acceptance"]["execution_identity"][identity_field] = original_identity

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_diff_mapping_is_recomputed(self):
        self.binding["evidence"]["diff_mapping"] = self.jsonref("diff.json", {"schema": "v42_version_diff.v1", "changes": []})
        with self.assertRaisesRegex(DispatchGateError, "diff does not match"): self.check()

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_diff_and_binding_producers_are_exclusive_and_match(self):
        output = self.run / "new-diff.json"
        result = write_version_diff(self.run, self.run / "answer.md", self.run / "source.md", output)
        self.assertEqual(result["change_count"], 1)
        with self.assertRaises(FileExistsError):
            write_version_diff(self.run, self.run / "answer.md", self.run / "source.md", output)
        paths = {k: self.run / v["path"] for k, v in self.binding["evidence"].items()}
        binding = self.run / "created-binding.json"
        result = create_version_binding(self.run, binding, self.view, "DOCX", "WRITE", "REVIEW", paths)
        self.assertEqual(result["docx_source_sha256"], self.source["sha256"])
        with self.assertRaises(FileExistsError):
            create_version_binding(self.run, binding, self.view, "DOCX", "WRITE", "REVIEW", paths)

    def test_diff_mapping_detects_new_or_reworded_text(self):
        a = "A\nB\n".encode()
        for b in ("A\nC\n".encode(), "A\nB\n新段落\n".encode()):
            mapping = build_version_diff(a, b)
            self.assertNotEqual(mapping["reviewed_sha256"], mapping["source_sha256"])
            self.assertTrue(mapping["changes"])

    def _completion(self):
        from docx import Document
        checked = self.check()
        node = self.view["nodes"][2]
        node.update({"status": "running", "attemptId": "docx-attempt", "leaseEpoch": 1,
                     "dispatchId": "docx-dispatch", "agentId": "/root/docx", "executionBackend": "NATIVE_AGENT"})
        self.view["revision"] = 10
        identity = {"run_id": "run-1", "node_id": "DOCX", "attempt_id": "docx-attempt", "lease_epoch": 1,
                    "dispatch_id": "docx-dispatch", "agent_id": "/root/docx", "execution_backend": "NATIVE_AGENT",
                    "thread_id": None, "turn_id": None}
        claim = {"action": "claim", "run_id": "run-1", "task_id": "DOCX", "accepted_view": True,
                 "revision_before": 8, "revision_after": 9, "controller_receipt": {
                     "run_id": "run-1", "task_id": "DOCX", "revision": 9, "attempt_id": "docx-attempt",
                     "lease_epoch": 1, "dispatch_id": "docx-dispatch"}, "v42_version_binding": checked}
        (self.run / "controller-client-receipts.jsonl").write_text(json.dumps(claim) + "\n", encoding="utf-8")
        docx_path = self.run / "output.docx"
        doc = Document()
        doc.add_paragraph("原题答案。")
        doc.add_paragraph("观点")
        doc.save(docx_path)
        artifact = {"path": str(docx_path), "sha256": hashlib.sha256(docx_path.read_bytes()).hexdigest(),
                    "source_markdown_path": str(self.run / "source.md"), "source_markdown_sha256": self.source["sha256"]}
        data = {"execution_identity": identity, "result": {"task_id": "DOCX", "artifact_paths": [str(docx_path)],
                "v42_document_artifact": artifact}}
        return data

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_completion_binds_actual_docx_and_source_to_claim(self):
        data = self._completion()
        checked = validate_version_completion(self.run, self.path, self.view, "DOCX", data)
        self.assertEqual(checked["docx_source_sha256"], self.source["sha256"])
        self.assertIn("visual and professional review not implied", checked["comparison"])

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_completion_stops_when_bookbox_structure_is_rejected(self):
        data = self._completion()
        with patch("v42_version_binding._validate_docx_bookboxes",
                   side_effect=DispatchGateError("missing actual bookbox")) as check:
            with self.assertRaisesRegex(DispatchGateError, "missing actual bookbox"):
                validate_version_completion(self.run, self.path, self.view, "DOCX", data)
        check.assert_called_once()

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_completion_rejects_invalid_matching_attempt_identity(self):
        data = self._completion()
        node = self.view["nodes"][2]
        identity = data["execution_identity"]
        for field, key, invalid in (("attemptId", "attempt_id", ""), ("dispatchId", "dispatch_id", ""),
                                    ("leaseEpoch", "lease_epoch", 0), ("leaseEpoch", "lease_epoch", True)):
            old_node, old_id = node[field], identity[key]
            node[field] = identity[key] = invalid
            with self.subTest(field=field, invalid=invalid), self.assertRaisesRegex(DispatchGateError, "valid attempt"):
                validate_version_completion(self.run, self.path, self.view, "DOCX", data)
            node[field], identity[key] = old_node, old_id

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_completion_deduplicates_only_identical_explicit_claim_replays(self):
        data = self._completion()
        receipts = self.run / "controller-client-receipts.jsonl"
        row = json.loads(receipts.read_text(encoding="utf-8"))
        row["command_id"] = "same-command"
        receipts.write_text((json.dumps(row) + "\n") * 2, encoding="utf-8")
        validate_version_completion(self.run, self.path, self.view, "DOCX", data)
        other = dict(row, command_id="different-command")
        receipts.write_text(json.dumps(row) + "\n" + json.dumps(other) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(DispatchGateError, "one hash-bound"):
            validate_version_completion(self.run, self.path, self.view, "DOCX", data)

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_completion_rejects_replaced_source_or_docx_content(self):
        from docx import Document
        data = self._completion()
        data["result"]["v42_document_artifact"]["source_markdown_sha256"] = "0" * 64
        with self.assertRaisesRegex(DispatchGateError, "different reviewed source"):
            validate_version_completion(self.run, self.path, self.view, "DOCX", data)
        data["result"]["v42_document_artifact"]["source_markdown_sha256"] = self.source["sha256"]
        path = self.run / "output.docx"
        doc = Document()
        doc.add_paragraph("未经复审的结论")
        doc.save(path)
        data["result"]["v42_document_artifact"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        with self.assertRaisesRegex(DispatchGateError, "DOCX text differs"):
            validate_version_completion(self.run, self.path, self.view, "DOCX", data)

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_completion_accepts_only_hash_bound_q10_generated_banner(self):
        from docx import Document
        self.source = self.ref("source.md", "Q10 部分作答，终审阻断。\n".encode())
        self.binding["evidence"]["prebuild_gate"], self.binding["evidence"]["prebuild_payload"] = self.make_prebuild()
        diff = build_version_diff((self.run / "answer.md").read_bytes(), (self.run / "source.md").read_bytes())
        self.mapping = self.jsonref("diff.json", diff)
        review = json.loads((self.run / "review.json").read_text(encoding="utf-8"))
        review.update(docx_source_sha256=self.source["sha256"], diff_mapping_sha256=self.mapping["sha256"],
                      reviewed_change_ids=[item["id"] for item in diff["changes"]])
        self.record = self.jsonref("review.json", review)
        self.binding["evidence"].update(docx_source=self.source, diff_mapping=self.mapping, review_record=self.record)
        self.view["nodes"][1]["reviewReceipts"][0]["evidence"] = ["note:version-review-sha256:" + self.record["sha256"]]
        data = self._completion()
        record = {"schema": "v54_q10_exception.v1", "run_id": "run-1", "question_id": "Q10",
                  "recorded_date": "2026-11-07", "choice": "B", "status": "user_confirmed_not_provided",
                  "required_material": "王利明《侵权行为法归责原则研究》关于过错的认定",
                  "answer_policy": "partial_answer_only; block Q10 final review", "user_decision": "选项 B",
                  "prohibited_substitutions": ["不得用其他材料替代指定专著"]}
        reference = self.jsonref("exception.json", record)
        reference["path"] = str(self.run / reference["path"])
        doc = Document()
        doc.add_paragraph("Q10 例外说明")
        doc.add_paragraph("部分作答：指定专著《侵权行为法归责原则研究》未提供；Q10 终审阻断。用户决定日期：2026-11-07；选项 B。")
        doc.add_paragraph("Q10 部分作答，终审阻断。")
        path = self.run / "output.docx"
        doc.save(path)
        artifact = data["result"]["v42_document_artifact"]
        artifact.update(sha256=hashlib.sha256(path.read_bytes()).hexdigest(), run_id="run-1",
                        q10_exception_record=reference, q10_exception_sha256=reference["sha256"])
        validate_version_completion(self.run, self.path, self.view, "DOCX", data)
        (self.run / "exception.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(DispatchGateError):
            validate_version_completion(self.run, self.path, self.view, "DOCX", data)

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_client_checks_completion_before_sending_command(self):
        data = self._completion()
        data_path = self.run / "completion.json"
        data_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        argv = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                "--run-dir", str(self.run), "--action", "complete", "--task-id", "DOCX",
                "--data-file", str(data_path), "--v42-version-binding", str(self.path)]
        calls = []
        def fake_request(url, token, path, body=None):
            calls.append(path)
            if path == "/view":
                return self.view if calls.count("/view") == 1 else dict(self.view, revision=self.view["revision"] + 1)
            return {"run_id": "run-1", "revision": self.view["revision"] + 1}
        with patch.object(sys, "argv", argv), patch.object(controller_client, "request", side_effect=fake_request), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(controller_client.main(), 0)
        self.assertEqual(calls, ["/view", "/command", "/view"])
        data["result"]["v42_document_artifact"]["source_markdown_sha256"] = "0" * 64
        data_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        calls.clear()
        with patch.object(sys, "argv", argv), patch.object(controller_client, "request", side_effect=fake_request), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(controller_client.main(), 2)
        self.assertEqual(calls, ["/view"])

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_lost_post_claim_view_recovers_exact_preflight_on_saved_replay(self):
        self.check()
        command_id = "recover-claim"
        argv = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                "--run-dir", str(self.run), "--action", "claim", "--task-id", "DOCX",
                "--command-id", command_id, "--v42-version-binding", str(self.path)]
        result = {"run_id": "run-1", "task_id": "DOCX", "revision": 9, "attempt_id": "a1",
                  "lease_epoch": 1, "dispatch_id": "d1"}
        calls = iter([self.view, result, OSError("post-commit view unavailable")])
        def failed_view(*args):
            item = next(calls)
            if isinstance(item, Exception):
                raise item
            return item
        with patch.object(sys, "argv", argv), patch.object(controller_client, "request", side_effect=failed_view), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(controller_client.main(), 2)
        command = self.run / "commands" / (command_id + ".json")
        after = dict(self.view, revision=10, nodes=[*self.view["nodes"][:2],
                     dict(self.view["nodes"][2], status="running", attemptId="a1", leaseEpoch=1, dispatchId="d1")])
        replay = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                  "--run-dir", str(self.run), "--command-file", str(command)]
        with patch.object(sys, "argv", replay), patch.object(controller_client, "request", side_effect=[after, result, after]), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(controller_client.main(), 0)
        rows = [json.loads(s) for s in (self.run / "controller-client-receipts.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[-1]["v42_version_binding"]["binding_sha256"], hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual((rows[-1]["revision_before"], rows[-1]["revision_after"]), (8, 9))
        modified = json.loads(command.read_text(encoding="utf-8"))
        modified["data"] = {"changed": True}
        self.assertIsNone(controller_client._recover_preflight(self.run / "controller-client-receipts.jsonl", modified))
        # Missing identities and identities from a different attempt cannot
        # reconstruct a hash-bound receipt, even with a matching command.
        for bad_result, bad_view in [
            (dict(result, attempt_id=None, dispatch_id=None, lease_epoch=None),
             dict(after, nodes=[*after["nodes"][:2], dict(after["nodes"][2], attemptId=None, dispatchId=None, leaseEpoch=None)])),
            (dict(result, attempt_id="other-attempt"), after),
            (dict(result, revision=11), after),
            (result, dict(after, ok=False)),
        ]:
            with patch.object(sys, "argv", replay), patch.object(controller_client, "request", side_effect=[after, bad_result, bad_view]), \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(controller_client.main(), 2)
            rows = [json.loads(s) for s in (self.run / "controller-client-receipts.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertNotIn("v42_version_binding", rows[-1])


if __name__ == "__main__": unittest.main()
