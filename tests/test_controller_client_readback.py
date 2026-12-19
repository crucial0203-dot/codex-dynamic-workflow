import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import controller_client as client
import v42_prebuild_assemble as assembler
import v42_source_evidence as source_evidence


def verified_view(view):
    build = {"service_sha256": "a" * 64, "workflow_state_sha256": "b" * 64,
             "v42_admission_sha256": "c" * 64, "v42_plan_checks_sha256": "d" * 64,
             "v42_gate_files_sha256": {"dispatch_gate": "e" * 64}}
    return {**view, "controllerBuild": build, "sourceBuild": build,
            "buildStatus": "confirmed_match", "executionReady": True}


class ReadbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (ROOT / "test-tmp").mkdir(exist_ok=True)

    def test_source_completion_guard_blocks_normal_and_saved_before_post(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "test-tmp") as tmp:
            run = Path(tmp)
            view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1,
                    "revision": 3, "nodes": [{"id": "SOURCE", "stage": "v42_source_lock"}]}
            data = {"result": {"task_id": "SOURCE"}}
            saved = {"schema_version": 1, "command_id": "11111111-1111-4111-8111-111111111111",
                     "run_id": "run-1", "plan_version": 1, "task_id": "SOURCE", "action": "complete",
                     "expected_revision": 3, "issued_at": "2026-11-14T00:00:00Z", "data": data}
            file = run / "saved.json"
            file.write_text(json.dumps(saved), encoding="utf-8")
            common = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture", "--run-dir", str(run)]
            for tail in (["--action", "complete", "--task-id", "SOURCE", "--data", json.dumps(data)],
                         ["--command-file", str(file)]):
                with self.subTest(tail=tail), patch.object(sys, "argv", common + tail), \
                     patch.object(client, "request", return_value=verified_view(view)) as req, \
                     patch.object(source_evidence, "validate_source_completion", side_effect=ValueError("bad source")), \
                     redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    self.assertEqual(client.main(), 2)
                    self.assertEqual(req.call_count, 1)
            self.assertFalse((run / "commands").exists())

    def test_build_mismatch_stops_client_write_before_post(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "test-tmp") as tmp:
            run = Path(tmp)
            view = verified_view({"ok": True, "freshness": "confirmed_sync", "runId": "run-1",
                                  "planVersion": 1, "revision": 3})
            view["sourceBuild"] = {**view["sourceBuild"], "v42_plan_checks_sha256": "f" * 64}
            argv = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                    "--run-dir", str(run), "--action", "block", "--task-id", "n", "--data", '{"reason":"fixture"}']
            with patch.object(sys, "argv", argv), patch.object(client, "request", return_value=view) as req, \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(client.main(), 2)
            self.assertEqual(req.call_count, 1)
            self.assertFalse((run / "commands").exists())

    def test_missing_build_fingerprint_stops_client_write_before_post(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "test-tmp") as tmp:
            run = Path(tmp)
            view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "revision": 3}
            argv = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                    "--run-dir", str(run), "--action", "block", "--task-id", "n", "--data", '{"reason":"fixture"}']
            with patch.object(sys, "argv", argv), patch.object(client, "request", return_value=view) as req, \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(client.main(), 2)
            self.assertEqual(req.call_count, 1)
            self.assertFalse((run / "commands").exists())
    def test_only_synchronized_matching_snapshot_at_or_after_receipt_is_verified(self):
        command = {"run_id": "run-1"}
        result = {"run_id": "run-1", "revision": 4}
        good = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "revision": 4}
        self.assertTrue(client._verified_commit_view(good, result, command))
        for change in ({"runId": "other"}, {"freshness": "snapshot_lagging"},
                       {"revision": 3}, {"revision": True}, {"ok": False}):
            with self.subTest(change=change):
                self.assertFalse(client._verified_commit_view({**good, **change}, result, command))
        self.assertFalse(client._verified_commit_view(good, {"run_id": "other", "revision": 4}, command))

    def test_post_receipt_saved_if_readback_fails(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "test-tmp") as tmp:
            run = Path(tmp)
            view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1, "revision": 3}
            calls = []
            def request(url, token, path, body=None):
                calls.append(path)
                if calls == ["/view"]:
                    return verified_view(view)
                if path == "/command":
                    return {"run_id": "run-1", "revision": 4}
                raise OSError("readback unavailable")
            argv = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                    "--run-dir", str(run), "--action", "block", "--task-id", "n", "--data", '{"reason":"fixture"}']
            with patch.object(sys, "argv", argv), patch.object(client, "request", side_effect=request), \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(client.main(), 2)
            receipt = json.loads((run / "controller-client-receipts.jsonl").read_text(encoding="utf-8"))
            self.assertFalse(receipt["accepted_view"])
            self.assertEqual(receipt["controller_receipt"]["revision"], 4)
            self.assertIn("readback unavailable", receipt["readback_error"])
            self.assertEqual(calls, ["/view", "/command", "/view"])

    def test_claim_and_link_require_same_attempt_and_agent(self):
        node = {"id": "n", "attemptId": "a", "dispatchId": "d", "leaseEpoch": 1, "agentId": "/root/real"}
        view = {"ok": True, "freshness": "confirmed_sync", "runId": "r", "revision": 4, "nodes": [node]}
        result = {"run_id": "r", "task_id": "n", "revision": 4, "attempt_id": "a", "dispatch_id": "d", "lease_epoch": 1, "agent_id": "/root/real"}
        identity = {"attempt_id": "a", "dispatch_id": "d", "lease_epoch": 1, "agent_id": "/root/real"}
        command = {"run_id": "r", "task_id": "n", "action": "agent-link", "data": {"execution_identity": identity}}
        self.assertTrue(client._verified_commit_view(view, result, command))
        self.assertFalse(client._verified_commit_view(view, {**result, "attempt_id": "old"}, command))
        self.assertFalse(client._verified_commit_view(view, {**result, "agent_id": "/root/other"}, command))
        identity["agent_id"] = "/root/other"
        self.assertFalse(client._verified_commit_view(view, result, command))

    def test_start_requires_verified_attempt_identity(self):
        node = {"id": "ANSWER", "attemptId": "attempt-1", "dispatchId": "dispatch-1",
                "leaseEpoch": 1, "status": "running"}
        view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "revision": 4,
                "nodes": [node]}
        command = {"run_id": "run-1", "task_id": "ANSWER", "action": "start"}
        result = {"run_id": "run-1", "task_id": "ANSWER", "revision": 4,
                  "attempt_id": "attempt-1", "dispatch_id": "dispatch-1", "lease_epoch": 1}
        self.assertTrue(client._verified_commit_view(view, result, command))
        for key, value in (("attempt_id", "old-attempt"), ("dispatch_id", "old-dispatch"),
                           ("lease_epoch", 2)):
            with self.subTest(key=key):
                self.assertFalse(client._verified_commit_view(view, {**result, key: value}, command))

    def test_start_runs_v42_preflight_and_persists_proof(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "test-tmp") as tmp:
            run = Path(tmp)
            gate_path = run / "gate.json"
            gate_path.write_text("synthetic validated gate", encoding="utf-8")
            before = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1,
                      "revision": 3, "nodes": [{"id": "ANSWER", "stage": "v42_answer", "attempts": 0}]}
            after = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1,
                     "revision": 4, "nodes": [{"id": "ANSWER", "stage": "v42_answer", "status": "running",
                                                  "attemptId": "attempt-1", "dispatchId": "dispatch-1",
                                                  "leaseEpoch": 1, "attempts": 1}]}
            result = {"run_id": "run-1", "task_id": "ANSWER", "revision": 4, "attempt_id": "attempt-1",
                      "dispatch_id": "dispatch-1", "lease_epoch": 1}
            calls = []

            def request(url, token, path, body=None):
                calls.append((path, body))
                if path == "/view":
                    raw = before if len([item for item in calls if item[0] == "/view"]) == 1 else after
                    return verified_view(raw)
                if path == "/command":
                    return result
                raise AssertionError(f"unexpected request path: {path}")

            argv = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                    "--run-dir", str(run), "--action", "start", "--task-id", "ANSWER",
                    "--v42-dispatch-gate", str(gate_path)]
            gate_receipt = {"kind": "dispatch_gate", "task_id": "ANSWER", "plan_version": 1,
                            "gate_sha256": "a" * 64}
            with patch.object(sys, "argv", argv), patch.object(client, "request", side_effect=request), \
                    patch.object(client, "enforce_v42_claim", return_value=gate_receipt) as preflight, \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(client.main(), 0)
            preflight.assert_called_once_with(verified_view(before), run, "ANSWER", str(gate_path), "")
            posted = next(body for path, body in calls if path == "/command")
            expected_proof = {"path": "gate.json", "sha256": client.hashlib.sha256(gate_path.read_bytes()).hexdigest()}
            self.assertEqual(posted["action"], "start")
            self.assertEqual(posted["data"]["v42_claim_evidence"], expected_proof)
            receipts = [json.loads(line) for line in (run / "controller-client-receipts.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertTrue(any(item.get("kind") == "v42_claim_preflight" for item in receipts))
            final = next(item for item in receipts if item.get("action") == "start")
            self.assertTrue(final["accepted_view"])
            self.assertEqual(final["v42_dispatch_gate"], gate_receipt)

    def test_rejection_is_preserved_even_if_error_readback_fails(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "test-tmp") as tmp:
            run = Path(tmp)
            view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1, "revision": 3}
            calls = iter([verified_view(view), client.ControllerHttpError(409, "identity mismatch"), OSError("offline")])
            def request(*args):
                item = next(calls)
                if isinstance(item, Exception):
                    raise item
                return item
            argv = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                    "--run-dir", str(run), "--action", "block", "--task-id", "n", "--data", '{"reason":"fixture"}']
            with patch.object(sys, "argv", argv), patch.object(client, "request", side_effect=request), \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(client.main(), 2)
            receipt = json.loads((run / "controller-client-receipts.jsonl").read_text(encoding="utf-8"))
            self.assertEqual(receipt["http_status"], 409)
            self.assertFalse(receipt["accepted_view"])
            self.assertIn("offline", receipt["readback_error"])

    def test_missing_completion_task_is_rejected_before_post(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "test-tmp") as tmp:
            run = Path(tmp)
            view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1, "revision": 3}
            argv = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                    "--run-dir", str(run), "--action", "complete", "--task-id", "n", "--data", '{"result":{}}']
            with patch.object(sys, "argv", argv), patch.object(client, "request", return_value=verified_view(view)) as req, \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(client.main(), 2)
            self.assertEqual(req.call_count, 1)
            self.assertFalse((run / "commands").exists())

    def test_marked_review_preflight_failure_stops_before_post(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "test-tmp") as tmp:
            run = Path(tmp)
            view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1, "revision": 3,
                    "nodes": [{"id": "REVIEW", "stage": "v42_version_review"}]}
            argv = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                    "--run-dir", str(run), "--action", "complete", "--task-id", "REVIEW",
                    "--data", '{"result":{"task_id":"REVIEW"}}']
            with patch.object(sys, "argv", argv), patch.object(client, "request", return_value=verified_view(view)) as req, \
                    patch.object(assembler, "validate_review_completion", side_effect=ValueError("missing draft evidence")), \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(client.main(), 2)
            self.assertEqual(req.call_count, 1)
            self.assertFalse((run / "commands").exists())

    def test_patch_with_new_unreviewed_document_stops_before_post(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "test-tmp") as tmp:
            run = Path(tmp)
            view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1,
                    "revision": 3, "nodes": []}
            data = {"plan": {"tasks": [{"task_id": "DOCX", "stage": "v42_docx", "depends_on": []}]}}
            data_path = run / "patch-data.json"
            data_path.write_text(json.dumps(data), encoding="utf-8")
            argv = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                    "--run-dir", str(run), "--action", "patch-plan", "--data-file", str(data_path)]
            with patch.object(sys, "argv", argv), patch.object(client, "request", return_value=verified_view(view)) as req, \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(client.main(), 2)
            self.assertEqual(req.call_count, 1)
            self.assertFalse((run / "commands").exists())

    def test_patch_changing_upstream_review_stops_before_post(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "test-tmp") as tmp:
            run = Path(tmp)
            view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1, "revision": 3,
                    "nodes": [{"id": "WRITE", "title": "WRITE", "stage": "v42_answer", "dependsOn": [], "acceptanceCriteria": []},
                              {"id": "REVIEW", "title": "REVIEW", "stage": "v42_version_review", "dependsOn": ["WRITE"], "acceptanceCriteria": []},
                              {"id": "DOCX", "title": "DOCX", "stage": "v42_docx", "dependsOn": ["WRITE", "REVIEW"], "acceptanceCriteria": []}]}
            plan = {"tasks": [{"task_id": "WRITE", "stage": "v42_answer", "depends_on": []},
                              {"task_id": "REVIEW", "stage": "v42_version_review", "depends_on": []},
                              {"task_id": "DOCX", "stage": "v42_docx", "depends_on": ["WRITE", "REVIEW"]}]}
            data_path = run / "patch-data.json"
            data_path.write_text(json.dumps({"plan": plan}), encoding="utf-8")
            argv = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                    "--run-dir", str(run), "--action", "patch-plan", "--data-file", str(data_path)]
            with patch.object(sys, "argv", argv), patch.object(client, "request", return_value=verified_view(view)) as req, \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(client.main(), 2)
            self.assertEqual(req.call_count, 1)
            self.assertFalse((run / "commands").exists())


if __name__ == "__main__":
    unittest.main()
