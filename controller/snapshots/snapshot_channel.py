"""A2 PoC: publish immutable snapshots from bytes already committed by writer."""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path

SNAPSHOT_RE = re.compile(r"^snapshot-(\d{12})\.json$")


def snapshot_dir_for(state_path: Path) -> Path:
    override = os.environ.get("V43_SNAPSHOT_DIR")
    return Path(override).resolve() if override else state_path.with_name(state_path.name + ".snapshots")


def _failpoint(name: str) -> None:
    """Test-only controlled failure. Production PoC runs leave this unset."""
    configured = os.environ.get("V43_POC_FAILPOINT", "")
    if configured == name:
        raise OSError(f"injected snapshot failure at {name}")
    if configured == "crash:" + name:
        os._exit(91)


def publish_snapshot(state_path: Path, payload: bytes, revision: int) -> dict[str, object]:
    """Atomically create a never-overwritten, revision-addressed snapshot.

    The payload is supplied by the writer after its authoritative state replace;
    this module never opens state_path and never touches the writer lock.
    """
    if revision < 0:
        raise ValueError("revision must be non-negative")
    directory = snapshot_dir_for(state_path)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"snapshot-{revision:012d}.json"
    if target.exists():
        existing = target.read_bytes()
        if existing == payload:
            return {"published": False, "revision": revision, "sha256": hashlib.sha256(payload).hexdigest(), "idempotent": True}
        raise FileExistsError(f"immutable snapshot already exists with different bytes: revision {revision}")

    fd, temp_name = tempfile.mkstemp(prefix=".snapshot-", suffix=".tmp", dir=directory)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        _failpoint("after_snapshot_fsync")
        # On Windows os.rename fails if target already exists. Readers only see
        # the final name after the same-volume rename completes.
        os.rename(temp, target)
        _failpoint("after_snapshot_publish")
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass
    return {"published": True, "revision": revision, "sha256": hashlib.sha256(payload).hexdigest(), "idempotent": False}


def list_snapshots(directory: Path) -> list[tuple[int, Path]]:
    """List only final immutable filenames; temporary files are never visible."""
    found: list[tuple[int, Path]] = []
    try:
        entries = directory.iterdir()
    except FileNotFoundError:
        return found
    for path in entries:
        match = SNAPSHOT_RE.fullmatch(path.name)
        if match and path.is_file():
            found.append((int(match.group(1)), path))
    return sorted(found, key=lambda row: row[0])


def read_latest_snapshot(directory: Path) -> tuple[int, bytes] | None:
    """Read exactly the highest published revision; never silently fall back."""
    candidates = list_snapshots(directory)
    if not candidates:
        return None
    revision, path = candidates[-1]
    payload = path.read_bytes()
    return revision, payload


def cleanup_old_snapshots(directory: Path, keep: int = 100) -> dict[str, object]:
    """Best-effort offline cleanup. Sharing errors are skipped, never fatal."""
    if keep < 1:
        raise ValueError("keep must be at least one")
    rows = list_snapshots(directory)
    removed: list[str] = []
    skipped: list[dict[str, str]] = []
    for _, path in rows[:-keep]:
        try:
            path.unlink()
            removed.append(path.name)
        except OSError as exc:
            skipped.append({"name": path.name, "error": type(exc).__name__})
    return {"removed": removed, "skipped": skipped, "remaining": len(list_snapshots(directory))}
