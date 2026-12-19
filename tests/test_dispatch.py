import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from controller.state import workflow_state as wf


class DispatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "state.json"
        plan = self.path.with_name("plan.json")
        plan.write_text(json.dumps({
            "objective": "dispatch regression",
            "limits": {"max_parallel_tasks": 1, "max_attempts_per_task": 1},
            "tasks": [{"task_id": name, "depends_on": deps,
                       "acceptance_criteria": [{"criterion_id": "ok"}]}
                      for name, deps in [("a", []), ("b", []), ("join", ["a", "b"])]],
        }), encoding="utf-8")
        wf.initialize(plan, self.path, "test")

    def change(self, action, *options):
        args = wf.build_parser().parse_args([
            action, "--state", str(self.path), "--executor", "test",
            "--expected-revision", str(wf.read_state(self.path)["revision"]), *options])
        return wf.mutate(self.path, args)

    def query(self, action="next"):
        return json.loads(subprocess.check_output([
            sys.executable, wf.__file__, action, "--state", str(self.path)]))

    def test_full_capacity_waits_without_losing_queue(self):
        self.change("claim", "--task-id", "a")
        view = self.query()
        self.assertEqual(view["action"], "wait_for_agents")
        self.assertEqual(view["checkpoint"]["next_action"], view["action"])
        self.assertEqual(view["queued_tasks"], ["b"])
        self.assertEqual(view["ready_tasks"], [])

    def test_exhausted_first_task_does_not_starve_second(self):
        self.change("claim", "--task-id", "a")
        self.change("fail", "--task-id", "a", "--reason", "failed")
        self.change("rework", "--task-id", "a", "--reason", "review")
        view = self.query("ready")
        self.assertEqual(view["ready_tasks"], ["b"])
        self.assertEqual(view["exhausted_tasks"], ["a"])
        self.assertEqual(view["checkpoint"]["exhausted"], ["a"])
        self.change("claim", "--task-id", "b")
        with self.assertRaisesRegex(ValueError, "attempt limit"):
            self.change("claim", "--task-id", "a")

    def test_repeated_resume_keeps_unresolved_tasks(self):
        self.change("claim", "--task-id", "a")
        self.change("resume")
        result = self.change("resume")
        self.assertEqual(result["reconciliation_required"], ["a"])
        self.assertEqual(result["next_action"], "reconcile")
        view = self.query()
        self.assertEqual(view["ready_tasks"], [])
        self.assertEqual(view["queued_tasks"], ["b"])
        self.assertEqual(view["available_parallel_slots"], 0)

    def test_direct_dispatch_cannot_bypass_reconciliation(self):
        self.change("claim", "--task-id", "a")
        self.change("resume")
        for action in ("start", "claim"):
            with self.assertRaisesRegex(ValueError, "reconcile"):
                self.change(action, "--task-id", "b")
        self.assertEqual(wf.task_map(wf.read_state(self.path))["b"]["attempts"], 0)


class EvidenceTests(unittest.TestCase):
    def test_relative_evidence_is_read_from_the_validated_run_directory(self):
        from controller import service
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp).resolve() / "run"
            controller = service.Controller(run, "test-token")
            self.addCleanup(controller.stop.set)
            from test_controller import command_for, ControllerTests
            ControllerTests.approve_run(controller)
            controller.submit(command_for(controller.view()))
            proof = run / "proof.txt"
            proof.write_text("verified", encoding="utf-8")
            result = {"task_id": "inspect-ui", "results": [
                {"criterion_id": "model-valid", "passed": True, "evidence": ["path:proof.txt"]}]}
            controller.submit(command_for(controller.view(), action="complete", data={"result": result}))
            node = next(n for n in controller.view()["nodes"] if n["id"] == "inspect-ui")
            self.assertEqual(node["acceptanceEvidence"][0]["evidence"], [f"path:{proof}"])
            self.assertEqual(result["results"][0]["evidence"], ["path:proof.txt"])
