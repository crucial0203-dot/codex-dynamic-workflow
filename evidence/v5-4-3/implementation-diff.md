# V5.4.3 实施差异

仅在 V5 隔离项目内将遗留可见版本标签改为统一标识；不触碰 Controller、state schema、审批或 Agent 派发。

| 文件 | 变化 |
| --- | --- |
| `apps/desktop/renderer/index.html` | `<title>` 从 `动态工作流 · V5.2` 改为 `动态工作流 · V5.4.3 · ZCode 时间线适配版`。 |
| `apps/desktop/renderer/src/Workbench.jsx` | 连接状态卡片从 `V5.2 · 隔离只读工作台` 改为 `V5.4.3 · ZCode 时间线适配版`；侧栏版本从 `5.2` 改为 `5.4.3`。 |

改前和改后 SHA-256 见 `modified-files-before.json`、`modified-files-after.json`。实际文本替换核验确认差异仅为上述三处版本字串。生产构建更新了 `apps/desktop/renderer/dist` 的入口与哈希 JS 资源，这是构建产物变化；CSS bundle 内容未变。无依赖新增。

V5.4.2 的 55 文件可恢复基线位于 `stable-baseline-v5-4-2/`，对应清单 `stable-baseline-manifest.json`。
