import tempfile
import unittest
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from v42_argumentation_review import accepted_reviewed_bundles, validate_argumentation_review_completion
from v42_answer_evidence import DispatchGateError

class ArgumentationReviewControllerGateTests(unittest.TestCase):
    def test_unsynchronized_controller_view_fails_closed(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            with self.assertRaisesRegex(DispatchGateError, "synchronized"):
                validate_argumentation_review_completion(Path(temp), {"ok": True, "freshness": "snapshot_lagging"}, "ARG", {})

    def test_downstream_assembly_reopens_only_review_receipt_bound_bundle(self):
        import hashlib, json
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            root = Path(temp)
            bundle = root / "reviewed.json"
            bundle.write_text(json.dumps({"question_id": "Q1"}), encoding="utf-8")
            digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
            record = {"schema": "v42_argumentation_review.v1", "run_id": "run-1", "task_id": "ARG",
                      "reviewer_agent_id": "/root/reviewer", "attempt_id": "attempt-1", "status": "ACCEPTED",
                      "questions": [{"question_id": "Q1", "reviewed_bundle": {"path": "reviewed.json", "sha256": digest}}]}
            review = root / "review.json"
            review.write_text(json.dumps(record), encoding="utf-8")
            review_hash = hashlib.sha256(review.read_bytes()).hexdigest()
            node = {"id": "ARG", "stage": "v42_argumentation_review", "status": "completed",
                    "agentId": "/root/reviewer", "attemptId": "attempt-1", "output": ["review.json", "reviewed.json"],
                    "acceptance": {"results": [{"criterion_id": "v42-argumentation-review:Q1", "evidence": [
                        "note:v42-argumentation-review-sha256:" + review_hash]}]},
                    "reviewReceipts": [{"decision": "ACCEPTED", "run_id": "run-1", "node_id": "ARG",
                        "attempt_id": "attempt-1", "agent_id": "/root/reviewer", "reviewer_id": "/root/controller-reviewer",
                        "evidence": ["note:v42-argumentation-review-sha256:" + review_hash]}]}
            view = {"runId": "run-1"}
            self.assertEqual(accepted_reviewed_bundles(root, view, node), [{"question_id": "Q1",
                "bundle_path": str(bundle.resolve()), "bundle_sha256": digest}])
            bundle.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(DispatchGateError, "hash mismatch"):
                accepted_reviewed_bundles(root, view, node)

    def test_stale_attempt_identity_fails_before_artifact_acceptance(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            node = {"id": "ARG", "stage": "v42_argumentation_review", "status": "running",
                    "executionBackend": "NATIVE_AGENT", "agentId": "/root/reviewer",
                    "attemptId": "attempt-2", "leaseEpoch": 2, "dispatchId": "dispatch-2"}
            view = {"ok": True, "freshness": "confirmed_sync", "runId": "run-1",
                    "planVersion": 3, "nodes": [node]}
            data = {"execution_identity": {"run_id": "run-1", "node_id": "ARG", "agent_id": "/root/reviewer",
                    "attempt_id": "attempt-1", "lease_epoch": 1, "dispatch_id": "dispatch-1",
                    "execution_backend": "NATIVE_AGENT", "thread_id": None, "turn_id": None}}
            with self.assertRaisesRegex(DispatchGateError, "attempt identity mismatch"):
                validate_argumentation_review_completion(Path(temp), view, "ARG", data)

if __name__ == "__main__": unittest.main()
