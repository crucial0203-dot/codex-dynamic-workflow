# V5.4.4 本地 Git 稳定基线验收

日期：2026-10-24  
仓库根目录：`D:\study\workflow-ui-delivery\v5-open-source-ui-port-20261024`

## 仓库边界与初始状态

- 项目及其父目录 `D:\study` 均未发现 `.git`；本项目没有原有分支、提交、暂存改动或 remote，也没有嵌套 Git 仓库。初始化前的源码哈希清单：`git-init-preinit-sha256.csv`（132 项）。
- 已在项目根创建独立 Git 仓库，分支 `main`，没有配置 remote；未修改父目录或全局 Git 配置。
- Git 全局姓名和邮箱为占位值，故未使用；经用户提供后，只在本地仓库配置 `crucial <crucial0203@gmail.COM>`。
- Windows Git 的全局 `core.autocrlf=true`。没有改动该全局设置。Git 的 LF/CRLF 提示在提交时出现；从提交对象抽取关键 JSX 后字节级哈希与工作树一致。

## 忽略规则和纳入范围

项目级 `.gitignore` 排除：`node_modules/`、生成的 renderer `dist/`、`runs/`（内含隔离状态、快照、token 文件及 SQLite 收据）、`test-tmp/`、Python bytecode/cache、SQLite/DB/lock 文件、`.env*` 和常见证书/私钥文件，以及独立备份目录 `evidence/v5-4-3/stable-baseline-v5-4-2/`。依赖目录约 50 MB；V5.4.2 独立备份约 2.54 MB，继续保留在磁盘并由原 SHA 清单校验，不在 Git 中重复存一份。

首个稳定提交纳入 135 个文件：React/Electron 源码、隔离 Controller 和状态 helper、入口脚本、V5 专用 Skill 副本、测试、`package.json`/`package-lock.json`、许可证、README/移植清单及 V5.4/V5.4.1/V5.4.2/V5.4.3 验收证据。没有纳入运行目录或生成 bundle。敏感路径和内容特征扫描未发现暂存命中；token 文件本身处于忽略的 `runs/` 下。

历史证据中的 Markdown/patch 有一些已有尾随空格，`git diff --cached --check` 会报告这些行。本次保留了历史验收材料原文，没有通过改写旧证据来消除提示。

## 稳定提交与标签

- V5.4.3 产品基线提交：`a853556bb90ec83498b54219b2ce0a38a424c929`
- 提交说明：`V5.4.3: establish verified ZCode timeline UI baseline`
- 本地标签：`v5.4.3-stable`，指向上述提交；没有覆盖既有标签（新仓库原无标签）。
- 基线提交纳入 135 个文件、13,173 行新增内容。
- 随后增加两个仅含验收材料的本地提交：`7d00b7f23a0522366716c7afed65a2d01feeb12b`（Git 恢复验证）及本报告提交。产品稳定标签仍固定指向第一条 V5.4.3 基线提交。

提交前后哈希清单：
- `git-init-preinit-sha256.csv`：初始化前候选文件哈希。与最终文件比较时只有 `.gitignore` 不同，因为仓库初始化后按既定决策增加了独立备份目录排除规则；其他记录项保持一致。
- `git-init-postinit-precommit-sha256.csv`：初始化后、首个提交前的 134 个候选文件哈希（清单自身不纳入自身哈希）。

## Git 恢复演练与独立备份

从 `a853556bb90ec83498b54219b2ce0a38a424c929` 提取 `apps/desktop/renderer/src/Workbench.jsx` 到 `test-tmp/` 临时目录，并逐字节比较。工作树源文件、Git blob、抽取副本的 SHA-256 均为 `E8D6BDBEA66D4B760838A15DC6A856665B4A40A3189BCDCA2D73D8FC1475A539`；临时副本随后删除。结果见 `git-recovery-verification.json`。

V5.4.2 独立恢复点 `evidence/v5-4-3/stable-baseline-v5-4-2/` 的 55 个文件重新校验，0 个缺失或哈希不符；详细清单仍为 `evidence/v5-4-3/stable-baseline-manifest.json`。独立备份与 Git 是两种不同恢复来源。

历史 V5.4/V5.4.1 的缺口保持不变：

- 有可恢复的精确修改前副本：V5.4.1 `Start-Workflow.ps1`；V5.4 `package.json`。
- 只有历史 SHA-256、无修改前源码：V5.4.1 `scripts/workflow_launcher.py`、README；V5.4 `Workbench.jsx`、`v5.css`、`PORTING-MANIFEST.md`、README。
- `source-diff.patch` 反向恢复检查失败。不能仅凭哈希重建上述文件。

## 当前验证状态

- 仓库：独立根目录正确，分支 `main`，无 remote。
- V5.4.3 稳定提交和标签已创建；单文件 `git show` 字节恢复验证通过。
- 当前工作树在报告提交后应为 clean；运行目录和构建依赖仍留在工作树但被忽略。
- 受保护目录按既有 327 项清单重新计算：327 匹配、0 变更、0 缺失。
- 历史源码完整回滚：不可完整保证；V5.4.3 当前基线恢复：可用 Git 标签；V5.4.2 本轮起点恢复：可用独立 55 文件备份。

## 常用命令

在 PowerShell 中：

```powershell
Set-Location 'D:\study\workflow-ui-delivery\v5-open-source-ui-port-20261024'
git status --short
git diff v5.4.3-stable..HEAD
git diff --cached
git show --stat v5.4.3-stable
git add <修改文件>
git diff --cached
git commit -m '说明本次变更和版本'
```

从稳定标签恢复单个文件（会覆盖该文件当前工作树内容，执行前先确认没有需要保留的本地修改）：

```powershell
git restore --source=v5.4.3-stable -- apps/desktop/renderer/src/Workbench.jsx
```

在新目录检出稳定版本以保留当前工作树：

```powershell
git worktree add ..\v5-4-3-stable-restore v5.4.3-stable
```

整体恢复优先在新目录用 `worktree` 检出，不需重置或清理当前目录。此仓库无远程副本；磁盘损坏时 Git 仓库本身不能替代异地备份。
