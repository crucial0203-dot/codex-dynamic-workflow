from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
from controller.dispatch_executor import DispatchExecutor, DispatchJournal, DispatchPorts, NoHostAdapter


class FakeNativeAgent:
    """Synthetic adapter for unit tests only; never evidence of real dispatch."""

    def __init__(self, run_dir: Path, *, linkable=True, spawn_result=True, return_status="returned", create_artifact=True, artifact_hash_ok=True):
        self.run_dir = run_dir
        self.linkable = linkable
        self.spawn_result = spawn_result
        self.return_status = return_status
        self.create_artifact = create_artifact
        self.artifact_hash_ok = artifact_hash_ok
        self.spawn_count = 0

    def capability(self):
        return {"status": "available", "adapter": "synthetic-test-only"}

    def concurrency_limit(self):
        return 2

    def spawn(self, contract):
        self.spawn_count += 1
        if self.spawn_result is False:
            raise RuntimeError("synthetic spawn failure")
        return {"agent_id": "synthetic-agent-1", "dispatch_id": "synthetic-tool-dispatch-1"}

    def wait(self, agent_id, timeout_seconds):
        output = self.run_dir / "agent-output.md"
        if self.create_artifact:
            output.write_text("synthetic artifact", encoding="utf-8")
        return {"status": self.return_status, "artifact_path": str(output),
                "artifact_sha256": hashlib.sha256(output.read_bytes()).hexdigest() if self.artifact_hash_ok and output.is_file() else "bad"}

    def inspect(self, agent_id):
        return {"status": "unknown", "agent_id": agent_id}

    def cancel(self, agent_id):
        return {"status": "cancelled", "agent_id": agent_id}


class DispatchExecutorTests(unittest.TestCase):
    def setUp(self):
        test_tmp = ROOT / "test-tmp"
        test_tmp.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=test_tmp)
        self.run_dir = Path(self.temp.name)
        self.input_path = self.run_dir / "input.txt"
        self.input_path.write_text("input fixture", encoding="utf-8")
        self.node = {"id": "task-a", "rawStatus": "就绪", "dependsOn": []}
        self.view = {"ok": True, "runId": "run-1", "planVersion": 1, "nodes": [self.node],
                     "approval": {"status": "consumed", "run_id": "run-1", "plan_version": 1,
                                  "request_id": "approval-1", "plan_sha256": "a" * 64}}
        self.link_ok = True
        self.ports = DispatchPorts(
            controller_view=lambda: self.view,
            controller_claim=lambda node: {"accepted_view": True, "controller_receipt": {"run_id": "run-1", "plan_version": 1, "dispatch_id": "ctrl-d-1", "status": "进行中"}},
            controller_agent_link=lambda node, agent: {"accepted_view": self.link_ok, "controller_receipt": {"run_id": "run-1", "plan_version": 1, "dispatch_id": "ctrl-d-1", "agent_id": agent}},
            controller_complete=lambda node, result: {"accepted_view": True, "controller_receipt": {"run_id": "run-1", "plan_version": 1, "dispatch_id": "ctrl-d-1", "agent_id": "synthetic-agent-1", "status": "已完成"}},
        )

    def tearDown(self):
        self.temp.cleanup()

    def executor(self, native=None):
        return DispatchExecutor(self.run_dir, self.ports, native or NoHostAdapter())

    def contract(self):
        return {"contract_version": "1.0", "package_id": "task-a", "run_id": "run-1", "plan_version": 1,
                "assigned_role": "focused_legal_analysis", "objective": "synthetic test package",
                "question_ids": ["Q1"], "input_sources": [str(self.input_path)],
                "input_hashes": {str(self.input_path): hashlib.sha256(self.input_path.read_bytes()).hexdigest()},
                "scope_in": ["analyze synthetic input"], "scope_out": [], "dependencies": [],
                "required_evidence": ["evidence locator"], "allowed_tools": ["read-only"],
                "acceptance_criteria": ["artifact exists"], "deadline": "2026-11-05T00:00:00Z",
                "budget": {"time_budget_minutes": 5, "basis": "unit fixture"},
                "output_path": "outputs/task-a.md", "status": "ready", "unresolved_items": []}

    def test_no_host_adapter_returns_capability_unavailable_without_claim(self):
        calls = []
        self.ports.controller_claim = lambda node: calls.append(node) or {}
        result = self.executor().dispatch(run_id="run-1", plan_version=1, node_id="task-a", attempt=1, contract={})
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "capability_unavailable")
        self.assertEqual(calls, [])

    def test_scheduler_respects_dependencies_and_parallel_limit(self):
        view = {"ok": True, "nodes": [
            {"id": "a", "rawStatus": "就绪", "dependsOn": []},
            {"id": "b", "rawStatus": "就绪", "dependsOn": ["a"]},
            {"id": "c", "rawStatus": "就绪", "dependsOn": []},
        ]}
        self.assertEqual(DispatchExecutor.ready_nodes(view, max_parallel=3, native_limit=1), ["a", "c"][:1])
        self.assertEqual(DispatchExecutor.ready_nodes(view, max_parallel=3, native_limit=3), ["a", "c"])
        self.assertEqual(DispatchExecutor.ready_nodes(view, max_parallel=3, native_limit=3, active_dispatches=2), ["a"])

    def test_intent_is_idempotent_and_contract_bound(self):
        journal = DispatchJournal(self.run_dir)
        digest = "a" * 64
        first = journal.create_intent(run_id="run-1", plan_version=1, node_id="task-a", attempt=1, contract_sha256=digest)
        second = journal.create_intent(run_id="run-1", plan_version=1, node_id="task-a", attempt=1, contract_sha256=digest)
        self.assertEqual(first["correlation_id"], second["correlation_id"])
        with self.assertRaisesRegex(ValueError, "different Agent contract"):
            journal.create_intent(run_id="run-1", plan_version=1, node_id="task-a", attempt=1, contract_sha256="b" * 64)

    def test_success_requires_review_then_controller_completion(self):
        executor = self.executor(FakeNativeAgent(self.run_dir))
        result = executor.dispatch(run_id="run-1", plan_version=1, node_id="task-a", attempt=1, contract=self.contract())
        self.assertEqual(result["status"], "returned")
        record = executor.journal.records()[result["correlation_id"]]
        self.assertEqual(record["state"], "validating")
        review = self.run_dir / "review.md"
        review.write_text("reviewed", encoding="utf-8")
        completed = executor.accept_review(result["correlation_id"], review_path=review, review_passed=True,
                                           result={"task_id": "task-a", "artifact_paths": [result["artifact_path"]], "results": []})
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(executor.journal.records()[result["correlation_id"]]["state"], "completed")

    def test_spawn_failure_is_recovery_required_not_retryable_spawn(self):
        native = FakeNativeAgent(self.run_dir, spawn_result=False)
        executor = self.executor(native)
        result = executor.dispatch(run_id="run-1", plan_version=1, node_id="task-a", attempt=1, contract=self.contract())
        self.assertEqual(result["status"], "recovery_required")
        record = executor.journal.records()[result["correlation_id"]]
        self.assertEqual(record["state"], "recovery_required")
        self.assertEqual(len(executor.journal.recovery_candidates()), 1)

    def test_link_failure_records_real_agent_and_requires_reconciliation(self):
        self.link_ok = False
        executor = self.executor(FakeNativeAgent(self.run_dir))
        result = executor.dispatch(run_id="run-1", plan_version=1, node_id="task-a", attempt=1, contract=self.contract())
        self.assertEqual(result["reason"], "agent_link_failed")
        record = executor.journal.records()[result["correlation_id"]]
        self.assertEqual(record["agent_id"], "synthetic-agent-1")
        self.assertEqual(record["state"], "recovery_required")

    def test_not_consumed_approval_blocks_before_claim(self):
        calls = []
        self.ports.controller_claim = lambda node: calls.append(node) or {}
        self.view["approval"]["status"] = "decided_approved"
        result = self.executor(FakeNativeAgent(self.run_dir)).dispatch(run_id="run-1", plan_version=1,
                                                                        node_id="task-a", attempt=1, contract=self.contract())
        self.assertEqual(result["reason"], "plan_approval_not_consumed")
        self.assertFalse(calls)

    def test_unmet_dependency_blocks_before_intent(self):
        self.node["dependsOn"] = ["upstream"]
        result = self.executor(FakeNativeAgent(self.run_dir)).dispatch(run_id="run-1", plan_version=1,
                                                                        node_id="task-a", attempt=1, contract=self.contract())
        self.assertEqual(result["reason"], "dependencies_unmet")
        self.assertEqual(DispatchJournal(self.run_dir).records(), {})

    def test_timeout_and_missing_artifact_fail_closed(self):
        timeout_executor = self.executor(FakeNativeAgent(self.run_dir, return_status="unknown"))
        timeout = timeout_executor.dispatch(run_id="run-1", plan_version=1, node_id="task-a", attempt=1, contract=self.contract())
        self.assertEqual(timeout["status"], "recovery_required")
        self.assertEqual(timeout["reason"], "agent_return_ambiguous")

        # A new run directory prevents reusing the prior synthetic dispatch record.
        other = self.run_dir / "another-run"
        other.mkdir()
        other_input = other / "input.txt"
        other_input.write_text("input fixture", encoding="utf-8")
        contract = self.contract()
        contract["input_sources"] = [str(other_input)]
        contract["input_hashes"] = {str(other_input): hashlib.sha256(other_input.read_bytes()).hexdigest()}
        missing = DispatchExecutor(other, self.ports, FakeNativeAgent(other, create_artifact=False)).dispatch(
            run_id="run-1", plan_version=1, node_id="task-a", attempt=1, contract=contract)
        self.assertEqual(missing["reason"], "artifact_missing")

    def test_duplicate_dispatch_does_not_spawn_twice(self):
        native = FakeNativeAgent(self.run_dir)
        executor = self.executor(native)
        first = executor.dispatch(run_id="run-1", plan_version=1, node_id="task-a", attempt=1, contract=self.contract())
        self.assertEqual(first["status"], "returned")
        duplicate = executor.dispatch(run_id="run-1", plan_version=1, node_id="task-a", attempt=1, contract=self.contract())
        self.assertEqual(duplicate["status"], "recovery_required")
        self.assertEqual(native.spawn_count, 1)

    def test_controller_complete_failure_requires_reconciliation(self):
        native = FakeNativeAgent(self.run_dir)
        executor = self.executor(native)
        result = executor.dispatch(run_id="run-1", plan_version=1, node_id="task-a", attempt=1, contract=self.contract())
        self.ports.controller_complete = lambda node, result: {"accepted_view": False}
        review = self.run_dir / "review.md"
        review.write_text("reviewed", encoding="utf-8")
        accepted = executor.accept_review(result["correlation_id"], review_path=review, review_passed=True,
                                          result={"task_id": "task-a", "artifact_paths": [result["artifact_path"]], "results": []})
        self.assertEqual(accepted["status"], "recovery_required")

    def test_contract_missing_or_tampered_input_blocks(self):
        native = FakeNativeAgent(self.run_dir)
        contract = self.contract()
        contract["input_hashes"][str(self.input_path)] = "0" * 64
        result = self.executor(native).dispatch(run_id="run-1", plan_version=1, node_id="task-a", attempt=1, contract=contract)
        self.assertEqual(result["reason"], "agent_contract_invalid")
        self.assertEqual(native.spawn_count, 0)


if __name__ == "__main__":
    unittest.main()
