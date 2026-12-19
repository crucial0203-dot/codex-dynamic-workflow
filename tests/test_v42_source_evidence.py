import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from v42_source_evidence import validate_source_completion, DispatchGateError


class SourceCompletionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.identity = {"protocol_version": 1, "run_id": "r", "node_id": "S", "attempt_id": "a",
                         "lease_epoch": 1, "dispatch_id": "d", "agent_id": "/root/source",
                         "execution_backend": "NATIVE_AGENT", "thread_id": None, "turn_id": None}
        node = {"id": "S", "status": "running", "stage": "v42_source_lock", "attemptProtocolVersion": 1,
                "attemptId": "a", "leaseEpoch": 1, "dispatchId": "d", "agentId": "/root/source",
                "executionBackend": "NATIVE_AGENT", "reviewReceipts": []}
        self.view = {"ok": True, "freshness": "confirmed_sync", "runId": "r", "revision": 3,
                     "planVersion": 1, "nodes": [node]}
        source = json.dumps({"questions": [{"question_id": "Q", "question_text": "什么是产品？"}]}, ensure_ascii=False).encode()
        (self.root / "question.json").write_bytes(source)
        digest = hashlib.sha256(source).hexdigest()
        self.manifest = {"run_id": "r", "node_id": "S", "attempt_id": "a", "lease_epoch": 1,
                         "dispatch_id": "d", "plan_version": 1, "question_source_kind": "born_digital",
                         "sources": [{"id": "question_source", "path": "question.json", "hash_match": True,
                                      "sha256_python": digest, "sha256_powershell": digest}]}
        self.data = {"execution_identity": dict(self.identity), "result": {"task_id": "S", "artifact_paths": ["manifest.json", "question.json"]}}
        self.bind()

    def bind(self):
        raw = json.dumps(self.manifest, ensure_ascii=False).encode()
        (self.root / "manifest.json").write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        self.data["result"]["v42_source_manifest"] = {"path": "manifest.json", "sha256": digest}
        self.view["nodes"][0]["reviewReceipts"] = [{**self.identity, "decision": "ACCEPTED",
            "reviewer_id": "/root", "evidence": ["note:source-manifest-sha256:" + digest]}]

    def check(self):
        return validate_source_completion(self.root, self.view, "S", self.data)

    def test_valid_binding_does_not_claim_semantics(self):
        self.assertEqual(self.check()["status"], "BINDING_ONLY_NOT_SEMANTIC_ACCEPTANCE")

    def test_missing_or_stale_review_is_blocked(self):
        self.view["nodes"][0]["reviewReceipts"] = []
        with self.assertRaises(DispatchGateError): self.check()

    def test_agent_or_attempt_mismatch_is_blocked(self):
        self.data["execution_identity"]["lease_epoch"] = 2
        with self.assertRaises(DispatchGateError): self.check()

    def test_tampered_source_is_blocked(self):
        (self.root / "question.json").write_text("changed", encoding="utf-8")
        with self.assertRaises(DispatchGateError): self.check()

    def test_missing_or_contradictory_hash_is_blocked(self):
        self.manifest["sources"][0]["sha256_powershell"] = "0" * 64
        self.bind()
        with self.assertRaises(DispatchGateError): self.check()

    def test_unidentified_source_is_blocked(self):
        self.manifest["question_source_kind"] = "unknown"
        self.bind()
        with self.assertRaises(DispatchGateError): self.check()

    def test_question_source_must_be_declared_output(self):
        self.data["result"]["artifact_paths"].remove("question.json")
        with self.assertRaisesRegex(DispatchGateError, "not declared as an output"): self.check()

    def test_unknown_source_reconcile_requires_terminal_evidence(self):
        self.view["nodes"][0]["status"] = "unknown"
        with self.assertRaisesRegex(DispatchGateError, "native terminal evidence"):
            validate_source_completion(self.root, self.view, "S", self.data, allow_terminal_reconcile=True)
        self.data["termination_evidence"] = ["native-turn:completed"]
        self.assertEqual(
            validate_source_completion(self.root, self.view, "S", self.data, allow_terminal_reconcile=True)["status"],
            "BINDING_ONLY_NOT_SEMANTIC_ACCEPTANCE")


if __name__ == "__main__": unittest.main()
