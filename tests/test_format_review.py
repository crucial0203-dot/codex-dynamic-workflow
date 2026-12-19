import json
import tempfile
import unittest
from pathlib import Path

from test_controller import command_for, service
import test_controller


class FormatReviewTests(unittest.TestCase):
    def test_parallel_checks_and_upstream_correction(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve() / "run"
            ctl = service.Controller(run, "test", service.PLAN.with_name("format-review-plan.json"))
            try:
                test_controller.ControllerTests.approve_run(ctl)

                def submit(action, task, **data):
                    ctl.submit(command_for(ctl.view(), action, task, data))

                def finish(task):
                    proof = run / f"{task}.json"
                    proof.write_text(json.dumps(list(range(1, 334))), encoding="utf-8")
                    submit("complete", task, result={"task_id": task, "results": [
                        {"criterion_id": task, "passed": True, "evidence": ["path:" + proof.name]}]})

                submit("claim", "baseline")
                finish("baseline")
                checks = ["layout", "structure", "citations"]
                for task in checks:
                    submit("claim", task)
                    submit("agent-link", task, agent_id="fixture-" + task)
                with self.assertRaisesRegex(RuntimeError, "cannot start|dependencies"):
                    submit("claim", "review")
                for task in reversed(checks):
                    finish(task)
                submit("rework", "layout", reason="correct page mapping")
                submit("claim", "layout")
                finish("layout")
                submit("claim", "review")
                submit("agent-link", "review", agent_id="fixture-independent")
                submit("fail", "review", reason="citation issue")
                submit("rework", "citations", reason="repeat citation check")
                submit("claim", "citations")
                finish("citations")
                nodes = {n["id"]: n for n in ctl.view()["nodes"]}
                self.assertEqual(nodes["review"]["rawStatus"], "失败")
                submit("retry", "review", reason="correction verified")
                submit("claim", "review")
                submit("agent-link", "review", agent_id="fixture-independent")
                finish("review")
                submit("claim", "delivery")
                finish("delivery")
                self.assertTrue(all(n["rawStatus"] == "已完成" for n in ctl.view()["nodes"]))
            finally:
                ctl.stop.set()
