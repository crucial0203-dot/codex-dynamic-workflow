"""Coordinator-owned preparation of a live-revision V4.2 handoff.

Reads an authenticated Controller view and exclusively writes runtime package,
package binding, and dispatch gate artifacts inside one isolated V5.4 run.
It never claims, starts, completes, reviews, or otherwise mutates Controller.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import sys
from pathlib import Path
from controller_client import local_url, request, verify_build_fingerprint
from v42_dispatch_gate import create_dispatch_gate, prepare_runtime_work_package


def _write_exclusive(root: Path, target: Path, value: dict, created: list[Path]) -> dict:
    target = target.resolve()
    target.relative_to(root)
    raw = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with target.open("xb") as handle:
        created.append(target)
        handle.write(raw)
        handle.flush()
    return {"path": target.relative_to(root).as_posix(), "sha256": hashlib.sha256(raw).hexdigest()}


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare current Controller-bound V4.2 runtime package and dispatch gate")
    for name in ("run-dir", "controller-url", "token-file", "task-id", "professional-package",
                 "runtime-output", "work-package-output", "gate-output", "preflight", "registry-receipt",
                 "source-manifest"):
        parser.add_argument("--" + name, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--scan-alignment")
    group.add_argument("--source-alignment")
    parser.add_argument("--question-scan")
    parser.add_argument("--question-source")
    args = parser.parse_args()
    created: list[Path] = []
    gate_path: Path | None = None
    gate_created = False
    try:
        root = Path(args.run_dir).resolve(strict=True)
        root.relative_to(Path(__file__).resolve().parents[1])
        token_path = Path(args.token_file).resolve(strict=True)
        token_path.relative_to(root)
        output_paths = [Path(x).resolve() for x in (args.runtime_output, args.work_package_output, args.gate_output)]
        if len(set(output_paths)) != len(output_paths):
            raise ValueError("runtime, work-package and gate output paths must be distinct")
        for path in output_paths:
            path.relative_to(root)
            if path.exists(): raise ValueError(f"output already exists; refusing to overwrite: {path.name}")
        token = token_path.read_text(encoding="utf-8").strip()
        if not token: raise ValueError("empty Controller token")
        view = request(local_url(args.controller_url), token, "/view")
        verify_build_fingerprint(view)
        if view.get("ok") is not True or view.get("freshness") != "confirmed_sync":
            raise ValueError("Controller view must be confirmed_sync")
        if not isinstance(view.get("runId"), str) or not view["runId"].strip():
            raise ValueError("authenticated Controller view has no run identity")
        professional_path = Path(args.professional_package).resolve(strict=True)
        professional_path.relative_to(root)
        professional = json.loads(professional_path.read_text(encoding="utf-8-sig"))
        runtime = prepare_runtime_work_package(professional, view=view, task_id=args.task_id, run_dir=root)
        runtime_ref = _write_exclusive(root, output_paths[0], runtime, created)
        professional_ref = {"path": professional_path.relative_to(root).as_posix(),
                            "sha256": hashlib.sha256(professional_path.read_bytes()).hexdigest()}
        package = {"schema": "v42_dispatch_work_package.v1", "run_id": view["runId"],
                   "plan_version": view["planVersion"], "controller_revision": view["revision"],
                   "task_id": args.task_id, "professional_package": professional_ref,
                   "runtime_package": runtime_ref, "question_ids": runtime.get("question_ids")}
        package_ref = _write_exclusive(root, output_paths[1], package, created)
        refs = {"preflight": Path(args.preflight), "registry_receipt": Path(args.registry_receipt),
                "work_package": output_paths[1], "source_manifest": Path(args.source_manifest)}
        if args.scan_alignment:
            if not args.question_scan: raise ValueError("--scan-alignment requires --question-scan")
            refs.update(scan_alignment=Path(args.scan_alignment), question_scan=Path(args.question_scan))
        if args.source_alignment:
            if not args.question_source: raise ValueError("--source-alignment requires --question-source")
            refs.update(source_alignment=Path(args.source_alignment), question_source=Path(args.question_source))
        gate_path = output_paths[2]
        gate_result = create_dispatch_gate(root, gate_path, view, args.task_id, refs)
        gate_created = True
        print(json.dumps({"ok": True, "run_id": view["runId"], "plan_version": view["planVersion"],
                          "controller_revision": view["revision"], "task_id": args.task_id,
                          "professional_package": professional_ref, "runtime_package": runtime_ref,
                          "work_package": package_ref,
                          "dispatch_gate": {"path": gate_path.relative_to(root).as_posix(),
                                            "sha256": hashlib.sha256(gate_path.read_bytes()).hexdigest()},
                          "validation": gate_result, "controller_mutation": False}, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        if gate_created and gate_path is not None:
            try: gate_path.unlink(missing_ok=True)
            except OSError: pass
        for path in reversed(created):
            try: path.unlink(missing_ok=True)
            except OSError: pass
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
