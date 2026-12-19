from __future__ import annotations

import copy
import hashlib
import http.client
import json
import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "controller"))
import service


def plan_fixture(*, answer_depends_on_source: bool = True) -> dict:
    checks = service.v42_admission._checks
    doc_contract = {
        "schema": "v42_document_contract.v2",
        "required_blocks": ["bookbox", "statute"],
        "prebuild_review_sections": sorted(checks.PREBUILD_REVIEW_SECTIONS),
        "gate_phase": "prebuild_before_review_complete",
        "recovery_policy": checks.DOCUMENT_RECOVERY_POLICY,
    }
    return {
        "objective": "Synthetic V4.2 server admission test",
        "limits": {"max_parallel_tasks": 1, "max_attempts_per_task": 2},
        "tasks": [
            {"task_id": "SOURCE", "title": "Source lock", "stage": "v42_source_lock",
             "depends_on": [], "acceptance_criteria": [
                 {"criterion_id": "source-lock", "description": "fixture", "required": True}]},
            {"task_id": "ANSWER", "title": "Answer", "stage": "v42_answer",
             "depends_on": ["SOURCE"] if answer_depends_on_source else [], "acceptance_criteria": [
                 {"criterion_id": "v42-question:SAMPLE", "description": "fixture", "required": True},
                 {"criterion_id": "answer-evidence-complete", "description": "fixture", "required": True}]},
            {"task_id": "REVIEW", "title": "Diagnostic review", "stage": "v42_answer_review",
             "depends_on": ["ANSWER"], "acceptance_criteria": [
                 {"criterion_id": "review-integrity", "description": "fixture", "required": True},
                 {"criterion_id": checks.DIAGNOSTIC_REVIEW_CRITERION,
                  "description": json.dumps(checks.DIAGNOSTIC_REVIEW_POLICY, separators=(",", ":")), "required": True}]},
            {"task_id": "REVISION", "title": "Bounded answer rework", "stage": "v42_answer_revision",
             "depends_on": ["REVIEW"], "acceptance_criteria": [
                 {"criterion_id": "v42-question:SAMPLE", "description": "fixture", "required": True},
                 {"criterion_id": "answer-evidence-complete", "description": "fixture", "required": True},
                 {"criterion_id": checks.REVISION_POLICY_CRITERION,
                  "description": json.dumps(checks.REVISION_POLICY, separators=(",", ":")), "required": True}]},
            {"task_id": "FINAL_REVIEW", "title": "Final review", "stage": "v42_version_review",
             "depends_on": ["REVISION"], "acceptance_criteria": [
                 {"criterion_id": "review-integrity", "description": "fixture", "required": True},
                 {"criterion_id": "prebuild-gate-pass", "description": "fixture", "required": True},
                 {"criterion_id": checks.VERSION_REVIEW_RECORD_CRITERION,
                  "description": json.dumps(checks.VERSION_REVIEW_RECORD_CONTRACT, separators=(",", ":")),
                  "required": True},
                 *[{"criterion_id": criterion, "description": "fixture", "required": True}
                   for criterion in sorted(checks.required_review_criteria())]]},
            {"task_id": "RECOVERY", "title": "Bounded recovery", "stage": "v42_answer_revision",
             "depends_on": ["FINAL_REVIEW"], "acceptance_criteria": [
                 {"criterion_id": "v42-question:SAMPLE", "description": "fixture", "required": True},
                 {"criterion_id": "answer-evidence-complete", "description": "fixture", "required": True},
                 {"criterion_id": checks.REVISION_POLICY_CRITERION,
                  "description": json.dumps(checks.REVISION_POLICY, separators=(",", ":")), "required": True}]},
            {"task_id": "RECHECK", "title": "Independent re-review", "stage": "v42_version_review",
             "depends_on": ["RECOVERY"], "acceptance_criteria": [
                 {"criterion_id": "review-integrity", "description": "fixture", "required": True},
                 {"criterion_id": "prebuild-gate-pass", "description": "fixture", "required": True},
                 {"criterion_id": checks.VERSION_REVIEW_RECORD_CRITERION,
                  "description": json.dumps(checks.VERSION_REVIEW_RECORD_CONTRACT, separators=(",", ":")), "required": True},
                 *[{"criterion_id": criterion, "description": "fixture", "required": True}
                   for criterion in sorted(checks.required_review_criteria())]]},
            {"task_id": "DOCX", "title": "DOCX", "stage": "v42_docx", "depends_on": ["RECHECK"],
             "acceptance_criteria": [
                 {"criterion_id": "document-integrity", "description": "fixture", "required": True},
                 {"criterion_id": "v42-document-contract:v2", "description": json.dumps(doc_contract), "required": True}]},
        ],
    }


def command(view: dict, action: str, data: dict, task_id: str | None = None) -> dict:
    return {"schema_version": 1, "command_id": str(uuid.uuid4()), "run_id": view["runId"],
            "plan_version": view["planVersion"], "task_id": task_id, "action": action,
            "expected_revision": view["revision"], "issued_at": "2026-11-15T00:00:00Z", "data": data}


class V42ServerAdmissionTests(unittest.TestCase):
    def test_controller_server_dispatches_argumentation_review_completion_gate(self):
        import v42_argumentation_review
        view = {"ok": True, "freshness": "confirmed_sync", "runId": "run", "nodes": [
            {"id": "ARG", "stage": "v42_argumentation_review", "status": "running"}]}
        expected = {"schema": "v42_argumentation_review_receipt.v1", "status": "PASSED"}
        with patch.object(v42_argumentation_review, "validate_argumentation_review_completion", return_value=expected) as gate:
            result = service.v42_admission.validate_completion_evidence(Path.cwd(), view, "ARG", {}, None)
        self.assertEqual(result, expected)
        gate.assert_called_once()

    def setUp(self):
        temp_root = ROOT / "test-tmp"
        temp_root.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="v42-server-admission-", dir=temp_root)
        self.root = Path(self.temp.name)
        self.controllers: list[service.Controller] = []

    def tearDown(self):
        for controller in self.controllers:
            controller.stop.set()
        self.temp.cleanup()

    def approved_controller_with_ready_answer(self, name: str) -> service.Controller:
        plan_path = self.root / f"{name}-plan.json"
        plan_path.write_text(json.dumps(plan_fixture()), encoding="utf-8")
        controller = service.Controller(self.root / name, f"{name}-token", plan_path=plan_path)
        self.controllers.append(controller)
        approval = controller.plan_approval()
        decision = {key: approval[key] for key in ("request_id", "run_id", "plan_version", "plan_sha256")}
        decision.update({"outcome": "approved", "comment": "synthetic admission integration test"})
        controller.submit_plan_decision(decision)
        controller.consume_plan_approval({key: decision[key] for key in (
            "request_id", "run_id", "plan_version", "plan_sha256")})

        view = controller.view()
        controller.submit(command(view, "claim", {}, "SOURCE"))
        view = controller.view()
        source_node = next(node for node in view["nodes"] if node["id"] == "SOURCE")
        identity = {
            "protocol_version": source_node["attemptProtocolVersion"],
            "run_id": view["runId"],
            "node_id": "SOURCE",
            "attempt_id": source_node["attemptId"],
            "lease_epoch": source_node["leaseEpoch"],
            "dispatch_id": source_node["dispatchId"],
            "agent_id": "/root/synthetic-source-agent",
            "execution_backend": "NATIVE_AGENT",
            "thread_id": None,
            "turn_id": None,
        }
        controller.submit(command(view, "agent-link", {"execution_identity": identity}, "SOURCE"))

        question_bytes = json.dumps({"questions": [{"question_id": "SAMPLE", "question_text": "synthetic question"}]}).encode()
        results_dir = self.root / name / "results"
        results_dir.mkdir(parents=True, exist_ok=True)
        question_path = results_dir / "question-source.json"
        question_path.write_bytes(question_bytes)
        question_hash = hashlib.sha256(question_bytes).hexdigest()
        manifest = {
            "run_id": view["runId"], "node_id": "SOURCE", "attempt_id": identity["attempt_id"],
            "lease_epoch": identity["lease_epoch"], "dispatch_id": identity["dispatch_id"],
            "plan_version": view["planVersion"], "question_source_kind": "born_digital",
            "sources": [{"id": "question_source", "path": "results/" + question_path.name, "hash_match": True,
                         "sha256_python": question_hash, "sha256_powershell": question_hash}],
        }
        manifest_bytes = json.dumps(manifest, ensure_ascii=False).encode()
        manifest_path = results_dir / "source-manifest.json"
        manifest_path.write_bytes(manifest_bytes)
        manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
        review_evidence = [f"note:source-manifest-sha256:{manifest_hash}"]
        view = controller.view()
        controller.submit(command(view, "review", {
            "execution_identity": identity, "reviewer_id": "/root/synthetic-source-reviewer",
            "decision": "ACCEPTED", "evidence": review_evidence,
        }, "SOURCE"))
        view = controller.view()
        source_result = {
            "task_id": "SOURCE",
            "artifact_paths": ["results/" + question_path.name, "results/" + manifest_path.name],
            "results": [{"criterion_id": "source-lock", "passed": True,
                         "evidence": [f"path:results/{manifest_path.name}"]}],
            "v42_source_manifest": {"path": "results/" + manifest_path.name, "sha256": manifest_hash},
        }
        controller.submit(command(view, "complete", {
            "execution_identity": identity, "result": source_result,
        }, "SOURCE"))
        self.assertEqual(next(node for node in controller.view()["nodes"] if node["id"] == "ANSWER")["status"], "ready")
        return controller

    def test_invalid_new_v42_plan_is_rejected_before_run_state_or_database(self):
        plan_path = self.root / "invalid-plan.json"
        plan_path.write_text(json.dumps(plan_fixture(answer_depends_on_source=False)), encoding="utf-8")
        run_dir = self.root / "invalid-run"
        with self.assertRaisesRegex(ValueError, "upstream v42_source_lock"):
            service.Controller(run_dir, "test-token", plan_path=plan_path)
        self.assertFalse((run_dir / "state.json").exists())
        self.assertFalse((run_dir / "controller-inbox.sqlite3").exists())

    def test_patch_admits_new_v2_recovery_branch_beside_unchanged_legacy_docx(self):
        checks = service.v42_admission._checks
        legacy = plan_fixture()
        legacy["tasks"] = [task for task in legacy["tasks"]
                           if task["task_id"] not in {"RECOVERY", "RECHECK"}]
        docx = next(task for task in legacy["tasks"] if task["task_id"] == "DOCX")
        docx["depends_on"] = ["FINAL_REVIEW"]
        marker = next(item for item in docx["acceptance_criteria"]
                      if item.get("criterion_id") == "v42-document-contract:v2")
        contract = json.loads(marker["description"])
        contract.pop("recovery_policy")
        contract["schema"] = "v42_document_contract.v1"
        marker["criterion_id"] = "v42-document-contract:v1"
        marker["description"] = json.dumps(contract, separators=(",", ":"))
        final_review = next(task for task in legacy["tasks"] if task["task_id"] == "FINAL_REVIEW")
        record = next(item for item in final_review["acceptance_criteria"]
                      if item.get("criterion_id") == checks.VERSION_REVIEW_RECORD_CRITERION)
        record["description"] = json.dumps(checks.LEGACY_VERSION_REVIEW_RECORD_CONTRACT, separators=(",", ":"))

        proposed = copy.deepcopy(legacy)
        recovery = plan_fixture()
        prefix = "V6_"
        for task in recovery["tasks"]:
            task["task_id"] = prefix + task["task_id"]
            task["depends_on"] = [prefix + dependency for dependency in task["depends_on"]]
        proposed["tasks"].extend(recovery["tasks"])
        view = {"ok": True, "freshness": "confirmed_sync", "nodes": [
            {"id": task["task_id"], "title": task["title"], "stage": task["stage"],
             "dependsOn": task["depends_on"], "acceptanceCriteria": task["acceptance_criteria"],
             "status": "waiting_dependencies"}
            for task in legacy["tasks"]
        ]}
        service.v42_admission.validate_plan_patch(proposed, view, legacy)

    def test_valid_v42_plan_is_accepted_by_server_admission(self):
        plan_path = self.root / "valid-plan.json"
        plan_path.write_text(json.dumps(plan_fixture()), encoding="utf-8")
        controller = service.Controller(self.root / "valid-run", "test-token", plan_path=plan_path)
        self.controllers.append(controller)
        self.assertEqual([node["id"] for node in controller.view()["nodes"]],
                         ["SOURCE", "ANSWER", "REVIEW", "REVISION", "FINAL_REVIEW", "RECOVERY", "RECHECK", "DOCX"])
        self.assertEqual(controller.plan_approval()["status"], "pending")

    def test_unknown_source_reconcile_requires_terminal_and_manifest_review(self):
        plan_path = self.root / "source-reconcile-plan.json"
        plan_path.write_text(json.dumps(plan_fixture()), encoding="utf-8")
        controller = service.Controller(self.root / "source-reconcile-run", "source-reconcile-token", plan_path=plan_path)
        self.controllers.append(controller)
        approval = controller.plan_approval()
        decision = {key: approval[key] for key in ("request_id", "run_id", "plan_version", "plan_sha256")}
        decision.update({"outcome": "approved", "comment": "synthetic recovery integration test"})
        controller.submit_plan_decision(decision)
        controller.consume_plan_approval({key: decision[key] for key in (
            "request_id", "run_id", "plan_version", "plan_sha256")})

        view = controller.view()
        controller.submit(command(view, "claim", {}, "SOURCE"))
        view = controller.view()
        node = next(item for item in view["nodes"] if item["id"] == "SOURCE")
        identity = {"protocol_version": node["attemptProtocolVersion"], "run_id": view["runId"],
                    "node_id": "SOURCE", "attempt_id": node["attemptId"], "lease_epoch": node["leaseEpoch"],
                    "dispatch_id": node["dispatchId"], "agent_id": "/root/synthetic-terminal-source-agent",
                    "execution_backend": "NATIVE_AGENT", "thread_id": None, "turn_id": None}
        controller.submit(command(view, "agent-link", {"execution_identity": identity}, "SOURCE"))

        run_dir = self.root / "source-reconcile-run"
        results_dir = run_dir / "results"
        results_dir.mkdir(parents=True, exist_ok=True)
        question_path = results_dir / "question-source.json"
        question_bytes = json.dumps({"questions": [{"question_id": "SAMPLE", "question_text": "synthetic question"}]}).encode()
        question_path.write_bytes(question_bytes)
        question_hash = hashlib.sha256(question_bytes).hexdigest()
        manifest = {"run_id": view["runId"], "node_id": "SOURCE", "attempt_id": identity["attempt_id"],
                    "lease_epoch": identity["lease_epoch"], "dispatch_id": identity["dispatch_id"],
                    "plan_version": view["planVersion"], "question_source_kind": "born_digital",
                    "sources": [{"id": "question_source", "path": "results/question-source.json", "hash_match": True,
                                 "sha256_python": question_hash, "sha256_powershell": question_hash}]}
        manifest_path = results_dir / "source-manifest.json"
        manifest_bytes = json.dumps(manifest, ensure_ascii=False).encode()
        manifest_path.write_bytes(manifest_bytes)
        manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
        view = controller.view()
        controller.submit(command(view, "review", {
            "execution_identity": identity, "reviewer_id": "/root/synthetic-independent-reviewer",
            "decision": "ACCEPTED", "evidence": ["note:source-manifest-sha256:" + manifest_hash],
        }, "SOURCE"))

        view = controller.view()
        controller.submit(command(view, "resume", {}, None))
        view = controller.view()
        self.assertEqual(next(item for item in view["nodes"] if item["id"] == "SOURCE")["status"], "unknown")
        result = {"task_id": "SOURCE", "run_id": view["runId"],
                  "artifact_paths": ["results/question-source.json", "results/source-manifest.json"],
                  "v42_source_manifest": {"path": "results/source-manifest.json", "sha256": manifest_hash},
                  "results": [{"criterion_id": "source-lock", "passed": True,
                               "evidence": ["path:results/source-manifest.json"]}]}
        terminal = ["native-agent-thread:synthetic-thread status=completed",
                    "native-agent-turn:synthetic-turn status=completed"]
        with self.assertRaisesRegex(RuntimeError, "native terminal evidence"):
            controller.submit(command(view, "reconcile", {
                "result": result, "execution_identity": identity,
            }, "SOURCE"))

        view = controller.view()
        controller.submit(command(view, "reconcile", {
            "reason": "verified original native terminal and accepted source manifest",
            "result": result, "execution_identity": identity, "termination_evidence": terminal,
        }, "SOURCE"))
        view = controller.view()
        self.assertEqual(next(item for item in view["nodes"] if item["id"] == "SOURCE")["status"], "completed")
        self.assertEqual(next(item for item in view["nodes"] if item["id"] == "ANSWER")["status"], "ready")
        state = service.helper.read_state(controller.state_path)
        completion = next(event for event in reversed(state["execution_log"])
                          if event.get("action") == "reconcile_complete")
        self.assertTrue(any("native-terminal:" in item for item in completion.get("evidence", [])))

    def test_terminal_reconcile_remains_restricted_to_source_lock(self):
        view = {"ok": True, "freshness": "confirmed_sync", "revision": 1,
                "nodes": [{"id": "ANSWER", "stage": "v42_answer", "status": "unknown"}]}
        with self.assertRaisesRegex(ValueError, "only enabled for V4.2 source-lock"):
            service.v42_admission.validate_completion_evidence(
                self.root, view, "ANSWER", {}, None, allow_source_reconcile=True)

    def test_completion_resolves_acceptance_evidence_from_run_root(self):
        controller = self.approved_controller_with_ready_answer("run-relative-evidence")
        state = service.helper.read_state(controller.state_path)
        source = next(task for task in state["tasks"] if task["task_id"] == "SOURCE")
        self.assertEqual(source["status"], "已完成")
        self.assertEqual(source["acceptance_result"]["results"][0]["evidence"],
                         ["path:results/source-manifest.json"])

    def test_v42_claim_preflight_requires_run_bound_gate_reference(self):
        view = {"ok": True, "freshness": "confirmed_sync", "runId": "fixture-run", "planVersion": 1,
                "revision": 4, "approval": {"status": "consumed", "run_id": "fixture-run",
                "plan_version": 1, "plan_sha256": "a" * 64},
                "nodes": [{"id": "ANSWER", "stage": "v42_answer", "status": "ready",
                           "acceptanceCriteria": [{"criterion_id": "v42-question:SAMPLE"}]}]}
        with self.assertRaisesRegex(ValueError, "V4.2 dispatch gate must be a run-local"):
            service.v42_admission.validate_claim_evidence(self.root, view, "ANSWER", None)
        gate_file = self.root / "dispatch-gate.json"
        gate_file.write_text("{}", encoding="utf-8")
        wrong_hash = {"path": gate_file.name, "sha256": "0" * 64}
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            service.v42_admission.validate_claim_evidence(self.root, view, "ANSWER", wrong_hash)

    def test_v42_claim_preflight_accepts_valid_run_bound_gate_reference(self):
        from test_v42_dispatch_gate import DispatchGateTests

        if getattr(DispatchGateTests, '__unittest_skip__', False):
            self.skipTest(DispatchGateTests.__unittest_skip_why__)
        gate_case = DispatchGateTests()
        gate_case.setUp()
        self.addCleanup(gate_case.doCleanups)
        self.addCleanup(gate_case.tearDown)

        expected = gate_case.check()
        reference = {
            "path": gate_case.path.name,
            "sha256": hashlib.sha256(gate_case.path.read_bytes()).hexdigest(),
        }
        result = service.v42_admission.validate_claim_evidence(
            gate_case.run, gate_case.view, "Q11", reference)

        self.assertEqual(result["kind"], "dispatch_gate")
        self.assertEqual(result["sha256"], reference["sha256"])
        self.assertEqual(result["validation"]["task_id"], expected["task_id"])

    def test_controller_rejected_v42_claim_does_not_consume_attempt(self):
        controller = self.approved_controller_with_ready_answer("rejected-claim-run")
        gate_path = self.root / "rejected-claim-run" / "gate.json"
        gate_path.write_text("synthetic gate", encoding="utf-8")
        reference = {"path": "gate.json", "sha256": hashlib.sha256(gate_path.read_bytes()).hexdigest()}
        before = controller.view()
        with patch.object(service.v42_admission, "validate_claim_evidence",
                          side_effect=ValueError("synthetic gate rejection")):
            with self.assertRaisesRegex(RuntimeError, "synthetic gate rejection"):
                controller.submit(command(before, "claim", {"v42_claim_evidence": reference}, "ANSWER"))
        after = controller.view()
        answer = next(node for node in after["nodes"] if node["id"] == "ANSWER")
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(answer["status"], "ready")
        self.assertEqual(answer["attempts"], 0)

    def test_controller_rejected_v42_start_does_not_consume_attempt(self):
        controller = self.approved_controller_with_ready_answer("rejected-start-run")
        gate_path = self.root / "rejected-start-run" / "gate.json"
        gate_path.write_text("synthetic gate", encoding="utf-8")
        reference = {"path": "gate.json", "sha256": hashlib.sha256(gate_path.read_bytes()).hexdigest()}
        before = controller.view()
        with patch.object(service.v42_admission, "validate_claim_evidence",
                          side_effect=ValueError("synthetic gate rejection")):
            with self.assertRaisesRegex(RuntimeError, "synthetic gate rejection"):
                controller.submit(command(before, "start", {"v42_claim_evidence": reference}, "ANSWER"))
        after = controller.view()
        answer = next(node for node in after["nodes"] if node["id"] == "ANSWER")
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(answer["status"], "ready")
        self.assertEqual(answer["attempts"], 0)

    def test_controller_accepted_v42_start_persists_attempt_bound_gate_proof(self):
        controller = self.approved_controller_with_ready_answer("accepted-claim-run")
        gate_path = self.root / "accepted-claim-run" / "gate.json"
        gate_path.write_text("synthetic gate", encoding="utf-8")
        reference = {"path": "gate.json", "sha256": hashlib.sha256(gate_path.read_bytes()).hexdigest()}
        proof = {"kind": "dispatch_gate", "path": reference["path"], "sha256": reference["sha256"],
                 "validation": {"task_id": "ANSWER"}}
        before = controller.view()
        with patch.object(service.v42_admission, "validate_claim_evidence", return_value=proof) as validator:
            receipt = controller.submit(command(before, "start", {"v42_claim_evidence": reference}, "ANSWER"))
        validator.assert_called_once()
        answer = next(node for node in controller.view()["nodes"] if node["id"] == "ANSWER")
        state_task = next(task for task in service.helper.read_state(controller.state_path)["tasks"]
                          if task["task_id"] == "ANSWER")
        context = controller._stored_claim_context("ANSWER", state_task)
        self.assertEqual(answer["status"], "running")
        self.assertEqual(answer["attempts"], 1)
        self.assertEqual(context["reference"], reference)
        self.assertEqual(context["receipt"]["attempt_id"], answer["attemptId"])
        self.assertEqual(context["receipt"]["lease_epoch"], answer["leaseEpoch"])
        self.assertEqual(receipt["attempt_id"], answer["attemptId"])

    def test_direct_authenticated_http_patch_cannot_bypass_v42_plan_checks(self):
        controller = service.Controller(self.root / "generic-run", "test-token")
        self.controllers.append(controller)
        approval = controller.plan_approval()
        decision = {"request_id": approval["request_id"], "run_id": approval["run_id"],
                    "plan_version": approval["plan_version"], "plan_sha256": approval["plan_sha256"],
                    "outcome": "approved", "comment": "synthetic server-admission test"}
        controller.submit_plan_decision(decision)
        controller.consume_plan_approval({key: decision[key] for key in ("request_id", "run_id", "plan_version", "plan_sha256")})

        server = service.LocalServer(("127.0.0.1", 0), service.Handler)
        server.controller = controller
        server.serve_ui = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        before = controller.view()
        proposed = copy.deepcopy(plan_fixture(answer_depends_on_source=False))
        command_body = command(before, "patch-plan", {"plan": proposed})
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            connection.request("POST", "/command", json.dumps(command_body),
                               {"Authorization": "Bearer test-token", "Content-Type": "application/json"})
            response = connection.getresponse()
            body = json.loads(response.read())
        finally:
            connection.close()
        self.assertEqual(response.status, 409)
        self.assertIn("upstream v42_source_lock", body["error"])
        after = controller.view()
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual([node["id"] for node in after["nodes"]], [node["id"] for node in before["nodes"]])
        self.assertFalse((self.root / "generic-run" / "results" / f"patch-{command_body['command_id']}.json").exists())


if __name__ == "__main__":
    unittest.main()
