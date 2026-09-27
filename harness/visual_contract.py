"""Deterministic planning checks. Geometry estimates are advice, not pixel evidence."""
from harness import story_state


def readability(box, width, height, precision='coarse'):
    if not story_state.valid_box(box) or min(width, height) < 1:
        raise ValueError('A valid planned region and positive dimensions are required')
    native = min((box[2]-box[0])*width, (box[3]-box[1])*height)
    overview = native*min(360/width, 640/height)
    return {'estimated_native_pixels': round(native, 2), 'estimated_overview_pixels': round(overview, 2),
            'native_first_suggested': precision == 'fine' or overview < 16,
            'fine_detail_unresolvable_at_assumed_source': precision == 'fine' and native < 64,
            'subtitle_region_intersection': box[3] > .73,
            'basis': 'authored_geometry_estimate_not_observed_pixels'}


def scale_check(prop_cm, reference_cm, prop_pixels, reference_pixels, *, same_plane=False, tolerance=2.):
    if min(prop_cm, reference_cm, prop_pixels, reference_pixels) <= 0 or tolerance < 1:
        raise ValueError('Positive dimensions and an explicit tolerance are required')
    if not same_plane:
        return {'status': 'needs_perspective_review', 'basis': 'different_depth_not_assumed_comparable'}
    ratio = (prop_pixels/reference_pixels)/(prop_cm/reference_cm)
    return {'status': 'inconsistent_authored_scale' if ratio > tolerance or ratio < 1/tolerance else 'plausible_estimate',
            'relative_scale_factor': ratio, 'basis': 'author_asserted_same_plane_not_image_measurement'}


def validate_design(plan):
    facts = {f['id']: f for f in plan['facts']}
    seen = set()
    for design in plan.get('design_attributes', []):
        if design['id'] in seen: raise ValueError('Duplicate design attribute')
        seen.add(design['id'])
        if design['importance'] == 'art_direction':
            if design['fact']: raise ValueError('A checked design must be explicitly declared required')
            continue
        if design['fact'] not in facts or not design['shots'] or len(design['reason'].strip()) < 8:
            raise ValueError('A required design needs a justified explicit fact and shot coverage')
        if len(set(design['shots'])) != len(design['shots']): raise ValueError('Duplicate design shot')
        for index in design['shots']:
            if type(index) is not int or not 0 <= index < len(plan['shots']): raise ValueError('Unknown design shot')
            rules = [r for r in plan['shots'][index]['constraints'] if r['fact'] == design['fact']]
            if len(rules) != 1 or rules[0]['presence'] != 'required':
                raise ValueError('Required design needs a required visible-state check, not optional or absent')
            if design['precision'] == 'fine' and rules[0]['precision'] != 'fine':
                raise ValueError('A required fine design cannot hide inside a coarse position check')
