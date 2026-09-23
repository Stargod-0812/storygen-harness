"""Durable requests that the producing agent fulfils: images it draws and observations it makes."""
import json
import time
import uuid

from harness import judgments
from harness.store import Conflict, canonical


class AssetPending(RuntimeError):
    """A production attempt can resume after the agent answers every listed request."""

    def __init__(self, ids):
        self.ids = [ids] if isinstance(ids, str) else list(ids)
        super().__init__(','.join(self.ids))


def gather(thunks):
    """Issue every independent request of one round before waiting on any of them."""
    results, waiting = [], []
    for thunk in thunks:
        try:
            results.append(thunk())
        except AssetPending as exc:
            waiting.extend(exc.ids)
            results.append(None)
    if waiting:
        raise AssetPending(waiting)
    return results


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
                raise Conflict('External asset request identity changed: '+key)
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


def request_judgment(store, job, epoch, key, prompt, schema, images, validator=None, context=None):
    """The producing agent answers from the attached frames. An answer is evidence, not approval."""
    value = {'prompt': prompt, 'schema': schema, 'references': [store.put(p) for p in images], 'kind': 'judgment'}
    if validator:
        value.update(validator=validator, context=context or {})
    return _reserve(store, job, epoch, key, value)


def pending(store):
    initialize(store)
    with store.connection() as db:
        rows = list(db.execute('''SELECT a.*, j.request_key FROM asset_requests a JOIN jobs j ON j.id=a.job
                                  WHERE a.receipt IS NULL AND j.state != 'CANCELLED' ORDER BY a.rowid'''))
    result = []
    for row in rows:
        value = json.loads(row['request'])
        value['reference_paths'] = [str(store.root/'blobs'/sha) for sha in value.get('references', [])]
        result.append(dict(id=row['id'], job=row['job'], task_key=row['request_key'], **value))
    return result


def _commit(store, ident, receipt, event):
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
            raise Conflict(_answered_message(store, ident))
        db.execute('UPDATE asset_requests SET receipt=? WHERE id=?', (sha, ident))
        # Requeue once the whole round is answered; one worker run then consumes all of it.
        if not db.execute('SELECT 1 FROM asset_requests WHERE job=? AND receipt IS NULL', (row['job'],)).fetchone():
            db.execute("UPDATE jobs SET state='QUEUED',error=NULL WHERE id=? AND state='WAITING_ASSET'", (row['job'],))
        store.event(db, row['job'], event, {'request': ident, 'receipt': sha})


def _spec(store, ident):
    initialize(store)
    with store.connection() as db:
        row = db.execute('SELECT request, receipt FROM asset_requests WHERE id=?', (ident,)).fetchone()
    if not row:
        raise ValueError('Unknown asset request')
    return dict(json.loads(row['request']), _receipt=row['receipt'])


def _answered_message(store, ident):
    with store.connection() as db:
        row = db.execute("SELECT created FROM events WHERE event IN ('judgment_received','asset_received') AND data LIKE ? "
                         'ORDER BY seq LIMIT 1', ('%'+ident+'%',)).fetchone()
    when = time.strftime(' at %H:%M', time.localtime(row['created'])) if row else ''
    return (f'Request {ident} was already answered{when}. The ledger keeps that first answer, so there is nothing more '
            'to do for this request. Call GET next for the next step.')


def submit(store, ident, body):
    """Route an HTTP body to the right kind of answer, with a message an agent can act on."""
    kind = _spec(store, ident).get('kind')
    if kind == 'judgment':
        if set(body) != {'output'}:
            raise ValueError('This is a judgment request: send {"output": {...}} with your answer object inside "output".')
        return complete_judgment(store, ident, body['output'])
    if 'path' not in body or 'tool' not in body:
        raise ValueError('This is an image request: send {"path": "/absolute/image.png", "tool": "<your real tool name>", '
                         '"model": null}.')
    return complete(store, ident, body['path'], body['tool'], body.get('model'))


def complete_judgment(store, ident, output):
    """Store the agent's structured answer. The controller still decides pass or fail."""
    if not isinstance(output, dict):
        raise ValueError('Judgment output must be an object')
    spec = _spec(store, ident)
    if spec.get('kind') != 'judgment':
        raise ValueError('This request needs an image, not a judgment')
    receipt = {'output': output, 'route': 'external-agent', 'quality': 'unreviewed'}
    if spec['_receipt']:
        # Resending the same answer is harmless; a different answer never replaces the first one.
        if store.put_json(receipt) == spec['_receipt']:
            return output
        raise Conflict(_answered_message(store, ident))
    judgments.validate(spec.get('validator'), spec.get('schema'), output, spec.get('context'))
    _commit(store, ident, receipt, 'judgment_received')
    return output


def complete(store, ident, path, tool, model=None):
    """An image receipt proves import/provenance, never visual approval."""
    spec = _spec(store, ident)
    if spec.get('kind') == 'judgment':
        raise ValueError('This request needs a judgment object, not an image')
    if not isinstance(tool, str) or not tool.strip() or (model is not None and not isinstance(model, str)):
        raise ValueError('Actual tool name required; unknown model must be null')
    if spec['_receipt']:
        receipt = store.read_json(spec['_receipt'])
        if receipt.get('tool') == tool and receipt.get('model') == model and judgments.image_digest(path) == receipt.get('image_hash'):
            return receipt
        raise Conflict(_answered_message(store, ident))
    judgments.check_image(path)
    image_hash = store.put(path)
    if image_hash in spec.get('references', []):
        raise ValueError('这是参考图，不是新的镜头图：提交的图像字节与请求参考图相同')
    receipt = {'image_hash': image_hash, 'tool': tool, 'model': model, 'route': 'external-agent', 'quality': 'unreviewed'}
    _commit(store, ident, receipt, 'asset_received')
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
