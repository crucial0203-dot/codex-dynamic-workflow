# V5.4 实施差异（2026-10-24）

本目标目录不是 Git 工作树；开始时只保存了源文件 SHA-256，没有保存完整原始内容副本。因此本文件提供可核验的文件级差异和源码对应关系，不伪称生成了基于 preimage 的完整 Git unified diff。

## 修改文件

| 文件 | 基线 SHA-256 | 当前 SHA-256 | 差异 |
|---|---|---|---|
| `apps/desktop/renderer/src/Workbench.jsx` | `2EA1CF1F8DEDDB1A04B7EB630BBD926CDABC1D1390F35B82EF0B5E323E20A971` | 见 `working-copy-source-hashes-after.csv` | 新增 ZCode 时间线组件导入；原 `Timeline` 实现改为薄适配层，传入 V5 `workflow`、筛选结果、选择回调及真实 `statusOf`。 |
| `apps/desktop/renderer/src/v5.css` | `D0F5E2CC9606A6177B90EB775A5FA5C133585FE4E2C03A27C55EF310ADA7BB8C` | 见 `working-copy-source-hashes-after.csv` | 在标记 `ZCode timeline station/rail adaptation` 下增加拓扑列、状态灯、依赖线、并行/汇合标记、悬停与选中样式。 |
| `package.json` | `DBD097BAF79DB6D23EAF0F7D5796F90F9900276B5FA429BE92A3D5A4711A5F93` | 见 `working-copy-source-hashes-after.csv` | `test:ui-model` 增加 `tests/zcode-timeline.test.mjs`；无 runtime dependency 变化。 |
| `PORTING-MANIFEST.md` | `9CA48030C939F706FEE5ADCD9655587FE3DBC444B880B0B50BE99EB7362885D9` | 见 `working-copy-source-hashes-after.csv` | 追加 V5.4 实际移植、路径映射和许可证说明，并澄清本轮之前的“未移植”记录。 |
| `README.md` | `58E49BE3AD13EAE73BED1440E2D9CAF0E3684BAD8A289A8C5DBFF5A1C5205DF9` | 见 `working-copy-source-hashes-after.csv` | 追加 V5.4 启动/验收结果和隔离范围内回滚步骤。 |

## 新增文件

- `apps/desktop/renderer/src/zcode-timeline-geometry.js`：移植 ZCode 的站点尺寸/坐标纯函数（168px 站宽、24px 间隙、192px pitch）。
- `apps/desktop/renderer/src/zcode-timeline-model.js`：V5 schema 适配实现，拓扑分层、并行节点列、依赖边、稳定过滤和 cycle warning。
- `apps/desktop/renderer/src/ZCodeTimelineNode.jsx`：基于 ZCode `StationHead` / `WorkflowStationRow` 的状态卡片和点击交互，显示真实快照数据。
- `apps/desktop/renderer/src/ZCodeWorkflowTimeline.jsx`：基于 ZCode 阶段轨道和摘要结构的 V5 时间线组件，保留 DAG 依赖连线。
- `tests/zcode-timeline.test.mjs`：线性、分支/汇合、15 节点、过滤及循环拓扑五项测试。
- `licenses/zcode/LICENSE`、`licenses/zcode/NOTICE.md`：Apache-2.0 许可和 NOTICE 副本。

## 来源差异原则

```text
ZCode timeline-model.ts      -> buildZCodeTimelineModel(V5 read-only workflow snapshot)
ZCode timeline-geometry.ts   -> stationX / timelineWidth / station pitch
ZCode WorkflowTimelineStation.tsx -> ZCodeTimelineNode (V5 status/role/agentId/dependency fields)
ZCode WorkflowTimeline.tsx + WorkflowRunDigest.tsx -> ZCodeWorkflowTimeline (V5 nodes/edges/progress)
V5 Workbench                 -> retains Controller snapshot, statusOf, filters, selection, detail inspector
```

ZCode 的 WorkflowRunState、执行引擎、graph projection、RPC、Agent transcript 和许可之外的文件均未复制。V5 `state.json`、Controller、快照及审批边界没有变化。

## 回滚

限本 V5.4 隔离目录：移除 `Workbench.jsx` 的 ZCode 导入/薄包装并恢复前一 Timeline 函数；删除 `v5.css` 中标记开始后的 V5.4 时间线样式段；恢复 `package.json` 中的原 UI 测试脚本；删除本节列出的 5 个运行时代码/测试文件和 `licenses/zcode/`；保留 `evidence/` 和历史验收材料。README 与 manifest 的 V5.4 追加部分可按标题删除。正式 V4.1/V4.2 以及其他 V5 目录不参与回滚。
