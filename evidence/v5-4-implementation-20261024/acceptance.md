# V5.4 开源 UI 移植验收记录

日期：2026-10-24  
工作副本：`D:\study\workflow-ui-delivery\v5-open-source-ui-port-20261024`  
源码：本机 `D:\ai\agent-references-all\ZCode`，commit `3c5b227649371507ddc4eb46ac5133afe6db1cab`。

## 结论

**实际源码移植：完成。产品级浏览器交互验收：未完成。** 交付的变化不是清单更新：V5 原横向时间线已替换为基于实际状态快照拓扑分层的阶段时间线组件，并新增真实源码适配组件/模型/几何与测试。由于本轮 Edge/CDP 页面未能访问本地隔离服务，无法诚实地确认真实视觉效果、截图或节点点击等浏览器交互；不得据此宣布整个 V5.4 UI 验收通过。

## 分类

| 项目 | 结论 | 证据 |
|---|---|---|
| ZCode 实际代码适配 | **已实施** | 新增 `ZCodeWorkflowTimeline.jsx`、`ZCodeTimelineNode.jsx`、`zcode-timeline-model.js`、`zcode-timeline-geometry.js`；来源路径和适配边界见 `implementation-diff.md`、`PORTING-MANIFEST.md`。 |
| UI 模型测试 | **已实测通过** | 19/19，日志 `ui-tests.log`。 |
| Vite 生产构建 | **已实测通过** | `vite-build.log` 末行为 `✓ built in 30.10s`。另有 `use client` 提示及 1.42 MB ELK chunk 警告。 |
| Python Controller 回归 | **已实测通过** | 20/20，`python-tests.log`。本轮 UI 改动没有修改 Controller。 |
| 15 节点分层、并行/汇合、筛选拓扑单元行为 | **已实测通过（模型层）** | `zcode-timeline.test.mjs`。 |
| 真实浏览器页面渲染/截图 | **未验证** | 启动器返回 URL `http://127.0.0.1:54483/?run_id=1a5a88ce-3430-4743-badd-79dc8aa4c200`；Edge/CDP 页面报 `ERR_CONNECTION_REFUSED` / `ERR_CONNECTION_TIMED_OUT`，随后 `Page.getFrameTree` 超时。没有保存截图；不能用错误页冒充产品截图。 |
| 浏览器视图切换、筛选、主题、节点详情、缩放/平移/适配全图/刷新 | **未验证（本轮）** | 代码及既往 V5.2 证据仍在，但不是本轮新组件的真实浏览器操作证据。 |
| 真实 Agent 运行 | **未执行** | 使用已有隔离 run 只启动只读面板；状态 revision 仍为 2，未派发 Agent。 |
| 受保护目录 | **哈希一致** | 基线和复核均 327 个文件，7 个保护根，0 变化。见 `protected-hash-comparison.json`。 |

## 界面连接尝试

隔离 run ID：`1a5a88ce-3430-4743-badd-79dc8aa4c200`，目录 `runs/daily-20261024-133544-709722`。启动器记录 Controller PID 40896 和端口 54483，并生成 `browser-start.log` / `browser-start-fixed.log`。Codex Edge 扩展中查看本机端口时出现 connection refused；另一次 CDP `Page.getFrameTree` 超时。当前环境无法证明这是否由沙箱本地回环隔离、宿主浏览器隔离或服务生命周期造成，故根因未知。按本项目 `Stop-Workflow.ps1` 调用后，`controller-stop.log` 记录该隔离 Controller 收到 shutdown；run state 仍为 revision 2。没有对任何其他 Edge 窗口执行关闭操作。

## 改动与许可

- 实际修改路径、基线哈希和来源对应：`implementation-diff.md`。
- ZCode checkout 为 Apache-2.0；仓库根 LICENSE、NOTICE 已复制到 `licenses/zcode/`。本地索引的许可证标记与实际 checkout 有冲突，本轮依据实际 LICENSE/NOTICE 文本，未复制 ZCode 整个组件包、协议或服务端。
- 未增加 npm 依赖；实际安装版本 Node `v24.18.1`、React `19.1.0`、React DOM `19.1.0`、`@xyflow/react` `12.12.0`、ELKjs `0.10.0`、Vite `7.1.7`（`npm ls --depth=0`）。
- ELKjs 仍为 EPL-2.0；本轮没有更改其分发方式。

## 保护文件复核

`protected-hashes-before.csv` 与 `protected-hashes-after.csv` 都覆盖 7 个受保护根、327 个文件；`protected-hash-comparison.json` 显示 `changes: 0`。V5.4 写入只发生在本工作副本。保护根具体清单可从 CSV 读取。由于正式 V4.1 源码不属于该 7 根清单，本轮修改文件列表限定于当前 V5.4 工作副本；未对正式 V4.1 做任何写入。

## 本机启动与复测

在 Windows PowerShell 中：

```powershell
Set-Location 'D:\study\workflow-ui-delivery\v5-open-source-ui-port-20261024'
.\Start-Workflow.cmd
```

也可用已有隔离 run：

```powershell
.\Start-Workflow.ps1 -Browser -SkipBuild -RunDirectory '.\runs\daily-20261024-133544-709722'
```

重跑验证：

```powershell
npm run test:ui-model
python -m unittest discover -s tests -v
npm run build
```

截图需在本机可访问该 localhost 服务的 Edge 中实际打开后再捕获；本轮不提供虚构截图路径。

## 回滚

按 `implementation-diff.md` 的回滚小节，仅撤销当前隔离目录中的时间线适配文件、CSS、测试脚本和文档追加。不得回滚其他 V5 版本或 V4 源文件。

### 正式 V4.1 基线说明

本轮 7 个保护根的完整前后比对覆盖 V4.2 原型、V5.0.1/V5.1/V5.2/V5.3/V5 Daily 和用户级 Skill，但未把正式 V4.1 helper 根纳入任务开始时的基线。正式 helper 路径 `D:\study\learning-workflow-acceptance\v4-implementation\learning-study-workflow` 的本轮事后 SHA-256 清单见 `v41-formal-helper-post-hashes.csv`。本轮修改路径均位于 V5.4 工作副本，未向正式 V4.1 写入；但对该目录没有可用的本轮前哈希，故不把它表述为严格的前后哈希比对。
