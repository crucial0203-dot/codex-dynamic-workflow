# UI source and attribution manifest

This isolated V5.4.3 snapshot uses the source and dependencies listed below. Source paths are repository-relative or upstream-relative; no local machine paths are required.

## ZCode timeline adaptation

- Upstream: `zai-org/ZCode`, commit `3c5b227649371507ddc4eb46ac5133afe6db1cab`.
- License: Apache-2.0. The upstream `LICENSE` and `NOTICE.md` are preserved under `licenses/zcode/`.
- Adapted files: `apps/desktop/renderer/src/zcode-timeline-geometry.js`, `zcode-timeline-model.js`, `ZCodeTimelineNode.jsx`, and `ZCodeWorkflowTimeline.jsx`.
- Adaptation: geometry and topology helpers, timeline station presentation, phase grouping, parallel/fan-in dependency display, and completion digest were adapted to the V5 read-only state model. ZCode's workflow runtime, private protocols, and unrelated UI infrastructure are not included.

## React Flow / XYFlow

- Upstream: `xyflow/xyflow`, MIT; runtime dependency `@xyflow/react` 12.12.0.
- Integration: official React Flow components and APIs are used by `Workbench.jsx`; no XYFlow source was copied into this repository.

## ELKjs

- Runtime dependency: `elkjs` 0.10.0, EPL-2.0.
- Use: layered DAG layout through the existing layout adapter. Review EPL-2.0 obligations for the actual distribution form before redistributing binaries or modified dependency artifacts.

## Other runtime dependencies

Exact versions are pinned in `package-lock.json` and `apps/desktop/package-lock.json`. No Flowise, Electron-hosted Agent runtime, or second workflow engine is included as a runtime dependency.

This repository has no top-level project license grant. The ZCode attribution and third-party license files apply to their respective upstream material and do not grant rights to unrelated project code.
