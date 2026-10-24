# V5.4.1 启动器实现差异

范围仅限当前 V5.4 隔离工作副本。

## `scripts/workflow_launcher.py`

- 新增 `verify_health(url, token, run_id, pid, process)`：READY 后访问认证 `/health`，最多 5 秒有界检查，校验身份和 run mutex。
- 复用既有 Controller 也执行同一 health 身份检查。
- JSON 启动结果新增 `health_check`、`browser_launcher_pid`，并使用 `status=service_ready` / `browser_launch=requested`，避免声称 Edge 已渲染。
- 不新增端口、不扫描其他 run，也不修改 Controller/状态协议。

## `Start-Workflow.ps1`

- 原脚本自行启动 Controller、独立查进程并直接写 `controller-process.json`，与 `.cmd` 的 Python launcher 重复。
- 现改为执行 `scripts/workflow_launcher.py start`，保留 `Browser`、`SkipBuild`、`RunDirectory`，新增可选 `Plan`。
- `.cmd` 未改，继续调用 Python launcher。

哈希：修改前见 `source-baseline.json`，修改后见 `source-hashes-after.json`。目标副本没有 Git preimage，故该记录是哈希和变更说明，不是可重放的 Git unified diff。
