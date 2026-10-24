---
name: learning-study-workflow-v5
description: V5 isolated route for explicit dynamic learning workflows in this project, preserving learning-study-workflow research, PPT, reading-note and acceptance practices.
---

# Learning Study Workflow — V5 isolated entry

Use this entry only while working in `D:\study\workflow-ui-delivery\v5-daily-20261023`. Ordinary study questions remain lightweight. Preserve the formal `learning-study-workflow` quality rules for source research, law, PPT, reading notes, exercises and deliverables; this file only changes the isolated execution path.

## Ownership and safety

- The Codex main Agent plans, dispatches native Agents, evaluates results and delivers. Workflow Controller serializes allowlisted state transitions and publishes snapshots; it never creates Agents or infers completion.
- Use only the loopback URL, token file, exact run directory and run ID emitted by the local launcher. Plan and run paths must remain under this V5 project.
- Never write `state.json` directly, call the V4.1 helper on a V5 run, mix legacy-helper and Controller writes, or target formal V4.1 runs and V5.0/V5.0.1 history.
- The Edge approval is run-bound to `request_id`, `run_id`, `plan_version` and plan SHA-256. After the user approves, the main Agent must inspect the request and consume it through `controller_client.py --consume-plan-approval`. Only a verified `consumed` receipt permits a claim. Reject, modification, close, expiry, mismatch, disconnect or uncertainty forbids dispatch.
- The plan confirmation does not replace Codex's native tool-permission approval. Node user-input sidecar is not enabled; collect node answers in the Codex conversation.

## Plan, claim, then spawn

1. Create a small task contract: objective, deliverable, evidence, constraints, acceptance criteria, explicit DAG dependencies, concurrency and bounded retries. Use parallel branches only for independent work; use a fan-in node for synthesis.
2. Launch `Start-Workflow.cmd --plan <plan-file-inside-project>`. For the same isolated run, reopen with `Start-Workflow.cmd --run-dir <exact-run-directory>`. Bind every call to the printed run ID, loopback URL and token file.
3. Read the current Controller view and review the plan in the Edge panel. Wait for an explicit user decision. The main Agent verifies the request identity and consumes the approved receipt before any claim.
4. Claim a node only after Controller reports it ready. Verify the accepted receipt, new revision and `dispatch_id` before calling native `spawn_agent`. Never create an execution Agent before a successful claim.
5. Dispatch independent nodes only up to `max_parallel_tasks`. Record each exact native Agent ID with `agent-link` immediately after creation. An Agent ID does not prove the Agent is still running.
6. Wait for actual Agent responses. Save the returned text/artifacts under the run directory; independently inspect each against acceptance criteria. Complete only with criterion-specific evidence. Otherwise use bounded retry or record a blocker.
7. After each state change, verify the Controller receipt and next view: same run ID, expected revision, actual task status and snapshot freshness. Re-read dependencies after each phase. Never complete a fan-in node while a prerequisite is incomplete.
8. Report run ID, revision, plan version, completed/running/ready/blocked/uncertain nodes and next action at start, material phase changes and delivery. Do not invent Agent activity or progress.

## Idempotency and recovery

- On timeout or uncertain result, query the Controller and replay only the same command ID with the same payload. Its `state.json` event contains command ID, request hash and durable result receipt within the same atomic state commit. Same ID with different content must fail. The SQLite inbox is an idempotency cache, not a second DAG authority.
- For an uncertain node, inspect real Agent output, artifacts and state events before resuming. Never blindly redispatch an already claimed node or infer success from a similar status.
- Closing the Edge app window must leave Controller and Agents running. Reopen the same run with `Start-Workflow.cmd --run-dir <run-directory>`. Stop only the Controller through `Stop-Workflow.cmd --run-dir <run-directory>`; that run/PID-bound shutdown does not terminate Edge.
- If UI or Controller disconnects, use Codex conversation or the prior Tkinter path; do not count an unreceived decision as approval. Deliver final work and evidence in the isolated task directory; preserve successful nodes and historical records.
