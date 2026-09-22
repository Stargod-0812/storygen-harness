# Local Production Service

StoryGen runs as a local Mac service. A submitted task continues independently of the agent's conversation. SQLite owns task state, immutable artifacts own inputs and candidates, and isolated worker processes perform generation and verification. The thin `skills/storygen-production` Skill is a client workflow; it does not grant release approval.

## Start and Submit

From the project root:

```sh
python3 tools/production_service.py setup
python3 tools/production_service.py start
python3 -m harness.client --root .storygen-service/runtime GET health
python3 -m harness.client --root .storygen-service/runtime POST tasks --json /absolute/story.json
```

`setup` creates a separate Python 3.11 environment using `requirements-harness.lock`. Mac dependencies are FFmpeg/ffprobe, Swift/Metal, Chinese system fonts and an authenticated Codex installation. The first local ASR execution requires the configured Whisper model cache. Installation creates no new provider account and copies no credentials.

`start` snapshots the Python source and Swift renderer under `.storygen-service/releases/<hash>`. Workers import this snapshot, so editing the checkout cannot silently change a running attempt's verifier. Health responses identify the actual installation directory. An upgrade does not force old checkpoints through a new verifier: use their original deployment or import a new task for revalidation. The service listens only on 127.0.0.1, uses a local token with mode 0600 and rejects browser Origin requests. This is isolation of execution and lifecycle, not a security sandbox against another process owned by the same macOS user.

`python3 tools/production_service.py stop` stops the controller and fences its active workers. Explicitly stopped tasks require resume. If the controller crashes, restarting it recovers RUNNING tasks; old process guards terminate orphaned work, and epoch checks reject stale commits. Ambiguous external effects remain blocked until their receipts are reconciled.

## Provider Boundaries

The default production path does not use Codex. The agent that owns the task writes the shot plan, supplies images, and returns structured observations of the actual frames. The service renders with Edge TTS, local MLX Whisper, Metal and FFmpeg, then accepts or rejects those observations. `observer_mode: builtin` still exists for an old Codex host and is not the path a new agent should start. Image and judgment receipts record provenance only; they are not approval.

There is no qualified automatic listening adapter. Therefore the service can deliver checked previews, while formal release remains gated. A successful ASR transcript or loudness meter does not claim listening acceptance.

Host calls within one service serialize to avoid competing App Server startup transactions. Only transport failures proven to occur before sending turn/start receive up to two startup retries; dispatched failures retain unknown outcome.

The service budget counts Host turns and preserves reservations across worker restarts. It does not estimate money. External image tools have their own budgets, and explicit child revisions have separate submitted budgets; a client must respect the user's total budget across revisions.

## Candidate Lifecycle

A story, authored shot collection, complete render plan or existing video may be admitted. Inputs are copied to CAS at admission. Request keys are idempotent and reject different input under the same key. Existing video import checks the exact imported bytes, rather than rendering a different file under an old identity.

For new renders, preview mode runs source-state checks and permits up to two automatic image repair attempts. A repair needs a sound state contract, native observations, protected final-check budget, and evidence that unrelated content was preserved. Failed repairs retain the accepted source. Preview mode allows unresolved issues to accompany a playable artifact; it does not turn them into passes.

Existing immutable videos skip source-image repair and go directly to actual-media checks. Contract-only revisions reuse exactly those video bytes, create a new candidate and rerun checks. Pixel, camera or subtitle edits require a new render and all checks again. Revision APIs reject removal or weakening of existing fact definitions and constraints.

Final checks keep technical decode, visual appearance, narrative state, camera motion, ASR and listening separate. General visual observations are matched by their exact IDs; reordered answers remain usable, while missing, duplicate or unknown answers retain uncertainty. Release authority stays in the ledger.

The selected candidate is exported with `video.mp4`, `manifest.json`, `evidence.json` and a short README. Both candidate and evidence version identify the export directory. Exported media is a separate copy, so editing it cannot corrupt CAS. The manifest lists unresolved issues and actions such as amending a contract, inspecting a native frame, revising a candidate or retrying temporary ASR failure.

## Handoff and Batch Operation

Any local agent with terminal access can read `GET tasks`, inspect a task and fulfill `GET assets`. No transcript handoff is needed. Submit multiple task JSON files for a batch. One worker is the default; two are supported, with Metal and ASR resource locks within the service root. Controllers using different roots do not share these resource locks.

An external image receipt atomically wakes its waiting task. Repeated submission of identical receipts is idempotent; changed receipts and receipts for cancelled tasks are rejected. A worker launch failure marks that task failed and leaves the remaining queue available.

This version operates on a single Mac. It does not install a boot-time launch agent, expose a network service, or migrate jobs between Macs. Keep the service process running, or restart it using the same root. The API examples and edit schemas are in `skills/storygen-production/references/api.md`.
