# V5.4.3 验收报告

日期：2026-10-24  
项目：`D:\study\workflow-ui-delivery\v5-open-source-ui-port-20261024`

## 结论

V5.4.2 当前源文件已形成可恢复的完整副本；两处可见旧版本标识已更新为 `V5.4.3 · ZCode 时间线适配版`。UI 模型测试、Controller 测试、生产构建及本轮真实 Edge 页面核验通过。正式 V4.1/V4.2 等 327 项受保护文件哈希全部一致。历史 V5.4/V5.4.1 的完整回滚材料仍有缺口，详见下文；这不影响恢复到本轮开始时的 V5.4.2 当前基线。

## 稳定基线与运行状态

- 基线目录：`evidence\v5-4-3\stable-baseline-v5-4-2\`；清单为 `stable-baseline-manifest.json`。共 55 个源文件，副本 SHA-256 全部与复制前源文件一致。
- 覆盖应用、Controller、脚本、测试、许可文件、配置、依赖锁文件和文档；不含 `node_modules`、`runs`、`test-tmp` 与旧 `evidence`。旧验收证据保留在原位。
- 恢复：先停止本项目实例；将当前项目对应文件移出或备份，再将基线目录中的文件按清单恢复到同一路径。该基线代表 V5.4.2 本轮开始时状态，不代表更早版本。
- 本轮开始时记录的两个隔离 run 均为 revision 2、plan_version 1：`1a5a88ce-3430-4743-badd-79dc8aa4c200`（记录 PID 66224）和 `96f768d3-cc58-43f0-ae73-14e616f94f0a`（记录 PID 74108）。没有重建或修改 run。
- 当前命令执行环境未能通过 `Get-Process` 枚举上述记录 PID，故 PID 存活性未确认。Edge 在 15:56:01 对第二个 run 的实际刷新显示 Controller connected、snapshot consistent；这证明当时端点可访问，不等同于独立核实 PID。

## 历史回滚材料缺口

- 可恢复的历史修改前源文件：V5.4.1 `Start-Workflow.ps1`，`evidence\v5-4-2\verified-preimages\Start-Workflow.ps1.pre-v5-4-1.ps1`；V5.4 `package.json.pre-v5-4.json`。两份均有匹配的历史哈希。
- 仅有历史哈希、没有可用修改前文件：V5.4.1 `scripts\workflow_launcher.py`、README；V5.4 `Workbench.jsx`、`v5.css`、`PORTING-MANIFEST.md`、README。
- `source-diff.patch` 的反向恢复核验失败，不是完整恢复来源。SHA-256 只能验证内容，不能重建缺失源文件。
- 本轮新建的 V5.4.2 基线不能伪装成 V5.4/V5.4.1 的修改前版本。因此可完整恢复到 V5.4.2 本轮起点，但不能完整重建上述历史版本原貌。

## 版本标识改动

只改了两个源文件中的可见文案：

1. `apps\desktop\renderer\index.html`：标题从 `动态工作流 · V5.2` 更新为 `动态工作流 · V5.4.3 · ZCode 时间线适配版`。
2. `apps\desktop\renderer\src\Workbench.jsx`：连接卡片旧标识替换为同一版本标识；导航栏 `5.2` 更新为 `5.4.3`。

改动前 SHA-256：
- `index.html`: `B6391D00B69253816E8F8C5948B6421C59EDF108B9505719D03CC97ECED38BF9`
- `Workbench.jsx`: `3EE75DE48E263DB550D6419112DC81EDB391AD9896E761B94A5E26DD3E7698B4`

改动后 SHA-256：
- `index.html`: `18F3DF207CBADF8F65D9675055D5E65BBD24C72A7C229681B03ACCE81A85D83E`
- `Workbench.jsx`: `E8D6BDBEA66D4B760838A15DC6A856665B4A40A3189BCDCA2D73D8FC1475A539`

除版本文案及生产构建生成的 `dist` 资源外，没有改动布局、状态投影、Controller、状态协议、审批或 Agent 派发逻辑。具体差异见 `implementation-diff.md` 和 `modified-files-before.json` / `modified-files-after.json`。

## 自动化与构建

- UI 模型测试：19/19 通过，`ui-tests.log`。
- Controller 测试：20/20 通过，`controller-tests.log`。
- Vite 生产构建：成功，耗时 21.85 秒，`vite-build.log`。构建保留 XYFlow `use client` 指令提示及 ELK 大 chunk 警告；不影响构建成功。

自动化测试和构建结果与真实浏览器验收分别记录，不互相替代。

## 真实 Edge 验收

- 实际页面：`http://127.0.0.1:55360/?run_id=96f768d3-cc58-43f0-ae73-14e616f94f0a`。
- 绑定 run：`96f768d3-cc58-43f0-ae73-14e616f94f0a`，revision 2，plan_version 1；状态显示为真实隔离状态、快照与已知提交一致。
- 浏览器实际显示标题 `动态工作流 · V5.4.3 · ZCode 时间线适配版` 和导航版本 `5.4.3`。
- 时间线实际显示 12 个任务、并行分组及“汇合 · 2 项依赖”；DAG 实际显示 12 个节点、15 条依赖边。点击“整理任务要求”后，详情显示 0 个前置、2 个后续节点、验收条件及 1 条事件。
- 页面保留正确的 run ID、revision 和 plan_version。最终浏览器停在高级 DAG 及节点详情视图。
- 实际截图由当前 Codex 会话的 Edge 浏览器控制取得并在会话中展示；该控制接口没有提供可保存到本机的 PNG 文件路径，故没有伪造截图文件。可见截图证据属于本轮现场浏览器状态。

## 受保护文件

按 `evidence\v5-4-1\protected-hashes-current.csv` 重新计算并对照 327 项：327 匹配、0 变更、0 缺失、0 无法读取。逐项结果在 `protected-hash-comparison.json`，汇总在 `protected-hash-summary.json`。

## 验收判定

- 当前 V5.4.2 基线：可恢复。
- V5.4.3 版本标识修正：已通过自动化测试、生产构建及真实 Edge 验收。
- 历史 V5.4/V5.4.1：只能恢复有真实 preimage 的部分文件；其余仅有哈希，不能完整回滚。
- 真实 Agent 运行和工作流执行逻辑：本轮未修改、未重新验收。
- 本轮结束于 V5.4.3，不启动 V5.5。
