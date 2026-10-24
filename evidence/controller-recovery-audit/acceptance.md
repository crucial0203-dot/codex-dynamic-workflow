# P0/P1 定向修复验收

日期：2026-10-24
项目：V5.4.3 开源 UI 移植工作副本
分支：`fix/controller-recovery-audit`
修复基线：`d4343912c49d4d8552d624e302d470c5c49b7de8`
稳定标签：`v5.4.3-stable` → `a853556bb90ec83498b54219b2ce0a38a424c929`（未移动）

## 结论

本轮修复已通过隔离测试与构建，未推送 GitHub、未合并 `main`。已复现并修复 Controller 的提交后异常分类缺口；同时修正 `patch-plan` 恢复时的计划版本对账。启动器现在只复用通过精确身份和认证 health 核验的 loopback Controller；无效旧记录转为临时端口启动，由 run mutex 拒绝重复 Controller，不杀进程、不抢锁。React Flow 只做引用稳定化，没有替换时间线或 DAG 实现。

## 缺陷与证据

| 项目 | 分类 | 证据/触发条件 | 修复 |
|---|---|---|---|
| 权威提交成功、异常响应路径可能将 SQLite 行写成 `rejected` | **实测复现并修复** | `_worker()` 原先统一捕获异常并写拒绝；故障注入在 helper 原子提交后、SQLite 回执前抛错。权威 `execution_log` 已有精确 command ID、请求哈希和回执。 | 异常路径以 state 中匹配的回执对账；确认提交后恢复为 committed 并返回原回执；证据不完整时保持 unknown，不重放。重启也会修复历史 processing/rejected/unknown 行。 |
| `patch-plan` 提交后恢复被判 unknown | **实测复现并修复** | `patch-plan` 的权威回执记录新 `plan_version`，而请求绑定旧版本；原恢复校验错误地要求两者相等。 | 对成功的 `patch-plan` 回执按输入版本 +1 校验；其余动作仍要求版本一致。 |
| 明确的提交前 revision 冲突被回复为通用 unknown | **实测复现并修复** | 两个不同 command 以同一 expected revision 并发提交，串行队列中后者在调用 helper 前遇到 revision conflict。 | worker 跟踪是否进入 helper mutation；未进入时可确定未提交，保留明确拒绝原因。helper 已开始后仍必须以权威回执或 unknown 判定。 |
| 快照发布失败是否否定权威提交 | **经测试确认已有保护** | 注入快照写入错误后，state revision 与命令回执成功推进，UI 的 snapshot status 显示 lagging。 | 不改快照语义；同 command 重放不重复写事件。 |
| 启动器旧进程记录可能复用他人占用的端口 | **实测复现并修复** | 启动器过去会从旧记录提取端口，即使 health 不可用仍在该端口重启/连接。 | 仅复用 loopback URL 且 authenticated health 的 run_id、PID、mutex 全匹配的 Controller；否则端口 0 启动，READY 后再次认证。未通过时输出中文阶段错误，不删除 mutex、不终止进程。 |
| React Flow 每次渲染重建 nodeTypes/config/callback | **源码风险并实测回归** | `nodeTypes`、`proOptions`、fit options 为内联对象；布局模型已按 topology identity 排除 revision/status。 | 常量提升、点击回调使用 `useCallback`。UI 模型测试验证 revision 不触发布局、拓扑变化仍布局、选择/过滤后的视口策略。 |

## 故障与回归测试

- Controller 全量：`30/30` 通过，日志见 `controller-tests.log`。
- UI 模型：`19/19` 通过，日志见 `ui-model-tests.log`。
- Vite production build：通过，日志见 `vite-build.log`。构建保留已有 chunk size 警告（ELK bundle 约 1.42 MB），不影响成功状态。
- 关键故障覆盖：提交前失败；提交后异常及同进程重放；真实子进程在 state 提交后以退出码 77 结束并重启恢复；snapshot 发布失败；旧 rejected 行恢复；相同 command ID 同 payload 幂等、不同 payload 拒绝；`patch-plan` 恢复。
- 启动器测试 6 项包含在 Controller 全量发现中：有效记录复用、死进程/旧端口、无关进程占端口、health PID 不一致、mutex 已占用、非 loopback/错误 run 记录。
- 本轮未改 UI 视觉或状态映射，因此未重复启动真实 Edge；P2 通过 UI 模型测试和构建验证，不声称做了浏览器实测。

## 修改文件

- `controller/service.py`：权威回执重建、三态错误区分、patch plan 版本校验。
- `tests/test_controller.py`：故障注入、同进程重放、进程退出恢复、快照失败与 legacy 行测试。
- `scripts/workflow_launcher.py`：loopback 身份核验、无效记录安全重启、READY/health 门禁、日志句柄关闭。
- `tests/test_workflow_launcher.py`：6 项 Windows 启动器边界测试。
- `apps/desktop/renderer/src/Workbench.jsx`：React Flow 稳定引用。

## 保护核验

- 对 `evidence/v5-4-3/protected-hash-comparison.json` 中的 327 个既有保护路径逐一重算 SHA-256：327 匹配、0 变化、0 缺失、0 读取错误；汇总见 `protected-hash-recheck.json`。
- 稳定标签仍指向原提交。当前修复分支从修复基线派生；没有修改标签、`main`、远端、正式 V4.1/V4.2、既有 run 或用户级配置。
- GitHub 发布快照与本地开发历史不同；本轮没有 cherry-pick、pull、push 或强推。

## 剩余边界

- 仍无法证明 OS 层阻止旧 helper 或其他进程绕过 Controller；V5 只对受控调用路径串行化，不宣称系统级排他。
- 若 state 回执缺失、重复、哈希不符或 revision 关系不确定，命令将进入 unknown/需对账，不自动重放。
- Windows launcher 用隔离测试验证旧记录和 mutex 逻辑；本轮未打开 Edge 做启动器 UI 生命周期实测。
- P2 只验证引用与布局模型回归，未做性能基准。

## 回滚

当前改动尚未提交时可在本修复分支按文件恢复：`git restore controller/service.py tests/test_controller.py scripts/workflow_launcher.py apps/desktop/renderer/src/Workbench.jsx`，再删除新增的 `tests/test_workflow_launcher.py` 与本目录新增证据。稳定标签和原分支不受影响。提交后可在该分支使用 `git revert <修复提交>`；不要 reset 或强制推送。
