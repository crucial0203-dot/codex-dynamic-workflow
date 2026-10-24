# V5.4.2 定向验收报告

日期：2026-10-24  
项目：`D:\study\workflow-ui-delivery\v5-open-source-ui-port-20261024`

## 结论

**浏览器实际运行 V5.4 的 ZCode 时间线适配组件，已由生产构建资源、React 调用链及 Edge 页面渲染共同确认。标题仍显示 V5.2 是静态遗留文案。回滚材料不完整：部分文件有精确修改前副本，多个关键文件只有哈希，完整回滚不能保证。** 本轮只修改 README 说明并新增证据；未修改产品代码。

## 实际 UI 版本核验

- 实际页面：`http://127.0.0.1:55360/?run_id=96f768d3-cc58-43f0-ae73-14e616f94f0a`。
- 当前隔离 run：`96f768d3-cc58-43f0-ae73-14e616f94f0a`；页面展示 revision `2`、plan version `1`、12 节点、15 条依赖，标记“真实隔离状态”和“快照与已知提交一致”。
- 调用链：`apps/desktop/renderer/index.html` 的 module 入口加载 `/src/Workbench.jsx`；`Workbench.jsx` 导入 `ZCodeWorkflowTimeline` 并由 `Timeline` 包装器渲染；组件调用 `buildZCodeTimelineModel`，由 `ZCodeTimelineNode` 显示节点及“汇合 · N 项依赖”。
- Vite 生产产物：`apps/desktop/renderer/dist/index.html` 引用 `/assets/index-Bi3o65JM.js` 和 `/assets/index-OuNQVXbB.css`；Controller `service.py` 将 `/`、`/assets/*` 映射到该 `dist` 目录。完成本轮生产构建后重新加载 Edge 页面，当前页面实际出现 `工作流时间线`、`并行 × 2` 和 `汇合 · 2 项依赖`，与新组件特征一致。构建资源名、SHA-256 和实际页面信息见 `browser-component-verification.json`。
- DAG 切换：同一真实 run 的 DAG 视图已在本轮浏览器检查中显示 12 节点、15 条边及并行分支/汇合，数据仍是当前隔离 run。截图未保存成单独 PNG；真实 Edge 截图由浏览器工具在本会话内显示，不能提供本地截图路径。没有原始 DevTools 网络面板日志；资源对应由新构建 `dist/index.html`、Controller 静态资源映射、构建后实际重载和渲染特征共同确认。
- 页面标题 `动态工作流 · V5.2` 来自 `apps/desktop/renderer/index.html` 的静态 `<title>`。`Workbench.jsx` 的连接卡片 `V5.2 · 隔离只读工作台` 及导航栏 `5.2` 也是遗留静态文案。`package.json` 版本为 `0.1.0`，没有 V5.4 构建版本注入逻辑。因此旧标题不能表示加载了旧代码，也没有被本轮当作版本证明。
- 判定：**已确认浏览器实际运行 V5.4 新组件，V5.2 是未更新的静态品牌文案。**

## 回滚材料盘点

| 文件 | 修改前哈希 | 修改前内容恢复源 | 结论 |
|---|---|---|---|
| V5.4.1 `scripts/workflow_launcher.py` | `E49846…` | 未找到精确副本 | 只有哈希，不能由哈希还原 |
| V5.4.1 `Start-Workflow.ps1` | `F3B17A…` | `verified-preimages/Start-Workflow.ps1.pre-v5-4-1.ps1`，从 V5.2 同名文件复制并验证哈希完全匹配 | 有精确源文件副本，可恢复此文件 |
| V5.4.1 `README.md` | `05C48A…` | 未找到精确副本 | 只有哈希，不能由哈希还原 |
| V5.4 `Workbench.jsx` | `2EA1CF…` | 未找到精确副本；历史反向 patch 检查失败 | 只有哈希，不能完整恢复 |
| V5.4 `v5.css` | `D0F5E2…` | 未找到精确副本；历史反向 patch 检查失败 | 只有哈希，不能完整恢复 |
| V5.4 `package.json` | `DBD097…` | `verified-preimages/package.json.pre-v5-4.json`，来自 V5.2 并精确匹配 | 有精确源文件副本，可恢复此文件 |
| V5.4 `PORTING-MANIFEST.md` | `9CA480…` | 未找到 | 只有哈希，不能还原 |
| V5.4 `README.md` | `58E49B…` | 未找到 | 只有哈希，不能还原 |

`evidence/v5-4-2/current-at-v5-4-2-start/` 是本轮开始时的当前版本副本，仅能回到 V5.4.2 开始时状态，不是 V5.4/V5.4.1 修改前文件。反向补丁检查结果保存在 `patch-reverse-check.log`，检查失败，不能作为可执行恢复来源。

## 本轮变更与测试

- 产品源代码：未修改。
- 文档：README 增补回滚材料真实状态和限制；前后 SHA-256 见 `implementation-diff.md`。
- UI 模型测试：19/19 通过，`ui-tests.log`。
- Controller 测试：20/20 通过，`controller-tests.log`。
- Vite 生产构建：成功，`vite-build.log`；存在 ELK chunk 大于 500 kB 的既有体积警告，不影响构建。
- 真实浏览器：Edge 实际显示同一 run 和时间线；截图在本 Codex 会话内显示，未生成可链接的本地 PNG。
- V4.1/V4.2 与其他受保护文件：沿用本轮受保护清单重新核验 327 个文件，变更/缺失 0，见 `protected-hash-comparison.json`。
- 本轮源文件哈希：与 `source-baseline.json` 对比，仅 README 文档有意变化；其他清单文件未变化，见 `source-hashes-after.json`。

## 逐项回答

1. 浏览器运行：**V5.4 构建，ZCode 时间线适配组件在运行调用链中**。
2. 组件调用：**是**，源码导入链及实际 DOM/AX 特征相互印证。
3. V5.2 标题：静态旧文案，未做版本标识。
4. 新组件证据：生产入口与 bundle、Controller `dist` 服务路径、构建后浏览器实际重载、时间线/并行分组/汇合标签，以及同 run DAG 视图。
5. 有修改前副本：V5.4.1 `Start-Workflow.ps1`、V5.4 `package.json`。
6. 只有哈希：V5.4.1 `workflow_launcher.py`、README；V5.4 `Workbench.jsx`、`v5.css`、`PORTING-MANIFEST.md`、README。
7. 本轮实际修改：仅 README 审计说明及 `evidence/v5-4-2/` 新证据文件。
8. 测试：19 UI 模型测试、20 Controller 测试、生产构建均通过；真实 Edge 视图已核实；截图未保存为 PNG。
9. 保护范围：327 个受保护文件核验无变化/缺失；正式目录未修改。
10. 回滚：本轮 README 可从 `current-at-v5-4-2-start/README.md` 恢复；两个可验证修改前源码可分别从 `verified-preimages/` 恢复。**V5.4/V5.4.1 全量回滚不可保证**，对只有哈希的文件无法从哈希重建原内容。

## 回滚与后续限制

本轮唯一产品文档改动可用 `current-at-v5-4-2-start/README.md` 恢复。本轮没有 UI/Controller 代码逻辑改动。若要完整回滚旧版本移植，必须另外找到缺失的修改前源文件或有效可反向应用的 Git commit/patch；SHA-256 仅用于比对，不能恢复文件内容。
