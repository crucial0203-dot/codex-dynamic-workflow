# Publication security review

This release directory was assembled from the committed `v5.4.3-stable` source snapshot. Historical `evidence/` files were not copied. No `.git` directory or local run folder was copied.

## Deliberately excluded

- Historical acceptance logs, screenshots, run IDs, Controller receipts and process metadata.
- `scripts/bootstrap_isolated.py`, which inventories local protected directories.
- `scripts/verify_agent_e2e.py`, which contains a fixed native Agent identity and dispatch identifier from an earlier run.
- `.git`, `runs/`, tokens, process records, SQLite files, caches, dependency folders, and build output.
- The duplicate V5.4.2 recovery copy.

The test fixture `controller/agent-e2e-plan.json` contains only a generic synthetic plan and is required by the Controller regression tests; it has no run identity or execution receipt.

## Scan result

The release source was scanned for common API-token/private-key patterns, credential assignments, Windows absolute user/workspace paths, UUID literals, and runtime state filenames. No matches were found after sanitization and exclusion. Pattern scans are a review aid, not a guarantee that arbitrary secrets cannot exist; inspect changes before future publication.

## Licensing

The ZCode upstream Apache-2.0 `LICENSE` and `NOTICE.md` are retained in `licenses/zcode/`. Attribution and adaptation scope are documented in `PORTING-MANIFEST.md`. The root project has no top-level license grant. ELKjs is pinned at 0.10.0 under EPL-2.0; review distribution obligations for the intended binary/package form before redistributing built artifacts.
