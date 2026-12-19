"""Build a native execution identity from a fresh authenticated Controller view.

This helper cannot verify that a supplied agent ID was actually returned by the
host. The coordinator must retain and verify that native-tool receipt.
"""
import argparse
import json
from pathlib import Path

from controller_client import local_url, request


def build_identity(view, run_id, task_id, agent_id):
    if view.get("ok") is not True or view.get("freshness") != "confirmed_sync" or view.get("runId") != run_id:
        raise ValueError("fresh matching Controller view required")
    nodes = [n for n in view.get("nodes", []) if n.get("id") == task_id]
    if len(nodes) != 1 or nodes[0].get("status") != "running":
        raise ValueError("unique running node required")
    node = nodes[0]
    if not isinstance(agent_id, str) or not agent_id.strip():
        raise ValueError("actual native agent ID required")
    if node.get("agentId") not in (None, agent_id):
        raise ValueError("linked agent identity mismatch")
    if node.get("executionBackend") not in (None, "NATIVE_AGENT"):
        raise ValueError("execution backend mismatch")
    if type(node.get("attemptProtocolVersion")) is not int or node["attemptProtocolVersion"] < 1:
        raise ValueError("attempt protocol version missing")
    if type(node.get("leaseEpoch")) is not int or node["leaseEpoch"] < 1:
        raise ValueError("lease epoch missing")
    if any(not isinstance(node.get(k), str) or not node[k].strip() for k in ("attemptId", "dispatchId")):
        raise ValueError("attempt or dispatch identity missing")
    if node.get("threadId") is not None or node.get("turnId") is not None:
        raise ValueError("native agent thread/turn must be null")
    return {"protocol_version": node["attemptProtocolVersion"], "run_id": run_id,
            "node_id": task_id, "attempt_id": node["attemptId"], "lease_epoch": node["leaseEpoch"],
            "dispatch_id": node["dispatchId"], "agent_id": agent_id,
            "execution_backend": "NATIVE_AGENT", "thread_id": None, "turn_id": None}


def main():
    p = argparse.ArgumentParser()
    for name in ("url", "token-file", "run-dir", "run-id", "task-id", "agent-id", "output"):
        p.add_argument("--" + name, required=True)
    a = p.parse_args()
    run = Path(a.run_dir).resolve(strict=True)
    output = Path(a.output).resolve()
    output.relative_to(run)
    view = request(local_url(a.url), Path(a.token_file).read_text(encoding="utf-8").strip(), "/view")
    identity = build_identity(view, a.run_id, a.task_id, a.agent_id)
    with output.open("x", encoding="utf-8") as f:
        json.dump({"execution_identity": identity}, f, ensure_ascii=False, indent=2)
    print(json.dumps({"output": str(output), "revision": view["revision"], "identity": identity}, ensure_ascii=False))


if __name__ == "__main__":
    main()
