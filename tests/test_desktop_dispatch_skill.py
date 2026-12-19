from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".agents" / "skills" / "v54-desktop-dispatch" / "SKILL.md"


class DesktopDispatchSkillContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = SKILL.read_text(encoding="utf-8")
        cls.frontmatter = cls.text.split("---", 2)[1]

    def test_skill_manifest_is_project_local_and_shortly_routed(self):
        self.assertRegex(self.frontmatter, r"(?m)^name: v54-desktop-dispatch$")
        description = re.search(r"(?m)^description: (.+)$", self.frontmatter)
        self.assertIsNotNone(description)
        self.assertLessEqual(len(description.group(1)), 200)
        self.assertTrue(SKILL.is_relative_to(ROOT / ".agents" / "skills"))

    def test_three_routes_keep_simple_and_domain_workflow_lightweight(self):
        for marker in ("Direct execution", "Domain reinforcement", "Authorized V5.4 orchestration"):
            with self.subTest(marker=marker):
                self.assertIn(marker, self.text)
        self.assertIn("A complex-task assessment is not itself run authorization", self.text)

    def test_controller_is_single_state_owner_and_python_host_dispatch_stays_closed(self):
        self.assertIn("docs/agent-collaboration-protocol.md", self.text)
        self.assertIn("sole authority", self.text)
        self.assertIn("NoHostAdapter", self.text)
        self.assertIn("cannot call conversation tools", self.text)
        self.assertIn("does not make Python executor-to-host dispatch available", self.text)

    def test_v42_document_required_blocks_has_an_explicit_string_array_contract(self):
        self.assertIn("requirements manifest, not a readiness/status object", self.text)
        self.assertIn("PENDING_DOCX_NODE", self.text)
        self.assertIn("v42-document-contract:v2", self.text)
        self.assertIn("v42_version_review_contract.v2", self.text)
        self.assertIn("legacy approved plans retain their original contract", self.text)
        self.assertIn("full statutory-text appendix", self.text)
        self.assertNotIn('["bookbox", "statute"]', self.text)
        self.assertIn("prebuild assembler rejects non-string, duplicate, or unsupported names", self.text)

    def test_post_review_repair_is_bounded_and_requires_independent_rereview(self):
        for marker in ("NEEDS_REVISION", "PREBUILD_GATE_BLOCKED", "exactly one post-review",
                       "distinct independent final re-review", "second unresolved review stops"):
            with self.subTest(marker=marker):
                self.assertIn(marker, self.text)

    def test_native_id_attempt_fencing_and_review_complete_loop_are_explicit(self):
        for marker in ("spawn_agent", "attempt_id", "lease_epoch", "dispatch_id", "agent-link",
                       "NEEDS_REVISION", "may proceed to `complete`", "real native `spawn_agent`"):
            with self.subTest(marker=marker):
                self.assertIn(marker, self.text)
        self.assertIn("Never claim a node complete merely because", self.text)

    def test_unknown_ambiguous_spawn_is_never_blindly_retried(self):
        self.assertIn("moves it to `unknown`", self.text)
        self.assertIn("Never call `spawn_agent` again for that attempt", self.text)
        self.assertIn("timeout is not failure or cancellation", self.text)

    def test_running_cancel_is_fenced_two_phase_and_requires_native_termination_evidence(self):
        for marker in ("persisted `cancel_requested`", "native `interrupt_agent`", "outcome: CANCELLED",
                       "termination_evidence", "outcome: UNKNOWN", "late completion cannot overwrite"):
            with self.subTest(marker=marker):
                self.assertIn(marker, self.text)

    def test_block_cannot_hide_a_live_attempt_and_rework_requires_terminal_receipt(self):
        self.assertIn("never use `block` to hide a claimed `in_progress` attempt", self.text)
        self.assertIn("Controller terminal receipt matching the current attempt identity", self.text)
        self.assertIn("For a legacy blocked node without such a receipt, reconcile first", self.text)
        self.assertIn("if a claim is in progress but no real Agent ID has been linked, do not submit `fail`", self.text)

    def test_session_and_controller_recovery_reconciles_before_redispatch(self):
        self.assertIn("Controller recovery never proves that a native Agent recovered", self.text)
        self.assertIn("Reconcile every unknown attempt before claim/spawn", self.text)
        self.assertIn("Do not create a replacement run", self.text)

    def test_resume_selection_never_guesses_between_multiple_runs(self):
        for marker in ("inventory candidate runs only under the active project root",
                       "If exactly one candidate remains", "If more than one candidate remains",
                       "ask the user to choose the exact run ID", "do not select by modification time",
                       "If none qualifies", "approval still covers the exact plan hash/version"):
            with self.subTest(marker=marker):
                self.assertIn(marker, self.text)
        self.assertIn("A complex-task assessment is not itself run authorization", self.text)

    def test_resume_inventory_is_read_only_and_unknown_attempts_block_redispatch(self):
        self.assertIn("Do not mutate or resume a candidate while identifying it", self.text)
        self.assertIn("If the prior Agent's liveness or terminal result cannot be established", self.text)
        self.assertIn("do not redispatch it", self.text)

    def test_plan_approval_helper_requires_explicit_confirmation(self):
        self.assertIn("scripts\\v54_plan_approval.py", self.text)
        self.assertIn("--confirmed", self.text)
        self.assertIn("Never use `--confirmed` by inference", self.text)

    def test_windows_unattended_file_operations_remain_blocked(self):
        self.assertIn("Keep Windows unattended file-operation security BLOCKED", self.text)
        self.assertIn("do not infer that child Agents are isolated", self.text)

    def test_infrastructure_credit_is_reserved_early_and_consumed_after_normal_cap(self):
        self.assertIn("even while ordinary attempts remain", self.text)
        self.assertIn("only by a later `retry → claim` after the normal attempt cap is reached", self.text)
        self.assertIn("must immediately preserve the exact native tool result object", self.text)
        self.assertIn("scripts/capture_native_failure_observation.py", self.text)


if __name__ == "__main__":
    unittest.main()
