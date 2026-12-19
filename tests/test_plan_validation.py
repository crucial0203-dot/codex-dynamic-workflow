from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = ROOT / "controller" / "state" / "workflow_state.py"
spec = importlib.util.spec_from_file_location("v5_workflow_state_for_plan_tests", STATE_PATH)
assert spec is not None and spec.loader is not None
workflow_state = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = workflow_state
spec.loader.exec_module(workflow_state)
sys.path.insert(0, str(ROOT / "controller"))
import service


def valid_plan(criteria: list[object] | None = None) -> dict:
    return {
        "objective": "isolated plan validation",
        "tasks": [{
            "task_id": "task-a",
            "acceptance_criteria": criteria if criteria is not None else [
                {"criterion_id": "task-a-ac-1", "description": "evidence exists", "required": True}
            ],
        }],
    }


class PlanAcceptanceCriteriaValidationTests(unittest.TestCase):
    def test_explicit_v42_package_mapping_is_valid_plan_criterion(self):
        criteria = [{"criterion_id": "v42-package:run-task-attempt1", "description": "bind package", "required": True},
                    {"criterion_id": "v42-question:Q1", "description": "cover question", "required": True}]
        workflow_state.validate_plan(valid_plan(criteria))

    def test_v42_package_mapping_requires_completion_evidence(self):
        criteria = [{"criterion_id": "v42-package:run-task-attempt1", "description": "bind package", "required": True},
                    {"criterion_id": "v42-question:Q1", "description": "cover question", "required": True}]
        task = valid_plan(criteria)["tasks"][0]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "result.json"
            import json
            rows = [{"criterion_id": "v42-question:Q1", "passed": True, "evidence": ["note:synthetic"]}]
            path.write_text(json.dumps({"task_id": "task-a", "results": rows}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "cover exactly"):
                workflow_state.result_file(path, task)
            rows.append({"criterion_id": "v42-package:run-task-attempt1", "passed": True, "evidence": ["note:package-hash"]})
            path.write_text(json.dumps({"task_id": "task-a", "results": rows}), encoding="utf-8")
            workflow_state.result_file(path, task)

    def test_accepts_object_criteria(self):
        workflow_state.validate_plan(valid_plan())

    def test_rejects_legacy_string_criteria_with_actionable_error(self):
        with self.assertRaisesRegex(ValueError, "must be objects with criterion_id"):
            workflow_state.validate_plan(valid_plan(["evidence exists"]))

    def test_rejects_mixed_object_and_string_criteria(self):
        criteria = [
            {"criterion_id": "task-a-ac-1", "text": "one"},
            "two",
        ]
        with self.assertRaisesRegex(ValueError, "must be objects with criterion_id"):
            workflow_state.validate_plan(valid_plan(criteria))

    def test_rejects_empty_criteria_and_duplicate_ids(self):
        with self.assertRaisesRegex(ValueError, "requires at least one"):
            workflow_state.validate_plan(valid_plan([]))
        duplicate_ids = [
            {"criterion_id": "same", "text": "one"},
            {"criterion_id": "same", "text": "two"},
        ]
        with self.assertRaisesRegex(ValueError, "criterion IDs must be unique"):
            workflow_state.validate_plan(valid_plan(duplicate_ids))

    def test_rejects_non_object_task_and_criterion(self):
        plan = valid_plan()
        plan["tasks"] = [None]
        with self.assertRaisesRegex(ValueError, "each plan task must be an object"):
            workflow_state.validate_plan(plan)

        with self.assertRaisesRegex(ValueError, "must be objects with criterion_id"):
            workflow_state.validate_plan(valid_plan([None]))

    def test_invalid_plan_controller_startup_creates_no_run_state_or_inbox(self):
        temp_root = ROOT / "test-tmp"
        temp_root.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="v5-invalid-plan-", dir=temp_root) as temp:
            run_dir = Path(temp) / "run"
            original = Path(temp) / "legacy-plan.json"
            original.write_text(__import__("json").dumps(valid_plan(["legacy criterion"])), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "must be objects with criterion_id"):
                service.Controller(run_dir, "isolated-test-token", plan_path=original)
            self.assertFalse((run_dir / "state.json").exists())
            self.assertFalse((run_dir / "controller-inbox.sqlite3").exists())


if __name__ == "__main__":
    unittest.main()
