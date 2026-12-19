from __future__ import annotations

import json
import copy
import http.client
from types import SimpleNamespace
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "controller"))
sys.path.insert(0, str(ROOT / "scripts"))
import service
import capture_native_failure_observation


def command_for(view, action="claim", task_id="inspect-ui", data=None, command_id=None):
    return {
        "schema_version": 1,
        "command_id": command_id or str(uuid.uuid4()),
        "run_id": view["runId"],
        "plan_version": view["planVersion"],
        "task_id": task_id,
        "action": action,
        "expected_revision": view["revision"],
        "issued_at": "2026-10-23T00:00:00Z",
        "data": data or {},
    }


def identity_for(view, task_id, agent_id="test-manual-agent", backend="MANUAL_RELAY"):
    node = next(node for node in view["nodes"] if node["id"] == task_id)
    return {"protocol_version": node["attemptProtocolVersion"], "run_id": view["runId"], "node_id": task_id,
            "attempt_id": node["attemptId"], "lease_epoch": node["leaseEpoch"], "dispatch_id": node["dispatchId"],
            "agent_id": agent_id, "execution_backend": backend, "thread_id": None, "turn_id": None}


def link_attempt(controller, task_id, agent_id="test-manual-agent"):
    view = controller.view()
    identity = identity_for(view, task_id, agent_id)
    return controller.submit(command_for(view, action="agent-link", task_id=task_id,
                                         data={"execution_identity": identity}))


class HandlerAuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.server = service.LocalServer(("127.0.0.1", 0), service.Handler)
        self.port = self.server.server_address[1]
        self.interaction = Mock(return_value={"status": "recorded_isolated_demo"})
        self.server.controller = SimpleNamespace(
            token="test-secret", run_id="test-run", authoritative_revision=1,
            snapshot_status="published", view=Mock(return_value={"ok": True, "runId": "test-run"}),
            interaction=self.interaction,
        )
        self.server.serve_ui = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        if self.thread.is_alive():
            self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, method, path, headers=None, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            payload = response.read()
            return response.status, payload
        finally:
            connection.close()

    def test_http_get_requires_exact_cookie_or_bearer(self):
        cookie_name = f"v5_session_{self.port}"
        self.assertEqual(self.request("GET", "/view")[0], 401)
        self.assertEqual(self.request("GET", "/view", {"Cookie": f"other_{cookie_name}=test-secret"})[0], 401)
        self.assertEqual(self.request("GET", "/view", {"Cookie": f"{cookie_name}=test-secret-extra"})[0], 401)
        self.assertEqual(self.request("GET", "/view", {"Cookie": f"{cookie_name}=é"})[0], 401)
        self.assertEqual(self.request("GET", "/view", {"Cookie": f"{cookie_name}=wrong; other_{cookie_name}=test-secret"})[0], 401)
        self.assertEqual(self.request("GET", "/view", {"Cookie": "v5_session=test-secret"})[0], 401)
        self.assertEqual(self.request("GET", "/view", {"Cookie": f"v5_session_{self.port + 1}=test-secret"})[0], 401)
        status, payload = self.request("GET", "/view", {"Cookie": f"theme=dark; {cookie_name}=test-secret; other=1"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["runId"], "test-run")
        status, payload = self.request("GET", "/health", {"Authorization": "Bearer test-secret"})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(payload)["ok"])
        self.assertEqual(json.loads(payload)["controller_build"], service.RUNTIME_BUILD_FINGERPRINT)
        self.assertEqual(self.request("GET", "/health", {"Authorization": "Bearer test-secret-extra"})[0], 401)

    def test_http_write_route_keeps_cookie_auth_and_origin_gate(self):
        cookie_name = f"v5_session_{self.port}"
        body = json.dumps({"request_id": "req-1", "kind": "plan", "outcome": "closed", "payload": {}})
        headers = {"Cookie": f"{cookie_name}=test-secret", "Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"}
        status, _ = self.request("POST", "/interaction", headers, body)
        self.assertEqual(status, 200)
        self.interaction.assert_called_once()
        bad_cookie_headers = {**headers, "Cookie": f"other_{cookie_name}=test-secret"}
        self.assertEqual(self.request("POST", "/interaction", bad_cookie_headers, body)[0], 401)
        bad_origin_headers = {**headers, "Origin": "http://127.0.0.1:1"}
        self.assertEqual(self.request("POST", "/interaction", bad_origin_headers, body)[0], 403)
        self.interaction.assert_called_once()

    def test_bearer_auth_still_reaches_shutdown_route(self):
        body = json.dumps({"run_id": "test-run", "pid": os.getpid()})
        headers = {"Authorization": "Bearer test-secret", "Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"}
        status, payload = self.request("POST", "/shutdown", headers, body)
        self.assertEqual(status, 202)
        self.assertEqual(json.loads(payload)["status"], "shutdown_accepted")

class ControllerTests(unittest.TestCase):
    def setUp(self):
        base = ROOT / "test-tmp"
        base.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="v5-controller-", dir=base)
        self.run_dir = Path(self.temp.name) / "run"
        self.controller = service.Controller(self.run_dir, "test-token")
        self.approve_run(self.controller)

    @staticmethod
    def approve_run(controller):
        approval = controller.plan_approval()
        body = {"request_id": approval["request_id"], "run_id": approval["run_id"], "plan_version": approval["plan_version"], "plan_sha256": approval["plan_sha256"], "outcome": "approved", "comment": "unit test approval"}
        controller.submit_plan_decision(body)
        controller.consume_plan_approval({k: body[k] for k in ("request_id", "run_id", "plan_version", "plan_sha256")})

    def tearDown(self):
        self.controller.stop.set()
        self.temp.cleanup()

    def test_state_rejects_invalid_attempt_counter_types(self):
        state = service.helper.read_state(self.controller.state_path)
        for bad in (True, False, -1, 1.0, "1", None):
            candidate = json.loads(json.dumps(state))
            candidate["tasks"][0]["attempts"] = bad
            with self.subTest(attempts=bad), self.assertRaisesRegex(ValueError, "attempts must be a non-negative integer"):
                service.helper.validate_state(candidate)

    def test_registered_v5_run_rejects_compatibility_cli_claim_and_start(self):
        before = self.controller.state_path.read_bytes()
        state = service.helper.read_state(self.controller.state_path)
        for action in ("claim", "start"):
            with self.subTest(action=action):
                result = subprocess.run(
                    [sys.executable, str(ROOT / "controller" / "state" / "workflow_state.py"), action,
                     "--state", str(self.controller.state_path), "--executor", "manual-cli",
                     "--expected-revision", str(state["revision"]), "--task-id", "inspect-ui"],
                    capture_output=True, text=True, encoding="utf-8",
                    env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("authenticated Controller", result.stderr)
                self.assertEqual(self.controller.state_path.read_bytes(), before)
        node = next(item for item in self.controller.view()["nodes"] if item["id"] == "inspect-ui")
        self.assertEqual(node["attempts"], 0)
        self.assertEqual(node["status"], "ready")

    def test_controller_inbox_without_run_metadata_still_rejects_compatibility_cli(self):
        target_dir = self.run_dir / "metadata-recovery-probe"
        target_dir.mkdir()
        state_path = target_dir / "state.json"
        state_path.write_bytes(self.controller.state_path.read_bytes())
        (target_dir / "controller-inbox.sqlite3").write_bytes(b"")
        before = state_path.read_bytes()
        result = subprocess.run(
            [sys.executable, str(ROOT / "controller" / "state" / "workflow_state.py"),
             "claim", "--state", str(state_path), "--executor", "v5-controller",
             "--expected-revision", "1", "--task-id", "inspect-ui"],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Controller inbox exists without V5 run metadata", result.stderr)
        self.assertEqual(state_path.read_bytes(), before)
        node = next(item for item in service.helper.read_state(state_path)["tasks"] if item["task_id"] == "inspect-ui")
        self.assertEqual(node["attempts"], 0)
        self.assertEqual(node["status"], "就绪")

    def test_infrastructure_recovery_credit_is_opt_in_and_capped_at_one(self):
        self.assertEqual(service.helper.workflow_limits(None)["max_infrastructure_recovery_credits_per_task"], 0)
        for invalid in (-1, 2, True, 1.0, "1"):
            with self.subTest(value=invalid), self.assertRaisesRegex(ValueError, "max_infrastructure_recovery_credits_per_task"):
                service.helper.workflow_limits({"max_infrastructure_recovery_credits_per_task": invalid})

    def _blocked_native_attempt_with_recovery_plan(self, run_name="infra-recovery-run", max_attempts=1, failure_attempts=None):
        plan = json.loads(service.PLAN.read_text(encoding="utf-8"))
        plan["limits"] = {"max_parallel_tasks": 1, "max_attempts_per_task": max_attempts,
                           "max_infrastructure_recovery_credits_per_task": 1}
        plan_path = Path(self.temp.name) / f"{run_name}-plan.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        run_dir = Path(self.temp.name) / run_name
        controller = service.Controller(run_dir, f"{run_name}-token", plan_path=plan_path)
        self.addCleanup(controller.stop.set)
        self.approve_run(controller)
        identity = None
        failure_attempt_count = max_attempts if failure_attempts is None else failure_attempts
        for index in range(failure_attempt_count):
            controller.submit(command_for(controller.view(), task_id="inspect-ui"))
            agent_id = f"native-test-agent-{index + 1}"
            identity = identity_for(controller.view(), "inspect-ui", agent_id, "NATIVE_AGENT")
            controller.submit(command_for(controller.view(), action="agent-link", task_id="inspect-ui",
                                          data={"execution_identity": identity}))
            controller.submit(command_for(controller.view(), action="fail", task_id="inspect-ui",
                                          data={"reason": "native Agent terminal; fixture awaits evidence",
                                                "execution_identity": identity}))
            if index < failure_attempt_count - 1:
                controller.submit(command_for(controller.view(), action="retry", task_id="inspect-ui",
                                              data={"reason": "consume a normal attempt"}))
        return controller, identity

    @staticmethod
    def _write_usage_limit_observation(run_dir, identity, message="You've hit your usage limit. Try again at 8:49 PM"):
        raw = {"is_error": True, "message": message}
        evidence_dir = run_dir / "evidence"
        evidence_dir.mkdir(parents=True, exist_ok=True)
        raw_path = evidence_dir / "native-tool-result.json"
        raw_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        identity_path = evidence_dir / "current-execution-identity.json"
        identity_path.write_text(json.dumps(identity, ensure_ascii=False), encoding="utf-8")
        receipt = capture_native_failure_observation.capture(
            run_dir, str(raw_path.relative_to(run_dir)), "evidence/native-terminal.json",
            identity, "USAGE_LIMIT")
        return Path(receipt["path"]), receipt["sha256"]

    def test_infrastructure_credit_is_bound_consumed_monotonically_and_survives_restart(self):
        # A verified infrastructure loss earns its reserve while normal attempts remain.
        controller, first_identity = self._blocked_native_attempt_with_recovery_plan(max_attempts=2, failure_attempts=1)
        path, digest = self._write_usage_limit_observation(controller.run_dir, first_identity)
        request = command_for(controller.view(), action="grant-infra-recovery", task_id="inspect-ui",
                              data={"execution_identity": first_identity,
                                    "evidence_path": str(path.relative_to(controller.run_dir)),
                                    "evidence_sha256": digest})
        grant = controller.submit(request)
        credit = grant["credit"]
        self.assertEqual(credit["source_attempt_id"], first_identity["attempt_id"])
        self.assertEqual(credit["source_lease_epoch"], 1)
        self.assertEqual(controller.view()["nodes"][0]["attempts"], 1)
        self.assertEqual(controller.submit(request), grant)
        view = controller.view()
        self.assertEqual(view["nodes"][0]["infrastructureRecoveryCredits"][0]["status"], "available")

        controller.stop.set()
        restarted = service.Controller(controller.run_dir, "infra-recovery-run-token",
                                      plan_path=Path(self.temp.name) / "infra-recovery-run-plan.json")
        self.addCleanup(restarted.stop.set)
        self.assertEqual(restarted.view()["nodes"][0]["infrastructureRecoveryCredits"][0]["credit_id"], credit["credit_id"])
        # Attempt 2 uses the ordinary budget; the earned reserve remains available.
        restarted.submit(command_for(restarted.view(), action="retry", task_id="inspect-ui",
                                     data={"reason": "retry after verified infrastructure loss"}))
        restarted.submit(command_for(restarted.view(), task_id="inspect-ui"))
        second_identity = identity_for(restarted.view(), "inspect-ui", "native-test-agent-after-infra", "NATIVE_AGENT")
        restarted.submit(command_for(restarted.view(), action="agent-link", task_id="inspect-ui",
                                     data={"execution_identity": second_identity}))
        criteria = next(node for node in restarted.view()["nodes"] if node["id"] == "inspect-ui")["acceptanceCriteria"]
        completion = {"task_id": "inspect-ui", "results": [
            {"criterion_id": criterion["criterion_id"], "passed": True, "evidence": ["note:synthetic accepted output"]}
            for criterion in criteria
        ]}
        restarted.submit(command_for(restarted.view(), action="complete", task_id="inspect-ui",
                                     data={"execution_identity": second_identity, "result": completion}))
        self.assertEqual(restarted.view()["nodes"][0]["infrastructureRecoveryCredits"][0]["status"], "available")
        restarted.submit(command_for(restarted.view(), action="rework", task_id="inspect-ui",
                                     data={"reason": "independent review requests a bounded correction"}))
        restarted.submit(command_for(restarted.view(), task_id="inspect-ui"))
        state = service.helper.read_state(restarted.state_path)
        node = next(item for item in state["tasks"] if item["task_id"] == "inspect-ui")
        self.assertEqual((node["attempts"], node["lease_epoch"]), (3, 3))
        self.assertNotEqual(node["attempt_id"], second_identity["attempt_id"])
        self.assertEqual(node["infrastructure_recovery_credits"][0]["status"], "consumed")
        self.assertEqual(node["infrastructure_recovery_credits"][0]["consumed_by_attempt_id"], node["attempt_id"])
        self.assertEqual(node["infrastructure_recovery_credits"][0]["consumed_lease_epoch"], node["lease_epoch"])
        invalid_state = json.loads(json.dumps(state))
        invalid_credit = next(item for item in invalid_state["tasks"] if item["task_id"] == "inspect-ui")["infrastructure_recovery_credits"][0]
        invalid_credit["consumed_lease_epoch"] = 2
        with self.assertRaisesRegex(ValueError, "beyond the normal attempt cap"):
            service.helper.validate_state(invalid_state)
        with self.assertRaisesRegex(RuntimeError, "attempt_id mismatch"):
            restarted.submit(command_for(restarted.view(), action="agent-link", task_id="inspect-ui",
                                          data={"execution_identity": first_identity}))

    def test_recovery_credit_rejects_content_unknown_cancel_and_accepted_outcomes(self):
        controller, identity = self._blocked_native_attempt_with_recovery_plan("infra-negative")
        raw = {"is_error": True, "message": "answer content error: revise the argument"}
        path = controller.run_dir / "evidence" / "invalid-native-terminal.json"
        envelope = {"schema_version": 1, "kind": "codex_native_agent_terminal_observation",
                    "identity": identity, "observed_status": "terminated", "failure_code": "USAGE_LIMIT",
                    "observer": "codex_main_agent", "observed_at": "2026-11-15T00:00:00Z",
                    "raw_tool_result": raw,
                    "raw_tool_result_sha256": __import__("hashlib").sha256(service.canonical_json(raw)).hexdigest()}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
        digest = __import__("hashlib").sha256(path.read_bytes()).hexdigest()
        bad = command_for(controller.view(), action="grant-infra-recovery", task_id="inspect-ui",
                          data={"execution_identity": identity, "evidence_path": str(path.relative_to(controller.run_dir)),
                                "evidence_sha256": digest})
        with self.assertRaisesRegex(RuntimeError, "does not substantiate a usage-limit"):
            controller.submit(bad)
        self.assertEqual(controller.view()["nodes"][0]["attempts"], 1)
        self.assertEqual(controller.view()["nodes"][0]["infrastructureRecoveryCredits"], [])

        # A successful native completion is never reclassified as an infrastructure failure.
        plan = json.loads(service.PLAN.read_text(encoding="utf-8"))
        plan["limits"] = {"max_parallel_tasks": 1, "max_attempts_per_task": 1,
                           "max_infrastructure_recovery_credits_per_task": 1}
        plan_path = Path(self.temp.name) / "infra-accepted-plan.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        accepted = service.Controller(Path(self.temp.name) / "infra-accepted", "infra-accepted-token", plan_path=plan_path)
        self.addCleanup(accepted.stop.set)
        self.approve_run(accepted)
        accepted.submit(command_for(accepted.view(), task_id="inspect-ui"))
        accepted_identity = identity_for(accepted.view(), "inspect-ui", "accepted-agent", "NATIVE_AGENT")
        accepted.submit(command_for(accepted.view(), action="agent-link", task_id="inspect-ui",
                                    data={"execution_identity": accepted_identity}))
        result = {"task_id": "inspect-ui", "results": [{"criterion_id": "model-valid", "passed": True,
                  "evidence": ["note:accepted"]}], "artifact_paths": []}
        accepted.submit(command_for(accepted.view(), action="complete", task_id="inspect-ui",
                                    data={"result": result, "execution_identity": accepted_identity}))
        good_path, good_digest = self._write_usage_limit_observation(accepted.run_dir, accepted_identity)
        good = command_for(accepted.view(), action="grant-infra-recovery", task_id="inspect-ui",
                           data={"execution_identity": accepted_identity,
                                 "evidence_path": str(good_path.relative_to(accepted.run_dir)),
                                 "evidence_sha256": good_digest})
        with self.assertRaisesRegex(RuntimeError, "already has an accepted completion"):
            accepted.submit(good)

        # UNKNOWN must be reconciled before any credit request.
        unknown_plan = json.loads(service.PLAN.read_text(encoding="utf-8"))
        unknown_plan["limits"] = {"max_parallel_tasks": 1, "max_attempts_per_task": 1,
                                  "max_infrastructure_recovery_credits_per_task": 1}
        unknown_plan_path = Path(self.temp.name) / "infra-unknown-plan.json"
        unknown_plan_path.write_text(json.dumps(unknown_plan, ensure_ascii=False), encoding="utf-8")
        unknown = service.Controller(Path(self.temp.name) / "infra-unknown", "infra-unknown-token", plan_path=unknown_plan_path)
        self.addCleanup(unknown.stop.set)
        self.approve_run(unknown)
        unknown.submit(command_for(unknown.view(), task_id="inspect-ui"))
        unknown_identity = identity_for(unknown.view(), "inspect-ui", "unknown-agent", "NATIVE_AGENT")
        unknown.submit(command_for(unknown.view(), action="agent-link", task_id="inspect-ui",
                                  data={"execution_identity": unknown_identity}))
        unknown.submit(command_for(unknown.view(), action="resume", task_id=None))
        unknown_path, unknown_digest = self._write_usage_limit_observation(unknown.run_dir, unknown_identity)
        unknown_request = command_for(unknown.view(), action="grant-infra-recovery", task_id="inspect-ui",
                                     data={"execution_identity": unknown_identity,
                                           "evidence_path": str(unknown_path.relative_to(unknown.run_dir)),
                                           "evidence_sha256": unknown_digest})
        with self.assertRaisesRegex(RuntimeError, "required terminal status"):
            unknown.submit(unknown_request)

        # A user cancellation cannot mint recovery credit, even with an otherwise eligible cause envelope.
        cancel_plan = json.loads(service.PLAN.read_text(encoding="utf-8"))
        cancel_plan["limits"] = {"max_parallel_tasks": 1, "max_attempts_per_task": 1,
                                  "max_infrastructure_recovery_credits_per_task": 1}
        cancel_plan_path = Path(self.temp.name) / "infra-cancel-plan.json"
        cancel_plan_path.write_text(json.dumps(cancel_plan, ensure_ascii=False), encoding="utf-8")
        cancelled = service.Controller(Path(self.temp.name) / "infra-cancel", "infra-cancel-token", plan_path=cancel_plan_path)
        self.addCleanup(cancelled.stop.set)
        self.approve_run(cancelled)
        cancelled.submit(command_for(cancelled.view(), task_id="inspect-ui"))
        cancel_identity = identity_for(cancelled.view(), "inspect-ui", "cancel-agent", "NATIVE_AGENT")
        cancelled.submit(command_for(cancelled.view(), action="agent-link", task_id="inspect-ui",
                                     data={"execution_identity": cancel_identity}))
        cancelled.submit(command_for(cancelled.view(), action="cancel", task_id="inspect-ui",
                                     data={"reason": "user cancellation", "execution_identity": cancel_identity}))
        cancel_path, cancel_digest = self._write_usage_limit_observation(cancelled.run_dir, cancel_identity)
        cancel_request = command_for(cancelled.view(), action="grant-infra-recovery", task_id="inspect-ui",
                                     data={"execution_identity": cancel_identity,
                                           "evidence_path": str(cancel_path.relative_to(cancelled.run_dir)),
                                           "evidence_sha256": cancel_digest})
        with self.assertRaisesRegex(RuntimeError, "user-cancelled|must be blocked or failed"):
            cancelled.submit(cancel_request)

    def test_duplicate_recovery_requests_and_concurrent_competitors_never_multiply_credit(self):
        controller, identity = self._blocked_native_attempt_with_recovery_plan("infra-duplicates")
        path, digest = self._write_usage_limit_observation(controller.run_dir, identity)
        view = controller.view()
        command = command_for(view, action="grant-infra-recovery", task_id="inspect-ui",
                              data={"execution_identity": identity,
                                    "evidence_path": str(path.relative_to(controller.run_dir)),
                                    "evidence_sha256": digest})
        competitor = command_for(view, action="grant-infra-recovery", task_id="inspect-ui",
                                  data=command["data"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda item: self._capture_submit(controller, item), (command, competitor)))
        accepted = [item for item in outcomes if isinstance(item, dict)]
        self.assertEqual(len(accepted), 1)
        state = service.helper.read_state(controller.state_path)
        node = next(item for item in state["tasks"] if item["task_id"] == "inspect-ui")
        self.assertEqual(len(node["infrastructure_recovery_credits"]), 1)
        duplicate = command_for(controller.view(), action="grant-infra-recovery", task_id="inspect-ui",
                                data=command["data"])
        receipt = controller.submit(duplicate)
        self.assertEqual(receipt["credit"]["credit_id"], node["infrastructure_recovery_credits"][0]["credit_id"])
        self.assertEqual(len(service.helper.read_state(controller.state_path)["tasks"][0]["infrastructure_recovery_credits"]), 1)

    def test_unknown_native_failure_must_reconcile_with_bound_evidence_before_credit(self):
        plan = json.loads(service.PLAN.read_text(encoding="utf-8"))
        plan["limits"] = {"max_parallel_tasks": 1, "max_attempts_per_task": 1,
                          "max_infrastructure_recovery_credits_per_task": 1}
        plan_path = Path(self.temp.name) / "infra-reconcile-plan.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        controller = service.Controller(Path(self.temp.name) / "infra-reconcile", "infra-reconcile-token", plan_path=plan_path)
        self.addCleanup(controller.stop.set)
        self.approve_run(controller)
        controller.submit(command_for(controller.view(), task_id="inspect-ui"))
        identity = identity_for(controller.view(), "inspect-ui", "native-test-agent", "NATIVE_AGENT")
        controller.submit(command_for(controller.view(), action="agent-link", task_id="inspect-ui",
                                      data={"execution_identity": identity}))
        controller.submit(command_for(controller.view(), action="resume", task_id=None))
        path, digest = self._write_usage_limit_observation(controller.run_dir, identity)
        reconcile = command_for(controller.view(), action="reconcile", task_id="inspect-ui",
                                data={"reason": "原生回执确认额度耗尽", "outcome": "FAILED",
                                      "execution_identity": identity,
                                      "failure_evidence": {"path": str(path.relative_to(controller.run_dir)),
                                                           "sha256": digest}})
        result = controller.submit(reconcile)
        self.assertEqual(result["status"], "失败")
        state = service.helper.read_state(controller.state_path)
        failure_event = next(event for event in reversed(state["execution_log"])
                             if event["action"] == "reconcile_failed")
        self.assertEqual((failure_event["attempt_id"], failure_event["lease_epoch"], failure_event["agent_id"]),
                         (identity["attempt_id"], identity["lease_epoch"], identity["agent_id"]))
        grant = command_for(controller.view(), action="grant-infra-recovery", task_id="inspect-ui",
                            data={"execution_identity": identity,
                                  "evidence_path": str(path.relative_to(controller.run_dir)),
                                  "evidence_sha256": digest})
        credit_result = controller.submit(grant)
        self.assertEqual(credit_result["credit"]["source_attempt_id"], identity["attempt_id"])
        with self.assertRaisesRegex(RuntimeError, "cannot start from status 失败"):
            controller.submit(command_for(controller.view(), task_id="inspect-ui"))
        retried = command_for(controller.view(), action="retry", task_id="inspect-ui",
                              data={"reason": "consume one approved infrastructure recovery credit"})
        controller.submit(retried)
        claimed = controller.submit(command_for(controller.view(), task_id="inspect-ui"))
        self.assertEqual((claimed["attempts"], claimed["lease_epoch"]), (2, 2))

    def test_infrastructure_observation_rejects_bad_timestamp_and_tampered_hash(self):
        controller, identity = self._blocked_native_attempt_with_recovery_plan("infra-bad-evidence")
        path, digest = self._write_usage_limit_observation(controller.run_dir, identity)
        observation = json.loads(path.read_text(encoding="utf-8"))
        observation["observed_at"] = "yesterday-ish"
        path.write_text(json.dumps(observation, ensure_ascii=False), encoding="utf-8")
        wrong_digest = command_for(controller.view(), action="grant-infra-recovery", task_id="inspect-ui",
                                   data={"execution_identity": identity,
                                         "evidence_path": str(path.relative_to(controller.run_dir)),
                                         "evidence_sha256": digest})
        with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
            controller.submit(wrong_digest)
        digest = __import__("hashlib").sha256(path.read_bytes()).hexdigest()
        bad_time = command_for(controller.view(), action="grant-infra-recovery", task_id="inspect-ui",
                                data={"execution_identity": identity,
                                      "evidence_path": str(path.relative_to(controller.run_dir)),
                                      "evidence_sha256": digest})
        with self.assertRaisesRegex(RuntimeError, "ISO-8601 timestamp"):
            controller.submit(bad_time)
        self.assertEqual(controller.view()["nodes"][0]["infrastructureRecoveryCredits"], [])

    def test_old_infrastructure_attempt_cannot_compensate_for_later_content_failure(self):
        plan = json.loads(service.PLAN.read_text(encoding="utf-8"))
        plan["limits"] = {"max_parallel_tasks": 1, "max_attempts_per_task": 2,
                          "max_infrastructure_recovery_credits_per_task": 1}
        plan_path = Path(self.temp.name) / "infra-stale-plan.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        controller = service.Controller(Path(self.temp.name) / "infra-stale", "infra-stale-token", plan_path=plan_path)
        self.addCleanup(controller.stop.set)
        self.approve_run(controller)
        controller.submit(command_for(controller.view(), task_id="inspect-ui"))
        first_identity = identity_for(controller.view(), "inspect-ui", "native-attempt-one", "NATIVE_AGENT")
        controller.submit(command_for(controller.view(), action="agent-link", task_id="inspect-ui",
                                      data={"execution_identity": first_identity}))
        controller.submit(command_for(controller.view(), action="fail", task_id="inspect-ui",
                                      data={"reason": "attempt one ended with a tool usage limit",
                                            "execution_identity": first_identity}))
        controller.submit(command_for(controller.view(), action="retry", task_id="inspect-ui",
                                      data={"reason": "ordinary retry under normal budget"}))
        controller.submit(command_for(controller.view(), task_id="inspect-ui"))
        second_identity = identity_for(controller.view(), "inspect-ui", "native-attempt-two", "NATIVE_AGENT")
        controller.submit(command_for(controller.view(), action="agent-link", task_id="inspect-ui",
                                      data={"execution_identity": second_identity}))
        controller.submit(command_for(controller.view(), action="fail", task_id="inspect-ui",
                                      data={"reason": "content review failed", "execution_identity": second_identity}))
        path, digest = self._write_usage_limit_observation(controller.run_dir, first_identity)
        stale = command_for(controller.view(), action="grant-infra-recovery", task_id="inspect-ui",
                            data={"execution_identity": first_identity,
                                  "evidence_path": str(path.relative_to(controller.run_dir)),
                                  "evidence_sha256": digest})
        with self.assertRaisesRegex(RuntimeError, "current attempt identity"):
            controller.submit(stale)
        self.assertEqual(controller.view()["nodes"][0]["infrastructureRecoveryCredits"], [])

    @staticmethod
    def _capture_submit(controller, command):
        try:
            return controller.submit(command)
        except Exception as exc:
            return exc

    def test_plan_metadata_survives_snapshot_and_restart(self):
        plan = json.loads(service.PLAN.read_text(encoding="utf-8"))
        first = plan["tasks"][0]
        first["role"] = "法条核验员"
        first["stage"] = "现行法核验"
        first["detail"] = "核验法律依据与生效日期"
        plan_path = Path(self.temp.name) / "metadata-plan.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        run_dir = Path(self.temp.name) / "metadata-run"
        controller = service.Controller(run_dir, "test-token", plan_path=plan_path)
        try:
            node = next(n for n in controller.view()["nodes"] if n["id"] == first["task_id"])
            self.assertEqual((node["role"], node["stage"], node["detail"]),
                             ("法条核验员", "现行法核验", "核验法律依据与生效日期"))
            resumed = service.Controller(run_dir, "test-token", plan_path=plan_path)
            try:
                node = next(n for n in resumed.view()["nodes"] if n["id"] == first["task_id"])
                self.assertEqual(node["role"], "法条核验员")
                self.assertEqual(node["detail"], "核验法律依据与生效日期")
            finally:
                resumed.stop.set()
        finally:
            controller.stop.set()

    def test_restart_recovers_exact_approved_plan_digest_when_state_merges_legacy_fields(self):
        plan = json.loads(service.PLAN.read_text(encoding="utf-8"))
        next(task for task in plan["tasks"] if task["task_id"] == "inspect-ui")["detail"] = "legacy approved detail retained by the state merge"
        plan_path = Path(self.temp.name) / "legacy-plan-v2.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        run_dir = Path(self.temp.name) / "legacy-plan-run"
        controller = service.Controller(run_dir, "test-token", plan_path=plan_path)
        self.approve_run(controller)
        try:
            original = controller.view()
            revised = json.loads(service.PLAN.read_text(encoding="utf-8"))
            target = next(task for task in revised["tasks"] if task["task_id"] == "inspect-ui")
            target["title"] = "Updated UI inspection"
            plan_path.write_text(json.dumps(revised, ensure_ascii=False), encoding="utf-8")
            controller.submit(command_for(original, action="patch-plan", task_id=None,
                                           data={"plan": revised}))
            approval = controller.plan_approval()
            self.approve_run(controller)
            state = service.helper.read_state(controller.state_path)
            version = state["plan_version"]
            self.assertEqual(approval["plan_version"], version)

            # Older Controllers bound approval to the submitted plan bytes,
            # while the merged state retains omitted legacy detail fields.
            legacy_digest = service.hashlib.sha256(plan_path.read_bytes()).hexdigest()
            with controller._db() as db:
                row = db.execute("SELECT request_id,decision_json,consume_json FROM plan_approvals WHERE run_id=? AND plan_version=?",
                                 (state["run_id"], version)).fetchone()
                decision = json.loads(row["decision_json"])
                consumed = json.loads(row["consume_json"])
                decision["plan_sha256"] = legacy_digest
                consumed["plan_sha256"] = legacy_digest
                db.execute("UPDATE plan_approvals SET plan_sha256=?,decision_json=?,consume_json=? WHERE request_id=?",
                           (legacy_digest, json.dumps(decision), json.dumps(consumed), row["request_id"]))

            before_revision = state["revision"]
            restarted = service.Controller(run_dir, "test-token", plan_path=plan_path)
            try:
                self.assertEqual(restarted.plan_sha256, legacy_digest)
                self.assertEqual(restarted.plan_approval()["status"], "consumed")
                self.assertEqual(restarted.view()["revision"], before_revision)
                self.assertEqual(service.helper.read_state(restarted.state_path)["revision"], before_revision)
            finally:
                restarted.stop.set()
        finally:
            controller.stop.set()

    def test_reconcile_unknown_accepts_verified_evidence_and_unlocks_join(self):
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-controller"))
        link_attempt(self.controller, "inspect-ui", "manual-ui")
        link_attempt(self.controller, "inspect-controller", "manual-controller")
        self.controller.submit(command_for(self.controller.view(), action="resume", task_id=None))
        unknown = self.controller.view()
        self.assertEqual(next(n for n in unknown["nodes"] if n["id"] == "inspect-ui")["status"], "unknown")

        result = {"task_id": "inspect-ui", "results": [
            {"criterion_id": "model-valid", "passed": True, "evidence": ["note:verified native Agent output"]}
        ], "artifact_paths": []}
        receipt = self.controller.submit(command_for(unknown, action="reconcile", task_id="inspect-ui",
                                                     data={"result": result, "reason": "reviewed original Agent result",
                                                           "execution_identity": identity_for(unknown, "inspect-ui", "manual-ui")}))
        self.assertEqual(receipt["status"], "已完成")
        mid = self.controller.view()
        self.assertEqual(next(n for n in mid["nodes"] if n["id"] == "inspect-ui")["status"], "completed")
        self.assertEqual(next(n for n in mid["nodes"] if n["id"] == "integration-check")["status"], "waiting_dependencies")

        second = {"task_id": "inspect-controller", "results": [
            {"criterion_id": "controller-valid", "passed": True, "evidence": ["note:verified original Agent result"]}
        ], "artifact_paths": []}
        self.controller.submit(command_for(mid, action="reconcile", task_id="inspect-controller",
                                            data={"result": second, "execution_identity": identity_for(mid, "inspect-controller", "manual-controller")}))
        unlocked = self.controller.view()
        self.assertEqual(next(n for n in unlocked["nodes"] if n["id"] == "integration-check")["status"], "ready")

    def test_reconcile_rejects_conflicting_retry_and_unsafe_evidence(self):
        self.controller.submit(command_for(self.controller.view()))
        linked = link_attempt(self.controller, "inspect-ui")
        self.controller.submit(command_for(self.controller.view(), action="resume", task_id=None))
        view = self.controller.view()
        result = {"task_id": "inspect-ui", "results": [
            {"criterion_id": "model-valid", "passed": True, "evidence": ["note:verified"]}
        ], "artifact_paths": []}
        with self.assertRaisesRegex(RuntimeError, "both verified result and retry_unstarted"):
            self.controller.submit(command_for(view, action="reconcile",
                                               data={"result": result, "retry_unstarted": True,
                                                     "execution_identity": identity_for(view, "inspect-ui")}))
        later = self.controller.view()
        unsafe = {**result, "artifact_paths": ["C:/Windows/win.ini"]}
        with self.assertRaisesRegex(RuntimeError, "outside isolated run"):
            self.controller.submit(command_for(later, action="reconcile", data={"result": unsafe,
                "execution_identity": identity_for(later, "inspect-ui")}))

    def test_precommit_failure_is_rejected_without_authoritative_change(self):
        view = self.controller.view()
        command = command_for(view)
        before = service.helper.read_state(self.controller.state_path)
        with patch.object(service.helper, "mutate", side_effect=OSError("injected before helper commit")):
            with self.assertRaisesRegex(RuntimeError, "injected before helper commit"):
                self.controller.submit(command)
        after = service.helper.read_state(self.controller.state_path)
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(after["execution_log"], before["execution_log"])
        with self.controller._db() as db:
            row = db.execute("SELECT status FROM commands WHERE command_id=?", (command["command_id"],)).fetchone()
        self.assertEqual(row["status"], "rejected")
        with self.assertRaisesRegex(RuntimeError, "injected before helper commit"):
            self.controller.submit(command)

    def test_postcommit_exception_returns_authoritative_receipt_and_same_process_replay(self):
        view = self.controller.view()
        command = command_for(view)
        raised = False

        def fail_once(point):
            nonlocal raised
            if point == "after_state_commit_before_sqlite_receipt" and not raised:
                raised = True
                raise OSError("injected after authoritative commit")

        self.controller._fault_hook = fail_once
        result = self.controller.submit(command)
        self.controller._fault_hook = None
        state = service.helper.read_state(self.controller.state_path)
        self.assertEqual(result["revision"], view["revision"] + 1)
        self.assertEqual(result, self.controller.submit(command))
        self.assertEqual(state["revision"], result["revision"])
        self.assertEqual(state["checkpoint"]["revision"], result["revision"])
        self.assertEqual(sum(e.get("controller_command", {}).get("command_id") == command["command_id"] for e in state["execution_log"]), 1)
        with self.controller._db() as db:
            row = db.execute("SELECT status,result_json FROM commands WHERE command_id=?", (command["command_id"],)).fetchone()
        self.assertEqual(row["status"], "committed")
        self.assertEqual(json.loads(row["result_json"]), result)

    def test_restart_repairs_legacy_rejected_receipt_after_authoritative_commit(self):
        view = self.controller.view()
        command = command_for(view)
        body = service.canonical_json(command).decode("utf-8")
        digest = __import__("hashlib").sha256(body.encode()).hexdigest()
        with self.controller._db() as db:
            db.execute("INSERT INTO commands(command_id,body_hash,body_json,status,expected_revision,received_at,updated_at) VALUES(?,?,?,?,?,?,?)", (command["command_id"], digest, body, "processing", view["revision"], service.utc_now(), service.utc_now()))

        class SimulatedCrash(Exception):
            pass

        self.controller._fault_hook = lambda point: (_ for _ in ()).throw(SimulatedCrash(point)) if point == "after_state_commit_before_sqlite_receipt" else None
        with self.assertRaises(SimulatedCrash):
            self.controller._process(command)
        with self.controller._db() as db:
            db.execute("UPDATE commands SET status='rejected',result_json=? WHERE command_id=?", (json.dumps({"error": "legacy worker classification"}), command["command_id"]))

        recovered = service.Controller(self.run_dir, "test-token")
        try:
            with recovered._db() as db:
                row = db.execute("SELECT status,result_json FROM commands WHERE command_id=?", (command["command_id"],)).fetchone()
            state = service.helper.read_state(recovered.state_path)
            self.assertEqual(row["status"], "committed")
            receipt = recovered._command_record(state, command["command_id"])["receipt"]
            self.assertEqual(json.loads(row["result_json"]), receipt)
            self.assertEqual(recovered.submit(command), receipt)
            self.assertEqual(sum(e.get("controller_command", {}).get("command_id") == command["command_id"] for e in state["execution_log"]), 1)
        finally:
            recovered.stop.set()

    def test_process_exit_after_state_commit_recovers_on_controller_restart(self):
        view = self.controller.view()
        command = command_for(view)
        runner = (
            "import json,os,sys; from pathlib import Path; "
            "sys.path.insert(0,sys.argv[1]); import service; "
            "controller=service.Controller(Path(sys.argv[2]),'test-token'); "
            "controller._fault_hook=lambda point: os._exit(77) if point == 'after_state_commit_before_sqlite_receipt' else None; "
            "controller.submit(json.loads(sys.argv[3])); os._exit(0)"
        )
        child = subprocess.run(
            [sys.executable, "-c", runner, str(ROOT / "controller"), str(self.run_dir), json.dumps(command)],
            cwd=ROOT, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(child.returncode, 77, msg=child.stderr)
        state = service.helper.read_state(self.controller.state_path)
        self.assertEqual(state["revision"], view["revision"] + 1)
        self.assertEqual(state["checkpoint"]["revision"], state["revision"])
        self.controller.stop.set()
        self.controller.worker.join(timeout=2)

        recovered = service.Controller(self.run_dir, "test-token")
        try:
            with recovered._db() as db:
                row = db.execute("SELECT status,result_json FROM commands WHERE command_id=?", (command["command_id"],)).fetchone()
            receipt = recovered._command_record(service.helper.read_state(recovered.state_path), command["command_id"])["receipt"]
            self.assertEqual(row["status"], "committed")
            self.assertEqual(json.loads(row["result_json"]), receipt)
            self.assertEqual(recovered.submit(command), receipt)
            state = service.helper.read_state(recovered.state_path)
            self.assertEqual(sum(e.get("controller_command", {}).get("command_id") == command["command_id"] for e in state["execution_log"]), 1)
        finally:
            recovered.stop.set()

    def test_initial_view_is_real_state_snapshot_and_bound_run(self):
        view = self.controller.view()
        self.assertTrue(view["ok"])
        self.assertEqual(view["source"], "isolated")
        self.assertEqual(view["buildStatus"], "confirmed_match")
        self.assertTrue(view["executionReady"])
        self.assertEqual(view["controllerBuild"], service.RUNTIME_BUILD_FINGERPRINT)
        self.assertEqual(view["sourceBuild"], service.current_source_fingerprint())
        self.assertEqual(view["controllerBuild"]["service_sha256"], service._file_sha256(Path(service.__file__).resolve()))
        self.assertEqual(view["controllerBuild"]["workflow_state_sha256"], service._file_sha256(service.HELPER_PATH.resolve()))
        self.assertEqual(view["revision"], 1)
        self.assertEqual([n["rawStatus"] for n in view["nodes"]], ["就绪", "就绪", "等待依赖"])
        self.assertEqual(view["edges"], [["inspect-ui", "integration-check"], ["inspect-controller", "integration-check"]])
        self.assertEqual([n["status"] for n in view["nodes"]], ["ready", "ready", "waiting_dependencies"])

    def test_source_build_drift_is_visible_and_fails_closed_for_all_writes(self):
        current = service.current_source_fingerprint()
        stale = dict(current)
        stale["service_sha256"] = "0" * 64
        before = service.helper.read_state(self.controller.state_path)
        approval = self.controller.plan_approval()
        decision = {key: approval[key] for key in ("request_id", "run_id", "plan_version", "plan_sha256")}
        decision.update(outcome="approved", comment="unit test approval")
        with patch.object(service, "current_source_fingerprint", return_value=stale):
            view = self.controller.view()
            self.assertTrue(view["ok"])  # diagnostics remain readable while execution is blocked
            self.assertEqual(view["buildStatus"], "mismatch")
            self.assertFalse(view["executionReady"])
            with self.assertRaisesRegex(RuntimeError, "source build mismatch"):
                self.controller.submit(command_for(view))
            with self.assertRaisesRegex(RuntimeError, "source build mismatch"):
                self.controller._process(command_for(view))
            with self.assertRaisesRegex(RuntimeError, "source build mismatch"):
                self.controller.submit_plan_decision(decision)
            with self.assertRaisesRegex(RuntimeError, "source build mismatch"):
                self.controller.consume_plan_approval({key: decision[key] for key in ("request_id", "run_id", "plan_version", "plan_sha256")})
            with self.assertRaisesRegex(RuntimeError, "source build mismatch"):
                self.controller.interaction({"request_id": "drift-probe", "kind": "plan", "outcome": "closed", "payload": {}})
        after = service.helper.read_state(self.controller.state_path)
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual([task["attempts"] for task in after["tasks"]], [task["attempts"] for task in before["tasks"]])
        self.assertEqual(view["nodes"][0]["input"], None)
        self.assertEqual(view["nodes"][0]["stage"], "并行验证")
        self.assertEqual(view["events"][0]["action"], "initialize")
        self.assertNotIn("reason", view["events"][0])

    def test_unknown_and_cancelled_keep_distinct_projection(self):
        first = self.controller.view()
        self.controller.submit(command_for(first, task_id="inspect-ui"))
        resume_command = command_for(self.controller.view(), action="resume", task_id=None)
        resume_result = self.controller.submit(resume_command)
        self.assertEqual(self.controller.submit(resume_command), resume_result)
        unknown = next(n for n in self.controller.view()["nodes"] if n["id"] == "inspect-ui")
        self.assertEqual((unknown["status"], unknown["rawStatus"]), ("unknown", "unknown"))
        self.controller.submit(command_for(self.controller.view(), action="cancel", task_id="integration-check", data={"reason": "isolated display test"}))
        cancelled = next(n for n in self.controller.view()["nodes"] if n["id"] == "integration-check")
        self.assertEqual((cancelled["status"], cancelled["rawStatus"]), ("cancelled", "cancelled"))

    def test_running_cancel_persists_intent_then_requires_fenced_termination_evidence(self):
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        link_attempt(self.controller, "inspect-ui", "cancel-agent")
        view = self.controller.view()
        identity = identity_for(view, "inspect-ui", "cancel-agent")
        request = command_for(view, action="cancel", task_id="inspect-ui",
            data={"reason": "isolated canary", "execution_identity": identity})
        requested = self.controller.submit(request)
        self.assertEqual(requested["status"], "cancel_requested")
        self.assertEqual(self.controller.submit(request), requested)
        view = self.controller.view()
        node = next(n for n in view["nodes"] if n["id"] == "inspect-ui")
        self.assertEqual(node["rawStatus"], "cancel_requested")
        self.assertTrue(node["cancellationRequested"])
        scheduler = subprocess.run([sys.executable, str(ROOT / "controller" / "state" / "workflow_state.py"),
                                    "next", "--state", str(self.controller.state_path)],
                                   capture_output=True, text=True, encoding="utf-8", check=True,
                                   env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        next_view = json.loads(scheduler.stdout)
        self.assertEqual(next_view["ready_tasks"], [])
        self.assertEqual(next_view["action"], "reconcile")
        with self.assertRaisesRegex(RuntimeError, "reconciliation required before new claims"):
            self.controller.submit(command_for(view, task_id="inspect-controller"))
        view = self.controller.view()

        result = {"task_id": "inspect-ui", "results": [
            {"criterion_id": "model-valid", "passed": True, "evidence": ["note:late completion"]}
        ], "artifact_paths": []}
        with self.assertRaisesRegex(RuntimeError, "revision conflict|cannot complete from status"):
            self.controller.submit(command_for(view, action="complete", task_id="inspect-ui",
                data={"result": result, "execution_identity": identity}))
        view = self.controller.view()
        with self.assertRaisesRegex(RuntimeError, "CANCELLED requires non-empty native termination evidence"):
            self.controller.submit(command_for(view, action="cancel", task_id="inspect-ui",
                data={"outcome": "CANCELLED", "execution_identity": identity}))
        view = self.controller.view()
        done = self.controller.submit(command_for(view, action="cancel", task_id="inspect-ui",
            data={"outcome": "CANCELLED", "execution_identity": identity,
                  "termination_evidence": ["note:native interrupt_agent returned; original Agent wait confirmed interrupted"]}))
        self.assertEqual(done["status"], "cancelled")
        final = next(n for n in self.controller.view()["nodes"] if n["id"] == "inspect-ui")
        self.assertEqual(final["rawStatus"], "cancelled")
        self.assertFalse(final["cancellationRequested"])
        self.assertTrue(final["cancellationEvidence"])

    def test_running_attempt_cannot_be_hidden_with_block(self):
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        link_attempt(self.controller, "inspect-ui", "block-guard-agent")
        view = self.controller.view()
        with self.assertRaisesRegex(RuntimeError, "without a matching terminal Controller receipt cannot be blocked"):
            self.controller.submit(command_for(view, action="block", task_id="inspect-ui",
                                               data={"reason": "do not hide a live native attempt"}))
        node = next(n for n in self.controller.view()["nodes"] if n["id"] == "inspect-ui")
        self.assertEqual(node["rawStatus"], "进行中")
        self.assertEqual(node["agentId"], "block-guard-agent")

    def test_legacy_blocked_live_attempt_requires_reconciliation_before_retry_or_rework(self):
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        link_attempt(self.controller, "inspect-ui", "legacy-blocked-agent")
        old_identity = identity_for(self.controller.view(), "inspect-ui", "legacy-blocked-agent")

        # Recreate the shape written by older Controllers that allowed a live
        # attempt to be hidden behind status=blocked without terminal evidence.
        state = service.helper.read_state(self.controller.state_path)
        task = service.helper.task_map(state)["inspect-ui"]
        task["status"] = "阻塞"
        task["blocker_reason"] = "legacy running-to-block transition"
        # Preserve the current revision: this is a fixture for a historical
        # persisted snapshot, not a Controller mutation being tested here.
        self.controller.state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                                              encoding="utf-8")

        for action in ("retry", "rework"):
            with self.subTest(action=action), self.assertRaisesRegex(
                    RuntimeError, "no matching terminal Controller receipt; reconcile"):
                self.controller.submit(command_for(self.controller.view(), action=action,
                                                   task_id="inspect-ui", data={"reason": "must reconcile first"}))

        uncertain = self.controller.submit(command_for(self.controller.view(), action="reconcile",
                                                        task_id="inspect-ui", data={"reason": "legacy terminal state is unknown"}))
        self.assertEqual(uncertain["status"], "unknown")
        request = self.controller.submit(command_for(self.controller.view(), action="cancel", task_id="inspect-ui",
            data={"reason": "confirm old native Agent termination", "execution_identity": old_identity}))
        self.assertEqual(request["status"], "cancel_requested")
        cancelled = self.controller.submit(command_for(self.controller.view(), action="cancel", task_id="inspect-ui",
            data={"outcome": "CANCELLED", "execution_identity": old_identity,
                  "termination_evidence": ["test fixture: exact old Agent identity confirmed terminated"]}))
        self.assertEqual(cancelled["status"], "cancelled")
        self.controller.submit(command_for(self.controller.view(), action="retry", task_id="inspect-ui",
                                           data={"reason": "retry only after terminal confirmation"}))
        new_attempt = self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        self.assertNotEqual(new_attempt["attempt_id"], old_identity["attempt_id"])
        self.assertEqual(new_attempt["lease_epoch"], old_identity["lease_epoch"] + 1)

    def test_unlinked_running_attempt_cannot_be_failed_without_agent_identity(self):
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        with self.assertRaisesRegex(RuntimeError, "unlinked running attempt cannot be marked failed"):
            self.controller.submit(command_for(self.controller.view(), action="fail", task_id="inspect-ui",
                                               data={"reason": "spawn result is ambiguous"}))
        node = next(n for n in self.controller.view()["nodes"] if n["id"] == "inspect-ui")
        self.assertEqual(node["rawStatus"], "进行中")
        self.assertIsNone(node["agentId"])
        self.controller.submit(command_for(self.controller.view(), action="resume", task_id=None))
        node = next(n for n in self.controller.view()["nodes"] if n["id"] == "inspect-ui")
        self.assertEqual(node["rawStatus"], "unknown")

    def test_legacy_failed_attempt_without_identity_receipt_enters_reconciliation(self):
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        state = service.helper.read_state(self.controller.state_path)
        task = service.helper.task_map(state)["inspect-ui"]
        task["status"] = "失败"
        task["blocker_reason"] = "legacy failure without attempt-bound receipt"
        self.controller.state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                                              encoding="utf-8")
        for action in ("retry", "rework"):
            with self.subTest(action=action), self.assertRaisesRegex(
                    RuntimeError, "no matching terminal Controller receipt; reconcile"):
                self.controller.submit(command_for(self.controller.view(), action=action,
                                                   task_id="inspect-ui", data={"reason": "must reconcile first"}))
        reconciled = self.controller.submit(command_for(self.controller.view(), action="reconcile",
            task_id="inspect-ui", data={"reason": "legacy failure receipt identity is unverified"}))
        self.assertEqual(reconciled["status"], "unknown")

    def test_cancel_complete_race_has_one_winner(self):
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        link_attempt(self.controller, "inspect-ui", "race-agent")
        view = self.controller.view()
        identity = identity_for(view, "inspect-ui", "race-agent")
        cancel = command_for(view, action="cancel", task_id="inspect-ui",
            data={"reason": "race", "execution_identity": identity})
        result = {"task_id": "inspect-ui", "results": [
            {"criterion_id": "model-valid", "passed": True, "evidence": ["note:race completion"]}
        ], "artifact_paths": []}
        complete = command_for(view, action="complete", task_id="inspect-ui",
            data={"result": result, "execution_identity": identity})
        barrier = threading.Barrier(3)
        outcomes = []
        def submit(command):
            barrier.wait()
            try:
                outcomes.append((command["action"], self.controller.submit(command)))
            except Exception as exc:
                outcomes.append((command["action"], exc))
        workers = [threading.Thread(target=submit, args=(cmd,)) for cmd in (cancel, complete)]
        for worker in workers: worker.start()
        barrier.wait()
        for worker in workers: worker.join(timeout=5)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        accepted = [action for action, value in outcomes if isinstance(value, dict)]
        self.assertEqual(len(accepted), 1)
        final = next(n for n in self.controller.view()["nodes"] if n["id"] == "inspect-ui")
        self.assertIn(final["rawStatus"], {"cancel_requested", "已完成"})

    def test_complete_wins_then_cancel_cannot_replace_terminal_state(self):
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        link_attempt(self.controller, "inspect-ui", "complete-first-agent")
        view = self.controller.view()
        identity = identity_for(view, "inspect-ui", "complete-first-agent")
        result = {"task_id": "inspect-ui", "results": [
            {"criterion_id": "model-valid", "passed": True, "evidence": ["note:complete first"]}
        ], "artifact_paths": []}
        self.controller.submit(command_for(view, action="complete", task_id="inspect-ui",
            data={"result": result, "execution_identity": identity}))
        with self.assertRaisesRegex(RuntimeError, "cannot cancel from status|revision conflict"):
            self.controller.submit(command_for(self.controller.view(), action="cancel", task_id="inspect-ui",
                data={"reason": "late cancel", "execution_identity": identity}))
        final = next(n for n in self.controller.view()["nodes"] if n["id"] == "inspect-ui")
        self.assertEqual(final["rawStatus"], "已完成")

    def test_unknown_attempt_can_be_cancelled_then_kept_unknown_without_false_terminal(self):
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        link_attempt(self.controller, "inspect-ui", "unknown-cancel-agent")
        self.controller.submit(command_for(self.controller.view(), action="resume", task_id=None))
        view = self.controller.view()
        identity = identity_for(view, "inspect-ui", "unknown-cancel-agent")
        request = self.controller.submit(command_for(view, action="cancel", task_id="inspect-ui",
            data={"reason": "cancel after interrupted session", "execution_identity": identity}))
        self.assertEqual(request["status"], "cancel_requested")
        view = self.controller.view()
        uncertain = self.controller.submit(command_for(view, action="cancel", task_id="inspect-ui",
            data={"outcome": "UNKNOWN", "reason": "native terminal status unavailable",
                  "execution_identity": identity}))
        self.assertEqual(uncertain["status"], "unknown")
        node = next(n for n in self.controller.view()["nodes"] if n["id"] == "inspect-ui")
        self.assertEqual(node["rawStatus"], "unknown")
        self.assertTrue(node["cancellationRequested"])

    def test_cancel_restart_recovery_and_stale_attempt_fencing(self):
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        link_attempt(self.controller, "inspect-ui", "old-cancel-agent")
        current = self.controller.view()
        old_identity = identity_for(current, "inspect-ui", "old-cancel-agent")
        self.controller.submit(command_for(current, action="cancel", task_id="inspect-ui",
            data={"reason": "restart test", "execution_identity": old_identity}))
        self.controller.stop.set()
        self.controller.worker.join(timeout=2)
        recovered = service.Controller(self.run_dir, "test-token")
        self.controller = recovered
        resumed = self.controller.submit(command_for(self.controller.view(), action="resume", task_id=None))
        self.assertEqual(resumed["run_id"], current["runId"])
        uncertain = self.controller.view()
        node = next(n for n in uncertain["nodes"] if n["id"] == "inspect-ui")
        self.assertEqual(node["rawStatus"], "unknown")
        self.assertTrue(node["cancellationRequested"])
        self.assertEqual(node["attemptId"], old_identity["attempt_id"])
        done = self.controller.submit(command_for(uncertain, action="reconcile", task_id="inspect-ui",
            data={"outcome": "CANCELLED", "reason": "native termination confirmed after reconnect",
                  "execution_identity": old_identity,
                  "termination_evidence": ["note:original Agent result confirmed interrupted"]}))
        self.assertEqual(done["status"], "cancelled")
        self.controller.submit(command_for(self.controller.view(), action="retry", task_id="inspect-ui",
            data={"reason": "operator chose retry after confirmed stop"}))
        self.controller.submit(command_for(self.controller.view(), action="claim", task_id="inspect-ui"))
        link_attempt(self.controller, "inspect-ui", "new-cancel-agent")
        current = self.controller.view()
        result = {"task_id": "inspect-ui", "results": [
            {"criterion_id": "model-valid", "passed": True, "evidence": ["note:stale fencing"]}
        ], "artifact_paths": []}
        with self.assertRaisesRegex(RuntimeError, "attempt_id mismatch"):
            self.controller.submit(command_for(current, action="cancel", task_id="inspect-ui",
                data={"reason": "stale", "execution_identity": old_identity}))
        latest = self.controller.view()
        self.assertEqual(next(n for n in latest["nodes"] if n["id"] == "inspect-ui")["status"], "running")
        with self.assertRaisesRegex(RuntimeError, "attempt_id mismatch"):
            self.controller.submit(command_for(latest, action="complete", task_id="inspect-ui",
                data={"result": result, "execution_identity": old_identity}))
        latest = self.controller.view()
        new_identity = identity_for(latest, "inspect-ui", "new-cancel-agent")
        self.controller.submit(command_for(latest, action="cancel", task_id="inspect-ui",
            data={"reason": "new attempt cancellation", "execution_identity": new_identity}))
        self.controller.submit(command_for(self.controller.view(), action="resume", task_id=None))
        latest = self.controller.view()
        with self.assertRaisesRegex(RuntimeError, "attempt_id mismatch"):
            self.controller.submit(command_for(latest, action="reconcile", task_id="inspect-ui",
                data={"outcome": "CANCELLED", "execution_identity": old_identity,
                      "termination_evidence": ["note:stale cancellation evidence"]}))
        final = next(n for n in self.controller.view()["nodes"] if n["id"] == "inspect-ui")
        self.assertEqual(final["attemptId"], new_identity["attempt_id"])
        self.assertEqual(final["rawStatus"], "unknown")

    def test_early_return_commands_commit_idempotent_receipts(self):
        for action, task_id, data in (
            ("verify-deps", None, {}),
            ("set-checkpoint", None, {"summary": "isolated checkpoint"}),
        ):
            command = command_for(self.controller.view(), action=action, task_id=task_id, data=data)
            result = self.controller.submit(command)
            self.assertEqual(self.controller.submit(command), result)
            state = service.helper.read_state(self.controller.state_path)
            record = self.controller._command_record(state, command["command_id"])
            self.assertEqual(record["receipt"], result)

    def test_patch_ready_node_waits_for_new_dependency(self):
        before = self.controller.view()
        plan = json.loads((ROOT / "controller" / "demo-plan.json").read_text(encoding="utf-8"))
        plan["tasks"].append({"task_id": "new-source", "title": "source", "stage": "source",
                              "depends_on": [], "acceptance_criteria": [{"criterion_id": "proof", "description": "proof", "required": True}]})
        target = next(t for t in plan["tasks"] if t["task_id"] == "inspect-ui")
        target["depends_on"] = ["new-source"]
        self.controller.submit(command_for(before, action="patch-plan", task_id=None, data={"plan": plan}))
        state = service.helper.read_state(self.controller.state_path)
        target = next(t for t in state["tasks"] if t["task_id"] == "inspect-ui")
        self.assertEqual(target["status"], "等待依赖")
        self.assertEqual(target["attempts"], 0)
        self.assertFalse(service.helper.dependency_report(state, target)["passed"])
        self.approve_run(self.controller)
        with self.assertRaisesRegex(RuntimeError, "cannot start from status"):
            self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        current = self.controller.view()
        target = next(n for n in current["nodes"] if n["id"] == "inspect-ui")
        self.assertEqual(target["attempts"], 0)
        self.controller.submit(command_for(current, task_id="new-source"))
        link_attempt(self.controller, "new-source")
        current = self.controller.view()
        result = {"task_id": "new-source", "results": [
            {"criterion_id": "proof", "passed": True, "evidence": ["note:source verified"]}
        ], "artifact_paths": []}
        self.controller.submit(command_for(current, action="complete", task_id="new-source",
            data={"result": result, "execution_identity": identity_for(current, "new-source")}))
        current = self.controller.view()
        target = next(n for n in current["nodes"] if n["id"] == "inspect-ui")
        self.assertEqual(target["status"], "ready")
        self.assertEqual(target["attempts"], 0)
        self.assertEqual(self.controller.submit(command_for(current, task_id="inspect-ui"))["status"], "进行中")

    def test_patch_plan_requires_new_approval_before_dispatch(self):
        old_approval = self.controller.plan_approval()
        initial = self.controller.view()
        plan = json.loads((ROOT / "controller" / "demo-plan.json").read_text(encoding="utf-8"))
        plan["tasks"].append({"task_id": "new-review", "title": "新增复核", "stage": "复核",
                              "depends_on": ["integration-check"],
                              "acceptance_criteria": [{"criterion_id": "new-proof", "description": "proof", "required": True}]})
        command = command_for(initial, action="patch-plan", task_id=None, data={"plan": plan})
        receipt = self.controller.submit(command)
        self.assertEqual(self.controller.submit(command), receipt)
        changed = self.controller.view()
        self.assertEqual(changed["planVersion"], initial["planVersion"] + 1)
        self.assertEqual(changed["revision"], initial["revision"] + 1)
        self.assertIn("new-review", [node["id"] for node in changed["nodes"]])
        new_approval = self.controller.plan_approval()
        self.assertNotEqual(new_approval["request_id"], old_approval["request_id"])
        self.assertEqual(new_approval["status"], "pending")
        with self.assertRaisesRegex(RuntimeError, "approval is not consumed"):
            self.controller.submit(command_for(changed, task_id="inspect-ui"))
        old_decision = {"request_id": old_approval["request_id"], "run_id": old_approval["run_id"],
                        "plan_version": old_approval["plan_version"], "plan_sha256": old_approval["plan_sha256"],
                        "outcome": "approved", "comment": "unit test approval"}
        with self.assertRaisesRegex(ValueError, "obsolete"):
            self.controller.submit_plan_decision(old_decision)
        self.approve_run(self.controller)
        self.assertEqual(self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))["status"], "进行中")

    def test_client_patch_v42_topology_over_real_loopback_http(self):
        """Real Controller and HTTP; plan is synthetic and no Agent is dispatched."""
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(lambda: sys.path.remove(str(ROOT / "scripts")))
        import controller_client
        server = service.LocalServer(("127.0.0.1", 0), service.Handler)
        server.controller = self.controller
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        plan = json.loads((ROOT / "controller" / "demo-plan.json").read_text(encoding="utf-8"))
        criteria = [{"criterion_id": "fixture", "description": "synthetic test", "required": True}]
        plan["tasks"].append({"task_id": "FIXTURE_DOCX", "stage": "v42_docx", "depends_on": [], "acceptance_criteria": copy.deepcopy(criteria)})
        data_path = self.run_dir / "fixture-patch.json"
        data_path.write_text(json.dumps({"plan": plan}), encoding="utf-8")
        args = ["controller_client.py", "--url", url, "--token", "test-token", "--run-dir", str(self.run_dir),
                "--action", "patch-plan", "--data-file", str(data_path)]
        before = self.controller.view()
        with patch.object(sys, "argv", args), redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(controller_client.main(), 2)
        after = self.controller.view()
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual([n["id"] for n in after["nodes"]], [n["id"] for n in before["nodes"]])
        self.assertFalse((self.run_dir / "commands").exists())
        saved_path = self.run_dir / "fixture-saved-command.json"
        saved_path.write_text(json.dumps(command_for(before, action="patch-plan", task_id=None, data={"plan": plan})), encoding="utf-8")
        saved_args = ["controller_client.py", "--url", url, "--token", "test-token", "--run-dir", str(self.run_dir),
                      "--command-file", str(saved_path)]
        with patch.object(sys, "argv", saved_args), redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(controller_client.main(), 2)
        self.assertEqual(self.controller.view()["revision"], before["revision"])
        plan["tasks"][-1]["depends_on"] = ["FIXTURE_RECHECK"]
        plan["tasks"][-1]["acceptance_criteria"].append({
            "criterion_id": "v42-document-contract:v2",
            "description": json.dumps({
            "schema": "v42_document_contract.v2",
            "required_blocks": ["bookbox"],
            "prebuild_review_sections": [
                "layers", "independent_review", "traceability", "law_source_checks",
                "textbook_checks", "argumentation_bundles", "source_material_checks",
                "document_required_blocks",
            ],
            "gate_phase": "prebuild_before_review_complete",
            "recovery_policy": service.v42_admission._checks.DOCUMENT_RECOVERY_POLICY,
            }, separators=(",", ":")),
            "required": True,
        })
        plan["tasks"].extend([
            {"task_id": "FIXTURE_SOURCE", "stage": "v42_source_lock", "depends_on": [], "acceptance_criteria": copy.deepcopy(criteria)},
            {"task_id": "FIXTURE_WRITE", "stage": "v42_answer", "depends_on": ["FIXTURE_SOURCE"], "acceptance_criteria": [
                {"criterion_id": "v42-question:SAMPLE", "description": "synthetic question"},
                {"criterion_id": "answer-evidence-complete", "description": "synthetic evidence"},
            ]},
            {"task_id": "FIXTURE_REVIEW", "stage": "v42_answer_review", "depends_on": ["FIXTURE_WRITE"], "acceptance_criteria": [
                {"criterion_id": "review-integrity", "description": "synthetic review"},
                {"criterion_id": "v42-diagnostic-review:v1", "description": json.dumps({
                    "schema": "v42_diagnostic_review.v1",
                    "verdict_field": "answer_quality_status",
                    "node_completion_means": "diagnostic_report_accepted",
                    "requires_prebuild_gate_pass": False,
                    "final_review_required": True,
                }, separators=(",", ":"))},
            ]},
            {"task_id": "FIXTURE_REVISION", "stage": "v42_answer_revision", "depends_on": ["FIXTURE_REVIEW"], "acceptance_criteria": [
                {"criterion_id": "v42-question:SAMPLE", "description": "synthetic question"},
                {"criterion_id": "answer-evidence-complete", "description": "synthetic revised evidence"},
                {"criterion_id": "v42-revision-policy:v1", "description": json.dumps({
                    "schema": "v42_revision_policy.v1",
                    "max_rework_rounds": 1,
                    "on_review_accepted": "copy_forward_no_change",
                    "on_needs_revision": "fix_only_reported_items",
                    "on_rejected": "stop",
                    "final_review_required": True,
                }, separators=(",", ":"))},
            ]},
            {"task_id": "FIXTURE_REVIEW_FINAL", "stage": "v42_version_review", "depends_on": ["FIXTURE_REVISION"], "acceptance_criteria": [
                {"criterion_id": "review-integrity", "description": "synthetic review"},
                {"criterion_id": "prebuild-gate-pass", "description": "synthetic prebuild contract"},
                {"criterion_id": "v42-version-review-record:v1", "description": json.dumps(
                    service.v42_admission._checks.VERSION_REVIEW_RECORD_CONTRACT, separators=(",", ":"))},
                *[{"criterion_id": criterion, "description": "synthetic review section"}
                  for criterion in sorted(service.v42_admission._checks.required_review_criteria())],
            ]},
            {"task_id": "FIXTURE_RECOVERY", "stage": "v42_answer_revision", "depends_on": ["FIXTURE_REVIEW_FINAL"], "acceptance_criteria": [
                {"criterion_id": "v42-question:SAMPLE", "description": "synthetic repair"},
                {"criterion_id": "answer-evidence-complete", "description": "synthetic evidence"},
                {"criterion_id": "v42-revision-policy:v1", "description": json.dumps(
                    service.v42_admission._checks.REVISION_POLICY, separators=(",", ":"))},
            ]},
            {"task_id": "FIXTURE_RECHECK", "stage": "v42_version_review", "depends_on": ["FIXTURE_RECOVERY"], "acceptance_criteria": [
                {"criterion_id": "review-integrity", "description": "synthetic review"},
                {"criterion_id": "prebuild-gate-pass", "description": "synthetic prebuild contract"},
                {"criterion_id": "v42-version-review-record:v1", "description": json.dumps(
                    service.v42_admission._checks.VERSION_REVIEW_RECORD_CONTRACT, separators=(",", ":"))},
                *[{"criterion_id": criterion, "description": "synthetic review section"}
                  for criterion in sorted(service.v42_admission._checks.required_review_criteria())],
            ]},
        ])
        data_path.write_text(json.dumps({"plan": plan}), encoding="utf-8")
        client_out, client_err = StringIO(), StringIO()
        with patch.object(sys, "argv", args), redirect_stdout(client_out), redirect_stderr(client_err):
            client_status = controller_client.main()
        self.assertEqual(client_status, 0, client_err.getvalue() or client_out.getvalue())
        after = self.controller.view()
        self.assertEqual(after["revision"], before["revision"] + 1)
        self.assertEqual(after["approval"]["status"], "pending")

    def test_patch_plan_invalid_dependency_does_not_change_dag(self):
        before = self.controller.view()
        plan = json.loads((ROOT / "controller" / "demo-plan.json").read_text(encoding="utf-8"))
        without_limits = dict(plan)
        without_limits.pop("limits")
        with self.assertRaisesRegex(RuntimeError, "requires objective, limits and tasks"):
            self.controller.submit(command_for(before, action="patch-plan", task_id=None, data={"plan": without_limits}))
        plan["tasks"][0]["depends_on"] = ["missing-node"]
        with self.assertRaisesRegex(RuntimeError, "invalid dependency"):
            self.controller.submit(command_for(before, action="patch-plan", task_id=None, data={"plan": plan}))
        after = self.controller.view()
        self.assertEqual(after["planVersion"], before["planVersion"])
        self.assertEqual(after["edges"], before["edges"])

    def test_patch_plan_rejects_cycle_and_started_node_edit(self):
        plan = json.loads((ROOT / "controller" / "demo-plan.json").read_text(encoding="utf-8"))
        plan["tasks"][0]["depends_on"] = ["integration-check"]
        with self.assertRaisesRegex(RuntimeError, "cycle"):
            self.controller.submit(command_for(self.controller.view(), action="patch-plan", task_id=None, data={"plan": plan}))
        self.assertEqual(self.controller.view()["planVersion"], 1)
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        plan = json.loads((ROOT / "controller" / "demo-plan.json").read_text(encoding="utf-8"))
        plan["tasks"][0]["title"] = "changed after claim"
        with self.assertRaisesRegex(RuntimeError, "immutable"):
            self.controller.submit(command_for(self.controller.view(), action="patch-plan", task_id=None, data={"plan": plan}))
        self.assertEqual(self.controller.view()["planVersion"], 1)

    def test_patch_commit_survives_approval_sidecar_failure_and_restart(self):
        plan = json.loads((ROOT / "controller" / "demo-plan.json").read_text(encoding="utf-8"))
        plan["tasks"].append({"task_id": "extra", "title": "extra", "stage": "review", "depends_on": [],
                              "acceptance_criteria": [{"criterion_id": "e", "description": "e", "required": True}]})
        command = command_for(self.controller.view(), action="patch-plan", task_id=None, data={"plan": plan})
        with patch.object(self.controller, "_ensure_plan_approval", side_effect=OSError("injected sqlite error")):
            result = self.controller.submit(command)
        self.assertEqual(self.controller.submit(command), result)
        self.assertEqual(self.controller.plan_approval()["status"], "unavailable")
        with self.assertRaisesRegex(RuntimeError, "approval is not consumed"):
            self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        second = service.Controller(self.run_dir, "test-token")
        try:
            self.assertEqual(second.plan_approval()["status"], "pending")
            self.assertEqual(second.submit(command), result)
        finally:
            second.stop.set()

    def test_patch_commit_before_receipt_recovers_without_reapplying(self):
        plan = json.loads((ROOT / "controller" / "demo-plan.json").read_text(encoding="utf-8"))
        plan["tasks"].append({"task_id": "recovery-review", "title": "recovery", "stage": "review", "depends_on": [],
                              "acceptance_criteria": [{"criterion_id": "r", "description": "r", "required": True}]})
        before = self.controller.view()
        command = command_for(before, action="patch-plan", task_id=None, data={"plan": plan})
        body = service.canonical_json(command).decode("utf-8")
        digest = __import__("hashlib").sha256(body.encode()).hexdigest()
        with self.controller._db() as db:
            db.execute("INSERT INTO commands(command_id,body_hash,body_json,status,expected_revision,received_at,updated_at) VALUES(?,?,?,?,?,?,?)", (command["command_id"], digest, body, "processing", before["revision"], service.utc_now(), service.utc_now()))
        class SimulatedCrash(Exception):
            pass
        self.controller._fault_hook = lambda point: (_ for _ in ()).throw(SimulatedCrash(point))
        with self.assertRaises(SimulatedCrash):
            self.controller._process(command)
        second = service.Controller(self.run_dir, "test-token")
        try:
            result = second.submit(command)
            self.assertEqual(result["revision"], before["revision"] + 1)
            self.assertEqual(second.view()["planVersion"], before["planVersion"] + 1)
            self.assertEqual(second.plan_approval()["status"], "pending")
            state = service.helper.read_state(second.state_path)
            self.assertEqual(sum(e["action"] == "patch_plan" for e in state["execution_log"]), 1)
        finally:
            second.stop.set()

    def test_controller_accepts_only_an_explicit_plan_inside_isolated_project(self):
        custom_plan = ROOT / "controller" / "agent-e2e-plan.json"
        run_dir = Path(self.temp.name) / "custom-plan-run"
        controller = service.Controller(run_dir, "custom-test-token", custom_plan)
        try:
            self.assertEqual([node["id"] for node in controller.view()["nodes"]], ["analyze-request", "native-agent-review", "main-agent-acceptance"])
        finally:
            controller.stop.set()
        with self.assertRaisesRegex(ValueError, "inside the isolated V5 project"):
            service.Controller(Path(self.temp.name) / "outside-plan-run", "custom-test-token", Path(tempfile.gettempdir()) / "outside-plan.json")

    def test_pristine_unregistered_initialization_recovers_without_mutating_state(self):
        run_dir = Path(self.temp.name) / "pristine-bootstrap-recovery"
        run_dir.mkdir()
        state_path = run_dir / "state.json"
        initialized = service.helper.initialize(service.PLAN, state_path, "v5-controller")
        before = state_path.read_bytes()
        (run_dir / "state.json.lock").write_text("pid=2147483647 time=stale-test-lock\n", encoding="utf-8")

        recovered = service.Controller(run_dir, "pristine-recovery-token", service.PLAN)
        try:
            meta = json.loads((run_dir / "v5-run.json").read_text(encoding="utf-8"))
            self.assertTrue(meta["recovered_initialization"])
            self.assertEqual(meta["run_id"], initialized["run_id"])
            self.assertEqual(meta["plan_sha256"], recovered.plan_sha256)
            self.assertEqual(state_path.read_bytes(), before)
            self.assertFalse((run_dir / "state.json.lock").exists())
            self.assertEqual(recovered.plan_approval()["status"], "pending")
            state = service.helper.read_state(state_path)
            self.assertTrue(all(task["attempts"] == 0 for task in state["tasks"]))
        finally:
            recovered.stop.set()

    def test_replay_is_idempotent_and_conflicting_body_is_rejected(self):
        before = self.controller.view()
        command = command_for(before)
        first = self.controller.submit(command)
        again = self.controller.submit(command)
        self.assertEqual(first, again)
        state = service.helper.read_state(self.controller.state_path)
        self.assertEqual(state["revision"], before["revision"] + 1)
        self.assertEqual(sum(e["action"] == "claim" and e["task_id"] == "inspect-ui" for e in state["execution_log"]), 1)
        altered = dict(command); altered["issued_at"] = "2026-10-23T00:01:00Z"
        with self.assertRaisesRegex(ValueError, "different content"):
            self.controller.submit(altered)

    def test_client_recovers_lost_claim_view_using_real_controller(self):
        """Controller is real, preflight and execution are synthetic; no Agent is spawned."""
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(lambda: sys.path.remove(str(ROOT / "scripts")))
        import controller_client
        command_id = str(uuid.uuid4())
        binding_path = self.run_dir / "fixtures" / "mock-version-binding.json"
        binding_path.parent.mkdir(parents=True, exist_ok=True)
        binding_path.write_text('{"fixture":"mock controller claim binding"}', encoding="utf-8")
        args = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                "--run-dir", str(self.run_dir), "--action", "claim", "--task-id", "inspect-ui",
                "--v42-version-binding", str(binding_path), "--command-id", command_id]
        count = {"view": 0}
        def request_with_lost_view(url, token, endpoint, body=None):
            if endpoint == "/view":
                count["view"] += 1
                if count["view"] == 2:
                    raise OSError("synthetic lost post-commit view")
                return self.controller.view()
            return self.controller.submit(body)
        binding = {"run_id": self.controller.view()["runId"], "task_id": "inspect-ui", "binding_sha256": "a" * 64}
        first_stdout, first_stderr = StringIO(), StringIO()
        with patch.object(sys, "argv", args), patch.object(controller_client, "request", side_effect=request_with_lost_view), \
                patch.object(controller_client, "enforce_v42_claim", return_value=binding), \
                redirect_stdout(first_stdout), redirect_stderr(first_stderr):
            first_code = controller_client.main()
        self.assertEqual(first_code, 2, first_stderr.getvalue() or first_stdout.getvalue())
        command_path = self.run_dir / "commands" / (command_id + ".json")
        self.assertTrue(command_path.exists(), f"saved command missing; first error={first_stderr.getvalue()}; stdout={first_stdout.getvalue()}; run files={list(self.run_dir.rglob('*'))}")
        def request_live(url, token, endpoint, body=None):
            return self.controller.view() if endpoint == "/view" else self.controller.submit(body)
        replay = ["controller_client.py", "--url", "http://127.0.0.1:8123", "--token", "fixture",
                  "--run-dir", str(self.run_dir), "--command-file", str(command_path)]
        replay_stdout, replay_stderr = StringIO(), StringIO()
        with patch.object(sys, "argv", replay), patch.object(controller_client, "request", side_effect=request_live), \
                redirect_stdout(replay_stdout), redirect_stderr(replay_stderr):
            replay_code = controller_client.main()
        self.assertEqual(replay_code, 0, replay_stderr.getvalue() or replay_stdout.getvalue())
        rows = [json.loads(line) for line in (self.run_dir / "controller-client-receipts.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[-1]["v42_version_binding"], binding)
        self.assertEqual(rows[-1]["revision_before"] + 1, rows[-1]["revision_after"])
        node = next(n for n in self.controller.view()["nodes"] if n["id"] == "inspect-ui")
        self.assertEqual(node["attempts"], 1)

    def test_client_claim_replay_via_authenticated_loopback_http(self):
        """Exercise real HTTP and Controller; gate and Agent remain synthetic."""
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(lambda: sys.path.remove(str(ROOT / "scripts")))
        import controller_client
        server = service.LocalServer(("127.0.0.1", 0), service.Handler)
        server.controller = self.controller
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        command_id = str(uuid.uuid4())
        binding_path = self.run_dir / "fixtures" / "loopback-version-binding.json"
        binding_path.parent.mkdir(parents=True, exist_ok=True)
        binding_path.write_text('{"fixture":"mock loopback claim binding"}', encoding="utf-8")
        argv = ["controller_client.py", "--url", url, "--token", "test-token", "--run-dir", str(self.run_dir),
                "--action", "claim", "--task-id", "inspect-ui", "--v42-version-binding", str(binding_path),
                "--command-id", command_id]
        original_request = controller_client.request
        count = {"view": 0}
        def lost_view(url_value, token, path, body=None):
            if path == "/view":
                count["view"] += 1
                if count["view"] == 2:
                    raise OSError("synthetic lost post-commit view")
            return original_request(url_value, token, path, body)
        binding = {"run_id": self.controller.view()["runId"], "task_id": "inspect-ui", "binding_sha256": "b" * 64}
        with patch.object(sys, "argv", argv), patch.object(controller_client, "request", side_effect=lost_view), \
                patch.object(controller_client, "enforce_v42_claim", return_value=binding), \
                redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(controller_client.main(), 2)
        command_path = self.run_dir / "commands" / (command_id + ".json")
        replay = ["controller_client.py", "--url", url, "--token", "test-token", "--run-dir", str(self.run_dir),
                  "--command-file", str(command_path)]
        with patch.object(sys, "argv", replay), redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(controller_client.main(), 0)
        rows = [json.loads(line) for line in (self.run_dir / "controller-client-receipts.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[-1]["v42_version_binding"], binding)
        self.assertEqual(next(n for n in self.controller.view()["nodes"] if n["id"] == "inspect-ui")["attempts"], 1)

    def test_client_records_predispatch_block_without_advancing_dependents(self):
        """Use a ready synthetic node, so no Agent is running or needs reconciliation."""
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(lambda: sys.path.remove(str(ROOT / "scripts")))
        import controller_client
        server = service.LocalServer(("127.0.0.1", 0), service.Handler)
        server.controller = self.controller
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        before = self.controller.view()
        args = ["controller_client.py", "--url", url, "--token", "test-token", "--run-dir", str(self.run_dir),
                "--action", "block", "--task-id", "inspect-ui", "--data", json.dumps({"reason": "synthetic missing input"})]
        stderr = StringIO()
        with patch.object(sys, "argv", args), redirect_stdout(StringIO()), redirect_stderr(stderr):
            self.assertEqual(controller_client.main(), 0, stderr.getvalue())
        after = self.controller.view()
        node = next(n for n in after["nodes"] if n["id"] == "inspect-ui")
        dependent = next(n for n in after["nodes"] if n["id"] == "integration-check")
        self.assertEqual(node["status"], "blocked")
        self.assertEqual(node["attempts"], 0)
        self.assertEqual(dependent["status"], "waiting_dependencies")
        self.assertEqual(after["revision"], before["revision"] + 1)
        with self.assertRaises(RuntimeError):
            self.controller.submit(command_for(after, task_id="inspect-ui"))

    def test_block_command_has_no_attempt_identity_field(self):
        view = self.controller.view()
        command = command_for(view, action="block", task_id="inspect-ui", data={"reason": "fixture",
                              "execution_identity": {"attempt_id": "not-supported"}})
        with self.assertRaisesRegex(ValueError, "unsupported fields"):
            self.controller.submit(command)
        self.assertEqual(self.controller.view()["revision"], view["revision"])

    def test_plan_approval_identity_idempotency_expiry_and_consumer_gate(self):
        fresh = service.Controller(Path(self.temp.name) / "approval-run", "approval-token")
        try:
            approval = fresh.plan_approval()
            self.assertEqual(approval["status"], "pending")
            view = fresh.view()
            with self.assertRaisesRegex(RuntimeError, "approval is not consumed"):
                fresh.submit(command_for(view))
            unapproved_recovery = command_for(
                view, action="grant-infra-recovery", task_id="inspect-ui",
                data={"execution_identity": {}, "evidence_path": "evidence/native.json",
                      "evidence_sha256": "0" * 64},
            )
            with self.assertRaisesRegex(RuntimeError, "approval is not consumed"):
                fresh.submit(unapproved_recovery)
            decision = {"request_id": approval["request_id"], "run_id": approval["run_id"], "plan_version": approval["plan_version"], "plan_sha256": approval["plan_sha256"], "outcome": "approved", "comment": "approve exact plan"}
            with self.assertRaisesRegex(ValueError, "identity or digest mismatch"):
                fresh.submit_plan_decision({**decision, "plan_version": approval["plan_version"] + 1})
            first = fresh.submit_plan_decision(decision)
            self.assertEqual(first["status"], "decided_approved")
            self.assertEqual(fresh.submit_plan_decision(decision), first)
            with self.assertRaisesRegex(ValueError, "different decision"):
                fresh.submit_plan_decision({**decision, "outcome": "rejected"})
            identity = {k: decision[k] for k in ("request_id", "run_id", "plan_version", "plan_sha256")}
            consumed = fresh.consume_plan_approval(identity)
            self.assertEqual(consumed["status"], "consumed")
            self.assertEqual(fresh.consume_plan_approval(identity), consumed)
            self.assertEqual(fresh.submit(command_for(fresh.view()))["status"], "进行中")
        finally:
            fresh.stop.set()

        expired = service.Controller(Path(self.temp.name) / "expired-run", "approval-token")
        try:
            approval = expired.plan_approval()
            with expired._db() as db:
                db.execute("UPDATE plan_approvals SET expires_at=? WHERE request_id=?", ("2000-01-01T00:00:00+00:00", approval["request_id"]))
            decision = {"request_id": approval["request_id"], "run_id": approval["run_id"], "plan_version": approval["plan_version"], "plan_sha256": approval["plan_sha256"], "outcome": "approved", "comment": "expired"}
            with self.assertRaisesRegex(ValueError, "expired"):
                expired.submit_plan_decision(decision)
        finally:
            expired.stop.set()

    def test_concurrent_same_command_id_commits_once(self):
        view = self.controller.view()
        command = command_for(view)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.controller.submit(command), range(8)))
        self.assertTrue(all(r == results[0] for r in results))
        state = service.helper.read_state(self.controller.state_path)
        self.assertEqual(state["revision"], view["revision"] + 1)
        self.assertEqual(sum(e["action"] == "claim" and e["task_id"] == "inspect-ui" for e in state["execution_log"]), 1)

    def test_malformed_legacy_rejection_is_conservatively_unknown_on_restart(self):
        before = self.controller.view()
        uncertain = command_for(before, task_id="inspect-controller")
        body = service.canonical_json(uncertain).decode("utf-8")
        digest = __import__("hashlib").sha256(body.encode()).hexdigest()
        with self.controller._db() as db:
            db.execute("INSERT INTO commands(command_id,body_hash,body_json,status,result_json,expected_revision,received_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                       (uncertain["command_id"], digest, body, "rejected", "not-json", before["revision"], service.utc_now(), service.utc_now()))
        self.controller.submit(command_for(before, task_id="inspect-ui"))
        self.controller.stop.set()
        restarted = service.Controller(self.run_dir, "test-token")
        self.addCleanup(restarted.stop.set)
        with restarted._db() as db:
            row = db.execute("SELECT status FROM commands WHERE command_id=?", (uncertain["command_id"],)).fetchone()
        self.assertEqual(row["status"], "unknown")
        with self.assertRaisesRegex(RuntimeError, "outcome unknown"):
            restarted.submit(uncertain)


    def test_advanced_revision_without_receipt_remains_unknown_on_restart(self):
        before = self.controller.view()
        uncertain = command_for(before, task_id="inspect-controller")
        body = service.canonical_json(uncertain).decode("utf-8")
        digest = __import__("hashlib").sha256(body.encode()).hexdigest()
        with self.controller._db() as db:
            db.execute("INSERT INTO commands(command_id,body_hash,body_json,status,expected_revision,received_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                       (uncertain["command_id"], digest, body, "processing", before["revision"], service.utc_now(), service.utc_now()))
        self.controller.submit(command_for(before, task_id="inspect-ui"))
        self.controller.stop.set()
        restarted = service.Controller(self.run_dir, "test-token")
        self.addCleanup(restarted.stop.set)
        with restarted._db() as db:
            row = db.execute("SELECT status FROM commands WHERE command_id=?", (uncertain["command_id"],)).fetchone()
        self.assertEqual(row["status"], "unknown")
        with self.assertRaisesRegex(RuntimeError, "outcome unknown"):
            restarted.submit(uncertain)
        node = next(n for n in restarted.view()["nodes"] if n["id"] == "inspect-controller")
        self.assertEqual((node["status"], node["attempts"]), ("ready", 0))


    def test_durable_commit_overrides_false_precommit_marker_on_restart(self):
        view = self.controller.view()
        command = command_for(view)
        receipt = self.controller.submit(command)
        with self.controller._db() as db:
            db.execute("UPDATE commands SET status='rejected',result_json=? WHERE command_id=?",
                       (json.dumps({"error": "injected incorrect marker", "precommit_revision_conflict": True}), command["command_id"]))
        self.controller.stop.set()
        restarted = service.Controller(self.run_dir, "test-token")
        self.addCleanup(restarted.stop.set)
        with restarted._db() as db:
            row = db.execute("SELECT status FROM commands WHERE command_id=?", (command["command_id"],)).fetchone()
        self.assertEqual(row["status"], "committed")
        self.assertEqual(restarted.submit(command), receipt)
        self.assertEqual(restarted.view()["revision"], receipt["revision"])


    def test_http_precommit_conflict_is_stable_after_restart(self):
        server = service.LocalServer(("127.0.0.1", 0), service.Handler)
        server.controller = self.controller
        server.serve_ui = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def cleanup():
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.addCleanup(cleanup)
        def post(command):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            try:
                connection.request("POST", "/command", json.dumps(command),
                    {"Authorization": "Bearer test-token", "Content-Type": "application/json"})
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()
        initial = self.controller.view()
        first = command_for(initial, task_id="inspect-ui")
        stale = command_for(initial, task_id="inspect-controller")
        self.assertEqual(post(first)[0], 200)
        status, rejection = post(stale)
        self.assertEqual(status, 409)
        self.assertIn("revision conflict", rejection["error"])
        self.assertEqual(post(stale), (status, rejection))
        self.controller.stop.set()
        restarted = service.Controller(self.run_dir, "test-token")
        self.addCleanup(restarted.stop.set)
        server.controller = restarted
        self.assertEqual(post(stale), (status, rejection))
        self.assertEqual(restarted.view()["revision"], initial["revision"] + 1)
        node = next(n for n in restarted.view()["nodes"] if n["id"] == "inspect-controller")
        self.assertEqual((node["status"], node["attempts"]), ("ready", 0))

    def test_precommit_revision_rejection_survives_replay_and_recovery(self):
        before = self.controller.view()
        accepted = command_for(before, task_id="inspect-ui")
        stale = command_for(before, task_id="inspect-controller")
        self.controller.submit(accepted)
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, "revision conflict"):
                self.controller.submit(stale)
        self.controller.stop.set()
        restarted = service.Controller(self.run_dir, "test-token")
        self.addCleanup(restarted.stop.set)
        with self.assertRaisesRegex(RuntimeError, "revision conflict"):
            restarted.submit(stale)
        with restarted._db() as db:
            row = db.execute("SELECT status FROM commands WHERE command_id=?", (stale["command_id"],)).fetchone()
        self.assertEqual(row["status"], "rejected")
        after = self.controller.view()
        self.assertEqual(after["revision"], before["revision"] + 1)
        self.assertEqual(next(n for n in after["nodes"] if n["id"] == "inspect-controller")["status"], "ready")


    def test_distinct_commands_are_serialized_and_revision_conflict_rejected(self):
        view = self.controller.view()
        commands = [command_for(view, task_id="inspect-ui"), command_for(view, task_id="inspect-controller")]
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.controller.submit, c) for c in commands]
            outcomes = []
            for f in futures:
                try: outcomes.append(("ok", f.result()))
                except Exception as exc: outcomes.append(("error", str(exc)))
        self.assertEqual(sum(o[0] == "ok" for o in outcomes), 1)
        self.assertEqual(sum(o[0] == "error" for o in outcomes), 1)
        self.assertTrue(any("revision conflict" in o[1] for o in outcomes if o[0] == "error"))

    def test_snapshot_failure_does_not_roll_back_authoritative_state(self):
        view = self.controller.view()
        with patch.object(service.snapshot, "publish_snapshot", side_effect=OSError("injected snapshot outage")):
            result = self.controller.submit(command_for(view))
        state = service.helper.read_state(self.controller.state_path)
        self.assertEqual(state["revision"], view["revision"] + 1)
        self.assertEqual(result["revision"], state["revision"])
        self.assertIn("lagging", self.controller.view()["snapshotStatus"])

    def test_rejected_mutation_publishes_its_committed_rejection_revision(self):
        before = self.controller.view()
        claimed = self.controller.submit(command_for(before, task_id="inspect-ui"))
        linked = link_attempt(self.controller, "inspect-ui")
        view = self.controller.view()
        invalid = command_for(view, action="complete", task_id="inspect-ui", data={"result": {"task_id": "inspect-ui", "results": [], "artifact_paths": []},
                                   "execution_identity": identity_for(view, "inspect-ui")})
        with self.assertRaisesRegex(RuntimeError, "cover exactly"):
            self.controller.submit(invalid)
        state = service.helper.read_state(self.controller.state_path)
        snapshot_view = self.controller.view()
        self.assertEqual(state["revision"], linked["revision"] + 1)
        self.assertEqual(snapshot_view["revision"], state["revision"])
        self.assertEqual(state["execution_log"][-1]["result"], "rejected")
        self.assertEqual(snapshot_view["nodes"][0]["rawStatus"], "进行中")

    def test_parallel_branches_unlock_merge_and_snapshot_readers_see_monotonic_revisions(self):
        observed = [[] for _ in range(4)]
        stop = threading.Event()
        def reader(index):
            last = -1
            while not stop.is_set():
                view = self.controller.view()
                if view.get("ok"):
                    observed[index].append(view["revision"])
                    if view["revision"] < last:
                        observed[index].append(-999)
                    last = view["revision"]
                time.sleep(0.002)
        readers = [threading.Thread(target=reader, args=(i,), daemon=True) for i in range(4)]
        for thread in readers: thread.start()
        try:
            first = self.controller.view()
            self.controller.submit(command_for(first, task_id="inspect-ui"))
            second = self.controller.view()
            self.controller.submit(command_for(second, task_id="inspect-controller"))
            for task_id in ("inspect-ui", "inspect-controller"):
                current = self.controller.view()
                link_attempt(self.controller, task_id)
                current = self.controller.view()
                node = next(n for n in current["nodes"] if n["id"] == task_id)
                result = {"task_id": task_id, "results": [{"criterion_id": c["criterion_id"], "passed": True, "evidence": ["note:test-evidence"]} for c in node["acceptanceCriteria"]], "artifact_paths": []}
                cmd = command_for(current, action="complete", task_id=task_id, data={"result": result,
                                        "execution_identity": identity_for(current, task_id)})
                self.controller.submit(cmd)
            final = self.controller.view()
            merge = next(n for n in final["nodes"] if n["id"] == "integration-check")
            self.assertEqual(merge["rawStatus"], "就绪")
        finally:
            stop.set()
            for thread in readers: thread.join(timeout=2)
        self.assertTrue(all(observed))
        for revisions in observed:
            self.assertNotIn(-999, revisions)
            self.assertEqual(revisions, sorted(revisions))

    def test_rejects_path_escape_and_unknown_command_data(self):
        view = self.controller.view()
        self.controller.submit(command_for(view, task_id="inspect-ui"))
        link_attempt(self.controller, "inspect-ui")
        current = self.controller.view()
        result = {"task_id": "inspect-ui", "results": [{"criterion_id": "model-valid", "passed": True, "evidence": ["path:C:/Windows/win.ini"]}], "artifact_paths": []}
        command = command_for(current, action="complete", task_id="inspect-ui", data={"result": result,
                                  "execution_identity": identity_for(current, "inspect-ui")})
        with self.assertRaisesRegex(RuntimeError, "outside isolated run"):
            self.controller.submit(command)
        invalid = command_for(current, task_id="inspect-ui", data={"command": "arbitrary shell"})
        with self.assertRaisesRegex(ValueError, "unsupported fields"):
            self.controller.submit(invalid)

    def test_attempt_fencing_rejects_stale_and_foreign_identities(self):
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        claimed = self.controller.view()
        first_identity = identity_for(claimed, "inspect-ui", "agent-first")
        result = {"task_id": "inspect-ui", "results": [], "artifact_paths": []}
        with self.assertRaisesRegex(RuntimeError, "agent_id is not linked|exact identity linked"):
            self.controller.submit(command_for(claimed, action="complete", task_id="inspect-ui",
                data={"result": result, "execution_identity": first_identity}))
        claimed = self.controller.view()
        first_identity = identity_for(claimed, "inspect-ui", "agent-first")
        self.controller.submit(command_for(claimed, action="agent-link", task_id="inspect-ui",
                                           data={"execution_identity": first_identity}))
        wrong_protocol = {**first_identity, "protocol_version": True}
        with self.assertRaisesRegex(RuntimeError, "unsupported execution_identity protocol_version"):
            self.controller.submit(command_for(self.controller.view(), action="complete", task_id="inspect-ui",
                data={"result": result, "execution_identity": wrong_protocol}))
        old = first_identity.copy()
        old["attempt_id"] = str(uuid.uuid4())
        with self.assertRaisesRegex(RuntimeError, "attempt_id mismatch"):
            self.controller.submit(command_for(self.controller.view(), action="agent-link", task_id="inspect-ui",
                                                data={"execution_identity": old}))
        changed_agent = {**first_identity, "agent_id": "agent-spoof"}
        with self.assertRaisesRegex(RuntimeError, "cannot replace|conflicts"):
            self.controller.submit(command_for(self.controller.view(), action="agent-link", task_id="inspect-ui",
                                                data={"execution_identity": changed_agent}))
        complete_result = result
        changed_backend = {**first_identity, "execution_backend": "NATIVE_AGENT"}
        with self.assertRaisesRegex(RuntimeError, "exact identity linked"):
            self.controller.submit(command_for(self.controller.view(), action="complete", task_id="inspect-ui",
                data={"result": complete_result, "execution_identity": changed_backend}))
        with self.assertRaisesRegex(RuntimeError, "run_id or node_id mismatch"):
            foreign_run = {**first_identity, "run_id": "another-run"}
            self.controller.submit(command_for(self.controller.view(), action="complete", task_id="inspect-ui",
                data={"result": complete_result, "execution_identity": foreign_run}))
        with self.assertRaisesRegex(RuntimeError, "lease_epoch mismatch"):
            wrong_epoch = {**first_identity, "lease_epoch": first_identity["lease_epoch"] + 1}
            self.controller.submit(command_for(self.controller.view(), action="complete", task_id="inspect-ui",
                data={"result": complete_result, "execution_identity": wrong_epoch}))

    def test_review_and_completion_are_bound_to_current_attempt_and_idempotent(self):
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        link_attempt(self.controller, "inspect-ui", "executor-agent")
        view = self.controller.view()
        identity = identity_for(view, "inspect-ui", "executor-agent")
        review = command_for(view, action="review", task_id="inspect-ui", data={"execution_identity": identity,
            "reviewer_id": "independent-reviewer", "decision": "ACCEPTED", "evidence": ["note:reviewed result"]})
        first = self.controller.submit(review)
        self.assertEqual(first["status"], "进行中")
        self.assertEqual(self.controller.submit(review), first)
        saved = service.helper.read_state(self.controller.state_path)
        self.assertEqual(saved["tasks"][0]["review_receipts"][0]["attempt_id"], identity["attempt_id"])
        result = {"task_id": "inspect-ui", "results": [{"criterion_id": "model-valid", "passed": True,
            "evidence": ["note:result"]}], "artifact_paths": []}
        completion = command_for(self.controller.view(), action="complete", task_id="inspect-ui",
            data={"result": result, "execution_identity": identity})
        completed = self.controller.submit(completion)
        self.assertEqual(self.controller.submit(completion), completed)
        self.assertEqual(completed["status"], "已完成")

    def test_new_claim_fences_old_completion_and_restart_preserves_identity(self):
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        link_attempt(self.controller, "inspect-ui", "old-agent")
        old_view = self.controller.view()
        old_identity = identity_for(old_view, "inspect-ui", "old-agent")
        fail_view = self.controller.view()
        fail_identity = identity_for(fail_view, "inspect-ui", "old-agent")
        self.controller.submit(command_for(fail_view, action="fail", task_id="inspect-ui",
                                           data={"reason": "retry test", "execution_identity": fail_identity}))
        self.controller.submit(command_for(self.controller.view(), action="retry", task_id="inspect-ui", data={"reason": "retry test"}))
        self.controller.submit(command_for(self.controller.view(), action="claim", task_id="inspect-ui"))
        link_attempt(self.controller, "inspect-ui", "new-agent")
        current = self.controller.view()
        result = {"task_id": "inspect-ui", "results": [{"criterion_id": "model-valid", "passed": True,
            "evidence": ["note:result"]}], "artifact_paths": []}
        with self.assertRaisesRegex(RuntimeError, "attempt_id mismatch"):
            self.controller.submit(command_for(current, action="complete", task_id="inspect-ui",
                data={"result": result, "execution_identity": old_identity}))
        restarted = service.Controller(self.run_dir, "test-token")
        try:
            restored = restarted.view()
            node = next(n for n in restored["nodes"] if n["id"] == "inspect-ui")
            self.assertEqual(node["attemptId"], current["nodes"][0]["attemptId"] if current["nodes"][0]["id"] == "inspect-ui" else next(n for n in current["nodes"] if n["id"] == "inspect-ui")["attemptId"])
            self.assertEqual(node["agentId"], "new-agent")
        finally:
            restarted.stop.set()

    def test_inflight_command_reconciles_after_commit_before_receipt(self):
        view = self.controller.view()
        command = command_for(view)
        body = service.canonical_json(command).decode("utf-8")
        digest = __import__("hashlib").sha256(body.encode()).hexdigest()
        with self.controller._db() as db:
            db.execute("INSERT INTO commands(command_id,body_hash,body_json,status,expected_revision,received_at,updated_at) VALUES(?,?,?,?,?,?,?)", (command["command_id"], digest, body, "processing", view["revision"], service.utc_now(), service.utc_now()))
        class SimulatedCrash(Exception):
            pass
        self.controller._fault_hook = lambda point: (_ for _ in ()).throw(SimulatedCrash(point))
        with self.assertRaisesRegex(SimulatedCrash, "after_state_commit_before_sqlite_receipt"):
            self.controller._process(command)
        second = service.Controller(self.run_dir, "test-token")
        try:
            with second._db() as db:
                row = db.execute("SELECT status FROM commands WHERE command_id=?", (command["command_id"],)).fetchone()
            self.assertEqual(row["status"], "committed")
            recovered = second.submit(command)
            self.assertEqual(recovered, service.helper.read_state(second.state_path)["execution_log"][-1]["controller_command"]["receipt"])
            state = service.helper.read_state(second.state_path)
            self.assertEqual(sum(e.get("controller_command", {}).get("command_id") == command["command_id"] for e in state["execution_log"]), 1)
            self.assertEqual(recovered["revision"], state["revision"])
            self.assertEqual(recovered["revision"], state["checkpoint"]["revision"])
            altered = {**command, "issued_at": "2026-10-23T01:00:00Z"}
            with self.assertRaisesRegex(ValueError, "different content"):
                second.submit(altered)
        finally:
            second.stop.set()

    def test_inflight_before_commit_is_retryable_and_commits_once(self):
        view = self.controller.view()
        command = command_for(view)
        body = service.canonical_json(command).decode("utf-8")
        digest = __import__("hashlib").sha256(body.encode()).hexdigest()
        with self.controller._db() as db:
            db.execute("INSERT INTO commands(command_id,body_hash,body_json,status,expected_revision,received_at,updated_at) VALUES(?,?,?,?,?,?,?)", (command["command_id"], digest, body, "processing", view["revision"], service.utc_now(), service.utc_now()))
        second = service.Controller(self.run_dir, "test-token")
        try:
            with second._db() as db:
                row = db.execute("SELECT status FROM commands WHERE command_id=?", (command["command_id"],)).fetchone()
            self.assertEqual(row["status"], "retryable")
            result = second.submit(command)
            self.assertEqual(result["revision"], view["revision"] + 1)
            state = service.helper.read_state(second.state_path)
            self.assertEqual(sum(e.get("controller_command", {}).get("command_id") == command["command_id"] for e in state["execution_log"]), 1)
        finally:
            second.stop.set()

    @unittest.skipUnless(os.name == "nt", "Windows named mutex test")
    def test_second_process_cannot_own_same_run_controller(self):
        first = subprocess.Popen([sys.executable, str(ROOT / "controller" / "service.py"), "--run-dir", str(self.run_dir), "--port", "0", "--token", "one"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        ready_line = []
        ready = threading.Event()
        reader = threading.Thread(target=lambda: (ready_line.append(first.stdout.readline()), ready.set()), daemon=True)
        reader.start()
        try:
            # Wait until the first child demonstrably owns the run before testing exclusion.
            self.assertTrue(ready.wait(10), "first controller did not publish READY within 10 seconds")
            first_event = json.loads(ready_line[0])
            self.assertEqual(first_event.get("event"), "READY", first_event)
            child = subprocess.run([sys.executable, str(ROOT / "controller" / "service.py"), "--run-dir", str(self.run_dir), "--port", "0", "--token", "two"], capture_output=True, text=True, timeout=10)
            self.assertEqual(child.returncode, 2)
            self.assertIn("another V5 controller", child.stderr)
        finally:
            first.terminate()
            try: first.wait(timeout=3)
            except subprocess.TimeoutExpired: first.kill()
            reader.join(timeout=1)
            if first.stdout: first.stdout.close()
            if first.stderr: first.stderr.close()


if __name__ == "__main__":
    unittest.main()
