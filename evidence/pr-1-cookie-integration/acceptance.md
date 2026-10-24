# PR #1 Cookie 认证修复整合验收

日期：2026-10-24
本地仓库：V5.4.3 隔离开发仓库
目标分支：`fix/controller-recovery-audit`
整合前提交：`ba1aa21f284b06da9ad19d03c629f4f0b4142385`
GitHub PR：[#1 fix: exact-match local session cookie authentication](https://github.com/crucial0203-dot/codex-dynamic-workflow/pull/1)
PR head 核验：`2ddd693f945cb503c5b80c01acd092f52244e7a3`；PR 仍为 open/draft，本轮未修改 PR。

## 结果

已将精确 Cookie 名称和值匹配整合到本地 `Handler._auth()`，保留 Bearer 认证，并用 `secrets.compare_digest` 比较 UTF-8 字节，避免非 ASCII Cookie 值导致 `compare_digest(str)` 抛出类型错误。仅修改认证函数及认证测试；没有从 PR 覆盖整个 `service.py`。本地 P0/P1 恢复逻辑保持在同一文件且原样保留。

## HTTP 与安全验收

- 真实 loopback HTTP GET `/view`：无凭据、`other_v5_session`、错误 Cookie 值及伪造的同名前缀 Cookie 均返回 401；`v5_session` 正确值（可与其他 Cookie 并存）返回 200。
- Bearer `/health` 返回 200；无效 Bearer 返回 401。
- Cookie 认证 POST `/interaction` 在正确 Origin 下返回 200；错误 Cookie 返回 401；错误 Origin 返回 403。
- Bearer POST `/shutdown` 在精确 run/PID 身份和正确 Origin 下返回 202（只关闭隔离测试 HTTP server）。
- 服务创建处仍明确绑定 `127.0.0.1`，未改监听地址。
- 初次测试受当前沙箱 loopback 限制，记录 `WinError 10013`；在限定本机 loopback 的授权环境中重跑通过。失败记录保留，不将其误报为代码失败。

## 自动化测试

- Controller、HTTP 认证和启动器：`33/33` 通过，日志 `controller-tests-final.log`。
- UI 模型：`19/19` 通过，日志 `ui-model-tests.log`。
- Vite 生产构建：通过，日志 `vite-build.log`；仍有已存在的 XYFlow `use client` 提示和 ELK bundle size 警告。
- 较早的 loopback 被沙箱拒绝日志保留在 `controller-tests.log`；本次最终结论以授权后的完整复跑为准。

## 文件与冲突

- `controller/service.py`：只修改 `Handler._auth()`；与本地提交恢复方法 `_worker()`、`_recover_inflight()` 等 P0 改动无代码重叠。
- `tests/test_controller.py`：增加 HTTP 集成测试类；保留既有 P0故障注入及恢复测试。
- 本轮代码没有覆盖或 cherry-pick GitHub 的发布仓库历史。

## Git 与边界

本轮尚未提交时的基线为 `ba1aa21f284b06da9ad19d03c629f4f0b4142385`。稳定标签 `v5.4.3-stable` 仍指向 `a853556bb90ec83498b54219b2ce0a38a424c929`。未移动标签、未改 `main`、未合并或推送 GitHub，也未更改 PR #1。待本地提交完成后，工作区状态和最终提交号以 Git 核验结果为准。

## 回滚

本轮改动仅涉及认证函数、认证测试和本验收证据。提交后可在本地修复分支用 `git revert <本轮提交>` 回滚；不要 reset、不移动稳定标签、不推送未经脱敏的本地分支。
