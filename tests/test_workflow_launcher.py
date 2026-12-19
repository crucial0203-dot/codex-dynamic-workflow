from __future__ import annotations

import json
import os
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "scripts"))
import workflow_launcher


class FakeProcess:
    def __init__(self, pid=7101, returncode=None):
        self.pid = pid
        self.returncode = returncode
        self.args = ["fake"]

    def poll(self):
        return self.returncode


class WorkflowLauncherTests(unittest.TestCase):
    def setUp(self):
        base = ROOT / "test-tmp"
        base.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="v5-launcher-", dir=base)
        self.run_dir = Path(self.temp.name) / "run"
        self.run_dir.mkdir()
        self.run_id = "11111111-1111-4111-8111-111111111111"
        (self.run_dir / "state.json").write_text(json.dumps({"run_id": self.run_id}), encoding="utf-8")
        (self.run_dir / "v5-run.json").write_text(json.dumps({"mode": "isolated", "run_id": self.run_id}), encoding="utf-8")
        self.token_path = self.run_dir / "controller-token.txt"
        self.token_path.write_text("test-token", encoding="ascii")
        self.record_path = self.run_dir / "controller-process.json"
        self.old = {"pid": 7001, "run_id": self.run_id, "url": "http://127.0.0.1:43123/", "mode": "edge-app"}
        self.record_path.write_text(json.dumps(self.old), encoding="utf-8")
        self.args = Namespace(run_dir=str(self.run_dir), plan="", browser=True)
        self.ready = {"url": "http://127.0.0.1:54001/", "run_id": self.run_id, "pid": 7202, "port": 54001}
        self.build = {"service_sha256": "a" * 64, "workflow_state_sha256": "b" * 64}
        self.health = {"run_id": self.run_id, "pid": 7202, "mutex": "owned",
                       "controller_build": self.build, "source_build": self.build}
        self.view = {"ok": True, "runId": self.run_id, "revision": 0, "freshness": "confirmed_sync",
                     "controllerBuild": self.build, "sourceBuild": self.build}

    def tearDown(self):
        self.temp.cleanup()

    def patch_edge(self, popen):
        return patch.multiple(
            workflow_launcher,
            token_for=Mock(return_value=self.token_path),
            edge_exe=Mock(return_value="msedge.exe"),
            verify_health=Mock(return_value=self.health),
            verify_view=Mock(return_value=self.view),
            read_ready=Mock(return_value=self.ready),
            subprocess=Mock(Popen=popen, DEVNULL=-3),
        )

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_invalid_plan_is_rejected_before_run_artifacts_are_created(self):
        plan_path = Path(self.temp.name) / "invalid-plan.json"
        plan_path.write_text(json.dumps({
            "objective": "invalid isolated plan",
            "tasks": [{"task_id": "task-a", "acceptance_criteria": ["must remain rejected"]}],
        }), encoding="utf-8")
        runs = ROOT / "runs"
        before = {item.name for item in runs.glob("daily-*")} if runs.exists() else set()
        args = Namespace(run_dir="", plan=str(plan_path), browser=True)
        with patch.object(workflow_launcher, "token_for") as token_for:
            with self.assertRaisesRegex(ValueError, "must be objects with criterion_id"):
                workflow_launcher.launch(args)
        token_for.assert_not_called()
        after = {item.name for item in runs.glob("daily-*")} if runs.exists() else set()
        self.assertEqual(after, before)

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_v42_document_plan_without_gate_contract_stops_before_run_creation(self):
        plan_path = Path(self.temp.name) / "unreviewed-v42.json"
        criteria = [{"criterion_id": "ok", "description": "fixture", "required": True}]
        plan_path.write_text(json.dumps({"objective": "synthetic plan", "tasks": [
            {"task_id": "WRITE", "stage": "v42_answer", "depends_on": [], "acceptance_criteria": criteria},
            {"task_id": "REVIEW", "stage": "independent_review", "depends_on": ["WRITE"], "acceptance_criteria": criteria},
            {"task_id": "DOCX", "stage": "v42_docx", "depends_on": ["REVIEW"], "acceptance_criteria": criteria},
        ]}), encoding="utf-8")
        before = {p.name for p in (ROOT / "runs").glob("daily-*")}
        with patch.object(workflow_launcher, "token_for") as token_for:
            with self.assertRaisesRegex(ValueError, "requires v42-document-contract:v2"):
                workflow_launcher.launch(Namespace(run_dir="", plan=str(plan_path), browser=True))
        token_for.assert_not_called()
        self.assertEqual({p.name for p in (ROOT / "runs").glob("daily-*")}, before)

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_valid_record_and_authenticated_health_reuse_controller(self):
        edge = FakeProcess(pid=9000)
        view_check = Mock(return_value=self.view)
        with self.patch_edge(Mock(return_value=edge)):
            with patch.object(workflow_launcher, "verify_view", view_check):
                with patch.object(workflow_launcher, "auth_request", return_value={"run_id": self.run_id, "pid": self.old["pid"], "mutex": "owned",
                                                                                 "controller_build": self.build, "source_build": self.build}) as auth:
                    code = workflow_launcher.launch(self.args)
        self.assertEqual(code, 0)
        auth.assert_called_once_with(self.old["url"], "test-token", "/health")
        self.assertEqual(view_check.call_count, 2)
        status = json.loads((self.run_dir / "controller-startup-status.json").read_text(encoding="utf-8"))
        self.assertEqual((status["status"], status["run_id"], status["revision"]), ("VERIFIED", self.run_id, 0))

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_stale_controller_build_is_not_reused_or_reported_ready(self):
        stale = {"run_id": self.run_id, "pid": self.old["pid"], "mutex": "owned",
                 "controller_build": {"workflow_state_sha256": "old"}, "source_build": self.build}
        popen = Mock()
        real_verify_health = workflow_launcher.verify_health
        with self.patch_edge(popen):
            with patch.object(workflow_launcher, "verify_health", real_verify_health):
                with patch.object(workflow_launcher, "auth_request", return_value=stale):
                    with self.assertRaisesRegex(RuntimeError, "does not match current source"):
                        workflow_launcher.launch(self.args)
        popen.assert_not_called()
        status = json.loads((self.run_dir / "controller-startup-status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["status"], "NOT_VERIFIED")

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_verify_view_rejects_wrong_run_identity(self):
        with patch.object(workflow_launcher, "auth_request", return_value={"ok": True, "runId": "different-run", "revision": 2}):
            with self.assertRaisesRegex(RuntimeError, "did not confirm"):
                workflow_launcher.verify_view(self.old["url"], "test-token", self.run_id)

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_verify_health_rejects_stale_loaded_build(self):
        stale = dict(self.health)
        stale["controller_build"] = {"service_sha256": "old"}
        with patch.object(workflow_launcher, "auth_request", return_value=stale):
            with self.assertRaisesRegex(RuntimeError, "does not match current source"):
                workflow_launcher.verify_health(self.old["url"], "test-token", self.run_id, 7202)

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_verify_view_rejects_stale_loaded_build(self):
        stale = dict(self.view)
        stale["controllerBuild"] = {"workflow_state_sha256": "old"}
        with patch.object(workflow_launcher, "auth_request", return_value=stale):
            with self.assertRaisesRegex(RuntimeError, "does not match current source"):
                workflow_launcher.verify_view(self.old["url"], "test-token", self.run_id)

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_post_service_ready_view_failure_marks_not_verified_and_blocks_success(self):
        controller = FakeProcess(pid=7202)
        popen = Mock(return_value=controller)
        with self.patch_edge(popen):
            with patch.object(workflow_launcher, "auth_request", side_effect=ConnectionError("WinError 10061")):
                with patch.object(workflow_launcher, "verify_view", side_effect=RuntimeError("WinError 10061")):
                    with self.assertRaisesRegex(RuntimeError, "WinError 10061"):
                        workflow_launcher.launch(self.args)
        status = json.loads((self.run_dir / "controller-startup-status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["status"], "NOT_VERIFIED")
        self.assertEqual(status["run_id"], self.run_id)
        self.assertEqual(popen.call_count, 1)  # no Edge launch and no service_ready result

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_dead_pid_or_unreachable_old_port_restarts_on_ephemeral_port(self):
        controller, edge = FakeProcess(pid=7202), FakeProcess(pid=9001)
        popen = Mock(side_effect=[controller, edge])
        with self.patch_edge(popen):
            with patch.object(workflow_launcher, "auth_request", side_effect=ConnectionError("old Controller is gone")):
                self.assertEqual(workflow_launcher.launch(self.args), 0)
        command = popen.call_args_list[0].args[0]
        self.assertEqual(command[command.index("--port") + 1], "0")
        self.assertIn("-E", command)  # controller process ignores host-injected PYTHONPATH/sitecustomize
        record = json.loads(self.record_path.read_text(encoding="utf-8"))
        self.assertEqual(record["pid"], self.ready["pid"])
        self.assertEqual(record["url"], self.ready["url"])

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_pristine_state_without_metadata_can_reach_controller_recovery(self):
        (self.run_dir / "v5-run.json").unlink()
        controller, edge = FakeProcess(pid=7202), FakeProcess(pid=9005)
        popen = Mock(side_effect=[controller, edge])
        with self.patch_edge(popen):
            with patch.object(workflow_launcher, "auth_request", side_effect=ConnectionError("no prior controller")):
                self.assertEqual(workflow_launcher.launch(self.args), 0)
        command = popen.call_args_list[0].args[0]
        self.assertIn("--run-dir", command)
        self.assertIn("-E", command)

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_port_owned_by_unrelated_process_is_never_reused(self):
        controller, edge = FakeProcess(pid=7202), FakeProcess(pid=9002)
        popen = Mock(side_effect=[controller, edge])
        with self.patch_edge(popen):
            with patch.object(workflow_launcher, "auth_request", side_effect=OSError("old port returns no authenticated health")):
                self.assertEqual(workflow_launcher.launch(self.args), 0)
        command = popen.call_args_list[0].args[0]
        self.assertEqual(command[command.index("--port") + 1], "0")
        self.assertNotIn(self.old["url"], command)

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_health_identity_mismatch_never_reuses_recorded_port(self):
        controller, edge = FakeProcess(pid=7202), FakeProcess(pid=9003)
        popen = Mock(side_effect=[controller, edge])
        wrong_health = {"run_id": self.run_id, "pid": 8888, "mutex": "owned"}
        with self.patch_edge(popen):
            with patch.object(workflow_launcher, "auth_request", return_value=wrong_health):
                self.assertEqual(workflow_launcher.launch(self.args), 0)
        command = popen.call_args_list[0].args[0]
        self.assertEqual(command[command.index("--port") + 1], "0")

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_live_mutex_owner_blocks_stale_record_restart_without_kill(self):
        exited = FakeProcess(pid=7202, returncode=2)
        popen = Mock(return_value=exited)
        with self.patch_edge(popen):
            with patch.object(workflow_launcher, "auth_request", side_effect=ConnectionError("stale endpoint")):
                with patch.object(workflow_launcher, "read_ready", side_effect=RuntimeError("another V5 controller already owns this run")):
                    with self.assertRaisesRegex(RuntimeError, "another V5 controller already owns this run"):
                        workflow_launcher.launch(self.args)
        command = popen.call_args.args[0]
        self.assertEqual(command[command.index("--port") + 1], "0")
        self.assertFalse(any("terminate" in str(call).lower() or "kill" in str(call).lower() for call in popen.mock_calls))

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_non_loopback_or_wrong_run_record_is_not_contacted(self):
        self.old["url"] = "http://example.invalid:43123/"
        self.record_path.write_text(json.dumps(self.old), encoding="utf-8")
        controller, edge = FakeProcess(pid=7202), FakeProcess(pid=9004)
        popen = Mock(side_effect=[controller, edge])
        with self.patch_edge(popen):
            with patch.object(workflow_launcher, "auth_request") as auth:
                self.assertEqual(workflow_launcher.launch(self.args), 0)
                auth.assert_not_called()
        command = popen.call_args_list[0].args[0]
        self.assertEqual(command[command.index("--port") + 1], "0")
        self.assertEqual(json.loads(self.record_path.read_text(encoding="utf-8"))["run_id"], self.run_id)


if __name__ == "__main__":
    unittest.main()
