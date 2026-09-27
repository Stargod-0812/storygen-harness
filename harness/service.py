"""Single-Mac production service. Agents use HTTP; workers own durable execution."""
import argparse
import copy
import fcntl
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import sys
import threading
import time
import traceback
from urllib.parse import urlparse

from harness import agent, assets, creative, delivery, diagnostics, judgments, media, process, repair, story_state
from harness.pipeline import DEFAULT_SECONDS, Pipeline
from harness.store import Conflict, Store, canonical, digest


class Production:
    """Stable agent-facing operations, independent of any chat history."""

    def __init__(self, root):
        self.store = Store(root)
        assets.initialize(self.store)

    def snapshot(self, plan):
        plan = copy.deepcopy(plan)
        media.validate(plan)
        for shot in plan['shots']:
            shot['path'] = self.store.put(shot['path'])
        for key in ('audio', 'music'):
            if plan.get(key):
                plan[key] = self.store.put(plan[key])
        for character in plan.get('characters', []):
            character['reference'] = self.store.put(character['reference'])
        return self.store.put_json(plan)

    def submit(self, value, client_id='local', *, _revision=False):
        client_id = client_id or 'local'
        if self.store.client_role(client_id) in {'draw', 'review'}:
            raise Conflict('Workers cannot submit or revise stories')
        if (value.get('parent') or value.get('changes')) and not _revision:
            raise Conflict('Submit revisions through candidates/{id}/revise; parent/changes cannot bypass validation')
        allowed = {'key', 'kind', 'story', 'plan', 'video', 'authored', 'max_host_turns', 'goal', 'image_mode',
                   'observer_mode', 'checks', 'parent', 'changes', 'seconds', 'creative', 'experiment'}
        if set(value) - allowed:
            raise ValueError('Unsupported submission fields')
        if value.get('goal', 'preview') not in {'preview', 'release'} or value.get('checks', 'full') not in {'full', 'technical'}:
            raise ValueError('Unsupported production goal/check profile')
        if value.get('image_mode', 'external') not in {'builtin', 'external'}:
            raise ValueError('Unsupported image adapter')
        if value.get('observer_mode', 'agent') not in {'agent', 'builtin'}:
            raise ValueError('Unsupported observer')
        budget = value.get('max_host_turns', 100)
        if value.get('observer_mode', 'agent') != 'agent' and (not isinstance(budget, int) or isinstance(budget, bool) or budget < 1):
            raise ValueError('Positive host-turn budget required')
        seconds = value.get('seconds', list(DEFAULT_SECONDS))
        if (not isinstance(seconds, list) or len(seconds) != 2 or not all(isinstance(s, (int, float)) and not isinstance(s, bool) for s in seconds)
                or not 10 <= seconds[0] < seconds[1] <= 300):
            raise ValueError('seconds must be [minimum, maximum] between 10 and 300')
        spec = {'max_host_turns': budget, 'candidate_preview': value.get('goal', 'preview') == 'preview',
                'image_mode': value.get('image_mode', 'external'), 'observer_mode': value.get('observer_mode', 'agent'),
                'max_repairs': 2, 'seconds': seconds}
        if spec['observer_mode'] == 'agent':
            spec.pop('max_host_turns')
        if value.get('checks') == 'technical':
            spec.update(skip_host_observers=True, host_observer_reason='Explicit technical-only preview; model checks not run')
        kind = value['kind']
        if value.get('creative') is not None:
            narration = value.get('story') if kind == 'story' else value.get('plan', {}).get('narration')
            checked = creative.check_draft(narration, value['creative'])
            if checked['conflicts']:
                raise ValueError('Resolve contradictory authored assertions before freezing narration: '+canonical(checked))
            spec['creative'] = self.store.put_json({'packet': value['creative'], 'report': checked})
            spec['creative_mode'] = 'checked_author_packet'
        else:
            spec['creative_mode'] = 'legacy_packet_not_recorded'
        spec['experiment'] = creative.experiment_metadata(value.get('experiment'))
        if kind in {'plan', 'candidate'}:
            spec['plan'] = self.snapshot(value['plan'])
            if kind == 'candidate':
                spec['candidate_video'] = self.store.put(value['video'])
        elif kind == 'story':
            story = value['story']
            if not isinstance(story, str) or not story.strip():
                raise ValueError('Nonempty narration required')
            if spec['observer_mode'] == 'agent' and not value.get('authored'):
                agent.check_story_length(story, seconds)
            temp = self.store.root/('.story-'+secrets.token_hex(8))
            try:
                temp.write_text(story)
                spec['source'] = self.store.put(temp)
            finally:
                temp.unlink(missing_ok=True)
            if value.get('authored'):
                authored = copy.deepcopy(value['authored'])
                for shot in authored['shots']:
                    shot['image'] = self.store.put(shot['image'])
                spec['authored'] = authored
        else:
            raise ValueError('kind must be story, plan or candidate')
        if value.get('parent'):
            self.store.read_json(value['parent'])
            spec['revision'] = self.store.put_json({'parent': value['parent'], 'changes': value.get('changes', [])})
        job = self.store.admit(value['key'], spec, controller=client_id)
        return self.status(job)

    def status(self, job, role='controller', client_id=None):
        with self.store.connection() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job,)).fetchone()
            if not row:
                raise ValueError('Unknown task')
            result = dict(row)
            if role in {'review', 'draw'}:
                ids = {r['id'] for r in db.execute('SELECT id FROM asset_requests WHERE job=?', (job,))}
                return {'id': job, 'state': row['state'], 'stage': self.store.phase(job),
                        'asset_requests': [r for r in assets.owned_pending(self.store, client_id, role) if r['id'] in ids]}
            result['events'] = [dict(r) for r in db.execute('SELECT seq,event,data,created FROM events WHERE job=? ORDER BY seq DESC LIMIT 30', (job,))]
        result['spec'] = json.loads(result['spec'])
        _, selected = self.store.selection(job, 'candidate-selection')
        result['candidate'] = selected['artifacts']['candidate'] if selected else None
        result['asset_requests'] = [r for r in assets.pending(self.store) if r['job'] == job]
        if client_id is not None:
            result['asset_requests'] = [r for r in assets.owned_pending(self.store, client_id, role) if r.get('job') == job]
        result['delivery'] = delivery.export(self.store, job) if selected else None
        result['stage'] = self.store.phase(job)
        result['budget'] = (agent.revision_usage(self.store, result['spec'])
                            if result['spec'].get('observer_mode') == 'agent' else
                            self.store.budget(job, result['spec'].get('max_host_turns', 100)))
        return result

    def revise(self, candidate, value, client_id=None):
        """All edits fork immutable plans and records; never overwrite a preview."""
        original = self.store.read_json(candidate)
        with self.store.connection() as db:
            owner = db.execute('SELECT j.id, j.spec FROM candidates c JOIN jobs j ON j.id=c.job WHERE c.hash=?', (candidate,)).fetchone()
        if owner is None:
            raise ValueError('Unknown candidate')
        client_id = client_id or 'local'
        self.store.assert_controller(owner['id'], client_id)
        previous_spec = json.loads(owner['spec'])
        usage = agent.revision_usage(self.store, previous_spec)
        if usage['media_used'] >= agent.MAX_REVISIONS or usage['static_used'] >= agent.MAX_STATIC_REVISIONS:
            raise ValueError(f'This film used {usage["media_used"]} rendered revisions (limit {agent.MAX_REVISIONS}) '
                             f'and {usage["static_used"]} still-gate attempts (limit {agent.MAX_STATIC_REVISIONS}). '
                             'Deliver it with its open issues or write a new story.')
        plan = self.store.read_json(original['artifacts']['render_plan'])
        changes = copy.deepcopy(value['changes'])
        if not isinstance(changes, list):
            raise ValueError('changes must be a list')
        if not changes:
            raise ValueError('At least one explicit change required')
        pixels_changed = False
        for change in changes:
            if change['kind'] == 'contract':
                contract = change['value']
                previous = plan.get('state_contract')
                if previous_spec.get('observer_mode') == 'agent':
                    judgments.check_contract(contract, plan['narration'], len(plan['shots']), previous=previous)
                elif previous:
                    judgments.check_not_weaker(previous, contract)
                plan['state_contract'] = contract
                story_state.validate(plan)
            elif change['kind'] == 'captions':
                plan['captions'] = change['value']
                media.validate(plan)
                pixels_changed = True
            else:
                if change['kind'] == 'replace_image':
                    judgments.check_image(change['path'])
                    image_hash = self.store.put(change['path'])
                    current = next((s for s in plan['shots'] if s['id'] == change['shot']), None)
                    if current is None:
                        raise ValueError('Unknown replacement shot')
                    current_path = Path(current['path'])
                    current_hash = digest(current_path) if current_path.is_absolute() else current_path.name
                    if image_hash == current_hash:
                        raise ValueError('修订没有换图：新图与当前镜头图的字节相同')
                    references = {digest(c['reference']) if Path(c['reference']).is_absolute() else Path(c['reference']).name
                                  for c in plan.get('characters', [])}
                    if image_hash in references:
                        raise ValueError('这是参考图，不是新的镜头图')
                    change['path'] = str(self.store.path(image_hash))
                plan, _ = repair.apply(plan, change)
                if change['kind'] == 'replace_image':
                    for field in ('current_description', 'generation_prompt', 'intent'):
                        if field in change and (not isinstance(change[field], str) or not change[field].strip()):
                            raise ValueError('Nonempty revision documentation required: '+field)
                    if change.get('current_description'):
                        next(s for s in plan['shots'] if s['id'] == change['shot'])['expectation'] = change['current_description']
                    change['image_sha256'] = image_hash
                pixels_changed = True
        pixels_changed = pixels_changed or 'video' not in original['artifacts']
        request = {'kind': 'plan' if pixels_changed else 'candidate', 'key': value['key'], 'plan': plan,
                   'parent': candidate, 'changes': changes, 'max_host_turns': value.get('max_host_turns', 100),
                   'goal': value.get('goal', 'preview'), 'checks': value.get('checks', 'full'),
                   'image_mode': value.get('image_mode', previous_spec.get('image_mode', 'external')),
                   'observer_mode': value.get('observer_mode', previous_spec.get('observer_mode', 'agent')),
                   'seconds': previous_spec.get('seconds', list(DEFAULT_SECONDS))}
        if previous_spec.get('creative'):
            request['creative'] = self.store.read_json(previous_spec['creative'])['packet']
        request['experiment'] = {k: v for k, v in previous_spec.get('experiment', {}).items()
                                 if k in {'topic', 'audience', 'hook_variant', 'story_version', 'cover', 'title', 'human_revision_count'}}
        if not pixels_changed:
            request['video'] = str(self.store.path(original['artifacts']['video']))
        return self.submit(request, client_id=client_id, _revision=True)


    def receipt(self, ident, client, role):
        """Read-only reconciliation; does not authorize another generation."""
        with self.store.connection() as db:
            row = db.execute('SELECT * FROM asset_requests WHERE id=?', (ident,)).fetchone()
            if row is None:
                raise ValueError('Unknown asset request')
            if row['dispatch_client'] != client:
                if role != 'controller':
                    raise Conflict('Only the assigned client can inspect this receipt')
                self.store.assert_controller(row['job'], client)
            request = json.loads(row['request'])
            return {'id': ident, 'status': 'received' if row['receipt'] else 'pending',
                    'receipt_sha256': row['receipt'], 'generation': row['dispatch_generation'],
                    'receipt': self.store.read_json(row['receipt']) if row['receipt'] else None,
                    'reconcile_only': request['kind'] == 'image', 'generation_authorized': False}

    def authenticate(self, headers, master_token):
        """Header role is only a consistency hint; the credential selects the fixed role."""
        if headers.get('Origin'):
            raise PermissionError('Local client token required')
        authorization = headers.get('Authorization', '')
        client, role = headers.get('X-StoryGen-Client'), headers.get('X-StoryGen-Role')
        if hmac.compare_digest(authorization, 'Bearer '+master_token):
            client = client or 'local'
            if (role and role != 'controller') or self.store.client_role(client) in {'draw', 'review'}:
                raise PermissionError('Workers must use their own registered credential')
            return {'client_id': client, 'role': 'controller', 'master': True, 'cooperative': bool(role)}
        if not authorization.startswith('Bearer '):
            raise PermissionError('Local client token required')
        try:
            return self.store.client_context(authorization[7:], client, role)
        except Conflict as exc:
            raise PermissionError(str(exc)) from exc

    def dispatch(self, method, endpoint, value, context, generation=None):
        """Testable HTTP boundary: ownership checks precede imports, exports and writes."""
        path = endpoint.strip('/').split('/')
        client, role = context['client_id'], context['role']
        worker = role in {'draw', 'review'}
        if method == 'POST' and path == ['clients']:
            if not context.get('master'):
                raise Conflict('Only the trusted master may register clients')
            return self.store.register_client(value['client_id'], value['role'], value.get('credential'))
        completion = method == 'POST' and len(path) == 3 and path[0] == 'assets' and path[2] == 'complete'
        if method == 'POST' and worker and not completion:
            raise Conflict('Workers may only submit their own assigned observations or images')
        if method == 'POST' and path == ['drafts', 'check']:
            return creative.check_draft(value['story'], value['creative'])
        if completion:
            supplied = value.get('generation', generation)
            if supplied is not None and (isinstance(supplied, bool) or str(supplied) != str(int(supplied))):
                raise ValueError('Integer dispatch generation required')
            if generation is not None and supplied is not None and int(generation) != int(supplied):
                raise Conflict('Conflicting generation envelope')
            return assets.submit(self.store, path[1], value, client=client,
                                 generation=int(supplied) if supplied is not None else None)
        if method == 'GET' and path == ['next']:
            return (agent.claim_worker_requests(self.store, client, role) if worker else
                    agent.next_action_for(self.store, client, cooperative=context.get('cooperative', False)))
        if method == 'GET' and len(path) == 2 and path[0] == 'assets':
            return self.receipt(path[1], client, role)
        if method == 'GET' and path == ['assets']:
            return assets.owned_pending(self.store, client, role)
        if method == 'GET' and path == ['tasks']:
            if worker:
                return [{'id': j['id'], 'state': j['state'], 'stage': self.store.phase(j['id'])} for j in self.store.list()]
            return [j for j in self.store.list() if (j.get('controller') or 'local') == client]
        if method == 'GET' and len(path) == 2 and path[0] == 'tasks':
            if not worker:
                self.store.assert_controller(path[1], client)
            return self.status(path[1], role, client)
        if method == 'POST':
            if len(path) == 3 and path[0] == 'tasks':
                self.store.assert_controller(path[1], client)
            if self.store.touch_producer(client) != 'producer':
                raise Conflict('Another client holds the production lease')
            if path == ['tasks']:
                return self.submit(value, client_id=client)
            if len(path) == 3 and path[0] == 'candidates' and path[2] == 'revise':
                return self.revise(path[1], value, client_id=client)
            if len(path) == 3 and path[0] == 'tasks' and path[2] in {'resume', 'stop', 'cancel', 'reconcile'}:
                if path[2] == 'reconcile':
                    from harness.reconcile import reconcile
                    return reconcile(self.store, path[1])
                getattr(self.store, path[2])(path[1])
                return self.status(path[1])
        raise ValueError('Unknown service operation')


class Scheduler:
    """A single controller supervises isolated processes; SQLite remains authoritative."""

    def __init__(self, production, workers):
        self.production, self.workers = production, workers
        self.active = {}
        self.stopping = threading.Event()
        self.failure = None
        self.phase = 'initializing'

    def recover(self):
        store = self.production.store
        for job in store.list():
            if job['state'] == 'RUNNING':
                store.stop(job['id'])
                store.resume(job['id'])
        with store.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = list(db.execute("""SELECT id FROM jobs WHERE state='WAITING_ASSET'
                AND EXISTS(SELECT 1 FROM asset_requests WHERE job=jobs.id)
                AND NOT EXISTS(SELECT 1 FROM asset_requests WHERE job=jobs.id AND receipt IS NULL)"""))
            for row in rows:
                db.execute("UPDATE jobs SET state='QUEUED',error=NULL WHERE id=?", (row['id'],))
                store.event(db, row['id'], 'asset_wait_recovered')

    def reap(self, job, entry):
        child, guard, output = entry
        try:
            process.stop_group(child)
        finally:
            try:
                process.stop_guard(guard)
            finally:
                output.close()
                self.active.pop(job, None)

    def run(self):
        store = self.production.store
        try:
            self.phase = 'recovering'
            self.recover()
            self.phase = 'dispatching'
            while not self.stopping.wait(.2):
                for job, entry in list(self.active.items()):
                    if entry[0].poll() is not None:
                        self.reap(job, entry)
                        if next(j for j in store.list() if j['id'] == job)['state'] == 'RUNNING':
                            store.stop(job)
                queued = [j for j in store.list() if j['state'] == 'QUEUED' and j['id'] not in self.active]
                for job in queued[:max(0, self.workers-len(self.active))]:
                    output = None
                    try:
                        logs = store.root/'worker-logs'
                        logs.mkdir(exist_ok=True)
                        output = (logs/(job['id']+'.log')).open('ab')
                        child, guard = process.spawn([sys.executable, '-m', 'harness.service', 'worker', '--root', str(store.root), '--job', job['id']],
                                                     cwd=Path(__file__).resolve().parents[1], stdout=output, stderr=output)
                        self.active[job['id']] = (child, guard, output)
                    except Exception as exc:
                        if output:
                            output.close()
                        with store.connection() as db:
                            db.execute("UPDATE jobs SET state='FAILED',error=? WHERE id=? AND state='QUEUED'",
                                       ('Worker launch failed: '+str(exc), job['id']))
                            store.event(db, job['id'], 'worker_launch_failed', str(exc))
        except Exception as exc:
            self.failure = {'type': type(exc).__name__, 'message': str(exc)}
            diagnostics.emit(store.root, 'scheduler_failed', phase=self.phase, error=self.failure,
                             traceback=traceback.format_exc()[-16000:])
            raise
        finally:
            for job, entry in list(self.active.items()):
                try:
                    store.stop(job)
                except Exception as exc:
                    diagnostics.emit(store.root, 'worker_stop_failed', job=job, error=str(exc))
                finally:
                    self.reap(job, entry)


def serve(root, port=8778, workers=1):
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    lock = (root/'controller.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    token_path = root/'access.token'
    if not token_path.exists():
        fd = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(secrets.token_urlsafe(32))
    token = token_path.read_text().strip()
    production = Production(root)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status, value):
            body = canonical(value).encode()
            self.response_status = status
            self.response_bytes = len(body)
            try:
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                diagnostics.emit(root, 'response_lost', method=self.command, path=urlparse(self.path).path,
                                 status=status, receipt_may_already_be_committed=True)

        def handle_request(self):
            started = time.monotonic()
            try:
                context = production.authenticate(self.headers, token)
                path = urlparse(self.path).path
                value = {}
                if self.command == 'POST':
                    size = int(self.headers.get('Content-Length', 0))
                    if not 0 < size <= 4_000_000:
                        raise ValueError('JSON body required, maximum 4 MB')
                    value = json.loads(self.rfile.read(size))
                    if not isinstance(value, dict):
                        raise ValueError('JSON object required')
                if self.command == 'GET' and path.strip('/') == 'health':
                    answer = {'status': 'ready' if thread.is_alive() and not scheduler.failure else 'failed',
                              'workers': workers, 'pid': os.getpid(), 'phase': scheduler.phase,
                              'scheduler_error': scheduler.failure}
                    if context['role'] == 'controller':
                        answer.update(root=str(root), installation=str(Path(__file__).resolve().parents[1]))
                else:
                    answer = production.dispatch(self.command, path, value, context, self.headers.get('X-StoryGen-Generation'))
                self.respond(200, answer)
            except PermissionError as exc:
                self.respond(401, {'error': str(exc)})
            except (ValueError, KeyError, Conflict, OSError) as exc:
                self.respond(409, {'error': str(exc)})
            except Exception as exc:
                diagnostics.emit(root, 'http_handler_failed', method=self.command, path=urlparse(self.path).path,
                                 error_type=type(exc).__name__, error=str(exc), traceback=traceback.format_exc()[-16000:])
                self.respond(500, {'error': str(exc), 'type': type(exc).__name__, 'reconcile_before_retry': True})
            finally:
                diagnostics.emit(root, 'http_request', method=self.command, path=urlparse(self.path).path,
                    status=getattr(self, 'response_status', None), bytes=getattr(self, 'response_bytes', 0),
                    elapsed_seconds=round(time.monotonic()-started, 6))

        do_GET = handle_request
        do_POST = handle_request

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    scheduler = Scheduler(production, workers)
    thread = threading.Thread(target=scheduler.run, daemon=True)
    thread.start()
    info = {'url': f'http://127.0.0.1:{server.server_port}', 'token_file': str(token_path), 'root': str(root), 'pid': os.getpid(),
            'installation': str(Path(__file__).resolve().parents[1])}
    temporary_info = root/'.service.json.tmp'
    temporary_info.write_text(canonical(info))
    temporary_info.replace(root/'service.json')
    exit_reason = {'reason': 'serve_loop_ended'}
    def stop(signum, *_):
        exit_reason['reason'] = 'signal:'+str(signum)
        diagnostics.emit(root, 'shutdown_requested', signal=signum, phase=scheduler.phase)
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    diagnostics.emit(root, 'service_started', installation=info['installation'],
                     previous_exit=diagnostics.previous_exit(root), phase=scheduler.phase)
    print(canonical(info), flush=True)
    try:
        server.serve_forever(poll_interval=.2)
    finally:
        scheduler.stopping.set()
        thread.join(timeout=30)
        server.server_close()
        diagnostics.emit(root, 'service_stopped', reason=exit_reason['reason'],
                         scheduler_error=scheduler.failure, phase=scheduler.phase)
        lock.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['serve', 'worker'])
    parser.add_argument('--root', required=True)
    parser.add_argument('--port', type=int, default=8778)
    parser.add_argument('--workers', type=int, choices=[1, 2], default=1)
    parser.add_argument('--job')
    args = parser.parse_args()
    if args.command == 'serve':
        serve(args.root, args.port, args.workers)
    else:
        store = Store(args.root)
        result = Pipeline(store, args.job).execute()
        result['delivery'] = delivery.export(store, args.job)
        print(canonical(result), flush=True)


if __name__ == '__main__':
    main()
