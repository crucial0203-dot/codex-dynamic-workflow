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
        self.health = {"run_id": self.run_id, "pid": 7202, "mutex": "owned"}
        self._popen_mocks = []

    def tearDown(self):
        # Mock records retain Popen stream objects; close them before Windows
        # TemporaryDirectory cleanup so failures do not leave locked files.
        for popen in self._popen_mocks:
            for call in popen.call_args_list:
                for key in ("stdout", "stderr"):
                    stream = call.kwargs.get(key)
                    if stream is not None and hasattr(stream, "close"):
                        stream.close()
        self.temp.cleanup()

    def patch_edge(self, popen):
        self._popen_mocks.append(popen)
        return patch.multiple(
            workflow_launcher,
            token_for=Mock(return_value=self.token_path),
            edge_exe=Mock(return_value="msedge.exe"),
            verify_health=Mock(return_value=self.health),
            read_ready=Mock(return_value=self.ready),
            subprocess=Mock(Popen=popen, DEVNULL=-3),
        )

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_valid_record_and_authenticated_health_reuse_controller(self):
        edge = FakeProcess(pid=9000)
        with self.patch_edge(Mock(return_value=edge)):
            with patch.object(workflow_launcher, "auth_request", return_value={"run_id": self.run_id, "pid": self.old["pid"], "mutex": "owned"}) as auth:
                code = workflow_launcher.launch(self.args)
        self.assertEqual(code, 0)
        auth.assert_called_once_with(self.old["url"], "test-token", "/health")
        self.assertEqual(json.loads(self.record_path.read_text(encoding="utf-8")), self.old)

    @unittest.skipUnless(os.name == "nt", "Windows launcher behavior")
    def test_dead_pid_or_unreachable_old_port_restarts_on_ephemeral_port(self):
        controller, edge = FakeProcess(pid=7202), FakeProcess(pid=9001)
        popen = Mock(side_effect=[controller, edge])
        with self.patch_edge(popen):
            with patch.object(workflow_launcher, "auth_request", side_effect=ConnectionError("old Controller is gone")):
                self.assertEqual(workflow_launcher.launch(self.args), 0)
        command = popen.call_args_list[0].args[0]
        self.assertEqual(command[command.index("--port") + 1], "0")
        record = json.loads(self.record_path.read_text(encoding="utf-8"))
        self.assertEqual(record["pid"], self.ready["pid"])
        self.assertEqual(record["url"], self.ready["url"])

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
        # A stale record bound to another run must never be contacted.
        self.old["run_id"] = "22222222-2222-4222-8222-222222222222"
        self.record_path.write_text(json.dumps(self.old), encoding="utf-8")
        popen = Mock(side_effect=[FakeProcess(pid=7202), FakeProcess(pid=9004)])
        with self.patch_edge(popen):
            with patch.object(workflow_launcher, "auth_request") as auth:
                self.assertEqual(workflow_launcher.launch(self.args), 0)
        wrong_run_contacted = auth.called

        # A record for this run with a remote URL must also remain untouched.
        self.old["run_id"] = self.run_id
        self.old["url"] = "http://example.invalid:43123/"
        self.record_path.write_text(json.dumps(self.old), encoding="utf-8")
        popen = Mock(side_effect=[FakeProcess(pid=7203), FakeProcess(pid=9005)])
        with self.patch_edge(popen):
            with patch.object(workflow_launcher, "auth_request", side_effect=ConnectionError("blocked test stub")) as auth:
                self.assertEqual(workflow_launcher.launch(self.args), 0)
        remote_url_contacted = auth.called
        self.assertFalse(wrong_run_contacted)
        self.assertFalse(remote_url_contacted)


if __name__ == "__main__":
    unittest.main()
