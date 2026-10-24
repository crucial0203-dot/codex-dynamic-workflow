from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def atomic_json(path: Path, value: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def token_for(run_dir: Path) -> Path:
    path = run_dir / "controller-token.txt"
    if not path.exists():
        path.write_text(secrets.token_urlsafe(32), encoding="ascii")
        icacls = shutil.which("icacls.exe")
        if icacls:
            user = os.getenv("USERDOMAIN", "") + "\\" + os.getenv("USERNAME", "")
            result = subprocess.run([icacls, str(path), "/inheritance:r", "/grant:r", f"{user}:(R,W)"], capture_output=True, text=True)
            if result.returncode:
                path.unlink(missing_ok=True)
                raise RuntimeError("Could not apply a restricted ACL to the Controller token file.")
    return path


def auth_request(url: str, token: str, route: str, body: dict | None = None, timeout: float = 2) -> dict:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url.rstrip("/") + route, data=data, method="GET" if body is None else "POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "Origin": url.rstrip("/"),
    })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def edge_exe() -> str:
    found = shutil.which("msedge.exe")
    if found:
        return found
    candidates = [
        Path(os.getenv("ProgramFiles", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.getenv("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.getenv("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise FileNotFoundError("Microsoft Edge executable was not found.")


def inside_root(path: Path) -> Path:
    path = path.resolve()
    try:
        path.relative_to(ROOT.resolve())
    except ValueError as exc:
        raise ValueError("run/plan path must stay inside this isolated V5 project") from exc
    return path


def read_ready(stdout: Path, process: subprocess.Popen, timeout: float = 15) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Controller exited with code {process.returncode}; inspect {process.args}")
        try:
            lines = stdout.read_text(encoding="utf-8", errors="replace").splitlines()
        except FileNotFoundError:
            lines = []
        for line in reversed(lines):
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if record.get("event") == "READY":
                return record
            if record.get("event") == "ERROR":
                raise RuntimeError(record.get("message", "Controller failed to start"))
        time.sleep(0.1)
    raise TimeoutError(f"Controller did not become ready within {timeout:g}s; see {stdout}")


def verify_health(url: str, token: str, run_id: str, pid: int, process: subprocess.Popen | None = None) -> dict:
    """Confirm the bound Controller over its authenticated loopback health route."""
    deadline = time.monotonic() + 5
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise RuntimeError(f"Controller exited with code {process.returncode} before health verification")
        try:
            health = auth_request(url, token, "/health", timeout=1)
            if health.get("run_id") != run_id or health.get("pid") != pid or health.get("mutex") != "owned":
                raise RuntimeError("Controller health identity did not match the READY event")
            return health
        except (OSError, urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
            time.sleep(0.1)
    raise RuntimeError(f"Controller health check failed after READY: {type(last_error).__name__}: {last_error}")


def reusable_controller(record_path: Path, run_id: str, token: str) -> tuple[dict | None, dict | None]:
    """Reuse only an authenticated loopback Controller matching this run record.

    A stale PID or URL is never treated as proof of liveness. If health cannot
    be authenticated exactly, launch on an ephemeral port and let the per-run
    kernel mutex decide whether another Controller still owns the run.
    """
    try:
        old = json.loads(record_path.read_text(encoding="utf-8"))
        if not isinstance(old, dict) or old.get("run_id") != run_id:
            return None, None
        url = old.get("url")
        parsed = urllib.parse.urlparse(url if isinstance(url, str) else "")
        if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
                or not parsed.port or parsed.username or parsed.password):
            return None, None
        try:
            health = auth_request(url, token, "/health")
        except Exception:
            return None, None
        if (health.get("run_id") == run_id and health.get("pid") == old.get("pid")
                and health.get("mutex") == "owned"):
            return old, health
    except (OSError, ValueError, TypeError, KeyError):
        return None, None
    return None, None


def launch(args: argparse.Namespace) -> int:
    if os.name != "nt":
        raise RuntimeError("The V5 desktop launcher is supported on Windows only.")
    if args.run_dir:
        run_dir = inside_root(Path(args.run_dir))
        if not (run_dir / "state.json").is_file() or not (run_dir / "v5-run.json").is_file():
            raise FileNotFoundError("Selected folder is not a registered isolated V5 run.")
    else:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        run_dir = inside_root(ROOT / "runs" / f"daily-{stamp}")
        run_dir.mkdir(parents=True, exist_ok=False)
    token_path = token_for(run_dir)
    token = token_path.read_text(encoding="ascii").strip()
    record_path = run_dir / "controller-process.json"
    record = None
    health = None
    if args.run_dir and record_path.is_file():
        run_id = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))["run_id"]
        record, health = reusable_controller(record_path, run_id, token)
    process = None
    if not record:
        plan = inside_root(Path(args.plan or (ROOT / "controller" / "demo-plan.json")))
        if not plan.is_file():
            raise FileNotFoundError("Plan file does not exist inside the V5 project.")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        stdout, stderr = run_dir / f"controller-{stamp}.stdout.log", run_dir / f"controller-{stamp}.stderr.log"
        out_handle, err_handle = stdout.open("w", encoding="utf-8"), stderr.open("w", encoding="utf-8")
        # Never bind a stale port from controller-process.json: it may now
        # belong to another process. A live Controller for this run is guarded
        # by the named mutex, which safely rejects this fresh ephemeral start.
        command = [sys.executable, "-u", str(ROOT / "controller" / "service.py"), "--run-dir", str(run_dir), "--port", "0", "--serve-ui", "--token-file", str(token_path), "--plan", str(plan)]
        with out_handle, err_handle:
            process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out_handle, stderr=err_handle, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            ready = read_ready(stdout, process)
            health = verify_health(ready["url"], token, ready["run_id"], ready["pid"], process)
        except Exception as exc:
            raise RuntimeError(
                f"Controller 启动未通过 READY/认证 health 检查（{type(exc).__name__}: {exc}）。"
                f"未复用旧端口、未删除锁或终止其他进程。请检查本次日志 {stdout} 和 {stderr}；"
                "若提示该 run 已有 Controller，请确认原服务状态后重开原面板，勿删除 mutex。"
            ) from exc
        record = {"pid": ready["pid"], "run_id": ready["run_id"], "url": ready["url"], "mode": "edge-app", "controller_log": str(stdout), "token_file": str(token_path), "started_at": datetime.now(timezone.utc).isoformat()}
        atomic_json(record_path, record)
    else:
        # Recheck immediately before opening the UI; a record alone is not
        # process-liveness evidence.
        health = verify_health(record["url"], token, record["run_id"], record["pid"])
    ui_url = record["url"].rstrip("/") + "/?" + urllib.parse.urlencode({"run_id": record["run_id"]})
    if args.browser:
        browser_process = subprocess.Popen([edge_exe(), ui_url], close_fds=True)
        mode = "browser-tab"
    else:
        browser_process = subprocess.Popen([edge_exe(), f"--app={ui_url}"], close_fds=True)
        mode = "edge-app-window"
    print(json.dumps({"status": "service_ready", "browser_launch": "requested", "mode": mode, "run_id": record["run_id"], "url": ui_url, "controller_pid": record["pid"], "browser_launcher_pid": browser_process.pid, "health_check": health, "run_dir": str(run_dir)}, ensure_ascii=False, indent=2))
    return 0


def stop(args: argparse.Namespace) -> int:
    run_dir = inside_root(Path(args.run_dir))
    record = json.loads((run_dir / "controller-process.json").read_text(encoding="utf-8"))
    token = Path(record["token_file"]).read_text(encoding="ascii").strip()
    result = auth_request(record["url"], token, "/shutdown", {"run_id": record["run_id"], "pid": record["pid"]})
    deadline = time.monotonic() + 10
    still_up = True
    while time.monotonic() < deadline:
        try:
            auth_request(record["url"], token, "/health")
        except (OSError, urllib.error.URLError, TimeoutError):
            still_up = False
            break
        time.sleep(0.1)
    if still_up:
        raise TimeoutError("Controller accepted shutdown but did not stop; no process was force-killed.")
    print(json.dumps({"status": "stopped", "run_id": record["run_id"], "controller_pid": record["pid"], "edge_windows_terminated": False, "receipt": result}, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start")
    start.add_argument("--run-dir", default="")
    start.add_argument("--plan", default="")
    start.add_argument("--browser", action="store_true")
    start.set_defaults(func=launch)
    stop_parser = sub.add_parser("stop")
    stop_parser.add_argument("--run-dir", required=True)
    stop_parser.set_defaults(func=stop)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"V5 workflow launcher error: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(2)
