"""The one question a producing agent can always ask: what should I do now?

The answer is derived from the ledger, so any agent, with or without earlier chat history,
gets the same next step. It never marks anything as passed.
"""
import json
from pathlib import Path

from harness import assets, delivery, media

MAX_REVISIONS = 3
CHARS_PER_SECOND = 3.9
REVISABLE = {'replace_image', 'inspect_or_replace_image', 'revise_captions', 'revise_camera', 'amend_contract'}
RETRYABLE = ('tts', 'edge', 'noaudioreceived', 'timed out', 'timeout', 'connection', 'network',
             'operator stopped', 'asr', 'temporarily')

HOW = {
    'image': ('Draw ONE vertical 9:16 image from `prompt` with your own image tool. Pass every file in '
              '`reference_paths` to the tool as a reference image, in order; they fix character identity. '
              'Look at the result yourself before submitting. Submit {"path": "<absolute image path>", '
              '"tool": "<your real tool name>", "model": null unless the tool reports its model}.'),
    'story_plan': ('Plan the shots for the narration in `prompt`. Return JSON matching `schema`. shots[].text '
                   'joined in order must equal the narration. Every character needs a fixed visual description. '
                   'Every shot has one rule per fact; facts use short snake_case values. If the prompt starts with '
                   '"The audit below", return the complete corrected plan; you may re-split shots. '
                   'Submit {"output": <plan>}.'),
    'audit': ('Re-read the story and the contract in `prompt` as a strict reviewer. Return {"status": "passed", '
              '"issues": []} only if every story-critical visible state is covered; otherwise failed with each '
              'concrete gap. Submit {"output": ...}.'),
    'contract_fix': ('The audit in `prompt` found gaps. Return the COMPLETE amended contract (schema: version, facts, '
                     'shots) that fixes every issue. Keep old facts and rules; only add or tighten. Every shot needs one '
                     'rule per fact. Submit {"output": <contract>}.'),
    'state_facts': ('Open every file in `reference_paths`. An overview request attaches one contact sheet whose frames '
                    'are numbered by frame_index from the left; a close review attaches full-size frames and crops in the '
                    'order the prompt lists. For each id report only what you see: visibility; value from its vocabulary '
                    'only when visible (use "" otherwise); bbox as fractions of that id\'s own frame. Outside the frame '
                    'is absent; there but undeterminable is unclear. Submit {"output": {"observations": [...]}}.'),
    'visual': ('Open every file in `reference_paths` and inspect each labelled frame. One observation per id. '
               'In defect always describe what you actually see; mark failed only for a visible defect and say '
               'what to repair. Submit {"output": {"observations": [...]}}.'),
    'identity': ('Compare each character in each shot with that character\'s reference image (top row of the '
                 'sheet; full-size copies follow). Different face, age, hair, build or outfit is different. '
                 'Submit {"output": {"observations": [...]}}.'),
    'preservation': ('Compare baseline and proposal frames and say whether anything outside the authorised '
                     'change moved. Submit {"output": {"status": ..., "reason": ...}}.'),
}


def estimate_seconds(story):
    return len(media.normalize(story)) / CHARS_PER_SECOND


def check_story_length(story, seconds):
    """Cheap early warning at submission. The exact check runs on the real voice track."""
    low, high = seconds
    estimate = estimate_seconds(story)
    if estimate < low * .8 or estimate > high * 1.25:
        count = len(media.normalize(story))
        raise ValueError(f'The narration has {count} characters, about {estimate:.0f} s of voice; the brief needs '
                         f'{low}-{high} s, roughly {round(low*CHARS_PER_SECOND)}-{round(high*CHARS_PER_SECOND)} '
                         'characters. Rewrite the story before submitting.')


def _spec(row):
    return json.loads(row['spec']) if isinstance(row['spec'], str) else row['spec']


def owner(store, candidate):
    with store.connection() as db:
        row = db.execute('SELECT j.id, j.spec FROM candidates c JOIN jobs j ON j.id=c.job WHERE c.hash=?', (candidate,)).fetchone()
    return (row['id'], json.loads(row['spec'])) if row else (None, None)


def lineage(store, spec):
    """How many revisions sit above this task in its film's history."""
    depth = 0
    while spec and spec.get('revision'):
        _, spec = owner(store, store.read_json(spec['revision'])['parent'])
        depth += 1
    return depth


def revision_material(store, candidate_hash, reasons):
    """Everything needed to redraw a named shot: its original prompt, current image and references."""
    candidate = store.read_json(candidate_hash)
    plan = store.read_json(candidate['artifacts']['render_plan'])
    references = {c['id']: str(store.root/'blobs'/Path(c['reference']).name) for c in plan.get('characters', [])}
    root, spec = owner(store, candidate_hash)
    while spec and spec.get('revision'):
        root, spec = owner(store, store.read_json(spec['revision'])['parent'])
    with store.connection() as db:
        prompts = {row['key']: json.loads(row['request'])['prompt'] for row in db.execute(
            "SELECT key, request FROM asset_requests WHERE job=? AND key LIKE 'image-%'", (root,))}
    shots = {}
    for reason in reasons:
        shot = next((s for s in plan['shots'] if s['id'] == reason.get('shot')), None)
        if shot is None or shot['id'] in shots:
            continue
        shots[shot['id']] = {'expectation': shot['expectation'], 'characters': shot.get('characters', []),
                             'current_image': str(store.root/'blobs'/Path(shot['path']).name),
                             'reference_paths': [references[c] for c in shot.get('characters', []) if c in references],
                             'original_prompt': prompts.get('image-'+str(int(shot['id'].split('-')[1])))}
    return {'shots': shots, 'character_references': references}


def _resumes(store, job):
    with store.connection() as db:
        return db.execute("SELECT count(*) FROM events WHERE job=? AND event='resumed'", (job,)).fetchone()[0]


def _brief(task):
    return {'task': task['id'], 'key': task['request_key'], 'state': task['state']}


def next_action(store):
    pending = assets.pending(store)
    if pending:
        request = pending[0]
        how = HOW['image'] if request['kind'] == 'image' else HOW.get(request.get('validator'), HOW['visual'])
        return {'action': 'answer_request', 'pending_requests': len(pending), 'how': how,
                'submit': f'POST assets/{request["id"]}/complete', 'request': request}
    tasks = [dict(t, spec=_spec(t)) for t in store.list()]
    agent = [t for t in tasks if t['spec'].get('observer_mode') == 'agent']
    busy = [t for t in agent if t['state'] in {'QUEUED', 'RUNNING'}]
    if busy:
        return {'action': 'wait', 'seconds': 20, 'tasks': [_brief(t) for t in busy],
                'how': 'The service is voicing, rendering or checking. Ask again after the wait.'}
    superseded = set()
    for task in agent:
        if task['spec'].get('revision'):
            job, _ = owner(store, store.read_json(task['spec']['revision'])['parent'])
            superseded.add(job)
    delivered = []
    for task in sorted(agent, key=lambda t: t['created'], reverse=True):
        if task['id'] in superseded or task['state'] == 'CANCELLED':
            continue
        error = task.get('error') or ''
        if task['state'] == 'WAITING_ASSET':
            return dict(_brief(task), action='resume', submit=f'POST tasks/{task["id"]}/resume',
                        how='Every request of this task is answered but it is still waiting; resume it.')
        if task['state'] in {'FAILED', 'BLOCKED'}:
            if error.startswith('Brief violation'):
                return dict(_brief(task), action='rewrite_story', error=error, submit=f'POST tasks/{task["id"]}/cancel',
                            how='Cancel this task, write a new story that fits the brief, and submit it with a new key.')
            if 'outcome unknown' in error:
                return dict(_brief(task), action='reconcile', error=error, submit=f'POST tasks/{task["id"]}/reconcile',
                            how='Reconcile the unknown external call. Never resend it.')
            if any(word in error.lower() for word in RETRYABLE) and _resumes(store, task['id']) < 3:
                return dict(_brief(task), action='resume', error=error, submit=f'POST tasks/{task["id"]}/resume',
                            how='This looks transient. Resume the same task; finished steps are reused.')
            return dict(_brief(task), action='report_failure', error=error, submit=f'POST tasks/{task["id"]}/cancel',
                        how='Tell the user this error, cancel the task, then continue with the next story.')
        if task['state'] not in {'REVIEW_REQUIRED', 'RELEASED'}:
            continue
        export = delivery.export(store, task['id'])
        if export is None:
            return dict(_brief(task), action='report_failure', error=error, submit=f'POST tasks/{task["id"]}/cancel',
                        how='No video was produced. Tell the user this error, cancel the task, then continue.')
        verdict = export['acceptance']
        if verdict['status'] == 'incomplete' and any(i['kind'] == 'asr' for i in verdict['incomplete']) \
                and _resumes(store, task['id']) < 3:
            return dict(_brief(task), action='resume', submit=f'POST tasks/{task["id"]}/resume',
                        how='The local transcript check did not run. Resume to retry only that check.')
        depth = lineage(store, task['spec'])
        fixable = [r for r in verdict['reasons'] if r['action'] in REVISABLE]
        if verdict['status'] == 'needs_revision' and fixable and depth < MAX_REVISIONS:
            return dict(_brief(task), action='revise', candidate=export['candidate'], video=export['video'],
                        reasons=verdict['reasons'], revisions_left=MAX_REVISIONS-depth,
                        submit=f'POST candidates/{export["candidate"]}/revise',
                        example={'key': task['request_key']+f'-r{depth+1}', 'changes': [
                            {'kind': 'replace_image', 'shot': 'shot-00N', 'path': '/absolute/new.png'}]},
                        how=('Open the video and the named shots. Fix only what the reasons name. For replace_image, '
                             'redraw that shot from its original_prompt with its reference_paths, look at the new image, '
                             'and put every redrawn shot into ONE revision. For amend_contract, send the full contract; '
                             'old rules may be tightened, never removed or widened.'),
                        **revision_material(store, export['candidate'], verdict['reasons']))
        delivered.append(dict(_brief(task), verdict=verdict['status'], video=export['video'],
                              storyboard=export['directory']+'/storyboard.md', open_reasons=verdict['reasons'],
                              revisions_used=depth))
    return {'action': 'idle', 'delivered': delivered,
            'how': ('Nothing is waiting. accepted_preview films are done. needs_revision films used every allowed '
                    'revision and are delivered with the open_reasons listed; report those reasons as they are. If the '
                    'user wants more films, write the next story and POST tasks with a new key; otherwise report the '
                    'delivered list and stop.')}
