import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from v42_dispatch_gate import DispatchGateError, validate_dispatch_gate, create_dispatch_gate, _validate_reading_scope, _load_current_authorities, prepare_runtime_work_package, V42_ROOT, AUTHORITY_ROOT
import controller_client


@unittest.skipUnless((V42_ROOT / "scripts" / "agent_collaboration.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter")
class DispatchGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Path(self.tmp.name)
        self.current_registry = {"registry_sha256": "registry", "skill_sha256": "skill",
                                 "implementation_file_receipts": [], "loaded_file_receipts": []}
        authority = patch("v42_dispatch_gate._load_current_authorities", return_value=(
            self.current_registry, lambda text: ["指定论文"] if "阅读指定论文" in text else []))
        authority.start()
        self.addCleanup(authority.stop)
        self.view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1,
                     "revision": 3, "approval": {"status": "consumed", "run_id": "run-1",
                     "plan_version": 1, "plan_sha256": "a" * 64},
                     "nodes": [{"id": "Q11", "status": "ready", "stage": "v42_answer", "dependsOn": ["SOURCE_LOCK"],
                                "acceptanceCriteria": [{"criterion_id": "quality", "description": "quality requirement"}, {"criterion_id": "v42-question:Q11", "description": "answer Q11"}]}]}
        # Simulate a modern Controller readback so client mutation tests reach
        # the V4.2 gate instead of failing the build-identity precondition.
        build = {key: hashlib.sha256(key.encode("ascii")).hexdigest() for key in (
            "service_sha256", "workflow_state_sha256", "v42_admission_sha256",
            "v42_plan_checks_sha256", "v42_gate_files_sha256")}
        self.view["controllerBuild"] = dict(build)
        self.view["sourceBuild"] = dict(build)
        scan = self.write("scan.pdf", b"scan fixture")
        sys.path.insert(0, str(V42_ROOT / "scripts"))
        from agent_collaboration import build_work_packages
        spec = {"package_id": "Q11", "assigned_role": "focused_legal_analysis", "objective": "synthetic fixture objective",
                "question_ids": ["Q11"], "input_sources": [str(self.run / "scan.pdf")], "scope_in": ["read"],
                "scope_out": [], "dependencies": [], "required_evidence": ["evidence"], "allowed_tools": ["read"],
                "acceptance_criteria": ["quality: quality requirement", "v42-question:Q11: answer Q11"], "deadline": "2026-12-01T00:00:00Z",
                "budget": {"time_budget_minutes": 5, "basis": "fixture"}, "output_path": "out/Q11.md"}
        professional = build_work_packages([spec])[0]
        prof_ref = self.jsonref("professional.json", professional)
        runtime_ref = self.jsonref("runtime.json", prepare_runtime_work_package(professional, view=self.view, task_id="Q11", run_dir=self.run))
        source = self.jsonref("source-manifest.json", {"run_id": "run-1", "plan_version": 1,
            "node_id": "SOURCE_LOCK", "attempt_id": "attempt-1", "lease_epoch": 1, "dispatch_id": "dispatch-1",
            "sources": [{"id": "question_scan", "sha256_python": scan["sha256"],
                         "sha256_powershell": scan["sha256"], "hash_match": True}]})
        execution = {"run_id": "run-1", "node_id": "SOURCE_LOCK", "attempt_id": "attempt-1",
                     "lease_epoch": 1, "dispatch_id": "dispatch-1", "agent_id": "/root/source",
                     "execution_backend": "NATIVE_AGENT", "thread_id": None, "turn_id": None}
        self.view["nodes"].append({"id": "SOURCE_LOCK", "status": "completed", "dependsOn": [],
            "attemptId": "attempt-1", "leaseEpoch": 1, "dispatchId": "dispatch-1",
            "agentId": "/root/source", "executionBackend": "NATIVE_AGENT",
            "acceptance": {"passed": True, "execution_identity": execution},
            "reviewReceipts": [{**execution, "decision": "ACCEPTED", "reviewer_id": "/root",
                                "evidence": ["note:source-manifest-sha256:" + source["sha256"]]}],
            "output": [str(self.run / "source-manifest.json")]})
        article = self.write("article.txt", b"article fixture")
        question = "什么是财产损害？阅读指定论文"
        contract = {"question_id": "Q11", "original_question": question,
                    "explicit_subquestions": ["什么是财产损害"]}
        child = self.jsonref("child-preflight.json", {"result": {"contract": contract,
                              "registry_load_receipt": self.current_registry}})
        materials = [{"question_id": "Q11", "required_material": "指定论文", "source_path": article["path"],
                      "source_sha256": article["sha256"]}]
        manifest = self.jsonref("readings.json", {"materials": materials})
        self.gate = {"schema": "v42_dispatch_gate.v1", "run_id": "run-1", "plan_version": 1,
                     "plan_sha256": "a" * 64, "controller_revision": 3, "task_id": "Q11",
                     "evidence_types": ["argument", "law", "textbook", "case"], "evidence": {
                         "question_scan": scan,
                         "preflight": self.jsonref("preflight.json", {"run_id": "run-1", "plan_version": 1,
                             "question_ids": ["Q11"], "reading_inputs_ready": True, "reading_input_blockers": [],
                             "questions": [{"question_id": "Q11", "contract": contract,
                                            "preflight_path": child["path"], "preflight_sha256": child["sha256"]}],
                             "required_reading_manifest": {**manifest, "materials": materials}}),
                         "scan_alignment": self.jsonref("alignment.json", {"run_id": "run-1",
                             "question_scan_sha256": scan["sha256"], "items": [{"question_id": "Q11",
                             "exact_original_question_match": True, "subquestion_alignment": "MATCH",
                             "source_map_question": question, "source_subquestions": ["什么是财产损害"],
                             "reviewer_id": "independent-reviewer", "transcriber_id": "source-transcriber"}]}),
                         "registry_receipt": self.jsonref("registry.json", {"run_id": "run-1", "plan_version": 1,
                                                                            "receipt": self.current_registry}),
                         "work_package": self.jsonref("work-package.json", {"run_id": "run-1", "plan_version": 1,
                             "task_id": "Q11", "source_lock_task_id": "SOURCE_LOCK",
                             "question_ids": ["Q11"], "criterion_ids": ["quality", "v42-question:Q11"], "professional_package": prof_ref, "runtime_package": runtime_ref,
                             "required_evidence_by_question": {"Q11": ["argument", "law", "textbook", "case"]}}),
                         "source_manifest": source}}
        self.path = self.run / "gate.json"

    def write(self, name, raw):
        (self.run / name).write_bytes(raw)
        return {"path": name, "sha256": hashlib.sha256(raw).hexdigest()}

    def jsonref(self, name, data):
        return self.write(name, json.dumps(data).encode())

    def check(self):
        self.path.write_text(json.dumps(self.gate), encoding="utf-8")
        return validate_dispatch_gate(self.run, self.path, self.view, "Q11")

    def test_valid_scoped_evidence(self):
        receipt = self.check()
        self.assertEqual(receipt["task_id"], "Q11")
        self.assertEqual(receipt["runtime_package"]["sha256"], hashlib.sha256((self.run / "runtime.json").read_bytes()).hexdigest())
        completion = receipt["completion_contract"]
        self.assertEqual(completion["question_ids"], ["Q11"])
        self.assertEqual(completion["minimum_law_sources"], 1)
        self.assertEqual(completion["schema"], "v42_completion_requirements.v2")
        self.assertIn("candidate_review_sha256", completion["review_handoff_requirements"]["not_found"])
        self.assertEqual(len(completion["basic_textbooks"]), 2)
        self.assertIn("search_terms", completion["textbook_search_requirements"]["fields"])
        self.assertEqual(len(completion["law_verification_requirements"]["checks"]), 5)
        self.assertIn("bibliography_checks", completion["required_evidence_lists"])
        self.assertIn("textbook_basis for each basic and assigned supplemental book",
                      completion["argument_link_requirements"]["per_unit"])
        self.assertEqual(completion["readiness"], "NOT_VERIFIED")

    def test_born_digital_source_requires_original_and_independent_lock(self):
        refs = self.gate["evidence"]
        align = json.loads((self.run / refs.pop("scan_alignment")["path"]).read_text(encoding="utf-8"))
        refs.pop("question_scan")
        source = self.jsonref("original-digital.json", {"questions": [
            {"question_id": "Q11", "question_text": "什么是财产损害？阅读指定论文"}]})
        align["question_source_sha256"] = source["sha256"]
        refs["question_source"] = source
        refs["source_alignment"] = self.jsonref("digital-alignment.json", align)
        manifest_path = self.run / refs["source_manifest"]["path"]
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["question_source_kind"] = "born_digital"
        manifest["sources"] = [{"id": "question_source", "sha256_python": source["sha256"],
                                "sha256_powershell": source["sha256"], "hash_match": True}]
        refs["source_manifest"] = self.jsonref("source-manifest.json", manifest)
        source_node = next(n for n in self.view["nodes"] if n["id"] == "SOURCE_LOCK")
        source_node["reviewReceipts"][0]["evidence"] = ["note:source-manifest-sha256:" + refs["source_manifest"]["sha256"]]
        self.assertEqual(self.check()["task_id"], "Q11")
        manifest.pop("question_source_kind")
        refs["source_manifest"] = self.jsonref("source-manifest.json", manifest)
        source_node["reviewReceipts"][0]["evidence"] = ["note:source-manifest-sha256:" + refs["source_manifest"]["sha256"]]
        with self.assertRaisesRegex(DispatchGateError, "explicitly marked born_digital"):
            self.check()
        manifest["question_source_kind"] = "born_digital"
        refs["source_manifest"] = self.jsonref("source-manifest.json", manifest)
        source_node["reviewReceipts"][0]["evidence"] = []
        with self.assertRaisesRegex(DispatchGateError, "not bound to an accepted independent review"):
            self.check()
        source_node["reviewReceipts"][0]["evidence"] = ["note:source-manifest-sha256:" + refs["source_manifest"]["sha256"]]
        bad = self.jsonref("different-digital.json", {"questions": [
            {"question_id": "Q11", "question_text": "不同题目"}]})
        refs["question_source"] = bad
        align["question_source_sha256"] = bad["sha256"]
        refs["source_alignment"] = self.jsonref("digital-alignment.json", align)
        manifest["sources"][0].update(sha256_python=bad["sha256"], sha256_powershell=bad["sha256"])
        refs["source_manifest"] = self.jsonref("source-manifest.json", manifest)
        source_node["reviewReceipts"][0]["evidence"] = ["note:source-manifest-sha256:" + refs["source_manifest"]["sha256"]]
        with self.assertRaisesRegex(DispatchGateError, "digital source does not match"):
            self.check()

    def test_real_v42_preflight_file_has_unwrapped_result(self):
        preflight_path = self.run / "preflight.json"
        preflight = json.loads(preflight_path.read_text(encoding="utf-8"))
        child_path = self.run / "child-preflight.json"
        child = json.loads(child_path.read_text(encoding="utf-8"))["result"]
        child_ref = self.jsonref("child-preflight.json", child)
        preflight["questions"][0]["preflight_sha256"] = child_ref["sha256"]
        self.gate["evidence"]["preflight"] = self.jsonref("preflight.json", preflight)
        self.assertEqual(self.check()["task_id"], "Q11")

    def test_real_v42_dispatch_preflight_is_consumed_by_gate(self):
        v42 = V42_ROOT
        questions = self.run / "questions.json"
        questions.write_text(json.dumps({"questions": [{"question_id": "Q11", "question_text": "什么是测试问题？"},
                                                       {"question_id": "Q12", "question_text": "本案是否构成测试情形？"}]},
                                        ensure_ascii=True), encoding="utf-8")
        out = self.run / "actual-preflight"
        proc = subprocess.run([sys.executable, "-B", str(v42 / "scripts/workflow_entry.py"),
                               "--question-set-file", str(questions), "--dispatch-preflight", "--output-dir", str(out),
                               "--run-id", "run-1", "--plan-version", "1"],
                              cwd=str(v42), capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        aggregate = json.loads((out / "task-preflight.json").read_text(encoding="utf-8"))
        child = json.loads(Path(aggregate["questions"][0]["preflight_path"]).read_text(encoding="utf-8"))
        record = child["registry_load_receipt"]
        self.gate["evidence"]["preflight"] = self.write("actual-aggregate.json", (out / "task-preflight.json").read_bytes())
        self.gate["evidence"]["registry_receipt"] = self.jsonref("registry.json", {"run_id": "run-1", "plan_version": 1, "receipt": record})
        alignment = json.loads((self.run / "alignment.json").read_text(encoding="utf-8"))
        alignment["items"][0]["source_map_question"] = child["contract"]["original_question"]
        alignment["items"][0]["source_subquestions"] = child["contract"]["explicit_subquestions"]
        case = aggregate["questions"][1]["contract"]
        alignment["items"].append({"question_id": "Q12", "exact_original_question_match": True,
                                   "subquestion_alignment": "MATCH", "source_map_question": case["original_question"],
                                   "source_subquestions": case["explicit_subquestions"],
                                   "reviewer_id": "reviewer", "transcriber_id": "transcriber"})
        self.gate["evidence"]["scan_alignment"] = self.jsonref("alignment.json", alignment)
        with patch("v42_dispatch_gate._load_current_authorities", side_effect=_load_current_authorities):
            self.assertEqual(self.check()["task_id"], "Q11")
            case_child_path = Path(aggregate["questions"][1]["preflight_path"])
            case_child = json.loads(case_child_path.read_text(encoding="utf-8"))
            fake_ref = self.write("fake-case.md", b"not the registered module")
            altered = json.loads(json.dumps(case_child))
            module = altered["registry_load_receipt"]["module_states"]["case_analysis"]
            old_path = module["path"]
            module.update(path=str(self.run / fake_ref["path"]), sha256=fake_ref["sha256"])
            entry = next(item for item in altered["registry_load_receipt"]["loaded_file_receipts"] if item["path"] == old_path)
            entry.update(path=module["path"], sha256=module["sha256"])
            case_child_path.write_text(json.dumps(altered, ensure_ascii=False), encoding="utf-8")
            aggregate["questions"][1]["preflight_sha256"] = hashlib.sha256(case_child_path.read_bytes()).hexdigest()
            self.gate["evidence"]["preflight"] = self.jsonref("actual-aggregate.json", aggregate)
            with self.assertRaisesRegex(DispatchGateError, "case-analysis module not loaded"):
                self.check()
            case_child["registry_load_receipt"]["module_states"]["case_analysis"]["status"] = "not_applicable"
            case_child_path.write_text(json.dumps(case_child, ensure_ascii=False), encoding="utf-8")
            aggregate["questions"][1]["preflight_sha256"] = hashlib.sha256(case_child_path.read_bytes()).hexdigest()
            self.gate["evidence"]["preflight"] = self.jsonref("actual-aggregate.json", aggregate)
            with self.assertRaisesRegex(DispatchGateError, "case-analysis module not loaded"):
                self.check()

    def test_run_relative_source_output_matches_controller_semantics(self):
        self.view["nodes"][1]["output"] = ["source-manifest.json"]
        self.assertEqual(self.check()["task_id"], "Q11")

    def test_conditional_authority_receipt_must_still_match_live_file(self):
        extra = self.write("conditional.md", b"original")
        recorded = dict(self.current_registry, loaded_file_receipts=[{"file_id": "OPTIONAL", "path": str(self.run / extra["path"]),
                                                                      "sha256": extra["sha256"], "status": "passed"}])
        self.gate["evidence"]["registry_receipt"] = self.jsonref("registry.json", {"run_id": "run-1", "plan_version": 1, "receipt": recorded})
        child = json.loads((self.run / "child-preflight.json").read_text(encoding="utf-8"))
        child["result"]["registry_load_receipt"] = recorded
        child_ref = self.jsonref("child-preflight.json", child)
        preflight = json.loads((self.run / "preflight.json").read_text(encoding="utf-8"))
        preflight["questions"][0]["preflight_sha256"] = child_ref["sha256"]
        self.gate["evidence"]["preflight"] = self.jsonref("preflight.json", preflight)
        self.assertEqual(self.check()["task_id"], "Q11")
        (self.run / extra["path"]).write_bytes(b"changed")
        with self.assertRaisesRegex(DispatchGateError, "authority changed"):
            self.check()

    def test_source_lock_requires_nonempty_attempt_identity(self):
        node = self.view["nodes"][1]
        original = json.loads((self.run / "source-manifest.json").read_text(encoding="utf-8"))
        for field, key, invalid in (("attemptId", "attempt_id", None), ("dispatchId", "dispatch_id", ""),
                                    ("leaseEpoch", "lease_epoch", 0), ("leaseEpoch", "lease_epoch", True)):
            old = node[field]
            node[field] = invalid
            node["acceptance"]["execution_identity"][key] = invalid
            node["reviewReceipts"][0][key] = invalid
            manifest = dict(original, **{key: invalid})
            reference = self.jsonref("source-manifest.json", manifest)
            self.gate["evidence"]["source_manifest"] = reference
            node["reviewReceipts"][0]["evidence"] = ["note:source-manifest-sha256:" + reference["sha256"]]
            with self.subTest(field=field, invalid=invalid), self.assertRaises(DispatchGateError):
                self.check()
            node[field] = old
            node["acceptance"]["execution_identity"][key] = old
            node["reviewReceipts"][0][key] = old

    def test_gate_creator_is_exclusive_and_removes_invalid_output(self):
        inputs = {key: self.run / row["path"] for key, row in self.gate["evidence"].items()}
        created = self.run / "created.json"
        self.assertEqual(create_dispatch_gate(self.run, created, self.view, "Q11", inputs)["task_id"], "Q11")
        original = created.read_bytes()
        with self.assertRaises(FileExistsError):
            create_dispatch_gate(self.run, created, self.view, "Q11", inputs)
        self.assertEqual(created.read_bytes(), original)
        self.view["approval"]["status"] = "pending"
        invalid = self.run / "invalid.json"
        with self.assertRaises(DispatchGateError):
            create_dispatch_gate(self.run, invalid, self.view, "Q11", inputs)
        self.assertFalse(invalid.exists())

    def test_changed_scan_or_stale_view_fails(self):
        (self.run / "scan.pdf").write_bytes(b"changed")
        with self.assertRaises(DispatchGateError): self.check()
        self.view["revision"] = 4
        with self.assertRaises(DispatchGateError): self.check()

    def test_missing_reading_and_unapproved_plan_fail(self):
        self.gate["evidence"]["preflight"] = self.jsonref("preflight.json", {"run_id": "run-1", "plan_version": 1,
            "question_ids": ["Q11"], "reading_inputs_ready": False, "reading_input_blockers": [{"question_id": "Q11"}]})
        with self.assertRaises(DispatchGateError): self.check()
        self.view["approval"]["status"] = "pending"
        with self.assertRaises(DispatchGateError): self.check()

    def test_unaligned_or_missing_evidence_fails(self):
        self.gate["evidence"].pop("scan_alignment")
        with self.assertRaises(DispatchGateError): self.check()

    def test_true_status_cannot_replace_missing_reading_or_current_registry(self):
        (self.run / "article.txt").unlink()
        with self.assertRaises((DispatchGateError, OSError)): self.check()
        self.write("article.txt", b"article fixture")
        self.current_registry["registry_sha256"] = "changed"
        with self.assertRaises(DispatchGateError): self.check()

    def test_match_flag_cannot_hide_original_or_subquestion_mismatch(self):
        path = self.run / "alignment.json"
        item = json.loads(path.read_text())
        item["items"][0]["source_map_question"] = "不同题目"
        self.gate["evidence"]["scan_alignment"] = self.jsonref("alignment.json", item)
        with self.assertRaisesRegex(DispatchGateError, "original question mismatch"): self.check()
        item["items"][0]["source_map_question"] = "什么是财产损害？阅读指定论文"
        item["items"][0]["source_subquestions"] = ["另一个小问"]
        self.gate["evidence"]["scan_alignment"] = self.jsonref("alignment.json", item)
        with self.assertRaisesRegex(DispatchGateError, "subquestion mapping incomplete"): self.check()

    def test_ready_flag_cannot_hide_missing_q11_reading(self):
        path = self.run / "preflight.json"
        preflight = json.loads(path.read_text())
        empty = self.jsonref("readings.json", {"materials": []})
        preflight["required_reading_manifest"] = {**empty, "materials": []}
        self.gate["evidence"]["preflight"] = self.jsonref("preflight.json", preflight)
        with self.assertRaisesRegex(DispatchGateError, "required reading missing"): self.check()

    def test_package_must_cover_each_question_and_controller_criteria(self):
        path = self.run / "work-package.json"
        package = json.loads(path.read_text())
        package["required_evidence_by_question"]["Q11"].remove("textbook")
        self.gate["evidence"]["work_package"] = self.jsonref("work-package.json", package)
        with self.assertRaisesRegex(DispatchGateError, "per-question evidence"): self.check()
        package["required_evidence_by_question"]["Q11"].append("textbook")
        package["criterion_ids"] = ["other"]
        self.gate["evidence"]["work_package"] = self.jsonref("work-package.json", package)
        with self.assertRaisesRegex(DispatchGateError, "acceptance criteria mismatch"): self.check()

    def test_runtime_package_tampering_blocks_claim(self):
        package = json.loads((self.run / "work-package.json").read_text(encoding="utf-8"))
        runtime = json.loads((self.run / "runtime.json").read_text(encoding="utf-8"))
        runtime["objective"] = "tampered objective"
        package["runtime_package"] = self.jsonref("runtime.json", runtime)
        self.gate["evidence"]["work_package"] = self.jsonref("work-package.json", package)
        with self.assertRaisesRegex(DispatchGateError, "runtime work package differs"):
            self.check()

    def test_runtime_packet_cannot_omit_approved_criterion(self):
        package = json.loads((self.run / "work-package.json").read_text(encoding="utf-8"))
        professional = json.loads((self.run / "professional.json").read_text(encoding="utf-8"))
        professional["acceptance_criteria"] = ["quality"]
        package["professional_package"] = self.jsonref("professional.json", professional)
        runtime = prepare_runtime_work_package(professional, view=self.view, task_id="Q11", run_dir=self.run)
        package["runtime_package"] = self.jsonref("runtime.json", runtime)
        self.gate["evidence"]["work_package"] = self.jsonref("work-package.json", package)
        with self.assertRaisesRegex(DispatchGateError, "omits approved criterion"):
            self.check()

    def test_runtime_packet_cannot_omit_approved_criterion_description(self):
        self.view["nodes"][0]["acceptanceCriteria"][0]["description"] = "mandatory detail"
        with self.assertRaisesRegex(DispatchGateError, "omits approved criterion: quality"):
            self.check()

    def test_plan_criterion_without_description_blocks_claim(self):
        self.view["nodes"][0]["acceptanceCriteria"][0].pop("description")
        with self.assertRaisesRegex(DispatchGateError, "omits approved criterion: quality"):
            self.check()

    def test_missing_or_changed_professional_package_blocks_claim(self):
        package = json.loads((self.run / "work-package.json").read_text(encoding="utf-8"))
        original = package.pop("professional_package")
        self.gate["evidence"]["work_package"] = self.jsonref("work-package.json", package)
        with self.assertRaises(DispatchGateError):
            self.check()
        package["professional_package"] = original
        self.gate["evidence"]["work_package"] = self.jsonref("work-package.json", package)
        (self.run / "professional.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(DispatchGateError, "SHA-256 mismatch"):
            self.check()

    def test_q10_partial_blocks_q10_but_not_q11(self):
        preflight = {"reading_inputs_ready": False,
                     "reading_input_blockers": [{"question_id": "Q10", "reason": "指定专著未提供"}]}
        _validate_reading_scope(preflight, ["Q10", "Q11"], ["Q11"])
        with self.assertRaisesRegex(DispatchGateError, "Q10"):
            _validate_reading_scope(preflight, ["Q10", "Q11"], ["Q10"])
        preflight["reading_inputs_ready"] = True
        with self.assertRaisesRegex(DispatchGateError, "inconsistent"):
            _validate_reading_scope(preflight, ["Q10", "Q11"], ["Q11"])

    def test_source_lock_must_be_accepted_and_same_attempt(self):
        source = self.view["nodes"][1]
        source["status"] = "blocked"
        with self.assertRaisesRegex(DispatchGateError, "accepted dependency"): self.check()
        source["status"] = "completed"
        source["attemptId"] = "different-attempt"
        with self.assertRaisesRegex(DispatchGateError, "attempt identity mismatch"): self.check()

    def test_rehashed_source_manifest_must_match_accepted_review(self):
        source = json.loads((self.run / "source-manifest.json").read_text())
        source["unreviewed_change"] = "modified after acceptance"
        self.gate["evidence"]["source_manifest"] = self.jsonref("source-manifest.json", source)
        with self.assertRaisesRegex(DispatchGateError, "digest not bound"): self.check()

    def test_approved_plan_question_coverage_cannot_be_narrowed(self):
        self.view["nodes"][0]["acceptanceCriteria"].append({"criterion_id": "v42-question:Q12"})
        package = json.loads((self.run / "work-package.json").read_text())
        package["criterion_ids"].append("v42-question:Q12")
        self.gate["evidence"]["work_package"] = self.jsonref("work-package.json", package)
        with self.assertRaisesRegex(DispatchGateError, "questions differ from approved plan"): self.check()

    def test_both_claim_paths_stop_before_post_or_new_command(self):
        saved = self.run / "saved.json"
        saved.write_text(json.dumps({"schema_version": 1, "run_id": "run-1", "plan_version": 1,
            "expected_revision": 3, "command_id": "saved-1", "task_id": "Q11", "action": "claim", "data": {}}))
        base = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                "--run-dir", str(self.run)]
        for tail in (["--action", "claim", "--task-id", "Q11"], ["--command-file", str(saved)]):
            calls = []
            def fake_request(url, token, path, body=None):
                calls.append(path)
                if path == "/view": return self.view
                raise AssertionError("claim must not be sent")
            with self.subTest(tail=tail), patch.object(sys, "argv", base + tail), \
                    patch.object(controller_client, "request", side_effect=fake_request), redirect_stderr(StringIO()):
                self.assertEqual(controller_client.main(), 2)
            self.assertEqual(calls, ["/view"])
            self.assertFalse((self.run / "commands").exists())

    def test_v42_question_criterion_requires_gate_even_with_wrong_stage(self):
        self.view["nodes"][0]["stage"] = "parallel_case_analysis"
        with self.assertRaisesRegex(ValueError, "requires --v42-dispatch-gate"):
            controller_client.enforce_v42_claim(self.view, self.run, "Q11", "")

    def test_both_claim_paths_send_after_valid_gate(self):
        self.check()
        saved = self.run / "saved.json"
        saved.write_text(json.dumps({"schema_version": 1, "run_id": "run-1", "plan_version": 1,
            "expected_revision": 3, "command_id": "saved-1", "task_id": "Q11", "action": "claim", "data": {}}))
        base = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                "--run-dir", str(self.run), "--v42-dispatch-gate", str(self.path)]
        for tail in (["--action", "claim", "--task-id", "Q11"], ["--command-file", str(saved)]):
            calls = []
            output = StringIO()
            def fake_request(url, token, path, body=None):
                calls.append(path)
                if path == "/view":
                    return self.view if calls.count("/view") == 1 else {**self.view, "revision": 4, "nodes": [dict(self.view["nodes"][0], attemptId="a", dispatchId="d", leaseEpoch=1), self.view["nodes"][1]]}
                return {"run_id": "run-1", "task_id": "Q11", "revision": 4, "attempt_id": "a", "dispatch_id": "d", "lease_epoch": 1}
            with self.subTest(tail=tail), patch.object(sys, "argv", base + tail), \
                    patch.object(controller_client, "request", side_effect=fake_request), \
                    redirect_stdout(output), redirect_stderr(StringIO()):
                self.assertEqual(controller_client.main(), 0)
            self.assertEqual(calls, ["/view", "/command", "/view"])
            receipt = json.loads(output.getvalue())
            self.assertEqual(receipt["v42_dispatch_gate"]["runtime_package"]["sha256"],
                             hashlib.sha256((self.run / "runtime.json").read_bytes()).hexdigest())

    def test_advanced_revision_allows_only_exact_saved_replay(self):
        saved = self.run / "saved.json"
        original = {"schema_version": 1, "run_id": "run-1", "plan_version": 1, "expected_revision": 3,
                    "command_id": "saved-1", "task_id": "Q11", "action": "claim", "data": {}}
        saved.write_text(json.dumps(original))
        self.view["revision"] = 4
        self.view["nodes"][0]["status"] = "running"
        calls = []
        def fake_request(url, token, path, body=None):
            calls.append((path, body))
            return self.view if path == "/view" else {"run_id": "run-1", "task_id": "Q11", "revision": 4, "attempt_id": "a", "dispatch_id": "d", "lease_epoch": 1, "prior_receipt": True}
        self.view["nodes"][0].update(attemptId="a", dispatchId="d", leaseEpoch=1)
        argv = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                "--run-dir", str(self.run), "--command-file", str(saved)]
        output = StringIO()
        with patch.object(sys, "argv", argv), patch.object(controller_client, "request", side_effect=fake_request), \
                redirect_stdout(output), redirect_stderr(StringIO()):
            self.assertEqual(controller_client.main(), 2)
        self.assertEqual(calls[1], ("/command", original))
        receipt = json.loads(output.getvalue())
        self.assertTrue(receipt["claim_replay_only"])
        self.assertTrue(receipt["accepted_view"])
        self.assertEqual(receipt["gate_recovery"], "NOT_VERIFIED")
        # Even a saved preflight row for the exact command cannot authorize a
        # different run. A correctly bound row restores the prior preflight.
        history = self.run / "controller-client-receipts.jsonl"
        preflight = {"kind": "v42_claim_preflight", "command_sha256": controller_client._command_digest(original),
                     "gate": {"run_id": "other", "task_id": "Q11", "plan_version": 1, "gate_sha256": "a" * 64}}
        with history.open("a", encoding="utf-8") as f:
            f.write(json.dumps(preflight) + "\n")
        with patch.object(sys, "argv", argv), patch.object(controller_client, "request", side_effect=fake_request), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(controller_client.main(), 2)
        rows = [json.loads(line) for line in history.read_text(encoding="utf-8").splitlines()]
        rows = [row for row in rows if row.get("kind") != "v42_claim_preflight"]
        preflight["gate"]["run_id"] = "run-1"
        rows.append(preflight)
        history.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
        with patch.object(sys, "argv", argv), patch.object(controller_client, "request", side_effect=fake_request), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(controller_client.main(), 0)


if __name__ == "__main__": unittest.main()
