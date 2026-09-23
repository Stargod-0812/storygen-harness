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
from urllib.parse import urlparse

from harness import agent, assets, delivery, judgments, media, process, repair, story_state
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

    def submit(self, value):
        allowed = {'key', 'kind', 'story', 'plan', 'video', 'authored', 'max_host_turns', 'goal', 'image_mode',
                   'observer_mode', 'checks', 'parent', 'changes', 'seconds'}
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
        job = self.store.admit(value['key'], spec)
        return self.status(job)

    def status(self, job):
        with self.store.connection() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job,)).fetchone()
            if not row:
                raise ValueError('Unknown task')
            result = dict(row)
            result['events'] = [dict(r) for r in db.execute('SELECT seq,event,data,created FROM events WHERE job=? ORDER BY seq DESC LIMIT 30', (job,))]
        result['spec'] = json.loads(result['spec'])
        _, selected = self.store.selection(job, 'candidate-selection')
        result['candidate'] = selected['artifacts']['candidate'] if selected else None
        result['asset_requests'] = [r for r in assets.pending(self.store) if r['job'] == job]
        result['delivery'] = delivery.export(self.store, job) if selected else None
        result['stage'] = self.store.phase(job)
        result['budget'] = ({'revisions_used': agent.lineage(self.store, result['spec']), 'revision_limit': agent.MAX_REVISIONS}
                            if result['spec'].get('observer_mode') == 'agent' else
                            self.store.budget(job, result['spec'].get('max_host_turns', 100)))
        return result

    def revise(self, candidate, value):
        """All edits fork immutable plans and records; never overwrite a preview."""
        original = self.store.read_json(candidate)
        with self.store.connection() as db:
            owner = db.execute('SELECT j.spec FROM candidates c JOIN jobs j ON j.id=c.job WHERE c.hash=?', (candidate,)).fetchone()
        if owner is None:
            raise ValueError('Unknown candidate')
        previous_spec = json.loads(owner['spec'])
        depth = agent.lineage(self.store, previous_spec)
        if depth >= agent.MAX_REVISIONS:
            raise ValueError(f'This film already has {depth} revisions, the limit is {agent.MAX_REVISIONS}. '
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
                    change['path'] = str(self.store.path(image_hash))
                plan, _ = repair.apply(plan, change)
                pixels_changed = True
        pixels_changed = pixels_changed or 'video' not in original['artifacts']
        request = {'kind': 'plan' if pixels_changed else 'candidate', 'key': value['key'], 'plan': plan,
                   'parent': candidate, 'changes': changes, 'max_host_turns': value.get('max_host_turns', 100),
                   'goal': value.get('goal', 'preview'), 'checks': value.get('checks', 'full'),
                   'image_mode': value.get('image_mode', previous_spec.get('image_mode', 'external')),
                   'observer_mode': value.get('observer_mode', previous_spec.get('observer_mode', 'agent')),
                   'seconds': previous_spec.get('seconds', list(DEFAULT_SECONDS))}
        if not pixels_changed:
            request['video'] = str(self.store.path(original['artifacts']['video']))
        return self.submit(request)


class Scheduler:
    """A single controller supervises isolated processes; SQLite remains authoritative."""

    def __init__(self, production, workers):
        self.production, self.workers = production, workers
        self.active = {}
        self.stopping = threading.Event()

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
            self.recover()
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
        finally:
            for job, entry in list(self.active.items()):
                try:
                    store.stop(job)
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
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def handle_request(self):
            if self.headers.get('Origin') or not hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer '+token):
                self.respond(401, {'error': 'Local client token required'})
                return
            try:
                path = urlparse(self.path).path.strip('/').split('/')
                value = {}
                if self.command == 'POST':
                    size = int(self.headers.get('Content-Length', 0))
                    if not 0 < size <= 4_000_000:
                        raise ValueError('JSON body required, maximum 4 MB')
                    value = json.loads(self.rfile.read(size))
                    if not isinstance(value, dict):
                        raise ValueError('JSON object required')
                if self.command == 'GET' and path == ['health']:
                    answer = {'status': 'ready' if thread.is_alive() else 'failed', 'root': str(root), 'workers': workers,
                              'pid': os.getpid(), 'installation': str(Path(__file__).resolve().parents[1])}
                elif self.command == 'GET' and path == ['tasks']:
                    answer = production.store.list()
                elif self.command == 'GET' and path == ['next']:
                    answer = agent.next_action(production.store)
                elif self.command == 'GET' and path == ['assets']:
                    answer = assets.pending(production.store)
                elif self.command == 'GET' and len(path) == 2 and path[0] == 'tasks':
                    answer = production.status(path[1])
                elif self.command == 'POST' and path == ['tasks']:
                    answer = production.submit(value)
                elif self.command == 'POST' and len(path) == 3 and path[0] == 'assets' and path[2] == 'complete':
                    answer = assets.submit(production.store, path[1], value)
                elif self.command == 'POST' and len(path) == 3 and path[0] == 'candidates' and path[2] == 'revise':
                    answer = production.revise(path[1], value)
                elif self.command == 'POST' and len(path) == 3 and path[0] == 'tasks' and path[2] in {'resume', 'stop', 'cancel', 'reconcile'}:
                    if path[2] == 'reconcile':
                        from harness.reconcile import reconcile
                        answer = reconcile(production.store, path[1])
                    else:
                        getattr(production.store, path[2])(path[1])
                        answer = production.status(path[1])
                else:
                    self.respond(404, {'error': 'Unknown service operation'})
                    return
                self.respond(200, answer)
            except (ValueError, KeyError, Conflict, OSError) as exc:
                self.respond(409, {'error': str(exc)})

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
    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print(canonical(info), flush=True)
    try:
        server.serve_forever(poll_interval=.2)
    finally:
        scheduler.stopping.set()
        thread.join(timeout=30)
        server.server_close()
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
