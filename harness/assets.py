"""Durable requests that the producing agent fulfils: images it draws and observations it makes."""
import json
import time
import uuid

from harness import judgments
from harness.store import Conflict, canonical


REVIEW_VALIDATORS = frozenset({'visual', 'state_facts', 'identity'})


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
        db.execute('''CREATE TABLE IF NOT EXISTS asset_routes(
            request_id TEXT PRIMARY KEY REFERENCES asset_requests(id), metadata TEXT NOT NULL)''')


def _reserve(store, job, epoch, key, value, routing=None):
    initialize(store)
    encoded = canonical(value)
    with store.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        store.check(db, job, epoch)
        row = db.execute('SELECT * FROM asset_requests WHERE job=? AND key=?', (job, key)).fetchone()
        if row:
            if row['request'] != encoded:
                raise Conflict('External asset request identity changed: '+key)
            route = db.execute('SELECT metadata FROM asset_routes WHERE request_id=?', (row['id'],)).fetchone()
            if route and route['metadata'] != canonical(routing or {}):
                raise Conflict('Request routing identity changed: '+key)
            if row['receipt']:
                receipt = store.read_json(row['receipt'])
                if value.get('kind') == 'judgment':
                    return receipt['output']
                store.path(receipt['image_hash'])
                return receipt
            ident = row['id']
        else:
            ident = uuid.uuid4().hex
            db.execute('INSERT INTO asset_requests(id, job, key, request, receipt) VALUES(?,?,?,?,NULL)',
                       (ident, job, key, encoded))
            if routing is not None:
                db.execute('INSERT INTO asset_routes(request_id,metadata) VALUES(?,?)', (ident, canonical(routing)))
            store.event(db, job, 'asset_requested', {'request': ident})
    raise AssetPending(ident)


def request(store, job, epoch, key, prompt, images):
    return _reserve(store, job, epoch, key,
                    {'prompt': prompt, 'references': [store.put(p) for p in images], 'kind': 'image'},
                    {'family': 'image', 'stage': 'generation', 'scope': job, 'targets': {}})


def request_judgment(store, job, epoch, key, prompt, schema, images, validator=None, context=None, routing=None):
    """Schedule immutable observations; routing is not part of the model's JSON or prompt."""
    value = {'prompt': prompt, 'schema': schema, 'references': [store.put(p) for p in images], 'kind': 'judgment'}
    if validator:
        value.update(validator=validator, context=context or {})
    metadata = dict(routing or {})
    metadata['family'] = validator if validator in REVIEW_VALIDATORS else 'controller'
    metadata.setdefault('scope', job)
    metadata.setdefault('stage', 'overview')
    metadata.setdefault('targets', {})
    return _reserve(store, job, epoch, key, value, metadata)


def with_origin(store, job, key, output):
    """Attach controller-owned provenance AFTER schema validation, never from model claims."""
    with store.connection() as db:
        store._dispatch_column(db)
        row = db.execute('SELECT a.*, r.metadata FROM asset_requests a LEFT JOIN asset_routes r '
                         'ON r.request_id=a.id WHERE a.job=? AND a.key=?', (job, key)).fetchone()
    if row is None or not row['receipt'] or not row['metadata']:
        return output
    route = json.loads(row['metadata'])
    if route.get('family') not in REVIEW_VALIDATORS:
        return output
    result = dict(output)
    result['observations'] = []
    for item in output.get('observations', []):
        target = route.get('targets', {}).get(item['id'], {})
        provenance = {'request_id': row['id'], 'observation_id': item['id'], 'receipt_hash': row['receipt'],
                      'client_id': row['dispatch_client'] or 'local', 'generation': row['dispatch_generation'] or 0,
                      'scope': route['scope'], 'stage': route['stage'],
                      'refines': route.get('parents', []) if route['stage'] == 'native' else []}
        result['observations'].append(dict(item, **target, scope=route['scope'], provenance=provenance))
    return result


def verify_origin(store, origin, *, db=None):
    """Read the accepted receipt and validate its controller-owned provenance."""
    if db is None:
        with store.connection() as connection:
            return verify_origin(store, origin, db=connection)
    if not isinstance(origin, dict):
        raise Conflict('Missing observation provenance')
    row = db.execute('SELECT a.*, r.metadata FROM asset_requests a JOIN asset_routes r ON r.request_id=a.id WHERE a.id=?',
                     (origin.get('request_id'),)).fetchone()
    if row is None or not row['receipt']:
        raise Conflict('Observation is not an accepted ledger receipt')
    route = json.loads(row['metadata'])
    ident = origin.get('observation_id')
    expected = {'request_id': row['id'], 'observation_id': ident, 'receipt_hash': row['receipt'],
                'client_id': row['dispatch_client'] or 'local', 'generation': row['dispatch_generation'] or 0,
                'scope': route['scope'], 'stage': route['stage'],
                'refines': route.get('parents', []) if route['stage'] == 'native' else []}
    if origin != expected or route.get('family') not in REVIEW_VALIDATORS:
        raise Conflict('Observation provenance differs from the ledger')
    raw = store.read_json(row['receipt'])['output'].get('observations', [])
    matches = [o for o in raw if o.get('id') == ident]
    target = route.get('targets', {}).get(ident)
    if len(matches) != 1 or not target or not target.get('source_hash'):
        raise Conflict('Missing exact observation target in the accepted receipt')
    return {'raw': matches[0], 'target': target, 'route': route, 'job': row['job']}


def bind_dispute_record(store, observation, report, verified):
    """Validate original receipts and the separately authorized confirmation."""
    from harness import inspection, story_state
    dispute = observation['dispute']
    base = {k: dispute[k] for k in ('scope', 'source_hash', 'fact', 'sources', 'targets', 'participants')}
    if dispute['id'] != story_state.key(dict(base, status='uncertain')) or observation['id'] not in dispute['targets']:
        raise Conflict('Dispute identity or coverage changed')
    if observation.get('source_hash') != dispute['source_hash'] or observation.get('fact') != dispute['fact']:
        raise Conflict('Dispute target hash/fact mismatch')
    sources = [verified(p, dispute['source_hash'], dispute['fact']) for p in dispute['sources']]
    participants = sorted({p['client_id'] for p in dispute['sources']})
    if participants != dispute['participants']:
        raise Conflict('Dispute participants changed')
    facts = [dict(s['raw'], **s['target'], scope=dispute['scope'], provenance=p)
             for s, p in zip(sources, dispute['sources'])]
    if not inspection.resolve_disputed_observations(facts):
        raise Conflict('Sources are not a genuine comparable fact dispute')
    confirmation = dispute.get('confirmation')
    if confirmation:
        resolved = verified(confirmation, dispute['source_hash'], dispute['fact'])
        route = resolved['route']
        if (confirmation['client_id'] in participants or route.get('stage') != 'dispute' or
                route.get('dispute_id') != dispute['id'] or route.get('parents') != dispute['sources'] or
                not set(participants) <= set(route.get('exclude_clients', []))):
            raise Conflict('Dispute confirmation is not an independent authorized observation')
        raw = resolved['raw']
        definite = (raw.get('visibility') == 'visible' and raw.get('match') in {'same', 'different'}
                    if dispute['fact'].startswith('identity:') else raw.get('visibility') in {'visible', 'absent'})
        if dispute['status'] == 'resolved' and not definite:
            raise Conflict('Unreadable confirmation cannot resolve a dispute')
    elif dispute['status'] == 'resolved':
        raise Conflict('Dispute resolved without a confirmed receipt')
    if (dispute['status'] != 'resolved') != bool(observation.get('disputed')):
        raise Conflict('Dispute uncertainty was hidden')
    if observation.get('disputed') and (observation.get('status') == 'passed' or report.get('status') == 'passed'):
        raise Conflict('Unresolved disputes cannot pass')


def request_view(store, row, role='controller', *, new_image=False):
    """One projection used by every worker-facing read endpoint."""
    from harness import agent
    body = json.loads(row['request'])
    if role == 'review' and body.get('validator') not in REVIEW_VALIDATORS:
        return None
    if role == 'draw' and body.get('kind') != 'image':
        return None
    fields = ('kind', 'validator', 'prompt', 'schema', 'references')
    value = {key: body[key] for key in fields if key in body}
    if role == 'controller':
        value = dict(body)
    else:
        context = body.get('context') or {}
        value['context'] = {k: context[k] for k in ('expected', 'vocabulary') if k in context}
    value.update(id=row['id'], reference_paths=[str(store.path(h)) for h in body.get('references', [])],
                 generation=row.get('dispatch_generation', 0) or 0,
                 expires_at=row.get('dispatch_expires'), submit=f'POST assets/{row["id"]}/complete')
    value['how'] = agent.HOW['image'] if body['kind'] == 'image' else agent.HOW.get(body.get('validator'), agent.HOW['visual'])
    if body['kind'] == 'image' and row.get('dispatch_client'):
        value['reconcile_only'] = not new_image
        if not new_image:
            value['how'] = '图片已派发；此读取不授权再次生图。只查原调用并提交原结果。'
    if role == 'controller':
        value['job'] = row['job']
    return value


def owned_pending(store, client_id, role):
    initialize(store)
    with store.connection() as db:
        store._dispatch_column(db)
        rows = [dict(r) for r in db.execute('SELECT a.* FROM asset_requests a JOIN jobs j ON j.id=a.job '
                    "WHERE a.receipt IS NULL AND a.dispatch_client=? AND j.state IN ('RUNNING','WAITING_ASSET') ORDER BY a.rowid",
                    (client_id,))]
    return [view for r in rows if (view := request_view(store, r, role)) is not None]


def check_submission(store, ident, client=None, generation=None, *, db=None):
    if db is None:
        with store.connection() as connection:
            return check_submission(store, ident, client, generation, db=connection)
    store._dispatch_column(db)
    row = db.execute('SELECT a.*, j.state AS job_state FROM asset_requests a JOIN jobs j ON j.id=a.job WHERE a.id=?',
                     (ident,)).fetchone()
    if row is None:
        raise ValueError('Unknown asset request')
    if row['job_state'] == 'CANCELLED' or (not row['receipt'] and row['job_state'] not in {'QUEUED', 'RUNNING', 'WAITING_ASSET'}):
        raise Conflict('Cancelled or terminated task cannot accept assets')
    routing = db.execute('SELECT metadata FROM asset_routes WHERE request_id=?', (ident,)).fetchone()
    route = json.loads(routing['metadata']) if routing else {}
    if route.get('stage') == 'dispute':
        role = db.execute('SELECT role FROM clients WHERE id=?', (client,)).fetchone()
        if not role or role['role'] != 'review' or client in route.get('exclude_clients', []):
            raise Conflict('A dispute requires a different registered review client')
    if generation is not None and (isinstance(generation, bool) or not isinstance(generation, int)):
        raise Conflict('Dispatch generation must be an integer')
    assigned = row['dispatch_client']
    if assigned:
        if client != assigned:
            raise Conflict('This request belongs to another client')
        current = row['dispatch_generation'] or 0
        registered = db.execute('SELECT 1 FROM clients WHERE id=?', (client,)).fetchone()
        if (generation is None and (current != 0 or registered)) or (generation is not None and generation != current):
            raise Conflict('Stale or missing dispatch generation; answer the current GET next request')
    elif client is not None:
        raise Conflict('Request not claimed; call GET next first')
    if (assigned and not row['receipt'] and row['dispatch_expires'] is not None
            and row['dispatch_expires'] < time.time() and json.loads(row['request'])['kind'] == 'judgment'):
        raise Conflict('Observation lease expired; renew through GET next before submitting')
    return row


def pending(store):
    initialize(store)
    with store.connection() as db:
        rows = list(db.execute('''SELECT a.*, j.request_key FROM asset_requests a JOIN jobs j ON j.id=a.job
                                  WHERE a.receipt IS NULL AND j.state IN ('RUNNING','WAITING_ASSET') ORDER BY a.rowid'''))
    result = []
    for row in rows:
        value = json.loads(row['request'])
        value['reference_paths'] = [str(store.root/'blobs'/sha) for sha in value.get('references', [])]
        result.append(dict(id=row['id'], job=row['job'], task_key=row['request_key'], **value))
    return result


def _commit(store, ident, receipt, event, client=None, generation=None):
    sha = store.put_json(receipt)
    with store.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        row = check_submission(store, ident, client, generation, db=db)
        if row['receipt']:
            if row['receipt'] != sha:
                raise Conflict(_answered_message(store, ident))
            return
        db.execute('UPDATE asset_requests SET receipt=? WHERE id=? AND receipt IS NULL', (sha, ident))
        if not db.execute('SELECT 1 FROM asset_requests WHERE job=? AND receipt IS NULL', (row['job'],)).fetchone():
            db.execute("UPDATE jobs SET state='QUEUED',error=NULL WHERE id=? AND state='WAITING_ASSET'", (row['job'],))
        store.event(db, row['job'], event, {'request': ident, 'receipt': sha,
                                          'client': client or 'local', 'generation': generation or 0})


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


def submit(store, ident, body, client=None, generation=None):
    """Route an HTTP body to the right kind of answer, with a message an agent can act on."""
    check_submission(store, ident, client, generation)
    kind = _spec(store, ident).get('kind')
    if kind == 'judgment':
        if 'output' not in body:
            raise ValueError('This is a judgment request: send {"output": {...}} with your answer object inside "output".')
        return complete_judgment(store, ident, body['output'], client=client, generation=generation)
    if 'path' not in body or 'tool' not in body:
        raise ValueError('This is an image request: send {"path": "/absolute/image.png", "tool": "<your real tool name>", '
                         '"model": null}.')
    return complete(store, ident, body['path'], body['tool'], body.get('model'), client=client, generation=generation)


def submission_source(store, client, generation):
    role = store.client_role(client) if client else None
    return {'submitted_by': client or 'local', 'registered_role': role,
            'credential_registered': role is not None, 'generation': generation,
            'observer_execution_identity': 'not_attested'}


def complete_judgment(store, ident, output, client=None, generation=None):
    """Store the agent's structured answer. The controller still decides pass or fail."""
    if not isinstance(output, dict):
        raise ValueError('Judgment output must be an object')
    check_submission(store, ident, client, generation)
    spec = _spec(store, ident)
    if spec.get('kind') != 'judgment':
        raise ValueError('This request needs an image, not a judgment')
    receipt = {'output': output, 'route': 'external-agent', 'quality': 'unreviewed'}
    if spec['_receipt']:
        # Resending the same answer is harmless; a different answer never replaces the first one.
        saved = store.read_json(spec['_receipt'])
        if canonical(saved['output']) == canonical(output):
            _commit(store, ident, saved, 'judgment_received', client, generation)
            return output
        raise Conflict(_answered_message(store, ident))
    judgments.validate(spec.get('validator'), spec.get('schema'), output, spec.get('context'))
    receipt['submission'] = submission_source(store, client, generation)
    _commit(store, ident, receipt, 'judgment_received', client=client, generation=generation)
    return output


def complete(store, ident, path, tool, model=None, client=None, generation=None):
    """An image receipt proves import/provenance, never visual approval."""
    check_submission(store, ident, client, generation)
    spec = _spec(store, ident)
    if spec.get('kind') == 'judgment':
        raise ValueError('This request needs a judgment object, not an image')
    if not isinstance(tool, str) or not tool.strip() or (model is not None and not isinstance(model, str)):
        raise ValueError('Actual tool name required; unknown model must be null')
    if spec['_receipt']:
        receipt = store.read_json(spec['_receipt'])
        if receipt.get('tool') == tool and receipt.get('model') == model and judgments.image_digest(path) == receipt.get('image_hash'):
            _commit(store, ident, receipt, 'asset_received', client, generation)
            return receipt
        raise Conflict(_answered_message(store, ident))
    judgments.check_image(path)
    image_hash = store.put(path)
    if image_hash in spec.get('references', []):
        raise ValueError('这是参考图，不是新的镜头图：提交的图像字节与请求参考图相同')
    receipt = {'image_hash': image_hash, 'tool': tool, 'model': model, 'route': 'external-agent', 'quality': 'unreviewed',
               'submission': submission_source(store, client, generation)}
    _commit(store, ident, receipt, 'asset_received', client=client, generation=generation)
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


def observation_lineage(store, candidate, db):
    owner = db.execute('SELECT job FROM candidates WHERE hash=?', (candidate,)).fetchone()
    jobs = set()
    job = owner['job'] if owner else None
    while job and job not in jobs:
        jobs.add(job)
        spec = json.loads(db.execute('SELECT spec FROM jobs WHERE id=?', (job,)).fetchone()['spec'])
        if not spec.get('revision'):
            break
        parent = store.read_json(spec['revision'])['parent']
        row = db.execute('SELECT job FROM candidates WHERE hash=?', (parent,)).fetchone()
        job = row['job'] if row else None
    return jobs


def bind_observations(store, report, *, db):
    """Use the same provenance checks for preview and formal release."""
    from harness import inspection
    rows = report.get('observations', [])
    allowed_jobs = observation_lineage(store, report.get('subject'), db)
    def verified(origin, source=None, fact=None):
        value = verify_origin(store, origin, db=db)
        if value['job'] not in allowed_jobs:
            raise Conflict('Observation belongs to another story lineage')
        if source is not None and value['target']['source_hash'] != source:
            raise Conflict('Observation source does not match routed frame hash')
        if fact is not None and value['target'].get('fact') != fact:
            raise Conflict('Observation fact does not match routed target')
        return value
    for row in rows:
        origin, dispute = row.get('provenance'), row.get('dispute')
        if origin:
            value = verified(origin, row.get('source_hash'), row.get('fact'))
            for key in ('visibility', 'value', 'match', 'defect', 'repair', 'bbox', 'evidence'):
                if key in value['raw'] and row.get(key) != value['raw'][key]:
                    raise Conflict('Reported facts differ from accepted observation bytes')
            if value['route']['stage'] == 'dispute' and not dispute:
                raise Conflict('Dispute confirmation lost its decision binding')
        if row.get('disputed') and not dispute:
            raise Conflict('Unresolved dispute has no source records')
        if dispute:
            bind_dispute_record(store, row, report, verified)
    for conflict in inspection.resolve_disputed_observations(rows):
        if any(not o.get('disputed') for o in rows if o['id'] in conflict['targets']):
            raise Conflict('Conflicting observations were not resolved before evidence sealing')
