# V5 工作流面板：开源 UI 移植隔离版

本目录是 V5.2 的独立工作副本，原 V5.2、正式 Skill 和历史 run 均未作为写入目标。`state.json` 仍是唯一权威状态；面板只读取经 Controller 返回并校验的快照。

## 启动

默认启动器会创建一个隔离合成 run 并打开 Edge：

```powershell
python scripts/workflow_launcher.py start
```

本轮的 12 节点、15 条依赖合成计划：

```powershell
python scripts/workflow_launcher.py start --browser --plan evidence\complex-12-plan.json
```

启动器把本次 `run_id` 自动加入页面 URL。恢复现有隔离 run 时传入 `--run-dir`，并使用创建该 run 时的相同计划：

```powershell
python scripts/workflow_launcher.py start --browser --run-dir "<run_dir>" --plan evidence\complex-12-plan.json
```

停止指定 run 的 Controller：

```powershell
python scripts/workflow_launcher.py stop --run-dir "<run_dir>"
```

若没有项目级依赖，先运行 `npm ci`。开发服务器、构建和现有回归命令：

```powershell
npm run dev
npm run build
npm run test:ui-model
npm run test:controller
```

## 本轮 UI 适配

DAG 继续使用原有 React Flow + ELK 和 V5.2 状态模型。本轮集成 XYFlow 官方 `Controls`、`MiniMap`、`Panel`，保留原生缩放、平移、适应全图、节点选择、关联边高亮和只读约束。启动器补上 run 绑定参数。来源和许可判定见 `PORTING-MANIFEST.md`。

## 本轮验收证据

- `evidence/ui-acceptance.md`：真实浏览器检查和未验证项。
- `evidence/source-diff.patch`：V5.2 与本副本 3 个代码文件的 unified diff。
- `evidence/ui-tests.log`：UI/模型/ELK 测试。
- `evidence/python-tests.log`：Controller 回归。
- `evidence/vite-build.log`：Vite 生产构建。
- `evidence/browser-start-fixed.log`、`evidence/revision-refresh.json`、`evidence/controller-stop.log`、`evidence/controller-reconnect.log`：启动绑定、revision 刷新、断连和重连记录。

## V5.4 时间线组件

V5.4 在当前隔离副本中实际适配了 ZCode `timeline-geometry.ts` 的站点几何、`timeline-model.ts` 的拓扑分层思路，以及 `WorkflowTimelineStation.tsx` 的站头状态布局。V5 的快照模型、状态协议、筛选和执行机制保持不变。时间线现在按真实 DAG 拓扑将并行任务分列，并在卡片中显示真实状态、已记录 Agent ID、前置/后续数和汇合依赖；高级 DAG 仍由原有 React Flow + ELK 提供。来源映射及许可副本见 `PORTING-MANIFEST.md` 和 `licenses/zcode/`。

V5.4 自动化结果：UI 模型 19/19，Controller 20/20，Vite production build 成功。**浏览器实际渲染和交互未验收**：当前 Codex 执行环境无法连到隔离 loopback 服务，因此没有本轮可证实的截图。请在 Windows 本机从本目录用既有 `Start-Workflow.cmd` 启动隔离 run 后检查时间线、DAG 和节点详情；本改动仍仅在隔离产品内。

### V5.4 本轮验证命令

```powershell
npm run test:ui-model
python -m unittest discover -s tests -v
npm run build
```

回滚仅影响本 V5.4 隔离目录：从 `Workbench.jsx` 移除 `ZCodeWorkflowTimeline` 导入及包装并恢复本轮前 Timeline 实现；从 `v5.css` 删除 `ZCode timeline station/rail adaptation` 标记开始的样式块；将 `package.json` 的 `test:ui-model` 恢复成仅运行 `ui-model.test.mjs` 与 `graph-layout.test.mjs`；删除新增的 `zcode-timeline-*.js`、`ZCode*.jsx`、`tests/zcode-timeline.test.mjs` 和 `licenses/zcode/`。不要触碰其他 V5/V4 目录。
# V5.4.1 启动器说明

`Start-Workflow.cmd` 通过 `scripts/workflow_launcher.py` 创建/恢复隔离 run。Python launcher 在报告 `service_ready` 之前会验证 Controller 的认证 `/health` 响应，并检查 run_id、PID 与 mutex 身份。Edge `Popen` 只记为启动请求，实际页面打开需以浏览器验收为准。

`Start-Workflow.ps1` 现委托同一 Python launcher，避免两套代码独立写入 `controller-process.json`。默认仍先构建前端；若不需要构建可传 `-SkipBuild`。完整实测见 `evidence\v5-4-1\acceptance.md`。
