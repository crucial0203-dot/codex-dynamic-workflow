# Microsoft Edge Playwright regression

## Scope

This suite runs only against a disposable Controller and synthetic plan created under `test-tmp/playwright-e2e/`. It does not read historical runs, dispatch Agents, or modify the formal V4.1/V4.2 projects. Each test shuts down the exact Controller process it started through the authenticated `/shutdown` route; fixture cleanup removes the temporary run directory.

## Run

```powershell
npm ci
npm run test:e2e
```

The suite uses the installed Microsoft Edge through Playwright's `channel: 'msedge'`. It does not download Chromium or install ffmpeg. The command first builds the production renderer, then runs the browser tests serially. On failure Playwright retains a screenshot and trace in `test-results/`; the HTML report is written to `playwright-report/`.

## Verified on 2026-10-25

| Check | Result |
|---|---|
| Missing `run_id` clears/does not expose a snapshot | Passed |
| Correct run binding, revision, role, stage, and task detail | Passed |
| Controller commit increments revision and Edge view refreshes | Passed |
| Authenticated Controller stop clears the old snapshot and shows disconnected state | Passed |
| Existing Controller/launcher suite | 36/36 passed |
| Existing UI model suite | 25/25 passed |
| Vite production build | Passed |

The final successful browser run produced no failure screenshots. The failure-only screenshot and trace policy is enabled for future regressions. Command output is written locally under `evidence/playwright-e2e/` (ignored by Git because it may contain machine-local identifiers). The Playwright HTML report is at `playwright-report/index.html` and is also ignored/generated.

## Runtime note

In the Codex sandbox, the controller/launcher suite's ephemeral loopback binds and Edge launch require the approved local execution context; running those checks inside the restrictive sandbox produced WinError 10013 / Edge process-pipe failures. The successful runs used the local Windows execution approval for the isolated test processes only. No security setting was changed.

The release-check logs and the intentional cleanup-probe artifacts are retained locally under `evidence/playwright-e2e/`; that directory is ignored by Git because its logs and trace contain ephemeral run IDs, PIDs, and temporary authorization context. The failure-only screenshot and `retain-on-failure` trace policy were exercised using a temporary, intentionally failing assertion (not part of the four-test regression suite). The screenshot and trace were retained; the fixture then exited the exact spawned Controller, released its port, and removed the disposable run directory. The final four-test suite was rerun afterward and passed.

The release-check logs and the intentional cleanup-probe artifacts are retained locally under `evidence/playwright-e2e/`; that directory is ignored by Git because its logs and trace contain ephemeral run IDs, PIDs, and temporary authorization context. The failure-only screenshot and `retain-on-failure` trace policy were exercised using a temporary, intentionally failing assertion (not part of the four-test regression suite). The screenshot and trace were retained; the fixture then exited the exact spawned Controller, released its port, and removed the disposable run directory. The final four-test suite was rerun afterward and passed.
