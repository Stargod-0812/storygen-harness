"""Check an agent's answer when it is submitted, before any render time is spent on it.

These checks prove shape and internal consistency only. None of them turns an answer
into a pass: the controller still derives every verdict from the reported facts.
"""
import re

from PIL import Image, ImageStat

from harness import media, story_state

TOKEN = re.compile(r'^[a-z0-9][a-z0-9_]{0,31}$')
FACT_ID = re.compile(r'^[a-z][a-z0-9_.-]{0,39}$')
CHARACTER_ID = re.compile(r'^[a-z][a-z0-9_-]{0,23}$')
TITLE_LIMIT = 14
SHOT_TEXT = (8, 70)
MAX_CHARACTERS = 4


def check_schema(schema, value, path='output'):
    if not isinstance(schema, dict):
        raise ValueError('Judgment schema missing')
    kind = schema.get('type')
    if kind == 'object':
        if not isinstance(value, dict):
            raise ValueError(path+' must be an object')
        properties = schema.get('properties') or {}
        for key in schema.get('required') or []:
            if key not in value:
                raise ValueError(path+'.'+key+' is required')
        if schema.get('additionalProperties') is False and set(value)-set(properties):
            raise ValueError(path+' has fields outside the schema: '+', '.join(sorted(set(value)-set(properties))))
        for key, child in properties.items():
            if key in value:
                check_schema(child, value[key], path+'.'+key)
    elif kind == 'array':
        if not isinstance(value, list):
            raise ValueError(path+' must be an array')
        if isinstance(schema.get('items'), dict):
            for index, child in enumerate(value):
                check_schema(schema['items'], child, f'{path}[{index}]')
    elif kind == 'string':
        if not isinstance(value, str):
            raise ValueError(path+' must be a string')
        if schema.get('enum') and value not in schema['enum']:
            raise ValueError(path+' must be one of: '+', '.join(schema['enum']))
    elif kind == 'integer':
        if isinstance(value, bool) or not isinstance(value, int) or (schema.get('enum') and value not in schema['enum']):
            raise ValueError(path+' must be an allowed integer')
    elif kind == 'number':
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(path+' must be a number')


def _box(value, path, allow_empty):
    if allow_empty and value == []:
        return
    if not story_state.valid_box(value):
        raise ValueError(path+' must be [left, top, right, bottom] as fractions of the full frame, '
                         'with left < right and top < bottom')


def _text(value, path, minimum):
    if len(str(value or '').strip()) < minimum:
        raise ValueError(f'{path} needs at least {minimum} characters of concrete description')


FILLER = ('电影感', '油画质感', 'cinematic', 'painterly', '电影级', '史诗感')


def _reject_filler(value, path):
    lowered = str(value or '')
    hit = [word for word in FILLER if word.lower() in lowered.lower()]
    if hit:
        raise ValueError(f'{path} bans empty art-direction filler such as {"/".join(hit)}; '
                         'write short concrete Chinese: place, conflict, gaze, prop')


def contract_from(output):
    return {'version': 1, 'facts': output['facts'],
            'shots': [{'shot': f'shot-{i:03}', 'constraints': shot['constraints']} for i, shot in enumerate(output['shots'])]}


def check_not_weaker(previous, contract):
    """An amendment may add facts and rules or tighten them, never remove or widen them."""
    new_facts = {f['id']: f for f in contract['facts']}
    if any(new_facts.get(f['id']) != f for f in previous['facts']):
        raise ValueError('Existing fact definitions cannot be changed or removed')
    new_rules = {r['shot']: {c['fact']: c for c in r['constraints']} for r in contract['shots']}
    for row in previous['shots']:
        for rule in row['constraints']:
            replacement = new_rules.get(row['shot'], {}).get(rule['fact'])
            if not replacement or not set(replacement['allowed']) <= set(rule['allowed']):
                raise ValueError(f'{row["shot"]}: the existing {rule["fact"]} rule was removed or widened')
            if rule['presence'] != 'optional' and replacement['presence'] != rule['presence']:
                raise ValueError(f'{row["shot"]}: the existing {rule["fact"]} presence was weakened')
            if rule['precision'] == 'fine' and replacement['precision'] != 'fine':
                raise ValueError(f'{row["shot"]}: the existing {rule["fact"]} precision was weakened')


def check_contract(contract, narration, shot_count, previous=None):
    """Every shot states every fact, so an audit cannot keep finding one unstated shot at a time."""
    for fact in contract['facts']:
        if not FACT_ID.match(fact['id']):
            raise ValueError(f'fact id {fact["id"]!r} must be lowercase ASCII such as "umbrella" or "scarf.owner"')
        if not fact['values']:
            raise ValueError(f'fact {fact["id"]} needs at least one value; for whether someone is on screen use one '
                             'value such as "shown" and express appearance with each rule\'s presence')
        if {'present', 'absent'} & set(fact['values']):
            raise ValueError(f'fact {fact["id"]}: do not use "present"/"absent" as values; whether it appears is the '
                             'rule\'s presence (required / optional / absent)')
        bad = [v for v in fact['values'] if not TOKEN.match(v)]
        if bad:
            raise ValueError(f'fact {fact["id"]} values must be short lowercase snake_case such as "open"; not: {bad}')
    story_state.validate({'narration': narration, 'state_contract': contract,
                          'shots': [{'id': f'shot-{i:03}'} for i in range(shot_count)]})
    facts = [f['id'] for f in contract['facts']]
    for row in contract['shots']:
        missing = [f for f in facts if f not in {rule['fact'] for rule in row['constraints']}]
        if missing:
            raise ValueError(f'{row["shot"]} has no rule for {", ".join(missing)}. Every shot must state every fact; '
                             'where it truly does not matter, use presence "optional" with every value allowed')
    if previous is not None:
        check_not_weaker(previous, contract)


def story_plan(output, context):
    from harness import visual_contract
    visual_contract.validate_design(output)
    narration = context['narration']
    title = output['title'].strip()
    if not 1 <= len(title) <= TITLE_LIMIT:
        raise ValueError(f'title must be 1-{TITLE_LIMIT} characters so it fits the opening card')
    _text(output['style'], 'style', 4)
    _reject_filler(output['style'], 'style')
    shots = output['shots']
    if not 2 <= len(shots) <= 40:
        raise ValueError('Plan 2 to 40 shots')
    if media.normalize(''.join(shot['text'] for shot in shots)) != media.normalize(narration):
        raise ValueError('shots[].text joined in order must equal the submitted narration exactly; '
                         'only punctuation and spacing may differ')
    characters = output['characters']
    if len(characters) > MAX_CHARACTERS:
        raise ValueError(f'Keep the cast to at most {MAX_CHARACTERS} characters')
    ids = [c['id'] for c in characters]
    if len(set(ids)) != len(ids) or not all(CHARACTER_ID.match(i) for i in ids):
        raise ValueError('characters[].id must be unique lowercase ASCII such as "sister" or "lin_xia"')
    for index, character in enumerate(characters):
        _text(character['description'], f'characters[{index}].description', 12)
    used = set()
    for index, shot in enumerate(shots):
        size = len(media.normalize(shot['text']))
        if not SHOT_TEXT[0] <= size <= SHOT_TEXT[1]:
            raise ValueError(f'shots[{index}].text has {size} characters; keep each shot between '
                             f'{SHOT_TEXT[0]} and {SHOT_TEXT[1]} so a still is not held too long')
        _text(shot['visual_prompt'], f'shots[{index}].visual_prompt', 8)
        _reject_filler(shot['visual_prompt'], f'shots[{index}].visual_prompt')
        _text(shot['expectation'], f'shots[{index}].expectation', 4)
        unknown = set(shot['characters']) - set(ids)
        if unknown:
            raise ValueError(f'shots[{index}].characters uses undefined ids: '+', '.join(sorted(unknown)))
        used.update(shot['characters'])
        camera = shot['camera']
        if len(camera['zoom']) != 2 or not all(1 <= v <= 1.3 for v in camera['zoom']):
            raise ValueError(f'shots[{index}].camera.zoom must be two numbers between 1.0 and 1.3')
        if len(camera['focus']) != 2 or not all(.2 <= v <= .8 for v in camera['focus']):
            raise ValueError(f'shots[{index}].camera.focus must be two numbers between 0.2 and 0.8')
    if set(ids) - used:
        raise ValueError('Every character must appear in at least one shot: '+', '.join(sorted(set(ids)-used)))
    check_contract(contract_from(output), narration, len(shots))


def contract_fix(output, context):
    check_contract(output, context['narration'], context['shot_count'], previous=context['previous'])


def audit(output, context):
    issues = [str(i).strip() for i in output['issues']]
    if output['status'] == 'passed' and issues:
        raise ValueError('A passed audit cannot list issues; return failed with the issues instead')
    if output['status'] != 'passed' and (not issues or any(len(i) < 8 for i in issues)):
        raise ValueError('A failed or uncertain audit must name each concrete issue')


def state_facts(output, context):
    from harness.review_policy import validate_visibility
    expected, vocabulary = context['expected'], context['vocabulary']
    for row in output['observations']: validate_visibility(row)
    rows = output['observations']
    if any(row['visibility'] in {'absent', 'unclear'} and row.get('value') for row in rows):
        raise ValueError('Absent/unclear observations cannot guess a state value')
    if [row['id'] for row in rows] != expected:
        raise ValueError('observations must list exactly these ids, once each, in this order: '+', '.join(expected))
    for row in rows:
        if row['visibility'] == 'visible':
            if row['value'] not in vocabulary[row['id']]:
                raise ValueError(f'{row["id"]}: when visible, value must be one of {vocabulary[row["id"]]}; '
                                 'use visibility "unclear" if none of them fits what you see')
            _box(row['bbox'], row['id']+'.bbox', allow_empty=False)
        else:
            _box(row['bbox'], row['id']+'.bbox', allow_empty=True)


def visual(output, context):
    expected = context['expected']
    ids = [row['id'] for row in output['observations']]
    if sorted(ids) != sorted(expected):
        raise ValueError('observations must cover each of these ids exactly once: '+', '.join(expected))
    for row in output['observations']:
        _text(row['defect'], row['id']+'.defect', 8)
        _box(row['bbox'], row['id']+'.bbox', allow_empty=True)
        if row['status'] == 'failed':
            _text(row['repair'], row['id']+'.repair', 4)
            if row['category'] not in {'image', 'caption', 'camera', 'story_timing'}:
                raise ValueError(row['id']+'.category must say what to repair: image, caption, camera or story_timing')


def identity(output, context):
    expected = context['expected']
    ids = [row['id'] for row in output['observations']]
    if sorted(ids) != sorted(expected):
        raise ValueError('observations must cover each of these ids exactly once: '+', '.join(expected))
    for row in output['observations']:
        _text(row['evidence'], row['id']+'.evidence', 8)


def preservation(output, context):
    _text(output['reason'], 'reason', 8)


def shot_resplit(output, context):
    """Return the source-shot mapping; resplitting cannot relax an audited contract."""
    shots, original = output['shots'], context['original_texts']
    overlong = set(context['overlong'])
    previous = context.get('original_plan')
    normalize = (lambda text: text) if previous is not None else media.normalize
    if normalize(''.join(s['text'] for s in shots)) != normalize(context['narration']):
        raise ValueError('resplit shots must keep the narration exactly')
    cursor, mapping = 0, []
    for index, text in enumerate(original):
        begin, parts = cursor, []
        while cursor < len(shots) and normalize(''.join(parts)) != normalize(text):
            parts.append(shots[cursor]['text'])
            cursor += 1
            if not normalize(text).startswith(normalize(''.join(parts))):
                raise ValueError(f'shot {index} is not a continuous exact partition')
        if normalize(''.join(parts)) != normalize(text):
            raise ValueError(f'shot {index} lost or duplicated words')
        if index not in overlong and (len(parts) != 1 or (previous is not None and shots[begin] != previous['shots'][index])):
            raise ValueError(f'shot {index} was not overlong and must stay unchanged')
        if index in overlong and not 2 <= len(parts) <= 8:
            raise ValueError(f'overlong shot {index} needs two to eight shorter shots')
        mapping.extend([index] * len(parts))
    if cursor != len(shots):
        raise ValueError('resplit has shots outside the original narration')
    if previous is not None:
        for key in ('title', 'style', 'characters', 'facts'):
            if output.get(key) != previous[key]:
                raise ValueError('resplit cannot change '+key)
        remapped_design = [dict(d, shots=[i for i, source in enumerate(mapping) if source in d['shots']])
                           for d in previous.get('design_attributes', [])]
        if output.get('design_attributes', []) != remapped_design:
            raise ValueError('resplit must preserve design attributes and remap their shot coverage')
        story_plan(output, {'narration': context['narration']})
        mapped = {'version': 1, 'facts': previous['facts'], 'shots': [
            {'shot': f'shot-{index:03}', 'constraints': previous['shots'][source]['constraints']}
            for index, source in enumerate(mapping)]}
        check_not_weaker(mapped, contract_from(output))
    return mapping


VALIDATORS = {'story_plan': story_plan, 'audit': audit, 'contract_fix': contract_fix, 'state_facts': state_facts,
              'visual': visual, 'identity': identity, 'preservation': preservation, 'shot_resplit': shot_resplit}


def validate(kind, schema, output, context):
    if schema:
        check_schema(schema, output)
    if kind:
        VALIDATORS[kind](output, context or {})


def image_digest(path):
    from harness.store import digest
    return digest(path)


def check_image(path):
    """Reject images the renderer would badly crop or that carry no picture."""
    with Image.open(path) as image:
        image.verify()
    with Image.open(path) as image:
        width, height = image.size
        if not .52 <= width/height <= .60:
            raise ValueError(f'Image is {width}x{height}; generate a vertical 9:16 image (width/height near 0.56)')
        if min(width, height) < 512:
            raise ValueError(f'Image is {width}x{height}; the short side must be at least 512 pixels')
        if ImageStat.Stat(image.convert('L').resize((72, 128))).stddev[0] < 6:
            raise ValueError('Image looks blank or flat; generate the described scene')
