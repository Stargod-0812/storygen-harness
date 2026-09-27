"""Shared observation semantics and bounded native batches; no verdict cache."""
from collections import OrderedDict
from pathlib import Path

from harness.store import canonical, digest

POLICY = 'native-observation-20260927-v1'
VISIBILITY = (
    'visible means the object is localized AND its requested state is discernible. '
    'If the object is localized but its state or type is unreadable, use unclear and its bbox. '
    'If the relevant region is visibly exposed and contains no such object, use absent and the region bbox. '
    'If a concrete occluder hides the relevant region, use unclear and identify that occluder in note. '
    'Do not invent hypothetical hidden objects merely because something elsewhere is occluded. '
    'If the relevant location is outside the frame, use absent, bbox [], and say out_of_frame in note; '
    'this means not visible in this frame, NOT nonexistent in the story world. '
    'If you cannot determine whether it is outside or hidden, use unclear. '
    'Never infer a desired value. For absent/unclear, value must be empty. '
    'Also record visibility_basis: object_state_visible, object_state_unreadable, region_clear_empty, '
    'region_occluded, out_of_frame or unresolved. Legacy missing bases are not inferred. '
)
COMPOSITION = (
    'Separate narrative facts (who has the ring, where it lands) from art-design attributes and generation advice. '
    'A necessary recurring design feature must have its own explicit check and adequate detail, not be smuggled '
    'into a coarse position fact. Never discard an established critical design to make a check pass. '
    'Use plausible framing, perspective and scale references (fingers, shoes, furniture) for small props. '
    'Move the camera or isolate a close-up instead of enlarging a ring beside a shoe to meet a screen-area quota. '
    'Check the subject at all planned camera extremes, the subtitle region, and the observer resolution before drawing. '
    'Describe a representative static instant: visible conflict, eyelines, expression, and spatial relationships; '
    'do not make all characters pose toward the viewer or require physical animation from a still. '
)


def native_batches(items, *, max_targets=4, max_bytes=12_000_000):
    """Share exact attachment bytes, not answers. Stable order and a row for EVERY target.

    Items must belong to one call's policy/scope. Each has id, shot, path, optional
    crop, bbox and context mapping. Even equal frame bytes retain separate IDs.
    """
    if max_targets < 1 or max_bytes < 1:
        raise ValueError('Positive native batch limits required')
    if len({i['id'] for i in items}) != len(items):
        raise ValueError('Duplicate native target IDs')
    groups = OrderedDict()
    for item in items:
        groups.setdefault(item['shot'], []).append(item)
    result = []

    def pack(group):
        images, hashes, sizes, targets, lookup = [], [], [], [], {}
        def attachment(path):
            sha = digest(path)
            if sha not in lookup:
                lookup[sha] = len(images)
                images.append(str(path)); hashes.append(sha); sizes.append(Path(path).stat().st_size)
            return lookup[sha]
        for item in group:
            row = {'id': item['id'], 'full_frame': attachment(item['path']),
                   'source_hash': digest(item['path']), 'bbox': item.get('bbox') or [],
                   'crop': attachment(item['crop']) if item.get('crop') else None,
                   'neighbors': {key: attachment(path) for key, path in item.get('context', {}).items()}}
            targets.append(row)
        return {'items': group, 'images': images, 'hashes': hashes, 'targets': targets,
                'attachment_bytes': sum(sizes), 'policy': POLICY}

    for group in groups.values():
        current = []
        for item in group:
            trial = pack(current + [item])
            if current and (len(current) >= max_targets or trial['attachment_bytes'] > max_bytes):
                result.append(pack(current)); current = []
            current.append(item)
        if current:
            result.append(pack(current))
    return result


def batch_prompt(batch):
    return (
        'Inspect EVERY target in this native-resolution batch independently. This is illustrated still imagery '
        'with camera motion, not character animation. Attachments are deduplicated by exact bytes only. '
        'The zero-based attachment map below links each ID to its full frame, optional 1:1 location crop, '
        'and neighboring actual frames. Neighbors provide continuity context, NOT the answer for this target. '
        'Judge each target including its own subtitle/crop state; never copy a verdict from a similar frame. '
        'Do not infer a story or a prior observer verdict. A bbox is a location hint, not proof of a defect. '
        'If detail is unreadable, return uncertain, not failed or passed. Keep bbox in that target full-frame '
        'coordinates. Return each requested ID exactly once, with actual observed detail even when it passes. '
        + canonical({'policy': batch['policy'], 'targets': batch['targets']})
    )


def repair_groups(acceptance, reports):
    """Actionable queues retain original reason/observation indexes; no gate changes."""
    groups = OrderedDict()
    observations = {kind: {o['id']: o for o in report.get('observations', [])}
                    for kind, report in reports.items()}
    for index, reason in enumerate(acceptance.get('reasons', [])):
        kind, ident = reason.get('kind'), reason.get('id')
        row = observations.get(kind, {}).get(ident, {})
        if kind in {'binding', 'evidence_binding', 'technical'} or reason.get('action') in {'reconcile_service_state', 'report_harness_problem'}:
            category, action = 'service_or_evidence', 'diagnose_service_or_binding'
        elif kind == 'state_contract':
            category, action = 'contract_conflict', 'review_contract_without_weakening'
        elif row.get('category') in {'caption', 'camera', 'story_timing'}:
            category, action = row['category'], reason.get('action')
        elif row.get('status') == 'uncertain' or reason.get('status') == 'uncertain':
            category, action = 'observation_insufficient', 'native_review_or_reframe'
        else:
            category, action = 'image_defect', 'local_image_repair'
        # Only exact matching evidence location/fact is grouped; unrelated image faults remain separate.
        box = row.get('bbox') or []
        key = canonical([reason.get('shot'), kind, category, row.get('fact'), box, reason.get('action')])
        group = groups.setdefault(key, {'shot': reason.get('shot'), 'kind': kind, 'category': category,
                    'action': action, 'reason_indexes': [], 'observation_ids': [], 'details': []})
        group['reason_indexes'].append(index)
        if ident: group['observation_ids'].append(ident)
        detail = reason.get('detail', '')
        if detail and detail not in group['details']: group['details'].append(detail)
    return list(groups.values())


VISIBILITY_BASES = {
    'object_state_visible': 'visible', 'object_state_unreadable': 'unclear',
    'region_clear_empty': 'absent', 'region_occluded': 'unclear',
    'out_of_frame': 'absent', 'unresolved': 'unclear',
}


def validate_visibility(row):
    basis = row.get('visibility_basis')
    if basis is None:
        return  # Immutable legacy receipts did not record a basis; never invent one retroactively.
    if basis not in VISIBILITY_BASES or row['visibility'] != VISIBILITY_BASES[basis]:
        raise ValueError('Visibility contradicts its observation basis')
    if basis == 'out_of_frame' and row.get('bbox'):
        raise ValueError('An out-of-frame region has no in-frame bbox')
    if basis in {'object_state_visible', 'object_state_unreadable', 'region_clear_empty'} and not row.get('bbox'):
        raise ValueError('A localized object or visible region requires a bbox')
