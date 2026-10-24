# V5 开源 UI 移植清单

## 范围与结论

本轮按 `D:\AI\agent-references-all\INDEX.md` 中列出的参考项目筛选与工作流时间线、DAG 画布和可复用 UI 直接相关的组件。运行时复用 XYFlow React 组件库，并适配到现有 V5.2 只读数据模型。没有把新写组件冒充开源项目源码移植。

| 参考项目 | 源码路径 / commit | 许可证 | 判定 | 本轮处理 |
|---|---|---|---|---|
| xyflow | `D:\AI\agent-references-all\xyflow\examples\react\src\examples\Basic\index.tsx`；`packages/react`；commit `8523d8dd9f1551954bc221dccabd6a3119ef9e22` | MIT，仓库 `LICENSE` | **直接集成官方组件 API** | 在 `apps/desktop/renderer/src/Workbench.jsx` 使用 `Controls`、`MiniMap`、`Panel`。按当前工作流状态给缩略图节点着色，缩略图可平移/缩放；原生 controls 执行缩放与 fitView。未复制 XYFlow 源码文件。 |
| ZCode | `packages/ui/src/components/workflow-timeline/WorkflowRunDigest.tsx`、`WorkflowTimeline.tsx`、`timeline-model.ts`；commit `3c5b227649371507ddc4eb46ac5133afe6db1cab` | 仓库根 `LICENSE` 为 Apache-2.0；根 `package.json` 的 `private: true` 表示不发布包，本身不撤销仓库许可证授权 | **未移植，完成源码复核** | 组件依赖 ZCode 的 `@zcode/shared` 协议、workflow-graph 投影、Intl 上下文、Agent/产物/留白组件及专用时间线子组件；把它接入 V5 需要携带第二套模型和较大依赖闭包，不比当前 V5 时间线与 XYFlow DAG 更简单可靠。未复制代码、样式或图标。
| Flowise | `packages/ui` 流程画布；commit `9291856d1ea4a4ceea9f8fef8ce14f4f6c81e8eb` | 根 `LICENSE.md`：通用部分 Apache-2.0；`packages/server/src/enterprise` 与显式标记文件受商业许可限制 | **排除直接移植** | 已确认许可文件存在；该画布与 Flowise 节点执行/编辑器模型耦合，仓库标注 archived，不能比 V5 已有 React Flow/ELK 更简单可靠。未复制。
| assistant-ui | 参考仓库；commit `1566f8439be3b25763102f1d00ed34747aa2e71c` | MIT | **不适用** | 主要为对话 UI，不是工作流时间线或 DAG 画布；未添加依赖或复制代码。 |
| OpenHands | 参考仓库 | MIT | **不适用** | 参考索引将其列为 Agent Canvas；其 UI 依赖面与本只读面板需要不匹配，未复制。 |
| Reaflow | `src/layout/elkLayout.ts`、`src/Canvas.tsx`；commit `ccfb3374d35c2c8585a327bbab3c6f7088e8bc42` | MIT | **仅检查布局经验** | 检查了 ELK 配置和 Canvas 交互依赖。V5.2 已有 ELK + React Flow，故不移植布局实现、不引入 Reaflow 或第二套引擎。 |
| 其余 `agent-references-all` 项目 | 统一目录 `D:\AI\agent-references-all\`，项目清单见其 `INDEX.md` | 各项目各异 | **按工作流时间线/DAG UI 相关性筛选** | 未对无关模型、编排、办公站点项目做架构级搬运；未引入其依赖。 |

## 改动文件与保留逻辑

### `apps/desktop/renderer/src/Workbench.jsx`

- **直接集成** XYFlow 官方 `Controls`、`MiniMap`、`Panel` 组件 API，源项目 Basic 示例展示了这些组件作为 React Flow 子组件的官方用法。
- **适配**：按 V5 的状态 tone 给 MiniMap 节点着色；将当前节点标题/状态或拓扑规模接入 Panel；关闭 Controls 的交互锁按钮，因为此画布只读；MiniMap 开放平移和滚轮缩放。
- **原样保留**：V5 `graphTopology`、ELK `layoutGraph`、run/plan 绑定、状态投影、节点点击、关联边高亮、初次 `fitView` 与用户 viewport 保持、只读节点。
- 移除旧的手写三按钮控件外壳，缩放和适应全图由 XYFlow 原生 `Controls` 提供。

### `apps/desktop/renderer/src/v5.css`

- **局部适配** XYFlow 官方控件 class：使用 V5 的 `--surface`、`--line`、`--text` 和语义状态变量；为小视口缩小 MiniMap。
- V5 时间线的结构、文案和状态映射没有被标注为开源移植；它仍是 V5.2 原有实现。

## 前后差异

- 移植前：React Flow DAG 有自制缩放按钮和点状背景；没有缩略导航，也没有画布内的节点/拓扑状态提示。
- 移植后：官方 Controls 提供 zoom in / zoom out / fit view；MiniMap 提供拓扑定位、节点状态色和缩略图内平移/缩放；Panel 随当前节点选择显示节点名与状态，未选中时显示节点/依赖计数。
- 布局引擎、Controller、状态协议、run 数据和写入能力均未改动。

## 测试记录

实际结果（2026-10-24）：

- `evidence/ui-tests.log`：14/14 通过。
- `evidence/python-tests.log`：20/20 通过。
- `evidence/vite-build.log`：生产构建通过；存在 XYFlow `use client` 提示及 ELK chunk 大小警告。
- `evidence/ui-acceptance.md`：Edge 中真实操作时间线、12/15 DAG、汇合节点详情、主题、筛选、缩放/平移/fitView、revision 1→2 viewport 保持、断连和重连；窄窗口实测；中窗口、坏 JSON 的真实浏览器注入、系统剪贴板最终值未验证。
- 真实浏览器图像通过本轮 CUA 返回并显示在会话，但没有本地截图落盘 API；未把 V5.2 旧 PNG 当作本轮证据。
- V5.2 与本隔离副本三个代码文件的 unified diff 见 `evidence/source-diff.patch`。

V5.2 旧日志和截图未复制进本目录，也不作为本轮证据。

## 参考范围与 Agent 工作流机制定向复核（2026-10-24）

参考根目录统一为 `D:\ai\agent-references-all`。按其 `INDEX.md` 使用既有记录 `D:\ai\deep-research\agent-website-design\results\item_1~item_14` 定位候选；本轮只复核与当前面板缺口直接相关的源码。实际目录枚举到 20 个 checkout，清单称“19 个仓库”与目录项数量不一致；没有因此重新克隆或改变项目范围。

| 候选 / 缺口 | 当前 checkout 中的源码、commit、许可证 | 决定（复用方式） | 相比 V5 是否更简单可靠 |
|---|---|---|---|
| XYFlow：画布缩放、导航和状态概览 | `xyflow/examples/react/src/examples/Basic/index.tsx`，及 `packages/react/src/additional-components/Controls/{index.tsx,Controls.tsx}、packages/react/src/additional-components/MiniMap/{index.tsx,MiniMap.tsx}、packages/react/src/components/Panel/index.tsx`；`8523d8dd9f1551954bc221dccabd6a3119ef9e22`；MIT | **直接集成官方组件 API**（不是复制 XYFlow 源文件）；V5 数据薄适配见上文和 `source-diff.patch` | 是；V5 已有 React Flow/ELK，仅使用同一画布的官方控件，不增加布局或执行引擎 |
| ZCode：阶段轨道、分支关系和运行摘要 | `ZCode/packages/ui/src/components/workflow-timeline/{WorkflowRunDigest.tsx,WorkflowTimeline.tsx,timeline-model.ts}`；`3c5b227649371507ddc4eb46ac5133afe6db1cab`；根 `LICENSE` Apache-2.0，根 package 标记 `private` | **未移植**。许可证允许使用；组件闭包依赖 ZCode 私有包发布边界、`@zcode/shared` V4 协议、graph 投影、Intl、Agent/产物/holes 组件和一组 timeline 子组件 | 否；完整带入会复制其模型与上下文，薄适配成本高。当前 V5 时间线保留，DAG 用 XYFlow 显示真实分支/汇合 |
| Reaflow：ELK 布局经验 | `reaflow/src/layout/elkLayout.ts`、`src/Canvas.tsx`；`ccfb3374d35c2c8585a327bbab3c6f7088e8bc42`；MIT | **仅参考**，不复制第二套画布或布局 | 否；V5 已有 ELK + XYFlow |
| assistant-ui：工具事件时间线 | `assistant-ui/packages/ui/src/components/react/assistant-ui/elements/tool-timeline.tsx`；`1566f8439be3b25763102f1d00ed34747aa2e71c`；MIT | **仅参考/排除**；它表达对话消息内的 tool-call 序列，不是 DAG/run 控制器时间线 | 否；会增加对话 UI 模型，无法替代 V5 节点/依赖投影 |
| LangGraph：可恢复 checkpoint | `langgraph/libs/checkpoint/langgraph/checkpoint/base/__init__.py` 与 `libs/checkpoint-sqlite/langgraph/checkpoint/sqlite/__init__.py`；`eb066bd31a2bf01fc0cd58256df4800a3695c233`；MIT | **复用机制，不引入代码/运行时**：持久检查点、按线程读取/列举、原子写入是成熟参照 | 当前 V5 更贴合任务域：run/plan/revision 绑定、审批回执和命令幂等必须由唯一 `state.json` 表达；再加 checkpointer 会形成双状态源 |
| DeepAgents：隔离 subagent delegation | `deepagents/libs/deepagents/deepagents/middleware/subagents.py`；`0f7ddb463fc6a0164756a98eed9ccb6f590cf797`；MIT | **仅参考**隔离上下文和明确回填；不替换 Codex 原生 `spawn_agent` | 否；V5 的审批→claim→native spawn→agent-link 顺序及原生 Agent ID 不能由 LangChain 子图调用替代 |
| Flowise：节点画布 | `Flowise/packages/ui`；`9291856d1ea4a4ceea9f8fef8ce14f4f6c81e8eb`；根 `LICENSE.md` 的通用部分 Apache-2.0，enterprise 路径有单独商业限制 | **排除复制**；仓库归档且画布绑定其编辑器和执行注册模型 | 否；低于现有 React Flow/ELK 方案 |
| Dify、n8n、LobeHub、Open WebUI、CopilotKit、Mastra、Agent Zero、Agent Flow、OpenHands、DeepSeek Harness、办公生成插件与 Presenton | 源码索引和既有逐项记录：`item_1` 至 `item_14`；对应 checkout commit 见各本地 Git HEAD | **按缺口排除或仅参考**：平台/聊天/办公产品边界、许可限制或依赖闭包均不提供比现有面板更小的可移植 UI；未复制其代码 | 当前目标下均未证明更简单可靠；没有引入第二个完整框架 |

### V5 的可执行、可恢复、可观察路径

Agent 执行机制留在 V5 Controller，不接入 LangGraph、Mastra 或 DeepAgents 运行时。当前实现已具备与成熟 checkpointer 目标相符的必要路径，同时保留其自身安全语义：

1. **可执行**：本地 `.agents/skills/learning-study-workflow-v5/SKILL.md` 规定 plan → 审批回执 → claim → Codex 原生 `spawn_agent` → `agent-link` → 核验证据 → complete；不会由 Controller 自动派发。
2. **可恢复**：`controller/service.py::_recover_inflight` 对处理中命令按 `state.json` 事件和 revision 对账；相同 command ID/相同 payload 可安全重放，冲突 payload 拒绝。`controller/state/workflow_state.py` 实现 `resume`、`reconcile`，不确定节点需要证据对账后才能完成或授权重试。
3. **可观察**：`state.json` 是唯一权威状态，事件含 command ID、请求哈希和持久回执；`controller/snapshots/snapshot_channel.py` 发布只读 revision 快照。SQLite inbox 仅作幂等缓存，不作为 DAG 状态源。
4. **实际证据**：`tests/test_controller.py` 覆盖 `test_replay_is_idempotent_and_conflicting_body_is_rejected`、`test_inflight_command_reconciles_after_commit_before_receipt` 等恢复边界；当前 `evidence/python-tests.log` 为 20/20。历史 UI 浏览器验收仍见 `evidence/ui-acceptance.md`。

因此本轮不复制 checkpointer 或 agent-loop 源码，也不改 Controller/状态协议；可复用的持久化、幂等、检查点与派发边界在现有实现中已有对应物。任何将执行引擎换成框架 runtime 的比较应另行在隔离实验中进行，不作为本面板移植。


## V5.4：ZCode 时间线真实代码适配（2026-10-24）

> 本节更新本轮移植事实。上文“未移植”仅描述此前版本，不适用于本次交付。

### 来源与授权

- 源码 checkout：`D:\ai\agent-references-all\ZCode`，HEAD `3c5b227649371507ddc4eb46ac5133afe6db1cab`。
- 实际读取 `packages/ui/src/components/workflow-timeline/{WorkflowRunDigest.tsx,WorkflowTimeline.tsx,WorkflowTimelineStation.tsx,timeline-model.ts,timeline-geometry.ts}`；源文件 SHA-256 见 `evidence/v5-4-implementation-20261024/zcode-reference-hashes.csv`。
- 本地 checkout 根 `LICENSE` 为 Apache-2.0，`NOTICE.md` 已随本次移植复制至 `licenses/zcode/`。本地 `INDEX.md` 对 ZCode 的旧标记与 checkout 许可证文本不一致；本轮以实际 checkout 的许可证文本为依据。根 `package.json` 的 `private: true` 是发布设置，不覆盖根许可证。
- 保留 LICENSE 与 NOTICE；未来分发时按 NOTICE 复核第三方组件声明。本轮未导入 ZCode npm 包、协议、执行引擎或专用依赖。

### 实际移植和适配对应

| V5.4 文件 | ZCode 对应源码 | 处理方式 |
|---|---|---|
| `apps/desktop/renderer/src/zcode-timeline-geometry.js` | `timeline-geometry.ts` | 直接移植后局部改写：保留站宽/间距、pitch、水平坐标和宽度纯函数；以 V5 的节点列替代 ZCode bands/arcs 几何。 |
| `apps/desktop/renderer/src/zcode-timeline-model.js` | `timeline-model.ts` | 算法适配：稳定拓扑分层、并行同列、筛选不改变拓扑位置、环路告警；不复制 ZCode 运行协议。 |
| `apps/desktop/renderer/src/ZCodeTimelineNode.jsx` | `WorkflowTimelineStation.tsx` 的 `StationHead` / `WorkflowStationRow` | 表现组件适配：复用站头层级、状态灯和可选择 button 布局，替换为 V5 的只读快照字段。 |
| `apps/desktop/renderer/src/ZCodeWorkflowTimeline.jsx` | `WorkflowTimeline.tsx` 阶段轨道模式、`WorkflowRunDigest.tsx` 完成度摘要 | 结构性适配：拓扑列、并行与汇合提示、SVG 依赖线及完成度；不携带 ZCode graph projection、Intl、Agent transcript 或协议闭包。 |
| `apps/desktop/renderer/src/Workbench.jsx` | 原 V5 Timeline 渲染入口 | 接入适配组件，继续使用 V5 `statusOf`、筛选和节点选择。高级 DAG 仍用既有 `@xyflow/react` + ELK。 |
| `apps/desktop/renderer/src/v5.css` | ZCode 站点卡片视觉层次 | 局部样式适配，颜色来自 V5 主题与状态 tokens。 |

没有新增 npm 依赖。本轮没有直接集成新的 XYFlow API，也没有引入其他候选仓库代码。原依赖 `@xyflow/react` 12.12.0 (MIT)、`elkjs` 0.10.0 (EPL-2.0) 保持不变；未来分发前仍应按实际打包方式复核 EPL-2.0 义务。

### 验收证据及限制

- `evidence/v5-4-implementation-20261024/ui-tests.log`：19/19 UI 模型测试通过，包含 15 节点 DAG、并行、汇合、过滤和环路用例。
- `evidence/v5-4-implementation-20261024/vite-build.log`：Vite production build 成功；有 React `use client` 提示和 ELK 大 chunk 警告。
- `evidence/v5-4-implementation-20261024/python-tests.log`：Controller 20/20 测试通过。
- 当前 Codex 执行环境无法连接隔离 loopback 服务，浏览器没有显示成功加载的工作流页面；本轮无有效实际 UI 截图。时间线、DAG、筛选、主题和节点详情的浏览器交互均标记“未验证”，单元测试与构建不替代该验收。
- 保护目录前后完整 SHA-256 清单及比较见同目录 `protected-hashes-before.csv`、`protected-hashes-after.csv`、`protected-hash-comparison.json`。
- 本轮源代码变更映射见 `evidence/v5-4-implementation-20261024/implementation-diff.md`。
