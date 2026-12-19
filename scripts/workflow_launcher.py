from __future__ import annotations

import argparse
import importlib.util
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


def require_loopback_url(url: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port or parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("Controller URL must be a plain 127.0.0.1 HTTP origin")


def auth_request(url: str, token: str, route: str, body: dict | None = None, timeout: float = 2) -> dict:
    require_loopback_url(url)
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url.rstrip("/") + route, data=data, method="GET" if body is None else "POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "Origin": url.rstrip("/"),
    })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def verify_loaded_build(payload: dict, loaded_key: str, source_key: str) -> None:
    loaded, source = payload.get(loaded_key), payload.get(source_key)
    if not isinstance(loaded, dict) or not isinstance(source, dict) or loaded != source:
        raise RuntimeError("Controller loaded build does not match current source files; launch is NOT_VERIFIED")


def edge_exe() -> str:
    found = shutil.which("msedge.exe")
    if found:
        return found
    candidates = [
        Path(base) / "Microsoft/Edge/Application/msedge.exe"
        for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
        if (base := os.getenv(variable))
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


def validate_plan_file(path: Path) -> None:
    """Use the Controller's validator before the launcher creates run files."""
    if not path.is_file():
        raise FileNotFoundError("Plan file does not exist inside the V5 project.")
    spec = importlib.util.spec_from_file_location(
        "v5_launcher_workflow_state", ROOT / "controller" / "state" / "workflow_state.py"
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Controller plan validator is unavailable.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    plan = json.loads(path.read_text(encoding="utf-8"))
    module.validate_plan(plan)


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
            verify_loaded_build(health, "controller_build", "source_build")
            return health
        except (OSError, urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
            time.sleep(0.1)
    raise RuntimeError(f"Controller health check failed after READY: {type(last_error).__name__}: {last_error}")


def verify_view(url: str, token: str, run_id: str, process: subprocess.Popen | None = None) -> dict:
    """Require a real authenticated Controller snapshot before reporting service_ready."""
    if process is not None and process.poll() is not None:
        raise RuntimeError(f"Controller exited with code {process.returncode} before view verification")
    view = auth_request(url, token, "/view", timeout=2)
    if view.get("ok") is not True or view.get("runId") != run_id or type(view.get("revision")) is not int:
        raise RuntimeError("Controller /view did not confirm the READY run identity and revision")
    verify_loaded_build(view, "controllerBuild", "sourceBuild")
    return view


def write_startup_status(run_dir: Path, status: str, *, run_id: str, pid: int | None = None,
                         revision: int | None = None, error: str | None = None) -> None:
    atomic_json(run_dir / "controller-startup-status.json", {
        "status": status,
        "run_id": run_id,
        "controller_pid": pid,
        "revision": revision,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "error": error,
    })


def launch(args: argparse.Namespace) -> int:
    if os.name != "nt":
        raise RuntimeError("The V5 desktop launcher is supported on Windows only.")
    plan = inside_root(Path(args.plan or (ROOT / "controller" / "demo-plan.json")))
    validate_plan_file(plan)
    if not args.run_dir:
        # New V4.2 plans must expose the early review check. Never apply this
        # added client-side rule to resuming an already approved historical run.
        from v42_plan_checks import validate_new_document_plan, validate_new_source_plan
        new_plan = json.loads(plan.read_text(encoding="utf-8-sig"))
        validate_new_document_plan(new_plan)
        validate_new_source_plan(new_plan)
    if args.run_dir:
        run_dir = inside_root(Path(args.run_dir))
        if not (run_dir / "state.json").is_file():
            raise FileNotFoundError("Selected folder has no Controller state to resume.")
        # A state file can be durably written just before a host shim blocks
        # StateLock cleanup and prevents v5-run.json from being written. The
        # Controller performs strict pristine-run identity checks before it
        # can register or expose any approval. Other unregistered folders fail closed.
    else:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        run_dir = inside_root(ROOT / "runs" / f"daily-{stamp}")
        run_dir.mkdir(parents=True, exist_ok=False)
    token_path = token_for(run_dir)
    token = token_path.read_text(encoding="ascii").strip()
    record_path = run_dir / "controller-process.json"
    record = None
    # Never reuse an old port unless the authenticated running controller
    # proves the exact run, PID and mutex identity. Stale records use port 0.
    restart_port = 0
    if args.run_dir and record_path.is_file():
        try:
            old = json.loads(record_path.read_text(encoding="utf-8"))
            if old.get("run_id") == json.loads((run_dir / "state.json").read_text(encoding="utf-8"))["run_id"]:
                require_loopback_url(old["url"])
                health = auth_request(old["url"], token, "/health")
                if health.get("run_id") == old["run_id"] and health.get("pid") == old["pid"] and health.get("mutex") == "owned":
                    record = old
        except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError, TimeoutError):
            record = None
    process = None
    if not record:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        stdout, stderr = run_dir / f"controller-{stamp}.stdout.log", run_dir / f"controller-{stamp}.stderr.log"
        command = [sys.executable, "-E", "-u", str(ROOT / "controller" / "service.py"), "--run-dir", str(run_dir), "--port", str(restart_port), "--serve-ui", "--token-file", str(token_path), "--plan", str(plan)]
        # The child inherits its own handles. Close the parent's handles even
        # when Popen raises; Windows otherwise locks the temporary log files.
        with stdout.open("w", encoding="utf-8") as out_handle, stderr.open("w", encoding="utf-8") as err_handle:
            process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out_handle, stderr=err_handle, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        ready = read_ready(stdout, process)
        try:
            health = verify_health(ready["url"], token, ready["run_id"], ready["pid"], process)
            view = verify_view(ready["url"], token, ready["run_id"], process)
        except Exception as exc:
            write_startup_status(run_dir, "NOT_VERIFIED", run_id=ready["run_id"], pid=ready["pid"], error=f"{type(exc).__name__}: {exc}")
            raise
        record = {"pid": ready["pid"], "run_id": ready["run_id"], "url": ready["url"], "mode": "edge-app", "controller_log": str(stdout), "token_file": str(token_path), "started_at": datetime.now(timezone.utc).isoformat()}
    else:
        try:
            health = verify_health(record["url"], token, record["run_id"], record["pid"])
            view = verify_view(record["url"], token, record["run_id"])
        except Exception as exc:
            write_startup_status(run_dir, "NOT_VERIFIED", run_id=record["run_id"], pid=record["pid"], error=f"{type(exc).__name__}: {exc}")
            raise
    ui_url = record["url"].rstrip("/") + "/?" + urllib.parse.urlencode({"run_id": record["run_id"]})
    if args.browser:
        browser_process = subprocess.Popen([edge_exe(), ui_url], close_fds=True)
        mode = "browser-tab"
    else:
        browser_process = subprocess.Popen([edge_exe(), f"--app={ui_url}"], close_fds=True)
        mode = "edge-app-window"
    try:
        # The browser launch is asynchronous; re-read the authoritative view
        # immediately before returning service_ready so dispatch cannot proceed
        # on READY or /health alone.
        view = verify_view(record["url"], token, record["run_id"], process)
    except Exception as exc:
        write_startup_status(run_dir, "NOT_VERIFIED", run_id=record["run_id"], pid=record["pid"], error=f"{type(exc).__name__}: {exc}")
        raise RuntimeError(f"Controller became unavailable after service_ready; dispatch blocked: {type(exc).__name__}: {exc}") from exc
    write_startup_status(run_dir, "VERIFIED", run_id=record["run_id"], pid=record["pid"], revision=view["revision"])
    atomic_json(record_path, record)
    print(json.dumps({"status": "service_ready", "browser_launch": "requested", "mode": mode, "run_id": record["run_id"], "url": ui_url, "controller_pid": record["pid"], "browser_launcher_pid": browser_process.pid, "health_check": health, "view_check": {"run_id": view["runId"], "revision": view["revision"], "ok": view["ok"]}, "run_dir": str(run_dir)}, ensure_ascii=False, indent=2))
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
