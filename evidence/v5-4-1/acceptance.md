# V5.4.1 启动链路修复与真实 UI 验收

日期：2026-10-24（Asia/Shanghai）
隔离目录：`D:\study\workflow-ui-delivery\v5-open-source-ui-port-20261024\evidence\v5-4-1`

## 结论

V5.4.1 启动链路和真实只读面板验收通过。`ERR_CONNECTION_REFUSED` 的直接实例由一个失效进程记录导致：记录指向 PID 66224 / `127.0.0.1:50851`，但同一 run 的真实 Controller 是 PID 54772 / `127.0.0.1:54483`。当时 50851 没有 listener，浏览器访问自然拒绝；54483 的认证 health 可正常响应。启动器按过期记录在旧端口另起 Controller，真实 owner 的 run mutex 拒绝第二实例。故障时序证据见 `root-cause.txt`、旧记录副本和原 Controller stdout/stderr。

本机普通沙箱此前对 loopback TCP 返回 socket access denied；本轮按获批的本机执行方式进行一次性本机回环访问，没有关闭沙箱或暴露公网。此前的 CDP 超时原因仍未单独归因；本轮连接到实际 Edge 页面并完成交互。

## 最小修复

- `scripts/workflow_launcher.py`：收到 Controller `READY` 后追加认证 `/health` 检查，并验证 `run_id`、PID 和 `mutex=owned`；复用既有 Controller 时也执行同一身份校验。成功输出增加 health 内容、浏览器启动器 PID，并用 `service_ready` / `browser_launch=requested` 区分服务就绪与窗口启动请求。
- `Start-Workflow.ps1`：移除第二套独立的 Controller/进程记录写入实现，改为转调同一 Python 启动器；保留可选 build、现有 run 参数及浏览器标签模式。`Start-Workflow.cmd` 本来就直接调用 Python 启动器，本轮未修改。
- 没有更改 Controller、V4.1 helper、state schema、UI 或 Agent 机制。

当前代码的准备检查只证明服务可认证且绑定身份，浏览器是否打开仍由本轮真实 Edge 测试证明；启动器不会再把 `Popen` 成功写成页面已渲染。

## 本轮隔离 run 与状态证据

- run_id：`96f768d3-cc58-43f0-ae73-14e616f94f0a`
- run_dir：`D:\study\workflow-ui-delivery\v5-open-source-ui-port-20261024\runs\daily-20261024-151648-378189`
- URL：`http://127.0.0.1:55360/?run_id=96f768d3-cc58-43f0-ae73-14e616f94f0a`
- Controller：首次 PID 67888，重启 PID 74108；最终 `/health`、`/` 和 `/view` HTTP 均为 200，run_id 一致，mutex owned。
- 单次无 Agent 的 `verify-deps`：revision 1→2，command_id `e8e32948-a0a2-4a51-a6bb-6526b55d8753`。state、checkpoint、Controller view 和不可变快照均为 revision 2；快照 `snapshot-000000000001.json` 与 `snapshot-000000000002.json` 存在。
- 节点没有 claim/start，未派发 Agent。state 中 12 个节点保持 1 个就绪、11 个等待依赖；execution_log 13 条（含本轮核验事件）。计划仍等待确认。状态对账见 `runtime-verification.json` 和 `controller-client-receipts.jsonl`。

## 真实浏览器逐项结果

| 检查 | 结果 | 实际证据 |
|---|---|---|
| Start-Workflow.cmd 一键启动 | 通过 | 本机实际运行；输出 run_id、run_dir、URL、PID 和成功认证 health；随后 Edge 页面实际加载。 |
| 初始 HTTP 服务与 UI | 通过 | `/`、`/health`、`/view` 均 HTTP 200；Cua Edge 页面标题“动态工作流 · V5.2”，页面显示正确 run_id、revision 1。 |
| 时间线与 DAG 切换 | 通过 | Edge 实际从时间线切到 DAG，再切回时间线；12 个节点、15 条依赖和汇合分支可见。 |
| 节点详情 | 通过 | 选择“整理任务要求”，详情显示状态、角色未知、尝试次数、0 项前置、2 项后续和验收条件；没有虚构 Agent ID。 |
| 筛选与恢复全部节点 | 通过 | 选择“已完成”过滤后显示 0 节点空态；再勾选“全部”恢复 12 个节点。 |
| 深浅主题 | 通过 | 点击主题后实际背景和卡片颜色从深色变浅色，再恢复深色。 |
| DAG 缩放、平移、适配 | 通过 | 实际点击 Zoom In、Fit View，并拖动画布空白处；截图可见节点比例与位置随操作变化。 |
| 自动 revision 刷新 | 通过 | 先以 Controller 提交 revision 1→2，页面自动显示 revision 2；后又点击手动刷新，时间戳更新。 |
| 停止后的断连与清空 | 通过 | 产品停止脚本关闭 PID 67888 后，Edge 显示“工作流连接中断”并提示旧快照已清除。 |
| 同 run 重连 | 通过 | Start-Workflow.cmd 重启同一 run 为 PID 74108；Edge 重新加载并显示相同 run_id、revision 2。 |
| 面板页面关闭不停止 Controller | 通过（页面生命周期） | 关闭本轮专用 Edge 页面后，认证 health 仍返回 PID 74108、revision 2、mutex owned；重新调用入口后同 run 再打开。未通过鼠标点击标题栏 X 单独验收。 |
| 宽/窄窗口 | 通过 | Edge app 窗口截图约 920×824，初始 Edge 截图 1536×860；Codex IAB 约 487px 宽实测。窄时间线文字换行，DAG 画布可滚动和缩放；未见固定控件遮挡。 |
| 错误页和旧端口 | 已解释 | 旧错误页的 50851 无 listener；本轮当前 URL 55360 实际加载。 |

实际截图由当前 Codex/CUA 页面观察工具捕获并在本轮会话内显示（深色时间线、DAG、节点详情、浅色主题、断连清空、窄视口）。该接口只把截图返回到会话，不提供可写入本地文件的截图路径；因此没有创建或伪造 PNG。实际运行页面和截图观察均来自本轮 run。

## 回归与保护

- `npm run test:ui-model`：19/19 通过，`ui-tests.log`。
- `python -m unittest discover -s tests -v`：20/20 通过，`controller-tests.log`。
- `npm run build`：通过，`vite-build.log`；仍有 XYFlow `use client` 提示和 ELK chunk 大于 500 KB 提示。
- `python -m py_compile scripts\workflow_launcher.py`：通过。
- `Start-Workflow.ps1 -SkipBuild -Browser -RunDirectory ...`：实际通过并复用同一 run、PID 和 health；测试后关闭了本轮临时普通标签。
- 目标项目 11 个启动/协议/UI 源文件的修改前后完整 SHA-256 清单见 `source-baseline.json`、`source-hashes-after.json`。本轮有代码变化的只有 Python launcher 与 PowerShell launcher；`.cmd`、Controller、state helper、UI 和配置文件未变。V5.4 原差异目录没有可用完整 preimage，故本轮提供本任务起点的源码哈希和变更文件清单，不伪称 git diff。
- 将本轮结果与上一次 V5.4 `protected-hashes-after.csv`（327 个文件）比较，0 个变化；V4.2 原型在该清单中。正式 V4.1 helper 未包含在该历史清单，本轮提供其当前只读 SHA-256（`v41-formal-post-hashes.json`），没有本任务前的 helper 基线，故不声称它有严格前后哈希对比。本轮没有向该目录写入。

## 回滚

只需将 `scripts/workflow_launcher.py` 与 `Start-Workflow.ps1` 恢复为 `source-baseline.json` 中对应的修改前版本；启动入口和其他文件不动。由于本工作副本没有可用 Git preimage，本轮保留的证据目录记录了准确修改范围和修改前哈希。不要回滚或删除 V4.1/V4.2、V5 Daily 或旧 run。

## 当前运行状态

为方便继续检查，V5.4.1 合成 run 及其 Controller 保持运行，Edge 面板显示深色横向时间线、run_id `96f768d3-cc58-43f0-ae73-14e616f94f0a`、revision 2。它不含 Agent 派发或真实学习任务。
