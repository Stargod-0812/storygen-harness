"""Recover confirmed host outcomes from their exact durable attempt event stream."""
import json
from pathlib import Path

from harness.store import Conflict
from harness.host import ALLOWED_ITEMS


def reconcile(store, job):
    """Reconcile only locally proven completions; missing receipts stay unknown."""
    with store.connection() as db:
        row = db.execute('SELECT state FROM jobs WHERE id=?', (job,)).fetchone()
        if not row or row['state'] == 'RUNNING':
            raise Conflict('Reconcile only an inactive job')
        effects = [dict(r) for r in db.execute("SELECT * FROM effects WHERE job=? AND state='SUBMITTING'", (job,))]
    results = []
    for effect in effects:
        paths = list((store.root / 'attempts' / job).glob('*/host-' + effect['id'] + '/events.jsonl'))
        if len(paths) != 1:
            results.append({'effect': effect['id'], 'state': 'UNKNOWN', 'reason': 'No unique local event stream'})
            continue
        events = []
        for line in paths[0].read_text().splitlines():
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                break  # A truncated last record is not completion evidence.
        completed = [e for e in events if e.get('method') == 'turn/completed' and e['params']['turn']['status'] == 'completed']
        if len(completed) != 1:
            results.append({'effect': effect['id'], 'state': 'UNKNOWN', 'reason': 'No successful turn receipt'})
            continue
        items = [e['params']['item'] for e in events if e.get('method') == 'item/completed']
        if any(item.get('type') not in ALLOWED_ITEMS for item in items):
            results.append({'effect': effect['id'], 'state': 'UNKNOWN', 'reason': 'Unauthorized tool in receipt'})
            continue
        if effect['key'].startswith(('image-', 'repair-image-')):
            images = [i for i in items if i.get('type') == 'imageGeneration' and i.get('savedPath')]
            if len(images) != 1 or not Path(images[0]['savedPath']).is_file():
                results.append({'effect': effect['id'], 'state': 'UNKNOWN', 'reason': 'No unique native image artifact'})
                continue
            image = images[0]
            output = {'path': image['savedPath'], 'native_item': image['id'], 'image_hash': store.put(image['savedPath'])}
        else:
            texts = [i['text'] for i in items if i.get('type') == 'agentMessage']
            if not texts:
                continue
            output = json.loads(texts[-1])
        receipt = {'output': output, 'events': store.put(paths[0]), 'reconciled': True,
                   'transport': 'codex-app-server', 'thread_id': completed[0]['params']['threadId'], 'monetary_cost': None}
        sha = store.put_json(receipt)
        with store.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT state FROM jobs WHERE id=?', (job,)).fetchone()['state'] == 'RUNNING':
                raise Conflict('Job restarted during reconciliation')
            changed = db.execute("UPDATE effects SET state='CONFIRMED',receipt=? WHERE id=? AND state='SUBMITTING'",
                                 (sha, effect['id'])).rowcount
            if changed:
                store.event(db, job, 'effect_reconciled', {'effect': effect['id'], 'receipt': sha})
        results.append({'effect': effect['id'], 'state': 'CONFIRMED', 'receipt': sha})
    return results
