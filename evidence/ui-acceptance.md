# V5 开源 UI 移植：本轮验收

日期：2026-10-24（Asia/Shanghai）  
隔离工作副本：`D:\study\workflow-ui-delivery\v5-open-source-ui-port-20261024`  
合成 run：`1a5a88ce-3430-4743-badd-79dc8aa4c200`  
最终 revision：2；plan version：1；12 节点、15 条依赖。所有节点保持未开始；未 claim/start、派发 Agent 或批准计划。

## 真实浏览器验收

| 检查 | 结果 | 证据 / 边界 |
|---|---|---|
| 默认时间线 | 通过 | Edge 实际页面显示 12 个计划节点、执行进度和并行/汇合阶段。 |
| DAG 12 节点 / 15 条依赖 | 通过 | Edge 图显示拓扑；状态栏为 12/12、15 条依赖。MiniMap DOM 实际渲染 12 个节点矩形。 |
| 节点详情与汇合解释 | 通过 | 选择“合并章节内容”后，详情显示 2 项前置、2 项后续，并列出“撰写章节一”和“撰写章节二”。 |
| 深色 / 浅色主题 | 通过 | 两种真实配色均截图检查；浅色背景为 `rgb(242,244,248)` 系，深色为 `rgb(16,19,26)`，切换后节点、连线和控件均同步变色。 |
| 缩放 / 平移 / 适应全图 | 通过 | 放大后 viewport 从 `scale(1)` 到 `scale(1.2)`；拖拽空白区域改变 translate；fitView 动画结束后到 `scale(0.419512)`。 |
| 筛选 / 恢复 | 通过 | 只筛“已完成”时视图显示 0 节点和空状态；恢复“全部”后回到 12 个节点。 |
| revision 更新与 viewport | 通过 | 仅经 Controller 对合成 run 提交一次 `verify-deps`：revision 1→2。Edge 自动显示 revision 2；前后 viewport transform 均为 `translate(93.8976px, 61.5805px) scale(0.419512)`。回执见 `revision-refresh.json`。 |
| 窄 / 中 / 宽窗口 | 部分验证 | Edge 1536×768 实测（宽）；Codex in-app browser 约 495px 宽实测（窄，时间线文字折行且导航仍可用）。没有独立中等宽度的视口调整工具，故中等宽度未验证。 |
| Controller 断连 / 重连 | 通过 | 使用目标启动器停止合成 run 后，Edge 显示连接中断并明确清除旧快照；重启同一 run 后恢复连接，显示 12 节点、15 依赖、revision 2。日志见 `controller-stop.log`、`controller-reconnect.log`。 |
| 坏快照 | 未做真实浏览器注入 | UI 自动测试覆盖 run 绑定与 revision/状态投影；没有通过直接改 `state.json` 或添加测试网络服务来伪造坏快照。损坏 JSON 的浏览器端实测未完成。 |
| 其他可见操作 | 部分通过 | 时间线/DAG 切换、详情开关、刷新、主题、筛选、连接详情重新读取、帮助弹窗、run ID 复制按钮均实际操作。浏览器 UI 给出复制成功提示；CDP 剪贴板读取返回空，故剪贴板最终内容未能独立确认。 |

### 截图

真实 Edge 深色 DAG、深浅主题和时间线截图，以及窄视口时间线截图，均由本轮真实浏览器控制捕获并显示在 Codex 对话记录中。当前截图工具仅把图片返回到会话，没有可用的本地落盘路径；本目录没有伪造截图文件，也未复用 V5.2 旧 PNG。

## 自动化测试与构建

- UI / 状态投影 / ELK：14/14 通过，原始日志 `ui-tests.log`。
- Python Controller：20/20 通过，原始日志 `python-tests.log`。
- Vite production build：通过，原始日志 `vite-build.log`。有 XYFlow `use client` bundler 提示及 ELK chunk 超 500 KB 警告，不阻止构建。
- Launcher 启动验证：`browser-start-fixed.log` 显示 URL 自动绑定同一 run ID。第一次启动时发现页面 URL 未带 run ID，已修复隔离副本启动器并用现有 run 验证。

## 移植与保护范围

- 实际集成：XYFlow `Controls`、`MiniMap`、`Panel` API；根据 V5 状态 tone 着色并传递 ELK 节点宽高，修复了 MiniMap 无节点问题。
- 局部适配：`Workbench.jsx`、`v5.css`；`scripts/workflow_launcher.py` 只补 UI 的 run_id 查询参数。
- ZCode 目标组件未移植：参考目录索引把它标成私有产品源码并明确不搬运分发。Reaflow 仅检查布局文件，未引入第二套引擎。逐项依据见 `PORTING-MANIFEST.md`。
- 没有复制 V5.2 历史 runs、旧截图、token 或旧验收日志。正式 V4.1/V4.2、V5 Daily、V5.1、V5.2 原目录没有写入操作。

## 与 V5.2 的差异与回滚

- V5.2 已有的 Controller、状态协议、ELK 布局、默认时间线、详情面板、过滤和主题逻辑保持原样。
- 新副本新增 XYFlow 原生缩略图导航与画布状态 Panel；DAG 节点对象补齐 ELK 宽高；启动器打开 URL 时补上 run_id。
- 回滚只需停止目标副本 Controller：`python scripts/workflow_launcher.py stop --run-dir "<run_dir>"`。整个新副本确认不再需要后，再手动移除 `D:\study\workflow-ui-delivery\v5-open-source-ui-port-20261024`。不要操作 V5.2 原目录。
