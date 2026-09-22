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


def request(store, job, epoch, key, prompt, images):
    initialize(store)
    value = {'prompt': prompt, 'references': [store.put(p) for p in images], 'kind': 'image'}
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
                store.path(receipt['image_hash'])
                return receipt
            ident = row['id']
        else:
            ident = uuid.uuid4().hex
            db.execute('INSERT INTO asset_requests VALUES(?,?,?,?,NULL)', (ident, job, key, encoded))
            store.event(db, job, 'asset_requested', {'request': ident})
    raise AssetPending(ident)


def pending(store):
    initialize(store)
    with store.connection() as db:
        rows = list(db.execute('SELECT a.* FROM asset_requests a JOIN jobs j ON j.id=a.job WHERE receipt IS NULL AND j.state != \'CANCELLED\''))
    return [dict(id=r['id'], job=r['job'], **json.loads(r['request'])) for r in rows]


def complete(store, ident, path, tool, model=None):
    """An image receipt proves import/provenance, never visual approval."""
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
