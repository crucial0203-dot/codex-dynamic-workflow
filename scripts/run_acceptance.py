from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence"


def protected_hashes() -> dict[str, str]:
    before = json.loads((EVIDENCE / "protected-before.json").read_text(encoding="utf-8"))
    return {
        name: (hashlib.sha256(Path(name).read_bytes()).hexdigest() if Path(name).is_file() else "MISSING")
        for name in before
    }


def run(name: str, command: list[str]) -> dict:
    process = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    (EVIDENCE / f"{name}.log").write_text(process.stdout + process.stderr, encoding="utf-8")
    return {"command": command, "exit_code": process.returncode, "log": str(EVIDENCE / f"{name}.log")}


def main() -> int:
    EVIDENCE.mkdir(exist_ok=True)
    commands = {
        "python-tests": [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
        "ui-tests": ["npm.cmd", "run", "test:ui-model"],
        "vite-build": ["npm.cmd", "run", "build"],
    }
    results = {name: run(name, command) for name, command in commands.items()}
    baseline = json.loads((EVIDENCE / "protected-before.json").read_text(encoding="utf-8"))
    after = protected_hashes()
    changed = [name for name, digest in baseline.items() if after[name] != digest]
    (EVIDENCE / "protected-after.json").write_text(json.dumps(after, ensure_ascii=False, indent=2), encoding="utf-8")
    report = {
        "at": datetime.now(timezone.utc).isoformat(),
        "results": results,
        "protected_files": len(baseline),
        "changed_protected_files": changed,
        "status": "passed" if all(item["exit_code"] == 0 for item in results.values()) and not changed else "failed",
    }
    (EVIDENCE / "acceptance-results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
