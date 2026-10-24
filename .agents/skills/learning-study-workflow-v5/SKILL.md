---
name: learning-study-workflow-v5
description: Isolated V5 route for explicit dynamic learning workflows, retaining research, PPT, reading-note and acceptance practices.
---

# Learning Study Workflow — V5 isolated entry

Use this entry only when the user explicitly selects the V5 project workflow. Ordinary study questions remain lightweight. Preserve the formal learning workflow's research, law, PPT, reading-note, exercise and deliverable practices; this entry describes the isolated execution route.

## Ownership and safety

- The Codex main Agent plans, dispatches native Agents, evaluates results and delivers. The Workflow Controller serializes allowlisted state transitions and publishes snapshots; it never creates Agents or infers completion.
- Use only the loopback URL, token file, exact run directory and run ID emitted by the local launcher. Keep plans and run paths under the selected V5 project.
- Never write `state.json` directly, call the V4.1 helper on a V5 run, mix legacy-helper and Controller writes, or target formal V4.1 runs or historical V5 runs.
- Plan confirmation is bound to `request_id`, `run_id`, `plan_version` and plan SHA-256. After explicit user approval, the main Agent verifies and consumes the approval through the Controller client. Only a verified `consumed` receipt permits a claim. Reject, modification, close, expiry, mismatch, disconnect or uncertainty forbids dispatch.
- Plan confirmation does not replace Codex native tool-permission approval. Node user-input sidecar is not enabled; collect node answers in the Codex conversation.

## Plan, claim, then spawn

1. Create a task contract: objective, deliverable, evidence, constraints, acceptance criteria, explicit DAG dependencies, concurrency and bounded retries. Parallelize only independent work; use a fan-in node for synthesis.
2. Launch `Start-Workflow.cmd --plan <plan-file-under-project>`. Reopen a run with `Start-Workflow.cmd --run-dir <exact-run-directory>`. Bind calls to the run ID, loopback URL and token file printed by that launcher.
3. Review the plan in the Edge panel and wait for the user's explicit decision. Verify the request identity and consume the approved receipt before any claim.
4. Claim a node only after the Controller reports it ready. Verify the accepted receipt, new revision and `dispatch_id` before calling native `spawn_agent`. Never create an execution Agent before a successful claim.
5. Dispatch independent nodes only up to `max_parallel_tasks`. Record each native Agent ID with `agent-link` after creation. An Agent ID alone does not prove that the Agent is still running.
6. Wait for actual Agent responses. Save returned text or artifacts under the run directory and independently check acceptance criteria. Complete only with criterion-specific evidence; otherwise use bounded retry or record a blocker.
7. After each state change, verify the Controller receipt and next view: same run ID, expected revision, actual task status and snapshot freshness. Re-read dependencies after each phase. Do not complete a fan-in node while any prerequisite is incomplete.
8. Report run ID, revision, plan version, completed/running/ready/blocked/uncertain nodes and next action at material phase changes and delivery. Do not invent Agent activity or progress.

## Idempotency and recovery

- On timeout or uncertain result, query the Controller and replay only the same command ID with the same payload. The `state.json` event records command ID, request hash and durable receipt within the same atomic state commit. A same-ID/different-payload command must fail. SQLite is an idempotency cache, not a second DAG authority.
- For an uncertain node, inspect real Agent output, artifacts and state events before resuming. Do not blindly redispatch an already claimed node or infer success from a similar status.
- Closing the Edge app window should leave the Controller and Agents running. Reopen the exact run with `Start-Workflow.cmd --run-dir <run-directory>`. Stop only the matching Controller with `Stop-Workflow.cmd --run-dir <run-directory>`.
- If UI or Controller disconnects, use the Codex conversation or the prior Tkinter path; an unreceived decision is not approval. Preserve successful nodes and historical records.
