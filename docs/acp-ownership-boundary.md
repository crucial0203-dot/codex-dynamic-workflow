# ACP ownership boundary

V5.4 is the sole owner of the Agent Collaboration Protocol (ACP) and its runtime lifecycle. The canonical protocol is [agent-collaboration-protocol.md](agent-collaboration-protocol.md). Domain workflows such as Economic Law V4.2 may submit professional work-package specifications, evidence requirements and acceptance criteria; they must not implement claim/spawn/link/receipt, approval, DAG scheduling, lifecycle, retries, recovery or runtime receipt verification.

```mermaid
flowchart LR
  D[Domain workflow: question, evidence, professional package] -->|explicitly requested runtime| V54[V5.4 Skill/Controller]
  ACP[V5.4 canonical ACP] --> V54
  V54 --> A[Agent execution, state and receipts]
  A --> DQA[Domain workflow: substantive quality review]
```

The V5.4 Controller can validate state transitions and receipt metadata. The default local executor currently uses `NoHostAdapter` and reports capability unavailable; this document does not claim automatic native Agent dispatch. A successful manual same-run canary proves the host can coordinate the sequence when Agents are explicitly spawned, but does not prove that the local executor can invoke the host Agent API.
