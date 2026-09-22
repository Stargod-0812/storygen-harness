# Service Implementation Review

Scope: working tree changes after `0b711d8` on `star/storygen-harness`, including the preserved Cursor authored-production additions. Independent review covered the local service, image handoff, candidate revisions, export, startup retry and deployment entrypoint. It did not establish perceptual quality of real media; that requires the separate production runs.

## Standards

Two deployment consistency findings were corrected:

- A new source snapshot could run against dependencies installed from an older lock. Setup now records the dependency lock hash, start checks it, and setup refuses to change a live service environment. The real independent environment was checked against all 51 pinned package versions.
- Computing file hashes before copying introduced a race with source edits. Deployment now hashes and writes the same bytes, constructs a temporary release directory, publishes it atomically and verifies every installed file against the manifest. A source-edit race regression test passes.

The restricted Host retry boundary also received independent review. Only an in-process failure before attempting turn/start can retry. Once dispatch is attempted, loss of the response remains unknown. Startup-failure event streams are retained. A final independent check exercised cancellation while waiting for the shared Host lock: no external-effect reservation or Host turn was created. The pipeline now acquires capacity before reserving a new effect, while confirmed receipts still validate their input fingerprint before reuse.

## Spec

Four independently reproduced workflow defects were corrected:

- A completed image receipt could leave a task permanently waiting after a worker crash. Waiting versus requeue is now atomic, and startup recovers historical stranded waits.
- One worker launch failure could terminate the entire scheduler. Launch failures are recorded per task; cleanup runs on scheduler exit.
- Technical-only jobs incorrectly reserved model-call capacity. Their reservation is now zero.
- Imported videos requested for formal review were stopped by an intentionally skipped source preflight. They now proceed to actual-media checks, with formal release still decided by the final evidence gate.

Further regression coverage checks identical media across separate task identities, stale worker fencing with unknown effects, preservation of partial observer responses, concurrent export, rejected weakening of contracts and actual HTTP handoff across controller restart.

## Validation Boundaries

Synthetic fault fixtures test state and failure behavior. They do not label an actual video as visually correct, prove listening quality, or establish unattended batch success rates. The local service remains a preview production system with an exception queue while the perceptual listening adapter is unavailable.

The final implementation regression run completed with 119 passing tests in 73.53 seconds. Ruff, Python compilation, Skill validation and whitespace checks also passed. Logs are retained locally under `analysis/service-2026-09-22/`.
