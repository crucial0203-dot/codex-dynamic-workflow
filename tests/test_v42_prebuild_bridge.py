"""Isolated real Controller/HTTP bridge; semantic acceptance is synthetic."""
import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from v42_dispatch_gate import V42_ROOT as V42, AUTHORITY_ROOT
sys.path.insert(0, str(ROOT / "controller"))
sys.path.insert(0, str(V42 / "scripts"))
import service
if (V42 / 'scripts' / 'acceptance_gates.py').is_file():
    import acceptance_gates
from v42_dispatch_gate import DispatchGateError
from v42_version_binding import _validate_prebuild_gate


@unittest.skipUnless((V42 / "scripts" / "acceptance_gates.py").is_file() and AUTHORITY_ROOT.is_dir(), "requires the separately installed V4.2 domain adapter")
class PrebuildBridgeTests(unittest.TestCase):
    def test_real_gate_status_and_controller_checkpoint_bridge(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            controller = service.Controller(run, "test-token")
            server = service.LocalServer(("127.0.0.1", 0), service.Handler)
            server.controller = controller
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_address[1]}"
                token = run / "fixture-token.txt"
                token.write_text("test-token", encoding="utf-8")
                source = run / "source.md"
                source.write_text("synthetic source\n", encoding="utf-8")
                source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
                reviewed_ref = {"path": "source.md", "sha256": source_sha}
                gate_path = run / "gate.json"
                payload = {"run_id": controller.run_id, "textbook_checks": [], "document_checks": {"word_requested": True, "markdown_source_path": str(source),
                            "markdown_source_sha256": source_sha, "required_blocks": []}}
                payload_path = run / "payload.json"
                payload_path.write_text(json.dumps(payload), encoding="utf-8")
                def sync(status):
                    return acceptance_gates.sync_gate_status_to_controller(status, gate_path,
                        controller_client=ROOT / "scripts" / "controller_client.py", controller_url=url,
                        token_file=token, run_dir=run)
                def refs():
                    return {"prebuild_gate": {"path": "gate.json", "sha256": hashlib.sha256(gate_path.read_bytes()).hexdigest()},
                            "docx_source": {"path": str(source.relative_to(run)), "sha256": source_sha},
                            "reviewed_answer": reviewed_ref,
                            "prebuild_payload": {"path": "payload.json", "sha256": hashlib.sha256(payload_path.read_bytes()).hexdigest()}}
                blocked = acceptance_gates.persist_gate_status(payload, gate_path, phase="prebuild")
                self.assertEqual(blocked["gate_status"], "BLOCKED")
                sync(blocked)
                with self.assertRaises(DispatchGateError) as blocked_error:
                    _validate_prebuild_gate(run, controller.view(), refs())
                self.assertIn("blocked", str(blocked_error.exception))
                self.assertIn(blocked["issues"][0], str(blocked_error.exception))
                from document_delivery import build_docx
                with self.assertRaisesRegex(ValueError, "生成前门禁未通过"):
                    build_docx(source, run / "must-not-exist.docx", gate_path)
                self.assertFalse((run / "must-not-exist.docx").exists())
                # Only the transport/schema success path is tested here, not
                # actual professional acceptance of the synthetic content.
                with patch.object(acceptance_gates, "validate_final_acceptance", return_value=[]):
                    passed = acceptance_gates.persist_gate_status(payload, gate_path, phase="prebuild")
                self.assertEqual(passed["gate_status"], "PASSED")
                sync(passed)
                with self.assertRaisesRegex(DispatchGateError, "recomputed V4.2 prebuild"):
                    _validate_prebuild_gate(run, controller.view(), refs())
                with patch("v42_version_binding._verify_prebuild_payload"):
                    _validate_prebuild_gate(run, controller.view(), refs())
                source.write_text("changed after prebuild", encoding="utf-8")
                with patch("v42_version_binding._verify_prebuild_payload"):
                    with self.assertRaises(DispatchGateError):
                        _validate_prebuild_gate(run, controller.view(), refs())
                source.write_text("synthetic source\n", encoding="utf-8")
                sys.path.insert(0, str(V42 / "tests"))
                try:
                    with patch.dict(os.environ, {"ECONOMIC_LAW_AUTHORITY_ROOT": str(AUTHORITY_ROOT)}):
                        import test_execution_mechanism as fixture
                        with patch.object(fixture, "TEST_ARTIFACT_ROOT", run):
                            valid = fixture.ExecutionMechanismTests.complete_minimal_acceptance()
                    valid["run_id"] = controller.run_id
                    valid["evidence_root"] = str(run.resolve())
                    candidate_review = run / "candidate-review.txt"
                    candidate_review.write_text("Synthetic search candidate review only", encoding="utf-8")
                    candidate_hash = hashlib.sha256(candidate_review.read_bytes()).hexdigest()
                    for item in valid["textbook_checks"]:
                        item.update(candidate_review_ref="candidate-review.txt", candidate_review_sha256=candidate_hash)
                    valid["agent_dispatch"] = {"dispatch_required": False, "status": "single_executor_justified",
                        "reason": "one synthetic package", "routing_factors": {"dispatch_exceptions": ["single synthetic task"]}}
                    source = Path(valid["document_checks"]["markdown_source_path"])
                    source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
                    bundle = json.loads(Path(valid["argumentation_bundles"][0]["bundle_path"]).read_text(encoding="utf-8"))
                    reviewed_ref = {"path": str(Path(bundle["answer"]["path"]).relative_to(run)), "sha256": bundle["answer"]["sha256"]}
                    valid["evidence_artifacts"] = [{"path": str(source), "sha256": source_sha},
                        {"path": str(candidate_review), "sha256": candidate_hash}]
                    valid["independent_review"] = {"review_mode": "separate_adversarial_pass", "author_id": "fixture",
                        "reviewer_id": "fixture", "source_question_ref": "fixture", "review_ref": "fixture",
                        "source_rechecked": True, "adversarial_checks_completed": True,
                        "separate_pass_timestamp": "2026-11-03T10:00:00Z"}
                    payload_path.write_text(json.dumps(valid, ensure_ascii=False), encoding="utf-8")
                    actual = acceptance_gates.persist_gate_status(valid, gate_path, phase="prebuild")
                    self.assertEqual(actual["gate_status"], "PASSED", actual["issues"])
                    # Exercise the review-section adapter against the actual
                    # V4.2 validator, using synthetic fixture claims only.
                    # This is not evidence of a real professional review.
                    from copy import deepcopy
                    from v42_prebuild_assemble import import_review_sections
                    original_row = {**valid["traceability"][0], "requirement_id": "fixture-1",
                                    "original_requirement": "什么是产品责任？"}
                    valid["traceability"] = [original_row]
                    draft = deepcopy(valid)
                    claims = {key: draft.pop(key) for key in ("layers", "independent_review", "traceability",
                              "law_source_checks", "textbook_checks", "argumentation_bundles", "source_material_checks")}
                    draft["traceability"] = [{**original_row, "status": "pending", "directly_answered": False,
                                              "answer_location": ""}]
                    claims["document_required_blocks"] = draft["document_checks"].pop("required_blocks")
                    draft["document_checks"]["required_blocks"] = None
                    draft["assembly_status"] = "DRAFT_NOT_ACCEPTED"
                    import_review_sections(draft, {"prebuild_sections": claims})
                    self.assertEqual(acceptance_gates.validate_final_acceptance(draft, phase="prebuild"), [])
                    self.assertEqual(draft["assembly_status"], "DRAFT_NOT_ACCEPTED")
                    incomplete = deepcopy(draft)
                    incomplete["law_source_checks"][0]["l4_fit"] = False
                    self.assertTrue(any("L1-L4" in issue for issue in
                                        acceptance_gates.validate_final_acceptance(incomplete, phase="prebuild")))
                    sync(actual)
                    _validate_prebuild_gate(run, controller.view(), refs())
                    # A free-text outcome must be rejected by the registered
                    # V4.2 gate and must never authorize the DOCX claim.
                    unclassified = deepcopy(valid)
                    unclassified["textbook_checks"][0]["conclusion"] = "已核验"
                    payload_path.write_text(json.dumps(unclassified, ensure_ascii=False), encoding="utf-8")
                    unclassified_gate = acceptance_gates.persist_gate_status(unclassified, gate_path, phase="prebuild")
                    self.assertEqual(unclassified_gate["gate_status"], "BLOCKED")
                    sync(unclassified_gate)
                    with self.assertRaisesRegex(DispatchGateError, "blocked"):
                        _validate_prebuild_gate(run, controller.view(), refs())
                    # Contradictory synthetic assertions must not reach DOCX:
                    # one textbook explicitly unverified while L3 says checked.
                    contradictory = deepcopy(valid)
                    contradictory["textbook_checks"][0]["conclusion"] = "NOT_VERIFIED"
                    payload_path.write_text(json.dumps(contradictory, ensure_ascii=False), encoding="utf-8")
                    contradiction_gate = acceptance_gates.persist_gate_status(contradictory, gate_path, phase="prebuild")
                    self.assertEqual(contradiction_gate["gate_status"], "BLOCKED")
                    sync(contradiction_gate)
                    with self.assertRaises(DispatchGateError):
                        _validate_prebuild_gate(run, controller.view(), refs())
                    payload_path.write_text(json.dumps(valid, ensure_ascii=False), encoding="utf-8")
                    actual = acceptance_gates.persist_gate_status(valid, gate_path, phase="prebuild")
                    sync(actual)
                    from document_delivery import build_docx, _markdown_plain_text, _docx_plain_text, _norm
                    from docx import Document
                    env = {"V54_CONTROLLER_CLIENT": str(ROOT / "scripts" / "controller_client.py"),
                           "V54_CONTROLLER_URL": url, "V54_CONTROLLER_TOKEN_FILE": str(token),
                           "V54_CONTROLLER_RUN_DIR": str(run), "V54_EXPECTED_RUN_ID": controller.run_id}
                    with patch.dict(os.environ, env):
                        artifact = build_docx(source, run / "synthetic-output.docx", gate_path)
                    self.assertEqual(_norm(_markdown_plain_text(source)), _norm(_docx_plain_text(Document(artifact["path"]))))
                    mismatch = dict(refs(), reviewed_answer={"path": "source.md", "sha256": "0" * 64})
                    with self.assertRaisesRegex(DispatchGateError, "differs from reviewed version"):
                        _validate_prebuild_gate(run, controller.view(), mismatch)
                finally:
                    sys.path.remove(str(V42 / "tests"))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)
                controller.stop.set()


if __name__ == "__main__": unittest.main()
