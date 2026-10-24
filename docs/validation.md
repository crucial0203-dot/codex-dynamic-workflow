# Release validation

- Snapshot source: `v5.4.3-stable` at `a853556bb90ec83498b54219b2ce0a38a424c929`.
- Runtime used for this validation: Node.js 24.18.1, npm 11.16.0, Python 3.13.14.
- UI model tests: 19 passed.
- Controller tests: 20 passed.
- Vite production build: passed.
- Browser/Edge UI: not rerun against this publication copy. Prior local screenshots and runtime evidence are intentionally excluded.

Reproduce from the repository root after installing the pinned packages:

```powershell
npm ci
npm run test:ui-model
npm run test:controller
npm run build
```

The included tests are code-level validation. They do not claim that a GitHub-hosted service or a formal user's workflow was run.
