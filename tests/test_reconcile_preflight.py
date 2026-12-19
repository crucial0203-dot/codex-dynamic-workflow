from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "validate_reconcile_result.py"


class ReconcilePreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.run_dir = self.base / "run"
        self.run_dir.mkdir()
        (self.run_dir / "state.json").write_text(json.dumps({
            "run_id": "run-test",
            "tasks": [{"task_id": "task-a", "acceptance_criteria": [
                {"criterion_id": "proof"}
            ]}],
        }), encoding="utf-8")
        (self.run_dir / "proof.txt").write_text("synthetic evidence", encoding="utf-8")
        self.result_path = self.run_dir / "result.json"
        self.output_path = self.run_dir / "controller-data.json"

    def invoke(self, result):
        self.result_path.write_text(json.dumps(result), encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--run-dir", str(self.run_dir),
             "--expected-run-id", "run-test", "--task-id", "task-a",
             "--result-file", str(self.result_path), "--output", str(self.output_path)],
            capture_output=True, text=True, check=False,
        )

    def valid_result(self):
        return {
            "task_id": "task-a", "run_id": "run-test",
            "results": [{"criterion_id": "proof", "passed": True,
                         "evidence": ["path:proof.txt"]}],
            "artifact_paths": ["proof.txt"],
        }

    def test_valid_result_is_normalized_into_new_run_local_data_file(self):
        result = self.invoke(self.valid_result())
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.output_path.read_text(encoding="utf-8"))
        self.assertEqual(data["result"]["artifact_paths"], [str(self.run_dir / "proof.txt")])
        self.assertEqual(data["result"]["results"][0]["evidence"], [f"path:{self.run_dir / 'proof.txt'}"])

    def test_external_evidence_is_rejected(self):
        outside = self.base / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        result_data = self.valid_result()
        result_data["results"][0]["evidence"] = [f"path:{outside}"]
        result = self.invoke(result_data)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("inside the bound run", result.stderr)
        self.assertFalse(self.output_path.exists())

    def test_result_must_cover_exactly_the_task_criteria(self):
        result_data = self.valid_result()
        result_data["results"] = []
        result = self.invoke(result_data)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must cover exactly the task criteria", result.stderr)
        self.assertFalse(self.output_path.exists())


if __name__ == "__main__":
    unittest.main()
