"""Durable requests for image tools owned by an external agent."""
import json
import uuid

from PIL import Image

from harness.store import Conflict, canonical


class AssetPending(RuntimeError):
    """A production attempt can resume after an agent supplies this asset."""


def initialize(store):
    with store.connection() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS asset_requests(
            id TEXT PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id), key TEXT NOT NULL,
            request TEXT NOT NULL, receipt TEXT, UNIQUE(job,key))''')


def _reserve(store, job, epoch, key, value):
    initialize(store)
    encoded = canonical(value)
    with store.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        store.check(db, job, epoch)
        row = db.execute('SELECT * FROM asset_requests WHERE job=? AND key=?', (job, key)).fetchone()
        if row:
            if row['request'] != encoded:
                raise Conflict('External asset request identity changed')
            if row['receipt']:
                receipt = store.read_json(row['receipt'])
                if value.get('kind') == 'judgment':
                    return receipt['output']
                store.path(receipt['image_hash'])
                return receipt
            ident = row['id']
        else:
            ident = uuid.uuid4().hex
            db.execute('INSERT INTO asset_requests VALUES(?,?,?,?,NULL)', (ident, job, key, encoded))
            store.event(db, job, 'asset_requested', {'request': ident})
    raise AssetPending(ident)


def request(store, job, epoch, key, prompt, images):
    return _reserve(store, job, epoch, key, {'prompt': prompt, 'references': [store.put(p) for p in images], 'kind': 'image'})


def request_judgment(store, job, epoch, key, prompt, schema, images):
    """The producing agent must answer from the attached frames. This is not approval."""
    return _reserve(store, job, epoch, key, {'prompt': prompt, 'schema': schema,
                                            'references': [store.put(p) for p in images], 'kind': 'judgment'})


def validate_json(schema, value, path='output'):
    if not isinstance(schema, dict):
        raise ValueError('Judgment schema missing')
    kind = schema.get('type')
    if kind == 'object':
        if not isinstance(value, dict):
            raise ValueError(path+' must be an object')
        properties = schema.get('properties') or {}
        for key in schema.get('required') or []:
            if key not in value:
                raise ValueError(path+'.'+key+' required')
        if schema.get('additionalProperties') is False and set(value)-set(properties):
            raise ValueError(path+' has fields outside the schema')
        for key, child in properties.items():
            if key in value:
                validate_json(child, value[key], path+'.'+key)
    elif kind == 'array':
        if not isinstance(value, list):
            raise ValueError(path+' must be an array')
        item = schema.get('items')
        if isinstance(item, dict):
            for index, child in enumerate(value):
                validate_json(item, child, f'{path}[{index}]')
    elif kind == 'string':
        if not isinstance(value, str) or (schema.get('enum') and value not in schema['enum']):
            raise ValueError(path+' is not an allowed string')
    elif kind == 'integer':
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(path+' is not an integer')
    elif kind == 'number':
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(path+' is not a number')
    elif kind == 'boolean':
        if not isinstance(value, bool):
            raise ValueError(path+' is not a boolean')


def _reject_blank_visual_pass(output):
    if output.get('status') == 'passed' and output.get('issues'):
        raise ValueError('A passed audit cannot also list issues')
    for item in output.get('observations') or []:
        if item.get('status') == 'passed' and len(str(item.get('defect') or '').strip()) < 8:
            raise ValueError('A passed frame observation must describe what is actually visible')


def pending(store):
    initialize(store)
    with store.connection() as db:
        rows = list(db.execute('SELECT a.* FROM asset_requests a JOIN jobs j ON j.id=a.job WHERE receipt IS NULL AND j.state != \'CANCELLED\''))
    return [dict(id=r['id'], job=r['job'], **json.loads(r['request'])) for r in rows]


def complete_judgment(store, ident, output):
    """Store the agent's structured answer. The controller still decides pass or fail."""
    if not isinstance(output, dict):
        raise ValueError('Judgment output must be an object')
    initialize(store)
    with store.connection() as db:
        row = db.execute('SELECT * FROM asset_requests WHERE id=?', (ident,)).fetchone()
    if not row:
        raise ValueError('Unknown asset request')
    spec = json.loads(row['request'])
    if spec.get('kind') != 'judgment':
        raise ValueError('This request needs an image, not a judgment')
    if spec.get('schema'):
        validate_json(spec['schema'], output)
    _reject_blank_visual_pass(output)
    receipt = {'output': output, 'route': 'external-agent', 'quality': 'unreviewed'}
    sha = store.put_json(receipt)
    with store.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT * FROM asset_requests WHERE id=?', (ident,)).fetchone()
        state = db.execute('SELECT state FROM jobs WHERE id=?', (row['job'],)).fetchone()['state']
        if state == 'CANCELLED':
            raise Conflict('Cancelled task cannot accept assets')
        if row['receipt'] and row['receipt'] != sha:
            raise Conflict('Asset request already completed with different receipt')
        db.execute('UPDATE asset_requests SET receipt=? WHERE id=?', (sha, ident))
        db.execute("UPDATE jobs SET state='QUEUED',error=NULL WHERE id=? AND state='WAITING_ASSET'", (row['job'],))
        store.event(db, row['job'], 'judgment_received', {'request': ident, 'receipt': sha})
    return output


def complete(store, ident, path, tool, model=None):
    """An image receipt proves import/provenance, never visual approval."""
    initialize(store)
    with store.connection() as db:
        row = db.execute('SELECT request FROM asset_requests WHERE id=?', (ident,)).fetchone()
    if row and json.loads(row['request']).get('kind') == 'judgment':
        raise ValueError('This request needs a judgment object, not an image')
    if not isinstance(tool, str) or not tool.strip() or (model is not None and not isinstance(model, str)):
        raise ValueError('Actual tool name required; unknown model must be null')
    with Image.open(path) as image:
        image.verify()
    receipt = {'image_hash': store.put(path), 'tool': tool, 'model': model, 'route': 'external-agent', 'quality': 'unreviewed'}
    sha = store.put_json(receipt)
    with store.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT * FROM asset_requests WHERE id=?', (ident,)).fetchone()
        if not row:
            raise ValueError('Unknown asset request')
        state = db.execute('SELECT state FROM jobs WHERE id=?', (row['job'],)).fetchone()['state']
        if state == 'CANCELLED':
            raise Conflict('Cancelled task cannot accept assets')
        if row['receipt'] and row['receipt'] != sha:
            raise Conflict('Asset request already completed with different receipt')
        db.execute('UPDATE asset_requests SET receipt=? WHERE id=?', (sha, ident))
        db.execute("UPDATE jobs SET state='QUEUED',error=NULL WHERE id=? AND state='WAITING_ASSET'", (row['job'],))
        store.event(db, row['job'], 'asset_received', {'request': ident, 'receipt': sha})
    return receipt


def wait(store, job, epoch):
    """Commit waiting or immediate requeue in the same transaction as receipt lookup."""
    with store.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        store.check(db, job, epoch)
        pending = db.execute('SELECT 1 FROM asset_requests WHERE job=? AND receipt IS NULL', (job,)).fetchone()
        state = 'WAITING_ASSET' if pending else 'QUEUED'
        db.execute('UPDATE jobs SET state=?,error=NULL WHERE id=?', (state, job))
        store.event(db, job, state)
    return state
