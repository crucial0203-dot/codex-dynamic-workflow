import hashlib
import http.client
import json
import sys
import tempfile
import unittest
import threading
from unittest.mock import patch
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from v42_answer_evidence import validate_answer_completion
from v42_dispatch_gate import DispatchGateError, V42_ROOT, AUTHORITY_ROOT
import controller_client


class AnswerEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="v42-answer-evidence-")
        self.addCleanup(self.temp.cleanup)
        self.run = Path(self.temp.name)
        self.contract = {"question_id": "Q1", "original_question": "Synthetic question",
                         "subtasks": [{"subquestion_id": "Q1", "text": "Synthetic question",
                                       "interrogative_type": "A7"}]}
        self.preflight = self.ref("preflight.json", {"questions": [{"question_id": "Q1", "contract": self.contract}]})
        professional = self.ref("professional.json", {"fixture": "professional"})
        runtime = self.ref("runtime.json", {"fixture": "runtime"})
        package = self.ref("work-package.json", {"supplemental_books_by_question": {},
                           "professional_package": professional, "runtime_package": runtime})
        self.gate = self.ref("gate.json", {"run_id": "run-1", "plan_version": 1, "plan_sha256": "p", "task_id": "Q1", "evidence": {"preflight": self.preflight, "work_package": package}})
        self.node = {"id": "Q1", "status": "running", "stage": "v42_answer", "attemptId": "a", "leaseEpoch": 1,
                     "dispatchId": "d", "agentId": "/root/test", "executionBackend": "NATIVE_AGENT",
                     "acceptanceCriteria": [{"criterion_id": "v42-question:Q1"}]}
        self.view = {"ok": True, "freshness": "confirmed_sync", "revision": 4, "runId": "run-1", "planVersion": 1,
                     "approval": {"status": "consumed", "run_id": "run-1", "plan_version": 1, "plan_sha256": "p"}, "nodes": [self.node]}
        self.identity = {"run_id": "run-1", "node_id": "Q1", "attempt_id": "a", "lease_epoch": 1,
                         "dispatch_id": "d", "agent_id": "/root/test", "execution_backend": "NATIVE_AGENT", "thread_id": None, "turn_id": None}
        claim = {"action": "claim", "accepted_view": True, "run_id": "run-1", "task_id": "Q1", "command_id": "c",
                 "v42_dispatch_gate": {"gate_sha256": self.gate["sha256"]},
                 "controller_receipt": {"attempt_id": "a", "lease_epoch": 1, "dispatch_id": "d"}}
        (self.run / "controller-client-receipts.jsonl").write_text(json.dumps(claim) + "\n", encoding="utf-8")
        canonical = json.dumps(self.contract, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        self.law_full_text = "第1条　经营者提供商品或者服务，造成消费者财产损害的，应当依法承担赔偿责任。"
        self.answer = self.ref("answer.md", "synthetic draft; synthetic law-to-claim link; synthetic direct textbook relation; synthetic no-direct-view relation")
        draft_span = ("synthetic draft; 现行法全文：" + self.law_full_text +
                      "; synthetic law-to-claim link; synthetic direct textbook relation; "
                      "synthetic no-direct-view relation; synthetic conclusion")
        self.plan = self.ref("plan.json", {"argumentation_version": "1.1", "schema_version": "3.2",
                                           "workflow_version": "4.2", "question_id": "Q1",
                                           "contract_sha256": hashlib.sha256(canonical).hexdigest(),
                                           "primary_route": "A",
                                           "requirements": [{"requirement_id": "Q1", "task_type": "A7", "route": "A",
                                               "original_requirement": "Synthetic question",
                                               "required_claims": [{"claim_id": "Q1-C1", "question_demand": "synthetic draft"}]}],
                                           "argument_units": [{"argument_id": "draft-1", "claim_id": "Q1-C1",
                                               "claim": "synthetic draft", "analysis": "synthetic law-to-claim link",
                                               "conclusion": "synthetic conclusion", "answer_location": f"chars:0-{len(draft_span)}",
                                               "answer_text": draft_span, "requirement_ids": ["Q1"],
                                               "law_basis": [{"evidence_id": "law-1", "why_supports_claim": "synthetic law-to-claim link"}],
                                               "textbook_basis": [
                                                   {"book": "杨紫烜《经济法》第五版", "status": "direct", "evidence_id": "book-1",
                                                    "relation_to_claim": "synthetic direct textbook relation"},
                                                   {"book": "马工程《经济法学》第三版", "status": "no_direct_view", "search_id": "search-marx",
                                                    "relation_to_claim": "synthetic no-direct-view relation"}]}]})
        source = self.ref("law-source.txt", self.law_full_text)
        status_source = self.ref("law-status.txt", "synthetic current-version status source")
        law_checks = {name: {"status": "verified", "analysis": f"synthetic {name} check",
                             "evidence_refs": [source]} for name in (
            "l1_text", "l2_version", "l3_function", "l4_fit", "normative_function_matches")}
        candidate_review = self.ref("book-search-review.txt", "synthetic candidate review")
        yang_page = self.ref("yang-page.png", b"\x89PNG\r\n\x1a\n\xff\x00synthetic image fixture")
        self.evidence = self.ref("evidence.json", {"law_sources": [{"evidence_id": "law-1", "law_name": "synthetic",
            "article": "1", "source_url": "https://example.org/law", "full_text": self.law_full_text,
            "source_path": source["path"], "source_sha256": source["sha256"],
            "verification": law_checks, "version_check": {"version": "synthetic current version", "checked_on": "2026-11-15",
                "status_source_url": "https://example.org/status", "status_source_ref": status_source}}],
            "textbook_evidence": [{"evidence_id": "book-1", "book": "杨紫烜《经济法》第五版", "chapter": "fixture chapter", "print_page": "1",
                "quotation": "synthetic quote", "view": "synthetic view", "page_image_path": yang_page["path"],
                "page_image_sha256": yang_page["sha256"], "page_image_reviewed": True}],
            "textbook_searches": [{"search_id": "search-marx", "book": "马工程《经济法学》第三版", "search_scope": "fixture", "search_terms": ["fixture term"],
                "search_result": "no direct view found", "search_status": "no_direct_view", "coverage_complete": True,
                "candidate_reviewed": True, "candidate_review_ref": candidate_review},
                {"search_id": "search-yang", "book": "杨紫烜《经济法》第五版", "search_scope": "fixture", "search_terms": ["fixture term"],
                 "search_result": "direct page evidence found", "search_status": "direct_view_found", "coverage_complete": True,
                 "candidate_reviewed": True}],
            "bibliography_checks": [{"book": "杨紫烜《经济法》第五版", "status": "not_verified",
                "reason": "synthetic fixture does not contain publication page"}], "case_fact_sources": []})
        self.answer = self.ref("answer.md",
            draft_span + "\n\n"
            ":::bookbox\n"
            f"<!-- v42-book-source: {{\"author\":\"Synthetic Author\",\"book\":\"杨紫烜《经济法》第五版\",\"reference_id\":\"book-1\",\"source_file\":\"yang-page.png\",\"source_sha256\":\"{yang_page['sha256']}\"}} -->\n"
            "章节：fixture chapter\n页码：刊印页 1\n原文：synthetic quote\n观点：synthetic view\n学理边界：synthetic scope limit\n:::\n")
        self.manifest_data = {"schema": "v42_answer_evidence.v1", "run_id": "run-1", "task_id": "Q1", "attempt_id": "a", "lease_epoch": 1, "dispatch_id": "d", "runtime_package_sha256": runtime["sha256"], "questions": [{"question_id": "Q1", "answer": self.answer, "argument_plan": self.plan, "evidence_manifest": self.evidence}]}
        self.manifest = self.ref("manifest.json", self.manifest_data)
        self.data = {"execution_identity": self.identity, "result": {"v42_answer_evidence": self.manifest,
                     "artifact_paths": ["manifest.json", "answer.md", "plan.json", "evidence.json", "law-source.txt",
                                        "law-status.txt", "book-search-review.txt", "yang-page.png"],
                     "results": [{"criterion_id": "v42-question:Q1", "passed": True,
                                  "evidence": ["note:v42-answer-evidence-sha256:" + self.manifest["sha256"]]}]}}

    def ref(self, name, obj):
        raw = obj if isinstance(obj, bytes) else obj.encode() if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False).encode()
        (self.run / name).write_bytes(raw)
        return {"path": name, "sha256": hashlib.sha256(raw).hexdigest()}

    def check(self):
        self.data["result"]["results"][0]["evidence"] = ["note:v42-answer-evidence-sha256:" + self.data["result"]["v42_answer_evidence"]["sha256"]]
        return validate_answer_completion(self.run, self.run / "gate.json", self.view, "Q1", self.data)

    def rebind_answer_span(self, plan_data, answer_text):
        unit = plan_data["argument_units"][0]
        span = unit["answer_text"].replace("\r\n", "\n").replace("\r", "\n")
        normalized = answer_text.replace("\r\n", "\n").replace("\r", "\n")
        start = normalized.find(span)
        unit["answer_location"] = f"chars:{start}-{start + len(span)}" if start >= 0 else "chars:invalid"

    def test_changed_claimed_runtime_package_blocks_completion(self):
        (self.run / "runtime.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(DispatchGateError, "SHA-256 mismatch"):
            self.check()

    def test_cited_law_full_text_is_required_in_answer_span(self):
        plan_data = json.loads((self.run / "plan.json").read_text(encoding="utf-8"))
        unit = plan_data["argument_units"][0]
        unit["answer_text"] = unit["answer_text"].replace("现行法全文：" + self.law_full_text, "仅引用第1条")
        self.plan = self.ref("plan.json", plan_data)
        answer_text = (self.run / "answer.md").read_text(encoding="utf-8").replace(
            "现行法全文：" + self.law_full_text, "仅引用第1条")
        self.rebind_answer_span(plan_data, answer_text)
        self.plan = self.ref("plan.json", plan_data)
        self.manifest_data["questions"][0]["argument_plan"] = self.plan
        self.answer = self.ref("answer.md", answer_text)
        self.evidence = self.ref("evidence.json", json.loads((self.run / "evidence.json").read_text(encoding="utf-8")))
        self.manifest_data["questions"][0]["argument_plan"] = self.plan
        self.manifest_data["questions"][0]["evidence_manifest"] = self.evidence
        self.manifest_data["questions"][0]["answer"] = self.answer
        self.manifest = self.ref("manifest.json", self.manifest_data)
        self.data["result"]["v42_answer_evidence"] = self.manifest
        self.data["result"]["artifact_paths"] = ["manifest.json", "answer.md", "plan.json", "evidence.json", "law-source.txt",
                                                   "law-status.txt", "book-search-review.txt", "yang-page.png"]
        self.data["result"]["results"][0]["evidence"] = ["note:v42-answer-evidence-sha256:" + self.manifest["sha256"]]
        with self.assertRaisesRegex(DispatchGateError, "answer span omits cited current-law full text"):
            self.check()

    def test_wrong_runtime_package_acknowledgment_blocks_completion(self):
        self.manifest_data["runtime_package_sha256"] = "0" * 64
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "runtime work package hash mismatch"):
            self.check()

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_approved_package_criterion_requires_exact_runtime_hash(self):
        criterion = "v42-package:distinct-package"
        self.node["acceptanceCriteria"].append({"criterion_id": criterion})
        row = {"criterion_id": criterion, "passed": True, "evidence": ["note:other"]}
        self.data["result"]["results"].append(row)
        with self.assertRaisesRegex(DispatchGateError, "package criterion lacks"):
            self.check()
        row["evidence"] = ["note:v42-runtime-package-sha256:" + self.manifest_data["runtime_package_sha256"]]
        self.check()

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_draft_evidence_bound_without_claiming_professional_review(self):
        self.assertIn("independent V4.2 professional review required", self.check()["scope"])

    def test_answer_completion_rejects_missing_required_claim_decomposition(self):
        plan = json.loads((self.run / "plan.json").read_text(encoding="utf-8"))
        plan["requirements"][0].pop("required_claims")
        self.plan = self.ref("plan.json", plan)
        self.manifest_data["questions"][0]["argument_plan"] = self.plan
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "lacks required_claims"):
            self.check()

    def test_answer_completion_rejects_missing_argumentation_fields(self):
        plan = json.loads((self.run / "plan.json").read_text(encoding="utf-8"))
        plan["argument_units"][0].pop("analysis")
        self.plan = self.ref("plan.json", plan)
        self.manifest_data["questions"][0]["argument_plan"] = self.plan
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "missing claim_id/analysis/conclusion/answer_location"):
            self.check()

    def test_answer_completion_rejects_wrong_answer_location(self):
        plan = json.loads((self.run / "plan.json").read_text(encoding="utf-8"))
        plan["argument_units"][0]["answer_location"] = "chars:1-2"
        self.plan = self.ref("plan.json", plan)
        self.manifest_data["questions"][0]["argument_plan"] = self.plan
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "answer_location does not point"):
            self.check()

    def test_answer_completion_rejects_route_drift_from_contract(self):
        plan = json.loads((self.run / "plan.json").read_text(encoding="utf-8"))
        plan["primary_route"] = "C"
        plan["requirements"][0]["route"] = "C"
        self.plan = self.ref("plan.json", plan)
        self.manifest_data["questions"][0]["argument_plan"] = self.plan
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "primary_route differs"):
            self.check()

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_malformed_bookbox_is_rejected_before_answer_completion(self):
        answer = (self.run / "answer.md").read_text(encoding="utf-8")
        answer = answer.replace("章节：fixture chapter", "教材观点\n章节：fixture chapter")
        self.answer = self.ref("answer.md", answer)
        self.manifest_data["questions"][0]["answer"] = self.answer
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "bookbox structure rejected before answer completion"):
            self.check()

    def test_positive_textbook_evidence_without_bookbox_is_rejected(self):
        answer = (self.run / "answer.md").read_text(encoding="utf-8")
        answer = answer.split(":::bookbox", 1)[0]
        self.answer = self.ref("answer.md", answer)
        self.manifest_data["questions"][0]["answer"] = self.answer
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "requires a matching AS-21 bookbox"):
            self.check()

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_bookbox_must_bind_page_hash_and_quotation_to_evidence(self):
        answer = (self.run / "answer.md").read_text(encoding="utf-8")
        answer = answer.replace("观点：synthetic view", "观点：unsupported view")
        self.answer = self.ref("answer.md", answer)
        self.manifest_data["questions"][0]["answer"] = self.answer
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "not uniquely bound"):
            self.check()

    def test_completion_requires_manifest_digest_in_question_receipt(self):
        self.data["result"]["results"][0]["evidence"] = ["note:unrelated"]
        with self.assertRaisesRegex(DispatchGateError, "digest must be bound"):
            validate_answer_completion(self.run, self.run / "gate.json", self.view, "Q1", self.data)

    def test_changed_answer_or_missing_evidence_is_rejected(self):
        (self.run / "answer.md").write_text("changed", encoding="utf-8")
        with self.assertRaises(DispatchGateError): self.check()

    def test_mismatched_identity_and_missing_outputs_are_rejected(self):
        self.identity["attempt_id"] = "old"
        with self.assertRaises(DispatchGateError): self.check()
        self.identity["attempt_id"] = "a"
        self.data["result"]["artifact_paths"].remove("evidence.json")
        with self.assertRaises(DispatchGateError): self.check()

    def test_stale_view_empty_agent_and_wrong_approval_are_rejected(self):
        self.view["freshness"] = "snapshot_lagging"
        with self.assertRaisesRegex(DispatchGateError, "synchronized"): self.check()
        self.view["freshness"] = "confirmed_sync"
        self.node["agentId"] = self.identity["agent_id"] = ""
        with self.assertRaisesRegex(DispatchGateError, "attempt identity"): self.check()
        self.node["agentId"] = self.identity["agent_id"] = "/root/test"
        self.view["approval"]["run_id"] = "another-run"
        with self.assertRaisesRegex(DispatchGateError, "approval changed"): self.check()

    def test_wrong_contract_or_missing_evidence_lane_is_rejected(self):
        self.plan = self.ref("plan.json", {"question_id": "Q1", "contract_sha256": "wrong"})
        self.manifest_data["questions"][0]["argument_plan"] = self.plan
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "contract"): self.check()

    def test_empty_law_and_missing_book_records_are_rejected(self):
        original = json.loads((self.run / "evidence.json").read_text(encoding="utf-8"))
        for evidence in ({"law_sources": [], "textbook_evidence": [], "textbook_searches": [], "case_fact_sources": []},
                         dict(original, textbook_searches=original["textbook_searches"][:1])):
            self.manifest_data["questions"][0]["evidence_manifest"] = self.ref("evidence.json", evidence)
            self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
            with self.assertRaises(DispatchGateError): self.check()

    def test_law_source_tampering_is_rejected(self):
        (self.run / "law-source.txt").write_text("modified", encoding="utf-8")
        with self.assertRaisesRegex(DispatchGateError, "SHA-256 mismatch"):
            self.check()

    def test_cited_law_requires_full_text_in_manifest(self):
        evidence = json.loads((self.run / "evidence.json").read_text(encoding="utf-8"))
        del evidence["law_sources"][0]["full_text"]
        self.manifest_data["questions"][0]["evidence_manifest"] = self.ref("evidence.json", evidence)
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "cited current-law provision full text missing"):
            self.check()

    def test_law_source_without_all_l1_l4_records_is_rejected(self):
        evidence = json.loads((self.run / "evidence.json").read_text(encoding="utf-8"))
        del evidence["law_sources"][0]["verification"]["l2_version"]
        self.manifest_data["questions"][0]["evidence_manifest"] = self.ref("evidence.json", evidence)
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "l2_version"):
            self.check()

    def test_law_check_cannot_claim_verified_without_hash_bound_evidence(self):
        evidence = json.loads((self.run / "evidence.json").read_text(encoding="utf-8"))
        evidence["law_sources"][0]["verification"]["l4_fit"]["evidence_refs"] = []
        self.manifest_data["questions"][0]["evidence_manifest"] = self.ref("evidence.json", evidence)
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "l4_fit"):
            self.check()

    def test_not_verified_law_status_blocks_answer_completion(self):
        evidence = json.loads((self.run / "evidence.json").read_text(encoding="utf-8"))
        evidence["law_sources"][0]["verification"]["l2_version"]["status"] = "not_verified"
        self.manifest_data["questions"][0]["evidence_manifest"] = self.ref("evidence.json", evidence)
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "l2_version is missing or not verified"):
            self.check()

    def test_page_citation_does_not_replace_per_question_basic_book_search(self):
        evidence = json.loads((self.run / "evidence.json").read_text(encoding="utf-8"))
        evidence["textbook_searches"] = [row for row in evidence["textbook_searches"]
                                         if row["book"] != "杨紫烜《经济法》第五版"]
        self.manifest_data["questions"][0]["evidence_manifest"] = self.ref("evidence.json", evidence)
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "per-question searches missing"):
            self.check()

    def test_incomplete_textbook_search_is_rejected_even_with_page_citation(self):
        evidence = json.loads((self.run / "evidence.json").read_text(encoding="utf-8"))
        evidence["textbook_searches"][1]["coverage_complete"] = False
        self.manifest_data["questions"][0]["evidence_manifest"] = self.ref("evidence.json", evidence)
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "complete scope"):
            self.check()

    def test_duplicate_textbook_search_identity_is_rejected(self):
        evidence = json.loads((self.run / "evidence.json").read_text(encoding="utf-8"))
        evidence["textbook_searches"][1]["search_id"] = evidence["textbook_searches"][0]["search_id"]
        self.manifest_data["questions"][0]["evidence_manifest"] = self.ref("evidence.json", evidence)
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "duplicate or missing textbook search_id"):
            self.check()

    def test_positive_bookbox_requires_explicit_bibliography_status(self):
        evidence = json.loads((self.run / "evidence.json").read_text(encoding="utf-8"))
        evidence["bibliography_checks"] = []
        self.manifest_data["questions"][0]["evidence_manifest"] = self.ref("evidence.json", evidence)
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "bibliography status"):
            self.check()

    def test_argument_support_relation_must_appear_in_answer_span(self):
        plan_data = json.loads((self.run / "plan.json").read_text(encoding="utf-8"))
        plan_data["argument_units"][0]["textbook_basis"][0]["relation_to_claim"] = "unwritten support relation"
        self.plan = self.ref("plan.json", plan_data)
        self.manifest_data["questions"][0]["argument_plan"] = self.plan
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        with self.assertRaisesRegex(DispatchGateError, "textbook claim-support explanation"):
            self.check()

    def test_nested_law_evidence_must_be_declared_as_output(self):
        self.data["result"]["artifact_paths"].remove("law-status.txt")
        with self.assertRaisesRegex(DispatchGateError, "not declared as output"):
            self.check()

    @unittest.skipUnless((V42_ROOT / "scripts" / "document_delivery.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter and its authorities")
    def test_declared_supplemental_book_requires_corresponding_record(self):
        package_data = json.loads((self.run / "work-package.json").read_text(encoding="utf-8"))
        package_data["supplemental_books_by_question"] = {"Q1": ["Supplemental Book"]}
        package = self.ref("work-package.json", package_data)
        gate = json.loads((self.run / "gate.json").read_text(encoding="utf-8"))
        gate["evidence"]["work_package"] = package
        self.gate = self.ref("gate.json", gate)
        receipts = self.run / "controller-client-receipts.jsonl"
        claim = json.loads(receipts.read_text(encoding="utf-8"))
        claim["v42_dispatch_gate"]["gate_sha256"] = self.gate["sha256"]
        receipts.write_text(json.dumps(claim) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(DispatchGateError, "supplemental textbook"):
            self.check()
        evidence = json.loads((self.run / "evidence.json").read_text(encoding="utf-8"))
        evidence["supplemental_books"] = ["Supplemental Book"]
        evidence["textbook_searches"].append({"search_id": "search-supplemental", "book": "Supplemental Book", "search_scope": "fixture",
            "search_terms": ["supplemental concept"], "search_result": "no direct view found",
            "search_status": "no_direct_view", "coverage_complete": True, "candidate_reviewed": True,
            "candidate_review_ref": {"path": "book-search-review.txt",
                "sha256": hashlib.sha256((self.run / "book-search-review.txt").read_bytes()).hexdigest()}})
        self.manifest_data["questions"][0]["evidence_manifest"] = self.ref("evidence.json", evidence)
        plan_data = json.loads((self.run / "plan.json").read_text(encoding="utf-8"))
        plan_data["argument_units"][0]["answer_text"] += "; synthetic supplemental relation"
        plan_data["argument_units"][0]["textbook_basis"].append({"book": "Supplemental Book",
            "status": "no_direct_view", "search_id": "search-supplemental",
            "relation_to_claim": "synthetic supplemental relation"})
        self.plan = self.ref("plan.json", plan_data)
        self.manifest_data["questions"][0]["argument_plan"] = self.plan
        previous_answer = (self.run / "answer.md").read_text(encoding="utf-8")
        prose, bookbox = previous_answer.split(":::bookbox", 1)
        answer_text = prose.rstrip() + "; synthetic supplemental relation\n\n:::bookbox" + bookbox
        self.rebind_answer_span(plan_data, answer_text)
        self.plan = self.ref("plan.json", plan_data)
        self.manifest_data["questions"][0]["argument_plan"] = self.plan
        self.answer = self.ref("answer.md", answer_text)
        self.manifest_data["questions"][0]["answer"] = self.answer
        self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
        self.assertIn("independent V4.2 professional review required", self.check()["scope"])

    def test_empty_argument_and_missing_subquestion_coverage_rejected(self):
        original = json.loads((self.run / "plan.json").read_text(encoding="utf-8"))
        for units in ([{}], [dict(original["argument_units"][0], requirement_ids=["other"])],
                      [dict(original["argument_units"][0], law_basis=[{"evidence_id": "unknown"}])]):
            self.manifest_data["questions"][0]["argument_plan"] = self.ref("plan.json", dict(original, argument_units=units))
            self.data["result"]["v42_answer_evidence"] = self.ref("manifest.json", self.manifest_data)
            with self.assertRaises(DispatchGateError): self.check()

    def test_client_stops_before_post_when_evidence_is_missing(self):
        self.view.update(ok=True, freshness="confirmed_sync", revision=4)
        path = self.run / "completion.json"
        path.write_text(json.dumps(self.data), encoding="utf-8")
        argv = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                "--run-dir", str(self.run), "--action", "complete", "--task-id", "Q1",
                "--data-file", str(path), "--v42-dispatch-gate", str(self.run / "gate.json")]
        (self.run / "evidence.json").unlink()
        calls = []
        def fake_request(url, token, endpoint, body=None):
            calls.append(endpoint)
            return self.view
        with patch.object(sys, "argv", argv), patch.object(controller_client, "request", side_effect=fake_request), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(controller_client.main(), 2)
        self.assertEqual(calls, ["/view"])

    def test_direct_http_answer_claim_requires_server_verified_v42_gate(self):
        sys.path.insert(0, str(ROOT / "controller"))
        self.addCleanup(lambda: sys.path.remove(str(ROOT / "controller")))
        import service
        from tests.test_controller import command_for, identity_for, ControllerTests
        # Keep this integration fixture inside its isolated temporary root;
        # production ROOT is not part of the test's authority boundary.
        root_patch = patch.object(service, "ROOT", self.run)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        client_root_patch = patch.object(controller_client, "ROOT", self.run)
        client_root_patch.start()
        self.addCleanup(client_root_patch.stop)
        plan = {"objective": "isolated synthetic evidence test", "limits": {"max_parallel_tasks": 1, "max_attempts_per_task": 2},
                "tasks": [{"task_id": "SOURCE", "title": "synthetic source lock", "stage": "v42_source_lock", "depends_on": [],
                           "acceptance_criteria": [{"criterion_id": "source-locked", "description": "synthetic", "required": True}]},
                          {"task_id": "Q1", "title": "synthetic", "stage": "v42_answer", "depends_on": ["SOURCE"],
                           "acceptance_criteria": [{"criterion_id": "v42-question:Q1", "description": "synthetic", "required": True},
                                                   {"criterion_id": "v42-package:synthetic-package", "description": "bind package", "required": True}]}]}
        plan_path = self.run / "synthetic-plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        controller = service.Controller(self.run, "test-token", plan_path=plan_path)
        self.addCleanup(controller.stop.set)
        ControllerTests.approve_run(controller)
        view = controller.view()
        source_claim = controller.submit(command_for(view, task_id="SOURCE"))
        source_view = controller.view()
        source_identity = identity_for(source_view, "SOURCE", "synthetic-source-agent", "NATIVE_AGENT")
        controller.submit(command_for(source_view, action="agent-link", task_id="SOURCE",
                                      data={"execution_identity": source_identity}))
        question = {"questions": [{"question_id": "Q1", "question_text": "Synthetic question"}]}
        source_path = self.run / "question-source.json"
        source_path.write_text(json.dumps(question), encoding="utf-8")
        source_bytes = source_path.read_bytes()
        source_hash = __import__("hashlib").sha256(source_bytes).hexdigest()
        manifest = {"run_id": source_view["runId"], "node_id": "SOURCE",
                    "attempt_id": source_identity["attempt_id"], "lease_epoch": source_identity["lease_epoch"],
                    "dispatch_id": source_identity["dispatch_id"], "plan_version": source_view["planVersion"],
                    "question_source_kind": "born_digital", "sources": [{"id": "question_source",
                    "path": source_path.name, "hash_match": True, "sha256_python": source_hash,
                    "sha256_powershell": source_hash}]}
        manifest_path = self.run / "source-manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        manifest_hash = __import__("hashlib").sha256(manifest_path.read_bytes()).hexdigest()
        review_view = controller.view()
        controller.submit(command_for(review_view, action="review", task_id="SOURCE", data={
            "execution_identity": source_identity, "reviewer_id": "synthetic-independent-reviewer",
            "decision": "ACCEPTED", "evidence": ["note:source-manifest-sha256:" + manifest_hash]}))
        complete_data = {"execution_identity": source_identity, "result": {"task_id": "SOURCE",
                         "artifact_paths": [source_path.name, manifest_path.name],
                         "v42_source_manifest": {"path": manifest_path.name, "sha256": manifest_hash},
                         "results": [{"criterion_id": "source-locked", "passed": True,
                                      "evidence": ["note:source-manifest-sha256:" + manifest_hash]}]}}
        controller.submit(command_for(controller.view(), action="complete", task_id="SOURCE", data=complete_data))
        ready_view = controller.view()
        self.assertEqual(next(node for node in ready_view["nodes"] if node["id"] == "Q1")["status"], "ready")

        server = service.LocalServer(("127.0.0.1", 0), service.Handler)
        server.controller = controller
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        before = controller.view()
        claim = command_for(before, task_id="Q1")
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            connection.request("POST", "/command", json.dumps(claim),
                               {"Authorization": "Bearer test-token", "Content-Type": "application/json"})
            response = connection.getresponse()
            rejection = json.loads(response.read())
        finally:
            connection.close()
        self.assertEqual(response.status, 409)
        self.assertIn("V4.2 dispatch gate must be a run-local", rejection["error"])
        after = controller.view()
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(next(node for node in after["nodes"] if node["id"] == "Q1")["status"], "ready")


if __name__ == "__main__": unittest.main()
