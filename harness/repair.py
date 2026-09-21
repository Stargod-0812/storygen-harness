"""Allowlisted repair edits with explicit dependency invalidation and acceptance."""
import copy

from harness.store import Conflict, canonical


ALLOWED = {'replace_image', 'camera', 'caption_timing'}


def apply(plan, action):
    """Produce a new plan; source narration, policy and unrelated shots are frozen."""
    kind = action.get('kind')
    if kind not in ALLOWED:
        raise ValueError('Repair action is not allowlisted')
    result = copy.deepcopy(plan)
    if kind == 'caption_timing':
        index = action['index']
        result['captions'][index]['start'] = action['start']
        result['captions'][index]['end'] = action['end']
        invalidates = ['caption-plate', 'render', 'technical', 'visual', 'motion', 'asr', 'listening', 'state']
    else:
        targets = [shot for shot in result['shots'] if shot['id'] == action['shot']]
        if len(targets) != 1:
            raise ValueError('Repair must target one existing ShotUse')
        target = targets[0]
        if kind == 'replace_image':
            target['path'] = action['path']
        else:
            target['camera'] = copy.deepcopy(action['camera'])
        invalidates = ['render', 'technical', 'visual', 'motion', 'asr', 'listening', 'state']
    if canonical(plan) == canonical(result):
        raise ValueError('Repair makes no change')
    return result, invalidates


def accept(before, after, targets):
    """Require observed defect removal and no new failure/uncertainty anywhere."""
    old = {o['id']: o for o in before['observations']}
    new = {o['id']: o for o in after['observations']}
    if old.keys() != new.keys() or not set(targets) <= old.keys():
        raise Conflict('Repair review coverage mismatch')
    if not targets or any(old[key]['status'] == 'passed' for key in targets):
        raise Conflict('Repair has no observed target defect')
    if any(new[key]['status'] != 'passed' for key in targets):
        raise Conflict('Target defect not resolved')
    if any(old[key]['status'] == 'passed' and new[key]['status'] != 'passed' for key in old):
        raise Conflict('Repair introduced a regression')
    return {'accepted': True, 'resolved': targets}


def admit(store, candidate, action, key):
    """Snapshot a local repair branch; no release or baseline is modified."""
    evaluation = store.read_json(candidate)
    baseline = store.read_json(evaluation['artifacts']['render_plan'])
    action = dict(action)
    if action['kind'] == 'replace_image':
        action['path'] = str(store.path(store.put(action['path'])))
    plan, invalidates = apply(baseline, action)
    from harness import media
    media.validate(plan)
    # Normalize every dependency to CAS before admitting the repair.
    for shot in plan['shots']:
        shot['path'] = store.put(shot['path'])
    plan['audio'] = store.put(plan['audio'])
    if plan.get('music'):
        plan['music'] = store.put(plan['music'])
    record = {'baseline': candidate, 'action': action, 'invalidates': invalidates}
    return store.admit(key, {'plan': store.put_json(plan), 'repair': store.put_json(record), 'max_host_turns': 45})
