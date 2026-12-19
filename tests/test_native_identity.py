import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_identity import build_identity


class NativeIdentityTests(unittest.TestCase):
    def setUp(self):
        self.node = {"id": "n", "status": "running", "attemptProtocolVersion": 1,
                     "attemptId": "a", "dispatchId": "d", "leaseEpoch": 1,
                     "agentId": None, "executionBackend": None, "threadId": None, "turnId": None}
        self.view = {"ok": True, "freshness": "confirmed_sync", "runId": "r", "nodes": [self.node]}

    def test_identity_contains_protocol(self):
        identity = build_identity(self.view, "r", "n", "/root/real")
        self.assertEqual(identity["protocol_version"], 1)
        self.assertEqual(identity["attempt_id"], "a")

    def test_missing_protocol_and_mismatch_fail_closed(self):
        self.node["attemptProtocolVersion"] = None
        with self.assertRaises(ValueError):
            build_identity(self.view, "r", "n", "/root/real")
        self.node["attemptProtocolVersion"] = 1
        self.node["agentId"] = "/root/other"
        with self.assertRaises(ValueError):
            build_identity(self.view, "r", "n", "/root/real")
        with self.assertRaises(ValueError):
            build_identity(self.view, "old-run", "n", "/root/real")


if __name__ == "__main__":
    unittest.main()
