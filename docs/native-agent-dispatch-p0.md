# Native Agent dispatch P0: root cause and implementation boundary

Date: 2026-11-03
Branch: `feat/native-dispatch-executor-p0-20261103`
Base: `2355f596e2f8fe697085cfa287a3ec9985f23b53`

## Root-cause finding

V5.4 is an authoritative run-state Controller, not a Codex Agent runtime. The current integration Skill assigns native tool calls to the main Agent. The repository README likewise says the Controller does not start Agents. This is an explicit architectural boundary, not a missing DAG node.

| Link | Verified implementation | Finding |
|---|---|---|
| Professional collaboration need | V4.2 `scripts/agent_dispatch_policy.py::evaluate_dispatch` | Assesses whether to request V5.4 based on domain-work package independence, benefit/cost, and handoff needs; it does not own ACP or call the host. |
| ACP rule owner | V5.4 `docs/agent-collaboration-protocol.md` | Sole ACP protocol owner; V4.2 retains only a pointer plus its professional task/quality interface. |
| DAG / approval | V5 `controller/service.py::plan_approval`, `submit_plan_decision`, `consume_plan_approval` | Approval is run/plan/hash bound. Consumption returns a receipt; no scheduler is triggered. |
| ready / claim | V5 `controller/state/workflow_state.py` claim transition and `controller/service.py::submit` | Claim changes a ready node to `进行中`, increments attempts, and creates Controller `dispatch_id`. It does not spawn an Agent. |
| native spawn | Codex conversation `collaboration.spawn_agent` | The current conversation can call the real tool. No verified Python, Node, HTTP, MCP, or Controller endpoint can call this tool. |
| agent-link | V5 `workflow_state.py` `agent-link` transition | Stores the supplied `agent_id`; it does not prove the host spawn receipt or correlate a durable host request. |
| result / complete | V5 `controller_client.py` and Controller `complete` path | Validates run-contained result/evidence structure and changes the task state. It cannot decide whether legal/academic work is substantively correct. |
| recovery | V5 `resume` / `reconcile` | Controller recovers its own command/state uncertainty. It has no native host inventory to resolve spawn-before-link uncertainty. |
| panel | V5 read-only snapshot projection | Can display Controller state. It does not prove native Agent liveness or quality acceptance. |

### Current chain

```mermaid
flowchart LR
  U[User request] --> V42[V4.2 professional collaboration assessment]
  V42 -->|explicit dynamic-workflow request only| A[V5.4 ACP protocol]
  A --> P[DAG plan]
  P --> AP[Run-bound approval]
  AP --> C[Approval consume]
  C --> R[Ready nodes]
  R --> CL[Controller claim and dispatch_id]
  CL -. main Agent must call native tool .-> N[Native Agent]
  N --> L[agent-link]
  L --> W[Agent work and return]
  W --> V[Main Agent checks artifact]
  V --> CO[Controller complete]
  CO --> S[Controller snapshot / Edge]
```

The dashed edge is not implemented by local code. V5.4 remains the unique ACP owner, but the current executor cannot call the host adapter. If a manually orchestrated run is interrupted between claim, spawn, and link, the Controller alone cannot determine whether an Agent exists. It must remain uncertain; absence of `agent_id` is not proof that spawn did not happen.

## Changes in this branch

Added `controller/dispatch_executor.py`, a V5-compatible execution overlay. It does not alter the Controller state schema. It provides:

- an explicit native-adapter protocol (`capability`, concurrency, spawn, wait, inspect, cancel);
- `NoHostAdapter`, which returns `capability_unavailable` and prevents claim/spawn from local processes without a verified host bridge;
- DAG-ready selection capped by plan and host concurrency;
- full ACP work-package contract, run/plan, input-hash, output-path, and dependency checks;
- a per-run append-only, hash-chained journal, keyed by `run_id + plan_version + node_id + attempt`;
- idempotent intent creation and fail-closed `recovery_required` handling for ambiguous spawn/link/return/complete outcomes;
- a scheduler loop that drives ready waves only when a real adapter is injected, requires a distinct main-review artifact, and calls Controller completion only after that review.

The engine's adapter interface is real code, but the current host adapter is deliberately unavailable from the command process. Synthetic adapters in unit tests verify the protocol and recovery logic only; they are not native Agent evidence.

## Target architecture and outstanding host seam

```mermaid
flowchart TB
  ACP[ACP policy and Work Package contracts] --> EX[Dispatch Executor]
  EX -->|read / claim / link / complete| V5[V5.4 Controller: authoritative run state]
  EX --> J[(run-local hash-chained dispatch journal)]
  EX --> H[Codex host native-Agent adapter]
  H -->|real spawn / wait / inspect / cancel| AG[Native child Agents]
  AG -->|artifacts and real IDs| H
  H --> EX
  EX --> QA[Main Agent substantive artifact review]
  QA -->|accepted result only| V5
  V5 --> SNAP[Same-run immutable snapshot]
  SNAP --> EDGE[Edge read-only projection]
```

`Codex host native-Agent adapter` is currently a required but unavailable integration point for a Python/Node executor. The conversation tool exists, but it is not callable by the Controller process. Until the host publishes a supported bridge, real dispatch can be orchestrated by the main Agent using the conversation tool and then recorded through V5; it cannot be honestly described as automatic executor dispatch.

## Failure handling implemented in the overlay

| Failure | Overlay response | Retry policy |
|---|---|---|
| Adapter unavailable | `capability_unavailable`; no claim | Do not retry until host capability changes |
| Approval not consumed / dependency unmet / contract mismatch | `blocked`; no spawn | Fix exact precondition first |
| Claim result ambiguous | `recovery_required` | Reconcile Controller receipt before any spawn |
| Spawn call throws or returns no real ID | `recovery_required` | Inspect host using the original correlation ID; never blind-spawn |
| Link fails after real spawn | Keep real ID and receipt, `recovery_required` | Link/reconcile the original Agent |
| Wait timeout / unknown outcome | `recovery_required` | Inspect or wait on the original Agent |
| Artifact missing/outside run/hash mismatch | `recovery_required` | Recover original output; no completion |
| Main review missing/rejects | `blocked` / `failed` | Revise or review; Controller not completed |
| Controller complete uncertain/fails | `recovery_required` | Re-read Controller and command receipts before retry |
| Duplicate intent | Existing correlation is returned; advanced work requires reconciliation | No duplicate spawn |

The journal uses a per-run exclusive lock and hash chain. A stale lock is not automatically stolen. An operator must inspect the recorded lock owner and run before recovery.

## Verification status

- Synthetic executor unit tests: 12 passed (2026-11-03). They cover unavailable adapter, DAG/dependency/concurrency, contract/hash binding, idempotency, spawn failure, link failure, timeout, missing artifact, review/complete failure, and success through injected synthetic ports.
- Existing V5 Controller unit tests are being run separately. The baseline full controller suite has three socket tests that fail inside the sandbox with Windows socket permission error; this does not establish a code regression and is not a live Edge test.

## Completion boundary

V5.4 is the unique ACP rule owner. This branch provides a fail-closed dispatch overlay,. It does **not** supply the unavailable Codex host adapter or prove automatic executor-to-host dispatch. The automatic execution objective therefore remains incomplete and this branch is not `LOCAL_READY`. This source snapshot does not include private live-run receipts.
