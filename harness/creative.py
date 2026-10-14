"""Author-facing pre-freeze checks. Assertions are not independently verified facts.

No keyword-based story judgement, external call, attractiveness score or fixed
30-second rule. Chronology is separate from the order in which events are told.
"""
import hashlib
import math
from harness import media

REVIEW_AREAS = ('timeline', 'evidence', 'knowledge', 'causality', 'payoff')
GUIDANCE = (
    'Before freezing narration, draft two or three concrete conflict openings and choose one with a reason '
    'and an exact payoff anchor. Genre is configurable; 重生复仇 / sister-fiance revenge is a regression fixture, '
    'not the golden path—prefer everyday concrete conflict unless the brief asks for that genre. '
    'Avoid 网文 AI 味: no stacked 上一世/这一世 slogans, no 冰冷的眼神 / 嘴角勾起 / 这一切不过是开始 filler, '
    'no melodramatic coincidence piles. Write spoken Chinese that a person would actually say aloud. '
    'Audit chronology separately from narration order: flashbacks, previous lives and quoted plans are legal. '
    'Check when evidence was acquired, who could know it, why actions follow, and whether the opening promise '
    'is actually paid off. A concern inferred by a model is an editorial judgement, not a proven contradiction. '
    'Give exact quotations and explain assumptions for concerns; do not invent off-screen events to repair them. '
    'Use one consolidated review, not a scoring call per sentence. '
)

# Phrases that usually signal 网文 AI 味; advisory only via GUIDANCE / Skill, not auto-reject on keywords.
AI_TASTE = ('冰冷的眼神', '嘴角勾起', '这一切不过是开始', '他/她不知道', '命运的齿轮',
            '上一世我死得不明不白', '这一世我要让他们付出代价')


def story_hash(story):
    return hashlib.sha256(story.encode('utf-8')).hexdigest()


def anchor_span(story, anchor):
    quote = anchor['quote'] if isinstance(anchor, dict) else anchor
    if not isinstance(quote, str) or not quote.strip():
        raise ValueError('A nonempty exact quotation is required')
    occurrence = anchor.get('occurrence') if isinstance(anchor, dict) else None
    positions, at = [], 0
    while (at := story.find(quote, at)) >= 0:
        positions.append(at); at += 1
    if not positions:
        raise ValueError('Quotation does not occur in this story: '+quote)
    if occurrence is None and len(positions) != 1:
        raise ValueError('Repeated quotation needs a zero-based occurrence: '+quote)
    occurrence = 0 if occurrence is None else occurrence
    if type(occurrence) is not int or not 0 <= occurrence < len(positions):
        raise ValueError('Invalid quotation occurrence')
    start = positions[occurrence]
    return start, start + len(quote)


def _chronology_conflicts(events, edges):
    """Propagate prerequisites within one clock, including untimed intermediates.

    Every reachable lower bound must fit the descendant's upper bound. World
    changes break numeric propagation; causal cycles are checked separately.
    """
    conflicts = []
    for first, left in events.items():
        if left.get('time') is None:
            continue
        paths = [(first, [first])]
        seen = {first}
        for node, path in paths:
            for child in sorted(edges[node]):
                right = events[child]
                if child in seen or right['world'] != left['world']:
                    continue
                seen.add(child)
                chain = path + [child]
                paths.append((child, chain))
                if right.get('time') is not None and left['time'][0] > right['time'][1]:
                    conflicts.append({
                        'kind': 'inconsistent_chronology', 'first': first, 'then': child,
                        'detail': 'The prerequisite path has no feasible time within the asserted intervals',
                        'path': chain, 'anchors': [events[item]['anchor'] for item in chain],
                    })
    return conflicts


def check_draft(story, packet):
    """Fail only malformed or internally inconsistent authored assertions.

    The report always labels semantic review as author/model assertions. It does
    not claim that a chronological graph extracted by a model is ground truth.
    """
    if not isinstance(story, str) or not story.strip() or not isinstance(packet, dict):
        raise ValueError('Story text and a creative packet are required')
    if packet.get('version') != 1 or packet.get('story_sha256') != story_hash(story):
        raise ValueError('Creative packet version or exact story hash mismatch; recheck the changed draft')
    hooks = packet.get('hooks', [])
    if not 2 <= len(hooks) <= 3 or len({h['id'] for h in hooks}) != len(hooks):
        raise ValueError('Provide two or three distinct hook candidates, not per-sentence scores')
    selected = next((h for h in hooks if h['id'] == packet.get('selected_hook')), None)
    if selected is None or not media.normalize(story).startswith(media.normalize(selected.get('text', ''))):
        raise ValueError('The selected opening must match this draft; another opening needs a separate story version')
    for hook in hooks:
        if not hook.get('text', '').strip() or len(hook.get('reason', '').strip()) < 8:
            raise ValueError('Each opening requires text and a concrete selection/rejection reason')
    payoff_start, _ = anchor_span(story, selected['payoff_anchor'])
    if payoff_start < len(selected['text']):
        raise ValueError('Opening payoff must be located later in this draft')
    reviews = packet.get('review', {})
    if set(reviews) != set(REVIEW_AREAS):
        raise ValueError('Review timeline, evidence, knowledge, causality and payoff together')
    advisories = []
    for area, item in reviews.items():
        if item.get('status') not in {'clear', 'concern', 'not_applicable'} or len(item.get('note', '').strip()) < 8:
            raise ValueError('Each review area needs a reason, not an unexplained score')
        for quote in item.get('anchors', []): anchor_span(story, quote)
        if item['status'] == 'concern':
            advisories.append({'area': area, 'basis': 'editorial_judgement', 'note': item['note']})
    events = packet.get('events', [])
    if not 1 <= len(events) <= 40 or len({e['id'] for e in events}) != len(events):
        raise ValueError('Provide unique, bounded story events')
    indexed = {e['id']: e for e in events}
    for event in events:
        anchor_span(story, event['anchor'])
        interval = event.get('time')
        if not event.get('world') or (interval is not None and (
            not isinstance(interval, list) or len(interval) != 2 or
            not all(type(x) in (int, float) and math.isfinite(x) for x in interval) or interval[0] > interval[1])):
            raise ValueError('Event needs a world and an optional finite [earliest, latest] story-time interval')
    relations = list(packet.get('before', []))
    for item in packet.get('evidence', []):
        if not item.get('acquired_by'): raise ValueError('Evidence must name who acquired it')
        relations.append({'first': item['source_event'], 'then': item['use_event'], 'anchor': item['anchor']})
    for item in packet.get('knowledge', []):
        if not item.get('character'): raise ValueError('Knowledge must name the character')
        relations.append({'first': item['learn_event'], 'then': item['act_event'], 'anchor': item['anchor']})
    edges = {i: set() for i in indexed}
    for relation in relations:
        a, b = relation['first'], relation['then']
        if a not in indexed or b not in indexed: raise ValueError('Relation references an unknown event')
        anchor_span(story, relation['anchor']); edges[a].add(b)
    conflicts = _chronology_conflicts(indexed, edges)
    visited, active = set(), set()
    def visit(node):
        if node in active: return True
        if node in visited: return False
        active.add(node)
        cycle = any(visit(child) for child in sorted(edges[node]))
        active.remove(node); visited.add(node)
        return cycle
    if any(visit(node) for node in indexed):
        conflicts.append({'kind': 'causal_cycle', 'detail': 'Asserted prerequisite relations form a cycle'})
    beats = packet.get('beats', {})
    if set(beats) != {'conflict', 'agency', 'payoff'}:
        raise ValueError('Locate conflict, protagonist agency and payoff in this exact text')
    for anchor in beats.values(): anchor_span(story, anchor)
    return {'version': 1, 'story_sha256': story_hash(story),
        'status': 'conflicting_assertions' if conflicts else 'consistent_assertions',
        'assurance': 'author_supplied_assertions_checked; semantic_truth_not_certified',
        'conflicts': conflicts, 'editorial_advisories': advisories,
        'selected_hook': selected['id'], 'story_version': packet.get('story_version'),
        'time_basis': packet.get('time_basis', 'author_defined_story_time')}


def timed_beats(story, packet, planned, words_by_shot, lengths, fps=30):
    """Bind editorial beat anchors to real provider word intervals, not char-rate estimates."""
    normalized, spans, offset = '', [], 0.
    for shot, words, frames in zip(planned['shots'], words_by_shot, lengths):
        if media.normalize(''.join(w['text'] for w in words)) != media.normalize(shot['text']):
            raise ValueError('Beat timing cannot align provider words to narration')
        for word in words:
            text = media.normalize(word['text'])
            start = len(normalized); normalized += text
            spans.append((start, len(normalized), offset+word['start'], offset+word['end']))
        offset += frames/fps
    if normalized != media.normalize(story): raise ValueError('Beat timing omitted or changed narration')
    result = {}
    for name, anchor in packet['beats'].items():
        a, b = anchor_span(story, anchor)
        left, right = len(media.normalize(story[:a])), len(media.normalize(story[:b]))
        hits = [s for s in spans if s[0] < right and s[1] > left]
        if not hits: raise ValueError('Beat has no aligned spoken words')
        result[name] = {'seconds': [round(hits[0][2], 3), round(hits[-1][3], 3)], 'anchor': anchor}
    return {'story_sha256': story_hash(story), 'duration_seconds': round(offset, 3), 'beats': result,
            'basis': 'actual_TTS_word_intervals', 'fixed_deadline_seconds': None}


def experiment_metadata(value=None):
    value = value or {}
    allowed = {'topic', 'audience', 'hook_variant', 'story_version', 'cover', 'title', 'human_revision_count'}
    if not isinstance(value, dict) or set(value)-allowed: raise ValueError('Unsupported experiment metadata')
    for key, item in value.items():
        if key == 'human_revision_count':
            if item is not None and (type(item) is not int or item < 0): raise ValueError('Invalid human revision count')
        elif item is not None and (not isinstance(item, str) or len(item) > 500):
            raise ValueError('Experiment labels must be text or null')
    return {**{key: None for key in sorted(allowed)}, **value,
            'human_revision_count_basis': 'author_reported_not_inferred',
            'platform_metrics': None, 'platform_status': 'not_connected'}
