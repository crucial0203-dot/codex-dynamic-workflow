from __future__ import annotations

import json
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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "controller"))
import service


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

    def test_reconcile_unknown_accepts_verified_evidence_and_unlocks_join(self):
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-ui"))
        self.controller.submit(command_for(self.controller.view(), task_id="inspect-controller"))
        self.controller.submit(command_for(self.controller.view(), action="resume", task_id=None))
        unknown = self.controller.view()
        self.assertEqual(next(n for n in unknown["nodes"] if n["id"] == "inspect-ui")["status"], "unknown")

        result = {"task_id": "inspect-ui", "results": [
            {"criterion_id": "model-valid", "passed": True, "evidence": ["note:verified native Agent output"]}
        ], "artifact_paths": []}
        receipt = self.controller.submit(command_for(unknown, action="reconcile", task_id="inspect-ui",
                                                     data={"result": result, "reason": "reviewed original Agent result"}))
        self.assertEqual(receipt["status"], "已完成")
        mid = self.controller.view()
        self.assertEqual(next(n for n in mid["nodes"] if n["id"] == "inspect-ui")["status"], "completed")
        self.assertEqual(next(n for n in mid["nodes"] if n["id"] == "integration-check")["status"], "waiting_dependencies")

        second = {"task_id": "inspect-controller", "results": [
            {"criterion_id": "controller-valid", "passed": True, "evidence": ["note:verified original Agent result"]}
        ], "artifact_paths": []}
        self.controller.submit(command_for(mid, action="reconcile", task_id="inspect-controller", data={"result": second}))
        unlocked = self.controller.view()
        self.assertEqual(next(n for n in unlocked["nodes"] if n["id"] == "integration-check")["status"], "ready")

    def test_reconcile_rejects_conflicting_retry_and_unsafe_evidence(self):
        self.controller.submit(command_for(self.controller.view()))
        self.controller.submit(command_for(self.controller.view(), action="resume", task_id=None))
        view = self.controller.view()
        result = {"task_id": "inspect-ui", "results": [
            {"criterion_id": "model-valid", "passed": True, "evidence": ["note:verified"]}
        ], "artifact_paths": []}
        with self.assertRaisesRegex(RuntimeError, "both verified result and retry_unstarted"):
            self.controller.submit(command_for(view, action="reconcile",
                                               data={"result": result, "retry_unstarted": True}))
        later = self.controller.view()
        unsafe = {**result, "artifact_paths": ["C:/Windows/win.ini"]}
        with self.assertRaisesRegex(RuntimeError, "outside isolated run"):
            self.controller.submit(command_for(later, action="reconcile", data={"result": unsafe}))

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
        self.assertEqual(view["revision"], 1)
        self.assertEqual([n["rawStatus"] for n in view["nodes"]], ["就绪", "就绪", "等待依赖"])
        self.assertEqual(view["edges"], [["inspect-ui", "integration-check"], ["inspect-controller", "integration-check"]])
        self.assertEqual([n["status"] for n in view["nodes"]], ["ready", "ready", "waiting_dependencies"])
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

    def test_plan_approval_identity_idempotency_expiry_and_consumer_gate(self):
        fresh = service.Controller(Path(self.temp.name) / "approval-run", "approval-token")
        try:
            approval = fresh.plan_approval()
            self.assertEqual(approval["status"], "pending")
            view = fresh.view()
            with self.assertRaisesRegex(RuntimeError, "approval is not consumed"):
                fresh.submit(command_for(view))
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
        view = self.controller.view()
        invalid = command_for(view, action="complete", task_id="inspect-ui", data={"result": {"task_id": "inspect-ui", "results": [], "artifact_paths": []}})
        with self.assertRaisesRegex(RuntimeError, "cover exactly"):
            self.controller.submit(invalid)
        state = service.helper.read_state(self.controller.state_path)
        snapshot_view = self.controller.view()
        self.assertEqual(state["revision"], claimed["revision"] + 1)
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
                node = next(n for n in current["nodes"] if n["id"] == task_id)
                result = {"task_id": task_id, "results": [{"criterion_id": c["criterion_id"], "passed": True, "evidence": ["note:test-evidence"]} for c in node["acceptanceCriteria"]], "artifact_paths": []}
                cmd = command_for(current, action="complete", task_id=task_id, data={"result": result})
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
        current = self.controller.view()
        result = {"task_id": "inspect-ui", "results": [{"criterion_id": "model-valid", "passed": True, "evidence": ["path:C:/Windows/win.ini"]}], "artifact_paths": []}
        command = command_for(current, action="complete", task_id="inspect-ui", data={"result": result})
        with self.assertRaisesRegex(RuntimeError, "outside isolated run"):
            self.controller.submit(command)
        invalid = command_for(current, task_id="inspect-ui", data={"command": "arbitrary shell"})
        with self.assertRaisesRegex(ValueError, "unsupported fields"):
            self.controller.submit(invalid)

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
        try:
            # This test controller already owns the same named mutex in the parent process.
            # A child process must fail before opening a second controller.
            time.sleep(0.2)
            child = subprocess.run([sys.executable, str(ROOT / "controller" / "service.py"), "--run-dir", str(self.run_dir), "--port", "0", "--token", "two"], capture_output=True, text=True, timeout=10)
            self.assertEqual(child.returncode, 2)
            self.assertIn("another V5 controller", child.stderr)
        finally:
            first.terminate()
            try: first.wait(timeout=3)
            except subprocess.TimeoutExpired: first.kill()
            if first.stdout: first.stdout.close()
            if first.stderr: first.stderr.close()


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

    def test_initial_view_is_real_state_snapshot_and_bound_run(self):
        view = self.controller.view()
        self.assertTrue(view["ok"])
        self.assertEqual(view["source"], "isolated")
        self.assertEqual(view["revision"], 1)
        self.assertEqual([n["rawStatus"] for n in view["nodes"]], ["就绪", "就绪", "等待依赖"])
        self.assertEqual(view["edges"], [["inspect-ui", "integration-check"], ["inspect-controller", "integration-check"]])
        self.assertEqual([n["status"] for n in view["nodes"]], ["ready", "ready", "waiting_dependencies"])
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
        self.controller._fault_hook = lambda point: (_ for _ in ()).throw(SimulatedCrash(point)) if point == "after_state_commit_before_sqlite_receipt" else None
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

    def test_plan_approval_identity_idempotency_expiry_and_consumer_gate(self):
        fresh = service.Controller(Path(self.temp.name) / "approval-run", "approval-token")
        try:
            approval = fresh.plan_approval()
            self.assertEqual(approval["status"], "pending")
            view = fresh.view()
            with self.assertRaisesRegex(RuntimeError, "approval is not consumed"):
                fresh.submit(command_for(view))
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
        command = command_for(view)
        with patch.object(service.snapshot, "publish_snapshot", side_effect=OSError("injected snapshot outage")):
            result = self.controller.submit(command)
        state = service.helper.read_state(self.controller.state_path)
        self.assertEqual(state["revision"], view["revision"] + 1)
        self.assertEqual(result["revision"], state["revision"])
        self.assertIn("lagging", self.controller.view()["snapshotStatus"])
        self.assertEqual(self.controller.submit(command), result)
        state = service.helper.read_state(self.controller.state_path)
        self.assertEqual(sum(e.get("controller_command", {}).get("command_id") == command["command_id"] for e in state["execution_log"]), 1)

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

    def test_rejected_mutation_publishes_its_committed_rejection_revision(self):
        before = self.controller.view()
        claimed = self.controller.submit(command_for(before, task_id="inspect-ui"))
        view = self.controller.view()
        invalid = command_for(view, action="complete", task_id="inspect-ui", data={"result": {"task_id": "inspect-ui", "results": [], "artifact_paths": []}})
        with self.assertRaisesRegex(RuntimeError, "cover exactly"):
            self.controller.submit(invalid)
        state = service.helper.read_state(self.controller.state_path)
        snapshot_view = self.controller.view()
        self.assertEqual(state["revision"], claimed["revision"] + 1)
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
                node = next(n for n in current["nodes"] if n["id"] == task_id)
                result = {"task_id": task_id, "results": [{"criterion_id": c["criterion_id"], "passed": True, "evidence": ["note:test-evidence"]} for c in node["acceptanceCriteria"]], "artifact_paths": []}
                cmd = command_for(current, action="complete", task_id=task_id, data={"result": result})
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
        current = self.controller.view()
        result = {"task_id": "inspect-ui", "results": [{"criterion_id": "model-valid", "passed": True, "evidence": ["path:C:/Windows/win.ini"]}], "artifact_paths": []}
        command = command_for(current, action="complete", task_id="inspect-ui", data={"result": result})
        with self.assertRaisesRegex(RuntimeError, "outside isolated run"):
            self.controller.submit(command)
        invalid = command_for(current, task_id="inspect-ui", data={"command": "arbitrary shell"})
        with self.assertRaisesRegex(ValueError, "unsupported fields"):
            self.controller.submit(invalid)

    def test_inflight_command_reconciles_after_commit_before_receipt(self):
        view = self.controller.view()
        command = command_for(view)
        body = service.canonical_json(command).decode("utf-8")
        digest = __import__("hashlib").sha256(body.encode()).hexdigest()
        with self.controller._db() as db:
            db.execute("INSERT INTO commands(command_id,body_hash,body_json,status,expected_revision,received_at,updated_at) VALUES(?,?,?,?,?,?,?)", (command["command_id"], digest, body, "processing", view["revision"], service.utc_now(), service.utc_now()))
        class SimulatedCrash(Exception):
            pass
        self.controller._fault_hook = lambda point: (_ for _ in ()).throw(SimulatedCrash(point)) if point == "after_state_commit_before_sqlite_receipt" else None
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
        try:
            # This test controller already owns the same named mutex in the parent process.
            # A child process must fail before opening a second controller.
            time.sleep(0.2)
            child = subprocess.run([sys.executable, str(ROOT / "controller" / "service.py"), "--run-dir", str(self.run_dir), "--port", "0", "--token", "two"], capture_output=True, text=True, timeout=10)
            self.assertEqual(child.returncode, 2)
            self.assertIn("another V5 controller", child.stderr)
        finally:
            first.terminate()
            try: first.wait(timeout=3)
            except subprocess.TimeoutExpired: first.kill()
            if first.stdout: first.stdout.close()
            if first.stderr: first.stderr.close()

if __name__ == "__main__":
    unittest.main()
