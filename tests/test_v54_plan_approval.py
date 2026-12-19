from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import v54_plan_approval as approval


class PlanApprovalTests(unittest.TestCase):
    def setUp(self):
        temp_root = ROOT / "test-tmp"
        temp_root.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=temp_root)
        self.run_dir = Path(self.tmp.name).resolve()
        self.token_file = self.run_dir / "controller-token.txt"
        self.token_file.write_text("test-only-token", encoding="utf-8")
        self.approval = {
            "status": "pending", "request_id": "request-1", "run_id": "run-1",
            "plan_version": 1, "plan_sha256": "a" * 64,
        }
        self.view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1", "planVersion": 1,
                     "revision": 3, "approval": dict(self.approval)}

    def tearDown(self):
        self.tmp.cleanup()

    def fake_request(self, responses):
        def request(url, token, path, body=None):
            self.assertEqual(url, "http://127.0.0.1:43210")
            self.assertEqual(token, "test-only-token")
            if path == "/view":
                return responses.pop(0)
            if path == "/plan-approval":
                self.assertEqual(body["request_id"], "request-1")
                self.assertEqual(body["plan_sha256"], "a" * 64)
                self.assertEqual(body["outcome"], "approved")
                return {"request_id": "request-1", "run_id": "run-1",
                        "plan_version": 1, "plan_sha256": "a" * 64,
                        "status": "decided_approved", "outcome": "approved"}
            self.fail(f"unexpected endpoint: {path}")
        return request

    def test_requires_explicit_confirmation_before_network_or_write(self):
        with patch.object(approval, "request") as request:
            with self.assertRaisesRegex(ValueError, "explicit confirmation"):
                approval.decide(url="http://127.0.0.1:43210", token_file=self.token_file,
                                run_dir=self.run_dir, expected_run_id="run-1", outcome="approved",
                                comment="authorized", confirmed=False)
            request.assert_not_called()

    def test_rejects_token_outside_exact_run_directory(self):
        external = self.run_dir.parent / f"{self.run_dir.name}-external-token.txt"
        try:
            external.write_text("fixture", encoding="utf-8")
            with patch.object(approval, "request") as request:
                with self.assertRaisesRegex(ValueError, "inside the exact isolated run"):
                    approval.decide(url="http://127.0.0.1:43210", token_file=external,
                                    run_dir=self.run_dir, expected_run_id="run-1", outcome="approved",
                                    comment="authorized", confirmed=True)
                request.assert_not_called()
        finally:
            external.unlink(missing_ok=True)

    def test_rejects_run_mismatch_without_submitting(self):
        mismatch = dict(self.view, runId="other-run")
        with patch.object(approval, "request", return_value=mismatch) as request:
            with self.assertRaisesRegex(ValueError, "expected run_id"):
                approval.decide(url="http://127.0.0.1:43210", token_file=self.token_file,
                                run_dir=self.run_dir, expected_run_id="run-1", outcome="approved",
                                comment="authorized", confirmed=True)
            self.assertEqual(request.call_count, 1)
            self.assertEqual(request.call_args.args[2], "/view")

    def test_rejects_non_pending_or_stale_approval(self):
        self.view["approval"]["status"] = "consumed"
        with patch.object(approval, "request", return_value=self.view) as request:
            with self.assertRaisesRegex(ValueError, "no pending plan approval"):
                approval.decide(url="http://127.0.0.1:43210", token_file=self.token_file,
                                run_dir=self.run_dir, expected_run_id="run-1", outcome="approved",
                                comment="authorized", confirmed=True)
            request.assert_called_once()

    def test_submits_exact_pending_identity_and_persists_receipt(self):
        after = {**self.view, "approval": {**self.approval, "status": "decided_approved"}}
        with patch.object(approval, "request", side_effect=self.fake_request([self.view, after])) as request:
            result = approval.decide(url="http://127.0.0.1:43210", token_file=self.token_file,
                                     run_dir=self.run_dir, expected_run_id="run-1", outcome="approved",
                                     comment="authorized canary", confirmed=True,
                                     expected_request_id="request-1", expected_plan_sha256="a" * 64)
        self.assertEqual(result["approval"]["status"], "decided_approved")
        self.assertEqual(request.call_count, 3)
        receipt = (self.run_dir / "controller-client-receipts.jsonl").read_text(encoding="utf-8")
        self.assertIn('"kind": "plan_approval_decision"', receipt)
        self.assertIn('"request_id": "request-1"', receipt)

    def test_approval_requires_confirmed_exact_request_and_plan(self):
        for request_id, digest in (("", ""), ("other", "a" * 64), ("request-1", "b" * 64)):
            with self.subTest(request_id=request_id, digest=digest), patch.object(approval, "request", return_value=self.view) as request:
                with self.assertRaisesRegex(ValueError, "confirmed"):
                    approval.decide(url="http://127.0.0.1:43210", token_file=self.token_file,
                                    run_dir=self.run_dir, expected_run_id="run-1", outcome="approved",
                                    comment="authorized", confirmed=True,
                                    expected_request_id=request_id, expected_plan_sha256=digest)
                self.assertEqual(request.call_count, 1)

    def test_stale_view_cannot_be_approved(self):
        with patch.object(approval, "request", return_value={**self.view, "freshness": "snapshot_lagging"}) as request:
            with self.assertRaisesRegex(ValueError, "expected run_id"):
                approval.decide(url="http://127.0.0.1:43210", token_file=self.token_file,
                                run_dir=self.run_dir, expected_run_id="run-1", outcome="approved",
                                comment="authorized", confirmed=True,
                                expected_request_id="request-1", expected_plan_sha256="a" * 64)
            request.assert_called_once()

    def test_requires_nonempty_comment(self):
        with self.assertRaisesRegex(ValueError, "comment must be non-empty"):
            approval.decide(url="http://127.0.0.1:43210", token_file=self.token_file,
                            run_dir=self.run_dir, expected_run_id="run-1", outcome="approved",
                            comment="  ", confirmed=True)


if __name__ == "__main__":
    unittest.main()
