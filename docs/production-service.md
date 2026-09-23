# Local Production Service

StoryGen runs as a local Mac service. A submitted task continues independently of the agent's conversation. SQLite owns task state, immutable artifacts own inputs and candidates, and isolated worker processes perform generation and verification. The thin `skills/storygen-production` Skill is a client workflow; it does not grant release approval.

## Start and Submit

From the project root:

```sh
python3 tools/production_service.py setup
python3 tools/production_service.py start
python3 -m harness.client --root .storygen-service/runtime GET next
python3 -m harness.client --root .storygen-service/runtime POST tasks --json /absolute/story.json
```

`setup` creates a separate Python 3.11 environment using `requirements-harness.lock`. Mac dependencies are FFmpeg/ffprobe, Swift/Metal and Chinese system fonts; the default agent path needs no Codex installation. The first local ASR execution downloads the configured Whisper model into the Hugging Face cache. Installation creates no new provider account and copies no credentials.

`status` reports `code_current`. When the checkout has changed since the running snapshot, `start` refuses and asks for `restart`, so an agent never keeps producing with old verifiers by accident.

`start` snapshots the Python source and Swift renderer under `.storygen-service/releases/<hash>`. Workers import this snapshot, so editing the checkout cannot silently change a running attempt's verifier. Health responses identify the actual installation directory. An upgrade does not force old checkpoints through a new verifier: use their original deployment or import a new task for revalidation. The service listens only on 127.0.0.1, uses a local token with mode 0600 and rejects browser Origin requests. This is isolation of execution and lifecycle, not a security sandbox against another process owned by the same macOS user.

`python3 tools/production_service.py stop` stops the controller and fences its active workers. Explicitly stopped tasks require resume. If the controller crashes, restarting it recovers RUNNING tasks; old process guards terminate orphaned work, and epoch checks reject stale commits. Ambiguous external effects remain blocked until their receipts are reconciled.

## Provider Boundaries

The default production path does not use Codex. The agent that owns the task writes the shot plan, supplies images, and returns structured observations of the actual frames. The service renders with Edge TTS, local MLX Whisper, Metal and FFmpeg, then accepts or rejects those observations. `observer_mode: builtin` still exists for an old Codex host and is not the path a new agent should start. Image and judgment receipts record provenance only; they are not approval.

There is no qualified automatic listening adapter. Therefore the service can deliver checked previews, while formal release remains gated. A successful ASR transcript or loudness meter does not claim listening acceptance.

For the legacy Codex path only: host calls within one service serialize to avoid competing App Server startup transactions. Only transport failures proven to occur before sending turn/start receive up to two startup retries; dispatched failures retain unknown outcome.

The service budget counts Host turns and preserves reservations across worker restarts. It does not estimate money. External image tools have their own budgets, and explicit child revisions have separate submitted budgets; a client must respect the user's total budget across revisions.

## Candidate Lifecycle

A story, authored shot collection, complete render plan or existing video may be admitted. Inputs are copied to CAS at admission. Request keys are idempotent and reject different input under the same key. Existing video import checks the exact imported bytes, rather than rendering a different file under an old identity.

An agent-mode story runs in rounds: shot plan, voice and exact duration check, contract audit, one reference sheet per character, every shot image with its characters' references, render, then visual, story-state and character-identity observations of the actual decoded frames in one round. Voice runs before any image, so a narration outside the brief's `seconds` fails before image time is spent. Pre-render state inspection is skipped in agent mode because the same agent drew the images; story state is judged on the decoded film instead, and targeted repair happens through `revise`.

For Codex-hosted renders, preview mode runs source-state checks and permits up to two automatic image repair attempts. A repair needs a sound state contract, native observations, protected final-check budget, and evidence that unrelated content was preserved. Failed repairs retain the accepted source. Preview mode allows unresolved issues to accompany a playable artifact; it does not turn them into passes.

Existing immutable videos skip source-image repair and go directly to actual-media checks. Contract-only revisions reuse exactly those video bytes, create a new candidate and rerun checks. Pixel, camera or subtitle edits require a new render and all checks again. Revision APIs reject removal or weakening of existing fact definitions and constraints.

Final checks keep technical decode, camera motion, loudness metering, visual appearance, narrative state, character identity, ASR and listening separate. The mix is normalised to about -16 LUFS with true-peak headroom; the `audio` evidence is metering only. General visual observations are matched by their exact IDs; missing, duplicate or unknown answers retain uncertainty. Release authority stays in the ledger.

The selected candidate is exported with `video.mp4`, `manifest.json`, `evidence.json`, `story.txt`, `storyboard.md` and a short README. Both candidate and evidence version identify the export directory. Exported media is a separate copy, so editing it cannot corrupt CAS. `manifest.acceptance` is the controller's verdict against the brief, with each open reason tied to a shot and an action; `GET next` turns a `needs_revision` verdict into a revise step that carries the shot's original prompt, current image and character references. A film may be revised at most three times.

## Handoff and Batch Operation

Any local agent with terminal access asks `GET next` and does what it says. No transcript handoff is needed. For a batch, submit several stories; `next` hands out open requests oldest first across all of them. One worker is the default; two are supported, with Metal and ASR resource locks within the service root. Controllers using different roots do not share these resource locks.

A task requeues only after every request of its current round is answered. Answers are validated on submission against the request's schema and semantic checks; a rejected answer leaves the request open. Repeated submission of identical receipts is idempotent; changed receipts and receipts for cancelled tasks are rejected. A worker launch failure marks that task failed and leaves the remaining queue available.

This version operates on a single Mac. It does not install a boot-time launch agent, expose a network service, or migrate jobs between Macs. Keep the service process running, or restart it using the same root. The API examples and edit schemas are in `skills/storygen-production/references/api.md`.
