# codex-dynamic-workflow

## V5.4.3 · ZCode Timeline Adaptation

An isolated Windows workflow panel built around a Python Controller, authoritative `state.json`, immutable revision snapshots, and a React/XYFlow interface with an adapted ZCode timeline.

This is a source snapshot. It does not install or replace the user's formal Codex Skill, modify Codex settings, or migrate existing workflow runs. The included demo plan and tests use isolated data. Native Agent dispatch and approval remain controlled by the Codex host; the Controller does not start Agents.

### Requirements

- Windows 10/11
- Python 3.10 or newer
- Node.js 20.19+ (or a compatible current Node.js release)
- Microsoft Edge for the local app-window fallback

### Install and run

From this repository directory:

```powershell
npm ci
npm --prefix apps/desktop ci
Start-Workflow.cmd
```

The launcher builds the renderer, creates or opens an isolated run, starts the Controller on loopback, checks readiness, and opens the Edge app window. Runtime state, tokens, snapshots, SQLite receipts, and process records are stored under a run directory and excluded from Git.

To open the included isolated demo plan:

```powershell
Start-Workflow.ps1 -Browser -Plan controller\demo-plan.json
```

To run the checks:

```powershell
npm run test:ui-model
npm run test:controller
npm run build
```

To run the browser regression suite in the installed Microsoft Edge (no Chromium download required):

```powershell
npm ci
npm run test:e2e
```

`test:e2e` builds the production renderer and runs four Playwright checks against a fresh, disposable local Controller per test. The suite does not dispatch Agents or use historical runs. HTML reports and failure traces/screenshots are written to `playwright-report/` and `test-results/`; temporary run data is removed after each test.

See [the Edge E2E guide](docs/playwright-edge-e2e.md) for the verified cases and evidence locations.

To stop only the Controller for a specific run, pass the run directory reported by the launcher:

```powershell
Stop-Workflow.ps1 -RunDirectory <run-directory>
```

Closing the Edge window does not intentionally stop the Controller. Use the run-bound stop command when you want to stop it.

### Architecture and safety

- `controller/state/workflow_state.py` owns the V4.1-compatible state transitions in this isolated product.
- `controller/service.py` serializes allowlisted commands per run, checks identity, revision and idempotency, and publishes snapshots after authoritative commits.
- `state.json` is the only workflow state authority. Snapshots are read-only display data.
- The renderer receives validated snapshots and does not write state files or execute shell commands.
- The Codex main Agent is responsible for planning, native Agent dispatch, result review and evidence-based completion.
- Plan confirmation is run-bound. It does not replace Codex's native tool approvals. If the panel or Controller is unavailable, use the Codex conversation; do not infer approval.

See `PORTING-MANIFEST.md` for upstream UI attribution and `licenses/zcode/` for the applicable ZCode Apache-2.0 license and notice.
