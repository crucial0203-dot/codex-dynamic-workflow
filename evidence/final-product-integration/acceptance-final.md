# V5.4 动态工作流最终产品验收

日期：2026-10-24
分支基线：`fix/final-product-integration`，`978b4a6987e5b2ef5801d04fbd4c81a02d3d9fe8`

## 结论

**暂不建议正式启用。** 大型图和时间线在 Edge 中可渲染、滚动和交互；Controller/UI 测试与生产构建通过。此次发现并修复了多端口 Controller 共用同名浏览器 Cookie 导致的 HTTP 401。修复后 12、30、50 节点三个 Edge 页面同时运行并连续轮询 8.5 秒，均保持各自 run/revision，无 401。

仍有两项限制：50 节点总览的节点文字在 Fit View 下很小；本轮恢复检查的 synthetic run 均保持待审批、未派发，因此证明的是 Controller 重启后的计划/审批状态保留和“未发生重复派发”，不是正在执行的 Agent 中断恢复。上一轮三节点真实并行与 revision 9 用例未重跑。

## 修复差异

- `controller/service.py` 将 Cookie 名改为 `v5_session_<端口>`，对应的 Controller 只接受自己的端口 Cookie。
- `tests/test_controller.py` 覆盖端口 Cookie 精确匹配、旧通用 Cookie 拒绝、跨端口 Cookie 拒绝；Bearer、Origin、Loopback 与命令协议未改。
- 修复前在多 run Edge 中观察到 HTTP 401，根因是浏览器 Cookie 不按端口隔离；用 `localhost` 规避被既有 Loopback 校验拒绝。修复后从相同 run 目录重启三个隔离 Controller 并同时打开，8.5 秒轮询期间连接稳定。

## 大型界面实测

均以实际隔离数据和 Edge 页面验证，状态筛选、节点详情、视图切换和主题改变页面实际内容。30 节点图为 52 条边、两组汇合；50 节点图为 96 条边、48 路并行汇合。50 节点画布拖拽改变 React Flow viewport transform；Fit View、缩放控件和缩略图实际可用。筛选“执行中”将 50 个时间线节点隐藏为 0，“全部”恢复 50 个。

| 节点数 | 依赖 | 宽屏就绪 / FCP | DAG 布局 | 选择节点 | 视图切换 | 窄屏时间线内容宽 / 可视宽 |
|---:|---:|---:|---:|---:|---:|---:|
| 12 | 15 | 1630 / 1068 ms | 429 ms | 115 ms | 121 ms | 1712 / 298 px |
| 30 | 52 | 658 / 392 ms | 451 ms | 118 ms | 112 ms | 752 / 298 px |
| 50 | 96 | 1482 / 452 ms | 582 ms | 138 ms | 158 ms | 560 / 298 px |

12 节点交叉核验节点选择后详情联动；30 节点两组汇合和 50 节点 48 路汇合连线均存在。窄屏内容采用横向滚动，实测有溢出但并未截断底层数据；50 节点时间线纵向高度 5858 px，滚动可访问全部分支。浅色/深色截图确认主题确实切换。

上述时间来自 Edge 页面 Navigation Timing、DOM 节点渲染完成时间与交互前后时间戳，不含 CUA 工具往返。连续运行 60 秒共 12 个采样：Controller 始终连接、revision 为 1、JS heap 34.6–36.0 MiB；页面累计 TaskDuration 0.733 秒、ScriptDuration 0.211 秒。该 CPU 指标是页面主线程工作时间，不是 Windows 整机/进程 CPU 百分比。

## 生命周期

- 单独关闭隔离 Edge 浏览器进程后，Controller 健康检查仍成功；重新打开相同 run 后读取到相同 run ID 与 revision。
- 30 节点 Controller 安全停止并重启。run ID `6c62db48-74fb-4164-85df-19925e49d126`、revision 1、状态 SHA256 `27D5925D…8C26BCC`、审批请求 ID `6f52c5ac-1163-430f-8956-6bd9e8c2b00e`、计划摘要 SHA256 `8816b1a6…cfaddd0`、审批状态 `pending` 与快照哈希均保持不变。
- 修复后 12、30、50 节点 Controller 从同一 run 目录重新启动；各自 run ID 和 revision 不变（12: revision 2；30: revision 1；50: revision 1）。三者都没有执行记录/Agent 派发，故未产生重复执行。
- 正在运行的 Agent 在 Controller 重启期间如何继续、超时或恢复，本轮未验证；不据此推断。

## 自动化验证

- Python Controller/launcher 全量：33/33 通过。日志：`controller-tests-postfix.log`。
- UI/模型/布局全量：21/21 通过。日志：`ui-tests-postfix.log`。
- `npm run build` 成功。日志：`vite-build-postfix.log`。Vite 提示 ELK bundle 1.42 MB（gzip 433 KB）超过 500 KB chunk 提示阈值；不影响构建。
- 初次因沙箱只读而未能启动的测试/构建已在隔离副本获批权限后重跑；那些权限拒绝不计入最终测试结果。

## 截图

PNG 由隔离的 Microsoft Edge Chromium renderer 经 CDP 实际捕获；同轮另以 CUA 在 Edge 桌面标签实际操作。截图中的 UI bundle 与修复后构建相同，修复只改变服务端 Cookie 名。

- 12 节点：[时间线宽屏暗色](timeline-12-wide-dark.png)、[时间线宽屏浅色](timeline-12-wide-light.png)、[时间线中屏](timeline-12-medium-dark.png)、[时间线窄屏](timeline-12-narrow-dark.png)、[DAG 宽屏](dag-12-wide-dark.png)、[DAG 中屏](dag-12-medium-dark.png)、[DAG 窄屏](dag-12-narrow-dark.png)
- 30 节点：[时间线宽屏暗色](timeline-30-wide-dark.png)、[时间线宽屏浅色](timeline-30-wide-light.png)、[时间线中屏](timeline-30-medium-dark.png)、[时间线窄屏](timeline-30-narrow-dark.png)、[DAG 宽屏](dag-30-wide-dark.png)、[DAG 中屏](dag-30-medium-dark.png)、[DAG 窄屏](dag-30-narrow-dark.png)
- 50 节点：[时间线宽屏暗色](timeline-50-wide-dark.png)、[时间线宽屏浅色](timeline-50-wide-light.png)、[DAG 宽屏](dag-50-wide-dark.png)、[DAG 中屏](dag-50-medium-dark.png)、[DAG 窄屏](dag-50-narrow-dark.png)
- `edge-50-timeline-dark.png` 保留为早期加载失败证据，非最终截图；最终截图均以上述 `timeline-50-*` 为准。

性能原始记录：`edge-cdp-metrics-{12,30,50}.json`、`edge-stability-60s.json`。生命周期记录：`lifecycle-before.json`、`lifecycle-after-stop.json`、`lifecycle-after-restart.json`、`lifecycle-stop.log`、`lifecycle-restart.log`。基线文件：`hash-baseline-v54.json`。

## 保护范围、Git 与回滚

基线复核对比 708 个文件：275 个受保护文件零变化。历史 runtime-data 清单中有 1 项变化：本轮 synthetic 12 节点 run 的 `controller-process.json` 因安全重启更新为当前 PID/端口；该 run 的状态、审批、执行历史未改。其余 284 项历史 run 文件零变化。当前 V5 副本仅 `controller/service.py` 与 `tests/test_controller.py` 两个预期源码文件变化。`main` 和 `v5.4.3-stable` 未改动。

哈希计数与引用：`protected-hash-final.json`。验收修复提交 `87a053e98222741a53ad7800cee5313d293e5f86` 已推送到 GitHub `fix/final-product-integration`，远端分支 SHA 与本地一致。GitHub 拒绝创建 PR（HTTP 422：该分支与远端 `main` 没有共同历史；本地基线 `978b4a6`，远端 `main` 为 `4ff507c`），因此本轮交付为可审查分支，未创建 PR、未合并、未改写历史。`main` 和 `v5.4.3-stable` 保持原 SHA。

回滚代码：撤销本分支的最终修复提交即可恢复固定 `v5_session` 行为；删除本目录下本轮新增的验收证据文件不会影响 Controller run。测试 run 只含待审批 synthetic 计划，不调用真实 Agent。
