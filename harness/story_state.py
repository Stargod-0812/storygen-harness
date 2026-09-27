"""Small, controller-owned contract for illustrated ShotUses (not action animation).

The planner proposes requirements, a separate call audits them, and the observer
reports visible facts. Only this module maps those facts to a verdict.
"""
import copy
import hashlib

from harness.store import Conflict, canonical, digest

class RepairRejected(Conflict):
    """Observed non-improvement; unlike an unknown host effect, consumes a repair round."""


VERSION = 1
VISIBILITY = {'visible', 'absent', 'unclear'}


def key(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def validate(plan):
    contract = plan.get('state_contract')
    if not isinstance(contract, dict) or set(contract) != {'version', 'facts', 'shots'} or contract['version'] != VERSION:
        raise ValueError('Missing/unsupported state_contract; do not infer approval from expectation text')
    facts = {}
    for fact in contract['facts']:
        if set(fact) != {'id', 'entity', 'values'} or not fact['id'] or fact['id'] in facts:
            raise ValueError('Invalid or duplicate state fact')
        if not fact['entity'] or not fact['values'] or len(set(fact['values'])) != len(fact['values']):
            raise ValueError('Empty/duplicate state vocabulary')
        if not all(isinstance(x, str) and x for x in fact['values']):
            raise ValueError('State vocabulary must contain nonempty strings')
        facts[fact['id']] = fact
    expected = [shot['id'] for shot in plan['shots']]
    if [row['shot'] for row in contract['shots']] != expected:
        raise ValueError('State contract must cover every ShotUse exactly once in order')
    for row in contract['shots']:
        if set(row) != {'shot', 'constraints'}:
            raise ValueError('Unsupported state ShotUse field')
        seen = set()
        for rule in row['constraints']:
            if set(rule) != {'fact', 'allowed', 'presence', 'precision', 'anchor'}:
                raise ValueError('Invalid state rule fields')
            fact = rule['fact']
            if fact not in facts or fact in seen:
                raise ValueError('Unknown/duplicate fact in ShotUse')
            seen.add(fact)
            if rule['presence'] not in {'required', 'optional', 'absent'} or rule['precision'] not in {'coarse', 'fine'}:
                raise ValueError('Invalid presence/precision policy')
            if not rule['allowed'] or not set(rule['allowed']) <= set(facts[fact]['values']):
                raise ValueError('Invalid allowed states')
            if not rule['anchor'] or rule['anchor'] not in plan['narration']:
                raise ValueError('State rule anchor must quote frozen narration')
    return contract


def vacuous(rule, values):
    """Optional and allowing every value: it cannot fail, so it needs no observation."""
    return rule['presence'] == 'optional' and set(rule['allowed']) >= set(values)


def rules_for(plan, shot):
    contract = plan['state_contract']
    values = {f['id']: f['values'] for f in contract['facts']}
    return [rule for rule in next(row['constraints'] for row in contract['shots'] if row['shot'] == shot)
            if not vacuous(rule, values[rule['fact']])]


def for_shots(plan, changed):
    """Restrict observation coverage without relaxing any selected ShotUse rule."""
    subset = copy.deepcopy(plan)
    subset['shots'] = [shot for shot in subset['shots'] if shot['id'] in changed]
    subset['state_contract']['shots'] = [row for row in subset['state_contract']['shots'] if row['shot'] in changed]
    if {s['id'] for s in subset['shots']} != set(changed):
        raise Conflict('Unknown pre-render revision shot')
    validate(subset)
    return subset


def probe_frames(plan):
    """Camera extremes and midpoint, without introductory/outro black fades."""
    return {f"{shot['id']}:state-{i}": (shot, frame)
            for shot in plan['shots']
            for i, frame in enumerate((max(shot['start'], min(12, shot['end']-1)),
                                       (shot['start']+shot['end']-1)//2,
                                       min(shot['end']-1, max(shot['start'], plan['frames']-19))))
            if rules_for(plan, shot['id'])}


def valid_box(box):
    return (isinstance(box, list) and len(box) == 4 and
            all(isinstance(x, (float, int)) and not isinstance(x, bool) for x in box) and
            0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)


def decide(rule, observation):
    """No confidence number or generator-provided 'passed' enters this decision."""
    if observation.get('disputed') or observation.get('dispute', {}).get('status') == 'uncertain':
        return 'uncertain', 'unresolved_observation_dispute'
    visibility = observation.get('visibility', 'unclear')
    if visibility not in VISIBILITY:
        raise ValueError('Unsupported visual fact visibility')
    if visibility == 'unclear':
        # optional = may be omitted, must not be visibly wrong; an undeterminable state at native view is neither.
        if rule['presence'] == 'optional' and observation.get('level') == 'native' and not observation.get('unknown_value'):
            return 'passed', 'optional_not_determinable'
        return 'uncertain', 'unreadable'
    if visibility == 'absent':
        if observation.get('level') != 'native':
            return 'uncertain', 'absence_needs_native_view'
        if rule['precision'] == 'fine' and observation.get('roi_pixels', 0) < 64:
            return 'uncertain', 'insufficient_native_detail'
        return ('failed', 'required_prop_missing') if rule['presence'] == 'required' else ('passed', 'allowed_omission')
    if not valid_box(observation.get('bbox')):
        return 'uncertain', 'unlocalized_fact'
    if rule['precision'] == 'fine' and (observation.get('level') != 'native' or observation.get('roi_pixels', 0) < 64):
        return 'uncertain', 'insufficient_native_detail'
    if rule['presence'] == 'absent':
        return 'failed', 'forbidden_presence'
    value = observation.get('value')
    if not value:
        return 'uncertain', 'unreadable'
    return ('passed', 'compatible_state') if value in rule['allowed'] else ('failed', 'contradictory_state')


def assess(plan, observations):
    validate(plan)
    expected = {f'{view}:{rule["fact"]}': (shot, rule)
                for view, (shot, _) in probe_frames(plan).items() for rule in rules_for(plan, shot['id'])}
    if len(observations) != len(expected) or {o['id'] for o in observations} != set(expected):
        raise Conflict('State observation coverage mismatch')
    findings = []
    for observation in observations:
        shot, rule = expected[observation['id']]
        known = next(f['values'] for f in plan['state_contract']['facts'] if f['id'] == rule['fact'])
        # Unknown strings are not evidence of a wrong state.
        obs = dict(observation)
        if rule['presence'] != 'absent' and obs.get('visibility') == 'visible' and obs.get('value') not in known:
            obs['visibility'], obs['unknown_value'] = 'unclear', True
        status, reason = decide(rule, obs)
        findings.append(dict(obs, status=status, reason=reason, shot=shot['id'], fact=rule['fact'],
                             asset=digest(shot['path']), requirement=rule))
    status = 'failed' if any(o['status'] == 'failed' for o in findings) else (
        'uncertain' if any(o['status'] == 'uncertain' for o in findings) else 'passed')
    return {'status': status, 'observations': findings, 'coverage': list(expected),
            'contract_hash': key(plan['state_contract']), 'mode': 'independent_facts_uncalibrated'}


def roots(report):
    """One root for one asset/property/required-state mismatch, across time samples.

    Unreadable details go to observation escalation, never image regeneration.
    Different requirements on the same asset deliberately form different roots.
    """
    groups = {}
    for item in report['observations']:
        if item['status'] != 'failed' or item.get('level') != 'native':
            continue
        rule = item['requirement']
        root = key({'asset': item['asset'], 'fact': item['fact'], 'allowed': sorted(rule['allowed']),
                    'presence': rule['presence'], 'observed': item.get('value'), 'reason': item['reason']})
        group = groups.setdefault(root, {'id': root, 'asset': item['asset'], 'fact': item['fact'],
                                        'requirement': rule, 'reason': item['reason'], 'observed_value': item.get('value'), 'targets': [], 'shots': []})
        group['targets'].append(item['id'])
        if item['shot'] not in group['shots']:
            group['shots'].append(item['shot'])
    return list(groups.values())


def repair_context(plan, root):
    """Resolve opaque fact IDs to frozen entities for editing and preservation."""
    fact = next(f for f in plan['state_contract']['facts'] if f['id'] == root['fact'])
    return {'fact': fact, 'requirement': root['requirement'],
            'observed': {'value': root.get('observed_value'), 'reason': root['reason'],
                         'targets': root['targets']},
            'shot_uses': [{'id': shot['id'], 'expectation': shot['expectation'],
                           'constraints': rules_for(plan, shot['id'])}
                          for shot in plan['shots'] if shot['id'] in root['shots']]}


def reuse_conflicts(plan):
    """Static warning only: an optional prop may legitimately be absent or cropped."""
    groups = {}
    for shot in plan['shots']:
        for rule in rules_for(plan, shot['id']):
            groups.setdefault((digest(shot['path']), rule['fact']), []).append((shot['id'], rule))
    warnings = []
    for (asset, fact), uses in groups.items():
        for i, (left, a) in enumerate(uses):
            for right, b in uses[i+1:]:
                if (not set(a['allowed']) & set(b['allowed']) or
                        (a['presence'] == 'absent') != (b['presence'] == 'absent')):
                    warnings.append({'asset': asset, 'fact': fact, 'shots': [left, right],
                                     'status': 'requires_use_observation', 'reason': 'incompatible_reuse_requirements'})
    return warnings


def replace(plan, root, path):
    """Fork only incompatible uses; the old source remains for compatible uses."""
    proposal = copy.deepcopy(plan)
    for shot in proposal['shots']:
        if shot['id'] in root['shots']:
            if digest(shot['path']) != root['asset']:
                raise Conflict('Repair target asset changed')
            shot['path'] = str(path)
    if not root['shots'] or canonical(proposal) == canonical(plan):
        raise RepairRejected('Repair has no changed ShotUse')
    return proposal


def invariants(before, after, shots):
    a, b = copy.deepcopy(before), copy.deepcopy(after)
    if [s['id'] for s in a['shots']] != [s['id'] for s in b['shots']]:
        raise RepairRejected('Repair altered ShotUse coverage')
    changed = []
    for left, right in zip(a['shots'], b['shots']):
        if left['id'] in shots:
            if digest(left['path']) != digest(right['path']):
                changed.append(left['id'])
            right['path'] = left['path']
    if set(changed) != set(shots) or canonical(a) != canonical(b):
        raise RepairRejected('Repair changed frozen/unrelated inputs, or did not change target pixels')
    return {'unchanged_inputs_hash': key(a), 'changed_shots': changed,
            'preserved_assets': {s['id']: digest(s['path']) for s in before['shots'] if s['id'] not in shots},
            'preserved_audio': digest(before['audio'])}


def accept(before, after, targets):
    old, new = ({o['id']: o for o in r['observations']} for r in (before, after))
    if (old.keys() != new.keys() or not targets or not set(targets) <= old.keys() or
            before['contract_hash'] != after['contract_hash']):
        raise RepairRejected('State repair changed contract/coverage')
    if any(old[i]['status'] != 'failed' or new[i]['status'] != 'passed' for i in targets):
        raise RepairRejected('State repair did not resolve target')
    rank = {'passed': 0, 'uncertain': 1, 'failed': 2}
    if any(rank[new[i]['status']] > rank[old[i]['status']] for i in old):
        raise RepairRejected('State repair introduced a regression')
    return {'accepted': True, 'resolved': targets}
