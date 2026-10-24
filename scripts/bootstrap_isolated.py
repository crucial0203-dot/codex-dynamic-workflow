"""One-time isolated copy and protection manifest for the source-guided delivery."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STUDY = Path(r"D:\study")
DAILY = STUDY / "workflow-ui-delivery" / "v5-daily-20261023"
UI = STUDY / "workflow-ui-delivery" / "v5-1-ui-redesign-20261023"
PROTECTED = [
    Path(r"C:\Users\chenquanda\.codex\skills\learning-study-workflow"),
    STUDY / "workflow-ui-acceptance" / "v4-2-prototype-20261023",
    DAILY,
    UI,
]
IGNORE_DIRS = {"node_modules", "dist", "__pycache__", ".git", ".cache"}


def manifest() -> dict[str, str]:
    result: dict[str, str] = {}
    for base in PROTECTED:
        if not base.is_dir():
            raise FileNotFoundError(base)
        for path in base.rglob("*"):
            if not path.is_file() or any(part in IGNORE_DIRS for part in path.relative_to(base).parts):
                continue
            result[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return dict(sorted(result.items()))


def copy_file(source: Path, target: Path) -> None:
    if not source.is_file() or target.exists():
        raise RuntimeError(f"copy source missing or target already exists: {source} -> {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def copy_tree(source: Path, target: Path) -> None:
    if not source.is_dir() or target.exists():
        raise RuntimeError(f"copy source missing or target already exists: {source} -> {target}")
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "dist"))


def main() -> None:
    evidence = ROOT / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    baseline = evidence / "protected-before.json"
    if baseline.exists():
        raise RuntimeError("isolated bootstrap already ran")
    baseline.write_text(json.dumps(manifest(), ensure_ascii=False, indent=2), encoding="utf-8")

    for dirname in ("controller", ".agents"):
        source = DAILY / dirname
        if dirname == ".agents":
            source = DAILY / ".agents" / "skills" / "learning-study-workflow-v5"
            copy_tree(source, ROOT / ".agents" / "skills" / "learning-study-workflow-v5")
        else:
            copy_tree(source, ROOT / dirname)
    copy_tree(DAILY / "apps" / "desktop" / "main", ROOT / "apps" / "desktop" / "main")
    copy_tree(DAILY / "apps" / "desktop" / "preload", ROOT / "apps" / "desktop" / "preload")
    copy_tree(UI / "apps" / "desktop" / "renderer", ROOT / "apps" / "desktop" / "renderer")
    copy_tree(UI / "tests", ROOT / "tests")

    for name in (
        "workflow_launcher.py", "controller_client.py", "verify_agent_e2e.py"
    ):
        copy_file(DAILY / "scripts" / name, ROOT / "scripts" / name)
    for name in ("Start-Workflow.cmd", "Start-Workflow.ps1", "Stop-Workflow.cmd", "Stop-Workflow.ps1"):
        copy_file(DAILY / name, ROOT / name)
    for name in ("package.json", "package-lock.json", "vite.config.js"):
        copy_file(UI / name, ROOT / name)
    for name in ("package.json", "package-lock.json"):
        copy_file(DAILY / "apps" / "desktop" / name, ROOT / "apps" / "desktop" / name)

    print(json.dumps({"baseline_files": len(json.loads(baseline.read_text(encoding="utf-8"))), "target": str(ROOT)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
