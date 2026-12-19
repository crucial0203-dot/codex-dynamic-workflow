from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import capture_native_failure_observation as capture


class NativeFailureObservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name)
        self.raw = {"is_error": True, "message": "Agent hit your usage limit. Please try again later."}
        self.identity = {"protocol_version": 1, "run_id": "run-1", "node_id": "task-1",
                         "attempt_id": "attempt-1", "lease_epoch": 1, "dispatch_id": "dispatch-1",
                         "agent_id": "native-agent-1", "execution_backend": "NATIVE_AGENT",
                         "thread_id": None, "turn_id": None}
        (self.run_dir / "raw-result.json").write_text(json.dumps(self.raw), encoding="utf-8")
        (self.run_dir / "identity.json").write_text(json.dumps(self.identity), encoding="utf-8")

    def test_captures_exact_raw_object_and_fenced_identity(self):
        (self.run_dir / "evidence").mkdir()
        result = capture.capture(self.run_dir, "raw-result.json", "evidence/observation.json",
                                 self.identity, "USAGE_LIMIT")
        saved = json.loads(Path(result["path"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["raw_tool_result"], self.raw)
        self.assertEqual(saved["identity"], self.identity)
        self.assertEqual(saved["raw_tool_result_sha256"], result["raw_tool_result_sha256"])
        self.assertEqual(result["attempt_id"], "attempt-1")
        self.assertEqual(result["agent_id"], "native-agent-1")

    def test_rejects_non_infrastructure_errors_and_path_escape(self):
        with self.assertRaisesRegex(ValueError, "does not establish"):
            capture.build_observation(self.identity, {"is_error": True, "message": "content issue"}, "USAGE_LIMIT")
        with self.assertRaisesRegex(ValueError, "inside the exact run"):
            capture.run_local_file(self.run_dir, str(self.run_dir.parent / "outside.json"), must_exist=False)

    def test_refuses_overwrite(self):
        (self.run_dir / "evidence").mkdir()
        existing = self.run_dir / "evidence" / "observation.json"
        existing.write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(FileExistsError, "refusing to overwrite"):
            capture.capture(self.run_dir, "raw-result.json", "evidence/observation.json", self.identity, "USAGE_LIMIT")
        self.assertEqual(existing.read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()
