# V5.4 Agent Collaboration Protocol（ACP）

> 唯一权威 ACP 规则，owner 为 V5.4。V4.2 仅提供专业协作需求、工作包内容和成果质量标准；不实现 Claim/Spawn/Link/Receipt、状态迁移、生命周期、重试或执行回执校验。V5.4 Skill、Controller、executor 及其报告只负责入口、实现或引用本文件，不得在其他工作流维护 ACP 规则副本。V4.2 `schema_version: 3.2`、`workflow_version: 4.2` 和 Question Contract 接口保持不变。

## ACP-01｜职责边界

- **V4.2 专业工作流**锁定题意、评估协作需求、提供题目/证据要求及专业成果验收标准；它不控制 Agent 生命周期。
- **V5.4 工作流引擎**是 ACP 的唯一执行者与状态所有者，负责获批 DAG、run/plan_version/revision、审批、claim、dispatch_id、spawn 请求、agent-link、complete、依赖、失败恢复和回执。
- **主协调 Agent**在 V5.4 授权执行上下文中组织专业产物整合，并把实质成果提交给 V4.2 专业验收；子 Agent 仅执行已绑定工作包，不得改题、扩范围或将自己的执行状态当作质量通过。V5.4 的执行完成与 V4.2 的成果质量结论必须分开记录。

## ACP-02｜运行准入与调度边界

V4.2 将协作请求及工作包需求提交给 V5.4；V5.4 校验审批、执行资源和运行前提，决定是否创建实际执行节点。未获批、能力不可用或依赖未满足时，V5.4 必须 fail-closed，不得伪造派发成功。专业任务复杂度、工作包独立性、收益与成本评估由调用方领域工作流提供，不构成 ACP 生命周期状态。

## ACP-03｜动态职能角色

角色是工作包上的职能标签，不是固定启动清单：法源研究、双教材研究、题目/事实整理、专项法律分析、独立质量复核、文档质量检查。按证据任务分配；只有能减少冲突或产生独立成果时才拆分同一职能。主 Agent 不得把“建议角色”当作已派发事实。

## ACP-04｜Work Package Contract

派发前，V4.2 专业工作包使用 V4.2 注册表 `agent_dispatch.contract_schemas.work_package_schema` 指向的 `<V42_ROOT>/templates/agent-work-package.schema.json` 校验专业字段；该专业 Schema 不含运行身份。V5.4 在专业字段校验后，将已验证的 `ready_for_v54` 交接状态转换为运行契约的 `ready`，绑定真实 `run_id` 与 `plan_version`，并按现有 `DispatchExecutor.validate_contract` 校验运行级工作包及输入哈希；该转换不构成计划审批或 Agent 终态；未创建 run 时只能保存 draft，不得 claim/spawn。专业 Schema 与 V5.4 运行身份共同构成 ACP-04 契约，不改变生命周期所有权。

派发检查须证明：目标具体；包之间无重复；输入完整且哈希匹配；依赖合法无环；验收可观察；产物路径唯一；范围符合用户要求。任何关键字段缺失或依赖失败，fail closed，不派发。

## ACP-05｜交接与质量状态

V4.2 专业成果按 V4.2 注册表 `agent_dispatch.contract_schemas.agent_result_schema` 指向的 `<V42_ROOT>/templates/agent-result.schema.json` 校验：包身份/范围、结论、证据和原始出处、条款/教材页码、限制、未决项、产物路径与 SHA-256、自检及逐项验收标准的结果。Schema 中 `quality_status` 由主协调 Agent 在独立核验后填写或确认，子 Agent 自报不得视为验收通过；V5.4 的 Agent 身份、attempt 与 Controller 回执仍按本协议单独核验。法律/教材证据必须足以回溯原文和定位；“已完成”或自我陈述不能代替证据。

V4.2 的专业质量判定只能是 `ACCEPTED`、`NEEDS_REVISION`、`REJECTED`，并写入专业报告/结果载荷；它与 ACP `review.decision` 是不同字段、不同判断对象。ACP `review.decision` 判断当前节点 Agent 的交付物是否符合该节点契约。新计划中的 `v42_answer_review` 是诊断报告节点：若报告完整、可追溯且正确记录答案为 `NEEDS_REVISION`，主 Agent 应接受“诊断报告”这一节点产物（ACP `ACCEPTED`），再由获批的修订节点处理；不得仅因报告中的答案质量结论为 `NEEDS_REVISION` 而把诊断报告节点标为失败。若诊断报告本身缺项、错引或不忠实，才对该报告节点提交 `NEEDS_REVISION` 或 `REJECTED`。`v42_version_review` 是修订后的最终复审节点，仍须满足正式 V4.2 prebuild Gate 后才能完成。Controller `complete` 仅证明执行状态转换被接受；**不会自动使答案专业质量 ACCEPTED**。缺失产物/哈希、证据或标准映射时不得接受相应节点或答案。

不同包不得同时写最终答案文件；子 Agent 使用只读输入和独立输出位置，主 Agent 统一整合、重核引用并写入正式答案。

## ACP-06｜依赖、并行与汇合

工作包依赖形成有向无环图。仅无依赖且输入已锁定的包可并行；最大并发 3。新的 V4.2 答案→DOCX 计划使用 `v42_document_contract.v3`，在原 v2 有限修复闭环上增加 Controller 绑定的 `v42_argumentation_review`：由独立原生 Agent 复核每题锁定答案对应的 V4.2 论证包，提交 source/reviewed bundle 哈希和答案字节不变证明；服务端重跑注册的 V4.2 论证 Gate，并要求复核者身份等于当前节点 Agent、不同于答案作者。该节点不能含答案写入标准。v1/v2 已批准计划按原合同兼容运行。协调器应使用 `scripts/v42_repair_handoff.py` 从同一次最新认证 Controller view 派生 runtime package、绑定工作包与 run-local dispatch gate，不得手写固定 revision 的派发脚本。原 v2 闭环为：初稿 → `v42_answer_review` 诊断 → 首轮 `v42_answer_revision` → `v42_version_review` → 第二轮（仅在最终复审或 prebuild Gate 阻断时）答案/证据修复 → 独立 `v42_version_review` 复审 → DOCX。初稿诊断后的第一轮修订与最终复审后的恢复修订各自最多一轮；修订只处理对应报告逐项列出的缺陷。首轮最终复审报告可如实记录专业结论 `NEEDS_REVISION` 或 `PREBUILD_GATE_BLOCKED`，此时该报告节点本身可按报告完整性被接受并进入唯一恢复轮；专业结论 `REJECTED` 仍立即硬停止。恢复轮后必须由不同 Agent 独立复审，最终答案质量和 prebuild Gate 均为 `ACCEPTED`/`PASSED` 才解锁 DOCX；再次未通过则停止并保留证据，不追加计划或 run。新计划准入校验器强制检查修订范围、恢复节点、两轮复审、最终复审对完整答案集的覆盖及精确合同；已经批准的历史计划按其原契约运行，不被静默改写。

DOCX 节点开始前以 V4.2 同一 SHA-256 注册校验器执行非持久 preflight；preflight 不写 Gate 状态、不同步 Controller。通过报告必须绑定相同的 validator、run、phase 与 acceptance payload SHA-256；v2 计划的正式 Gate 状态落盘及 Controller 同步在没有该通过回执时硬阻断。失败时只允许在当前 DOCX attempt 内进行一轮文档/证据更正并重跑同一校验器，锁定答案不得在 DOCX 阶段修改；仍失败即停止并保留产物。质量 `NEEDS_REVISION`、Gate `BLOCKED` 与 Controller 执行失败分别记录，不互相冒充；`failed`、`unknown`、`blocked` 沿依赖传播。汇合前逐项核对题目责任包、产物、证据、冲突和未决事项；已验收且输入指纹未变的包不重复执行。

## ACP-07｜独立复核与仲裁

独立复核者不得编写被复核内容、不得仅继承作者的自检结论；须重新读取该任务来源材料、适用规则和成果验收依据，输出可定位缺陷及 PASS/返工意见。领域专属的实质验收标准由调用方工作流提供。

结论冲突时，由主 Agent按“争议定位→原始证据→效力与适用→具体款项/规范功能→教材与现行法区分→证据支持的整合结论”仲裁；禁止多数表决、信心分数裁决或隐藏分歧。未能解决的分歧必须并列保留并缩小结论范围。

## ACP-08｜失败、重试与预算

- 工具瞬时故障：排除原因后最多自动重试 1 次；再次失败转主 Agent 判断。
- 证据缺失/工作包错界：只补派或重建受影响包；不重跑已通过且输入未变的包。
- Agent 超时/状态 unknown：先检查现有产物、Controller receipt 和进程证据，再决定恢复、人工对账或重派；不得盲目重复 claim/spawn。
- 复核失败：生成逐项问题单，定向退回责任包；复核人复验修订结果。
- 时间/Token 接近预算：停止低价值扩展，保留题意、现行法、教材、证据和独立复核门槛；预算耗尽则阻断未完成节点，不得降标宣称通过。

普通 `max_attempts_per_task` 在 `claim` 时单调消耗；不得重置 attempt、复用 attempt_id 或 lease_epoch。获批计划可显式设置 `max_infrastructure_recovery_credits_per_task` 为 1（未声明默认为 0，最大值为 1），只补偿已核实的原生 Agent 基础设施终止，不覆盖内容错误、复审退回、用户取消或状态未知。额度申请仍须经 Controller 当前 run/plan 审批、revision 校验及 Attempt Fencing。

可申请的终止原因仅为原生工具明确返回的额度限制或宿主不可用。协调者必须把原生工具实际返回对象原样保存至该 run 内，连同精确当前 execution_identity、观察时间和 SHA-256；不得把 Agent 自述、普通超时、取消请求、人工推测或手写摘要冒充宿主回执。当前 Codex 工具面未提供可供 Controller 验证的宿主签名，因此该记录是“主协调 Agent 直接观察并保存的工具回执”，不是密码学宿主证明；报告不得称其为签名或自动验证。若原始结果、真实 Agent ID、身份绑定、哈希或终态任何一项缺失/含糊，保持 UNKNOWN/BLOCKED，不发额度。

若 Controller/主会话恢复后节点为 `unknown`，先用现有 `reconcile` 以同一身份和终态证据将节点记为 `FAILED`，事件必须绑定 attempt_id、lease_epoch、agent_id 及证据路径/哈希；不得直接改状态文件。当前 attempt 已有接受完成、取消意图、不同身份或其他未决节点时拒绝恢复额度。之后通过 `grant-infra-recovery` 申请最多一枚额度。额度可在符合条件的基础设施失败终态确认后立即授予，即使普通 attempt 预算尚有剩余；它作为独立预留额度保留，不替代、不回退普通 attempt。普通 attempt 仍按 `claim` 单调消耗；只有当普通 attempt 上限已达到、后续又按正常 `retry → claim` 流程申请额外执行时，才消费该预留额度，并生成新的 attempt_id/dispatch_id 和递增 lease_epoch，旧回执继续被 fencing。普通预算尚未用尽时，后续普通 claim 不消费该额度。重复相同申请幂等，换证据重复申请、并发申请或超过计划额度均拒绝。协调者不能证明终态时，不因预算耗尽而重派。

每个包记录时间预算及依据。Token 预算按当前可观测上下文/任务估算动态记录；没有实测基线时不得编造固定 Token 上限。用户的截止时间进入总计划，但不得删减必经质量门槛。

## ACP-09｜Controller 协议与对账

有状态工作只能在已批准的精确 V5.4 DAG 中运行。每包按 `claim → 原生 Agent 调用 → agent-link 真实 Agent ID → 检查实际产物 → Controller complete` 顺序执行；命令须使用当前 `run_id`、`plan_version`、revision 并保存 receipt。`claim`、`spawn`、`agent-link`、`complete` 是执行回执；ACP 质量 sidecar 另行判定。

对含 `v5-run.json` 且 `mode=isolated` 的已注册 run，所有状态变更必须经认证 Controller API/客户端提交；`workflow_state.py` 的兼容 CLI 仅可用于只读 `status/ready/next` 与 `validate`，直接 `start/claim` 或其他 mutation 会在写状态前 fail-closed。不要把内部状态转换函数当作第二个调度入口；即使 CLI 预检通过，也不能替代计划审批、Controller admission 或 native Agent 回执。

认证 `/health` 与 `/view` 必须报告 Controller 进程启动时加载的 `controller/service.py` 和 `controller/state/workflow_state.py` SHA-256。V4.2 运行证据须将该指纹绑定到同一次认证 `/view`，并与注册 ACP 所属 V5.4 项目的当前源文件路径和哈希核对；缺失、路径不符或任一哈希不符均为 `not_verified` 并 fail-closed。仅检查磁盘文件、Skill、ACP 或历史 run receipt，不能证明当前服务进程运行的是这些代码。若服务进程早于代码更新启动，应通过受支持方式在原已批准 run 中重启后重新认证读取；不得为取得证据改写 run state。

运行中取消按 `RUNNING → CANCEL_REQUESTED → CANCELLED / UNKNOWN` 两阶段处理：Controller 先用精确当前 attempt identity 持久化 `cancel_requested` 并停止 DAG 推进；主协调 Agent 再用原生 `interrupt_agent` 中断其真实 Agent ID。只有对同一 attempt 收到可核验的原生终止证据后，Controller 才能确认 `cancelled`；没有终态证据时保持 `unknown` 并先对账。完成与取消使用当前 revision 串行提交，先接受的一方封住另一方的冲突终态；重复取消必须保持同一 attempt 身份。Controller/会话恢复不代表原生 Agent 恢复：恢复把运行中或取消请求中的节点转为 `unknown`，在确认原 Agent 状态前不得重派。已确认终止的取消 attempt 可经 Controller `retry` 后以新 attempt/epoch 重试，旧 attempt 的取消、完成与对账回执均不得影响新 attempt。

`block` 不能替代运行中取消：已 claim 的 `进行中` attempt 不得直接改为 `阻塞`，必须先走取消并取得终态证据；会话中断则走 `resume → unknown → reconcile`。为兼容旧 Controller 曾写入的“运行中直接阻塞”状态，`阻塞` 且已有 attempt 的节点可先经 `reconcile` 转入 `unknown`；没有与当前 `attempt_id + lease_epoch (+ agent_id)` 匹配的已接受终态 Controller 回执时，`retry` 与 `rework` 必须拒绝。确认 Agent 已终止后按原取消/失败/完成对账路径收口；确认从未派发时才可使用既有 `reconcile --retry-unstarted`。无身份或终态证据时保持 UNKNOWN/BLOCKED，不重派。

运行中 attempt 尚无 `agent-link` 时不得直接 `fail`：spawn 可能已发出但 Agent ID 尚未登记，必须通过 `resume → unknown → reconcile` 核实派发状态。旧状态若已被记为 `失败` 但没有匹配当前身份的终态回执，也可进入该对账路径；不能把 `失败` 状态本身当作 Agent 已终止的证据。

对账至少核验同一 run/package/task 的计划版本、revision 单调性、claim dispatch_id、link Agent ID、complete 状态、结果文件和 SHA-256。不得修改 V5.4 状态 schema；既有协议不兼容、审批缺失或回执不完整时停止执行并报 `BLOCKED`。

基础设施恢复是同一生命周期内的受限预算补偿，不是第二套重试机制：`claim` 消耗普通 attempt；确认原生终止后以 attempt 身份绑定的 `fail` 或 `reconcile outcome=FAILED` 留下 Controller 终态回执；通过获批计划限定的 `grant-infra-recovery` 记录一个可预留额度（可在普通 attempt 尚未耗尽时授予）；普通 attempt 仍优先按上限消耗，额度只在普通 attempt 上限达到后的后续 `retry → claim` 被消费。后续仍走原有 `retry → claim → agent-link → review → complete`，且 attempt 身份严格递增。主协调 Agent 对原生工具结果的直接观察不能被 Controller 当作密码学来源认证，故本能力仅用于受控人工中继；`NoHostAdapter` 仍不得自动派发或自动生成恢复证明。

## ACP-10｜真实协同效果评估

只从真实日志和经哈希绑定的产物计算：工作包覆盖率、首次验收通过率、重复工作率、有效证据率、独立复核缺陷发现率、定向修复率、端到端耗时、Token、失败率及与可比单 Agent 基线的质量/效率变化。配对对照须固定题目范围、输入材料、模型配置、可用工具和质量门槛，并记录两种模式各自指标；不能实际观察的 Token/时间/返工等指标标为未测量。无同材料/相近配置的单 Agent 对照时只报告绝对值，不宣称协同提速或质量提升。策略单元测试和合成 fixture 只证明路由/验收规则，不证明真实协同效果。

## ACP-11｜失败关闭

缺 ACP 规则、Skill 未加载 ACP、契约版本不兼容、必要依赖失败、输入哈希变化、主规则/模板缺失、证据不足、真实 Agent/Controller 能力未知、未获计划批准、receipt 与 run 快照不一致、Agent 结果未通过独立验收时，相关节点保持 `BLOCKED`/`NOT VERIFIED`。不得用测试 fixture、静态计划、Controller complete、截图或 Agent 自述替代真实运行与实质验收。保持 `schema_version: 3.2`、`workflow_version: 4.2` 与既有 Question Contract 接口。
