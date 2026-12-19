"""Tests for exclusive coordinator-owned V4.2 handoff artifact writes."""
import tempfile
import unittest
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from v42_repair_handoff import _write_exclusive

class RepairHandoffTests(unittest.TestCase):
    def test_run_local_artifacts_are_created_exclusively_and_hash_bound(self):
        import hashlib, json
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            root = Path(temp).resolve(); target = root / "handoff" / "runtime.json"
            target.parent.mkdir()
            created = []
            ref = _write_exclusive(root, target, {"run_id": "run-1"}, created)
            self.assertEqual(ref["path"], "handoff/runtime.json")
            self.assertEqual(ref["sha256"], hashlib.sha256(target.read_bytes()).hexdigest())
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"run_id": "run-1"})
            self.assertEqual(created, [target])
            with self.assertRaises(FileExistsError):
                _write_exclusive(root, target, {"run_id": "run-2"}, created)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"run_id": "run-1"})

    def test_output_outside_run_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp, tempfile.TemporaryDirectory() as outside:
            root = Path(temp).resolve(); created = []
            with self.assertRaises(ValueError):
                _write_exclusive(root, Path(outside) / "package.json", {}, created)
            self.assertEqual(created, [])

if __name__ == "__main__": unittest.main()
