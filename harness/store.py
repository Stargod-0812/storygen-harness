"""Trusted-local controller ledger and content-addressed artifact store.

Workers run as the current OS user. This is crash/consistency isolation, not a
security sandbox against a malicious user with filesystem access.
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid


def canonical(value):
    """Serialize a JSON value reproducibly for hashing."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(path):
    """Hash a file without loading media into memory."""
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class Conflict(RuntimeError):
    """An idempotency key, lease or immutable record conflicts."""


class Store:
    """Own durable transitions; callers cannot supply a release verdict."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.blobs = self.root / 'blobs'
        self.blobs.mkdir(exist_ok=True)
        with self.connection() as db:
            db.executescript('''
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS jobs(
              id TEXT PRIMARY KEY, request_key TEXT UNIQUE NOT NULL,
              spec TEXT NOT NULL, state TEXT NOT NULL, epoch INTEGER NOT NULL DEFAULT 0,
              owner TEXT, heartbeat REAL, created REAL NOT NULL, error TEXT);
            CREATE TABLE IF NOT EXISTS stages(
              job TEXT NOT NULL REFERENCES jobs(id), name TEXT NOT NULL,
              fingerprint TEXT NOT NULL, result TEXT NOT NULL, created REAL NOT NULL,
              PRIMARY KEY(job,name,fingerprint));
            CREATE TABLE IF NOT EXISTS effects(
              id TEXT PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id),
              key TEXT NOT NULL, state TEXT NOT NULL, receipt TEXT,
              created REAL NOT NULL, UNIQUE(job,key));
            CREATE TABLE IF NOT EXISTS effect_requests(
              effect TEXT PRIMARY KEY REFERENCES effects(id), fingerprint TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS budget_holds(
              job TEXT NOT NULL REFERENCES jobs(id), key TEXT NOT NULL,
              capacity INTEGER NOT NULL CHECK(capacity>=0), remaining INTEGER NOT NULL CHECK(remaining>=0),
              state TEXT NOT NULL, PRIMARY KEY(job,key));
            CREATE TABLE IF NOT EXISTS selections(
              job TEXT NOT NULL REFERENCES jobs(id), slot TEXT NOT NULL,
              artifact TEXT NOT NULL, PRIMARY KEY(job,slot));
            CREATE TABLE IF NOT EXISTS candidates(
              hash TEXT PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id),
              plan TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS evidence(
              candidate TEXT NOT NULL REFERENCES candidates(hash), kind TEXT NOT NULL,
              artifact TEXT NOT NULL, created REAL NOT NULL,
              PRIMARY KEY(candidate,kind));
            CREATE TABLE IF NOT EXISTS releases(
              job TEXT NOT NULL REFERENCES jobs(id), candidate TEXT NOT NULL,
              manifest TEXT NOT NULL, created REAL NOT NULL,
              PRIMARY KEY(job,candidate));
            CREATE TABLE IF NOT EXISTS events(
              seq INTEGER PRIMARY KEY, job TEXT NOT NULL, event TEXT NOT NULL,
              data TEXT NOT NULL, created REAL NOT NULL);
            CREATE TRIGGER IF NOT EXISTS immutable_releases_update
              BEFORE UPDATE ON releases BEGIN SELECT RAISE(ABORT,'immutable'); END;
            CREATE TRIGGER IF NOT EXISTS immutable_releases_delete
              BEFORE DELETE ON releases BEGIN SELECT RAISE(ABORT,'immutable'); END;
            ''')

    @contextlib.contextmanager
    def connection(self):
        db = sqlite3.connect(self.root / 'ledger.sqlite', timeout=30)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA synchronous=FULL')
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def put(self, path):
        """Copy into CAS atomically; verify existing and newly copied bytes."""
        source = Path(path)
        sha = digest(source)
        target = self.blobs / sha
        temporary = self.blobs / ('.' + uuid.uuid4().hex)
        try:
            with source.open('rb') as src, temporary.open('xb') as dst:
                while data := src.read(1024 * 1024):
                    dst.write(data)
                dst.flush()
                os.fsync(dst.fileno())
            if digest(temporary) != sha:
                raise Conflict('Source changed during import')
            try:
                os.link(temporary, target)
            except FileExistsError:
                if digest(target) != sha:
                    raise Conflict('CAS corruption: ' + sha)
            target.chmod(0o444)
            fd = os.open(self.blobs, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            temporary.unlink(missing_ok=True)
        return sha

    def put_json(self, value):
        temp = self.root / ('.json-' + uuid.uuid4().hex)
        try:
            temp.write_text(canonical(value), encoding='utf-8')
            return self.put(temp)
        finally:
            temp.unlink(missing_ok=True)

    def path(self, sha):
        if len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
            raise ValueError('Invalid artifact hash')
        path = self.blobs / sha
        if digest(path) != sha:
            raise Conflict('Artifact corruption: ' + sha)
        return path

    def read_json(self, sha):
        return json.loads(self.path(sha).read_text())

    def event(self, db, job, event, data=None):
        db.execute('INSERT INTO events(job,event,data,created) VALUES(?,?,?,?)',
                   (job, event, canonical(data), time.time()))

    def admit(self, key, spec):
        encoded = canonical(spec)
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT * FROM jobs WHERE request_key=?', (key,)).fetchone()
            if existing:
                if existing['spec'] != encoded:
                    raise Conflict(f'The key {key!r} already belongs to task {existing["id"]} ({existing["state"]}) with '
                                   'different input. If that task is yours, continue it through GET next instead of '
                                   'resubmitting; for a genuinely new submission use a new key.')
                return existing['id']
            job = uuid.uuid4().hex
            db.execute('INSERT INTO jobs(id,request_key,spec,state,created) VALUES(?,?,?,?,?)',
                       (job, key, encoded, 'QUEUED', time.time()))
            self.event(db, job, 'admitted')
            return job

    def list(self):
        with self.connection() as db:
            return [dict(row) for row in db.execute('SELECT * FROM jobs ORDER BY created')]

    def claim(self, job, owner):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job,)).fetchone()
            if not row or row['state'] != 'QUEUED':
                raise Conflict('Job is not queued')
            epoch = row['epoch'] + 1
            db.execute("UPDATE jobs SET state='RUNNING',owner=?,epoch=?,heartbeat=?,error=NULL WHERE id=?",
                       (owner, epoch, time.time(), job))
            self.event(db, job, 'claimed', {'epoch': epoch, 'owner': owner})
            return epoch, json.loads(row['spec'])

    def check(self, db, job, epoch):
        row = db.execute('SELECT state,epoch FROM jobs WHERE id=?', (job,)).fetchone()
        if not row or row['epoch'] != epoch or row['state'] != 'RUNNING':
            raise Conflict('Stale or cancelled attempt')

    def heartbeat(self, job, epoch):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            self.check(db, job, epoch)
            db.execute('UPDATE jobs SET heartbeat=? WHERE id=?', (time.time(), job))

    def set_phase(self, job, epoch, stage):
        """A fenced sleep hint for GET /next, not an external-process poll or deadline."""
        if stage not in {'voicing', 'rendering', 'transcribing', 'checking'}:
            raise ValueError('Unsupported worker stage')
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            self.check(db, job, epoch)
            self.event(db, job, 'worker_stage', {'stage': stage, 'epoch': epoch})

    def phase(self, job):
        with self.connection() as db:
            row = db.execute("SELECT data FROM events WHERE job=? AND event='worker_stage' ORDER BY seq DESC LIMIT 1",
                             (job,)).fetchone()
        stage = json.loads(row['data']).get('stage') if row else None
        return stage if stage in {'voicing', 'rendering', 'transcribing', 'checking'} else None

    def finish(self, job, epoch, state, error=None):
        if state not in {'REVIEW_REQUIRED', 'BLOCKED', 'FAILED', 'RELEASED', 'WAITING_ASSET'}:
            raise ValueError(state)
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            self.check(db, job, epoch)
            db.execute('UPDATE jobs SET state=?,error=? WHERE id=?', (state, error, job))
            self.event(db, job, state, error)

    def cancel(self, job):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE jobs SET state='CANCELLED',epoch=epoch+1 WHERE id=? AND state!='RELEASED'", (job,))
            self.event(db, job, 'cancelled')

    def stop(self, job):
        """Fence an active attempt for operator maintenance; resume remains explicit."""
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE jobs SET state='BLOCKED',epoch=epoch+1,error='Operator stopped worker' WHERE id=? AND state='RUNNING'", (job,))
            self.event(db, job, 'operator_stop')

    def resume(self, job, stale_seconds=120):
        """Fence stale attempts; external ambiguous effects remain quarantined."""
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job,)).fetchone()
            if not row or row['state'] in {'RELEASED', 'CANCELLED'}:
                raise Conflict('Cannot resume this job')
            if row['state'] == 'RUNNING' and time.time() - row['heartbeat'] < stale_seconds:
                raise Conflict('Live worker still owns this job')
            db.execute("UPDATE jobs SET state='QUEUED',epoch=epoch+1,owner=NULL WHERE id=?", (job,))
            self.event(db, job, 'resumed')

    def cached(self, job, name, fingerprint):
        with self.connection() as db:
            row = db.execute('SELECT result FROM stages WHERE job=? AND name=? AND fingerprint=?',
                             (job, name, fingerprint)).fetchone()
        if row:
            value = self.read_json(row['result'])
            for sha in value.get('artifacts', {}).values():
                self.path(sha)
            return value
        return None

    def stage(self, job, epoch, name, fingerprint, result):
        sha = self.put_json(result)
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            self.check(db, job, epoch)
            old = db.execute('SELECT result FROM stages WHERE job=? AND name=? AND fingerprint=?',
                             (job, name, fingerprint)).fetchone()
            if old:
                if old['result'] != sha:
                    raise Conflict('Stage completion differs from its immutable result')
                return
            db.execute('INSERT INTO stages VALUES(?,?,?,?,?)', (job, name, fingerprint, sha, time.time()))
            self.event(db, job, 'stage_completed', {'stage': name, 'artifact': sha})

    def begin_effect(self, job, epoch, key, max_calls, reservation=None, request_hash=None):
        """Reserve invocation before I/O; unknown reservations are never retried."""
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            self.check(db, job, epoch)
            row = db.execute('SELECT * FROM effects WHERE job=? AND key=?', (job, key)).fetchone()
            if row:
                if request_hash is not None:
                    request = db.execute('SELECT fingerprint FROM effect_requests WHERE effect=?', (row['id'],)).fetchone()
                    if not request or request['fingerprint'] != request_hash:
                        raise Conflict('Effect request identity changed or legacy fingerprint missing; explicit new job required')
                if row['state'] == 'CONFIRMED':
                    return row['id'], self.read_json(row['receipt'])
                raise Conflict('External effect outcome unknown; reconcile exact receipt: ' + row['id'])
            count = db.execute('SELECT count(*) FROM effects WHERE job=?', (job,)).fetchone()[0]
            held = db.execute("SELECT coalesce(sum(remaining),0) FROM budget_holds WHERE job=? AND state='OPEN'", (job,)).fetchone()[0]
            if reservation is not None:
                changed = db.execute("UPDATE budget_holds SET remaining=remaining-1 WHERE job=? AND key=? AND state='OPEN' AND remaining>0",
                                     (job, reservation)).rowcount
                if changed != 1:
                    raise Conflict('Verification reservation exhausted or closed')
                if count >= max_calls:
                    raise Conflict('Host invocation budget exhausted')
            elif count + held >= max_calls:
                raise Conflict('Host invocation budget exhausted (includes protected verification turns)')
            effect = uuid.uuid4().hex
            db.execute('INSERT INTO effects VALUES(?,?,?,?,?,?)',
                       (effect, job, key, 'SUBMITTING', None, time.time()))
            if request_hash is not None:
                db.execute('INSERT INTO effect_requests VALUES(?,?)', (effect, request_hash))
            self.event(db, job, 'effect_reserved', {'effect': effect, 'key': key})
            return effect, None

    def budget(self, job, max_calls):
        with self.connection() as db:
            spent = db.execute('SELECT count(*) FROM effects WHERE job=?', (job,)).fetchone()[0]
            held = db.execute("SELECT coalesce(sum(remaining),0) FROM budget_holds WHERE job=? AND state='OPEN'", (job,)).fetchone()[0]
        return {'limit': max_calls, 'submitted_including_unknown': spent, 'reserved': held,
                'available': max_calls-spent-held, 'unit': 'host_turns_not_image_calls_or_money'}

    def reserve_budget(self, job, epoch, key, capacity, max_calls):
        """Atomically protect generation AND all mandatory post-repair observers.

        Existing holds survive crashes; replay does not reserve a second envelope.
        Submission-unknown calls have already consumed a slot and stay counted.
        """
        if not isinstance(capacity, int) or capacity < 0:
            raise ValueError('Invalid reservation capacity')
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            self.check(db, job, epoch)
            old = db.execute('SELECT * FROM budget_holds WHERE job=? AND key=?', (job, key)).fetchone()
            if old:
                if old['capacity'] != capacity or old['state'] != 'OPEN':
                    raise Conflict('Budget envelope key changed or closed')
                return key
            spent = db.execute('SELECT count(*) FROM effects WHERE job=?', (job,)).fetchone()[0]
            held = db.execute("SELECT coalesce(sum(remaining),0) FROM budget_holds WHERE job=? AND state='OPEN'", (job,)).fetchone()[0]
            if spent + held + capacity > max_calls:
                raise Conflict('Insufficient generation AND verification budget')
            db.execute('INSERT INTO budget_holds VALUES(?,?,?,?,?)', (job, key, capacity, capacity, 'OPEN'))
            self.event(db, job, 'budget_protected', {'key': key, 'turns': capacity})
        return key

    def close_budget(self, job, epoch, key):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            self.check(db, job, epoch)
            db.execute("UPDATE budget_holds SET remaining=0,state='CLOSED' WHERE job=? AND key=?", (job, key))
            self.event(db, job, 'budget_released', {'key': key})

    def selection(self, job, slot):
        with self.connection() as db:
            row = db.execute('SELECT artifact FROM selections WHERE job=? AND slot=?', (job, slot)).fetchone()
        if not row:
            return None, None
        value = self.read_json(row['artifact'])
        for sha in value.get('artifacts', {}).values():
            self.path(sha)
        return row['artifact'], value

    def select(self, job, epoch, slot, value, expected=None):
        """Fenced compare-and-swap head; former heads remain immutable CAS objects."""
        artifact = self.put_json(value)
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            self.check(db, job, epoch)
            row = db.execute('SELECT artifact FROM selections WHERE job=? AND slot=?', (job, slot)).fetchone()
            old = row['artifact'] if row else None
            if old == artifact:
                return artifact
            if old != expected:
                raise Conflict('Accepted selection changed; refusing stale or regressive commit')
            db.execute('INSERT INTO selections VALUES(?,?,?) ON CONFLICT(job,slot) DO UPDATE SET artifact=excluded.artifact',
                       (job, slot, artifact))
            self.event(db, job, 'selection_changed', {'slot': slot, 'before': old, 'after': artifact})
        return artifact

    def evidence_for(self, candidate, kind):
        with self.connection() as db:
            row = db.execute('SELECT artifact FROM evidence WHERE candidate=? AND kind=?', (candidate, kind)).fetchone()
        return self.read_json(row['artifact']) if row else None

    def confirm_effect(self, job, epoch, effect, receipt):
        sha = self.put_json(receipt)
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            self.check(db, job, epoch)
            changed = db.execute("UPDATE effects SET state='CONFIRMED',receipt=? WHERE id=? AND job=? AND state='SUBMITTING'",
                                 (sha, effect, job)).rowcount
            if changed != 1:
                raise Conflict('Effect already resolved')
            self.event(db, job, 'effect_confirmed', {'effect': effect, 'receipt': sha})

    def candidate(self, job, epoch, plan):
        plan = dict(plan, job_id=job)
        sha = self.put_json(plan)
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            self.check(db, job, epoch)
            db.execute('INSERT OR IGNORE INTO candidates VALUES(?,?,?,?)', (sha, job, sha, time.time()))
        return sha

    def record_evidence(self, job, epoch, candidate, kind, report):
        if report.get('subject') != candidate or report.get('kind') != kind:
            raise Conflict('Evidence subject/type mismatch')
        sha = self.put_json(report)
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            self.check(db, job, epoch)
            row = db.execute('SELECT job FROM candidates WHERE hash=?', (candidate,)).fetchone()
            if not row or row['job'] != job:
                raise Conflict('Wrong candidate owner')
            existing = db.execute('SELECT artifact FROM evidence WHERE candidate=? AND kind=?', (candidate, kind)).fetchone()
            if existing:
                if existing['artifact'] != sha:
                    raise Conflict('Evidence is immutable; create a new evaluation candidate')
                return sha
            db.execute('INSERT INTO evidence VALUES(?,?,?,?)', (candidate, kind, sha, time.time()))
        return sha

    def bind_evidence(self, job, candidate, *, db=None):
        """The SAME immutable evidence/coverage/source check for preview and release.

        This binds reports, not their quality statuses. A failed/unknown observation
        can be shown in a preview, but cannot become a formal release.
        """
        if db is None:
            with self.connection() as connection:
                return self.bind_evidence(job, candidate, db=connection)
        plan = self.read_json(candidate)
        required = {'technical', 'asr', 'visual', 'motion', 'listening'}
        if plan.get('policy') in {'storygen-v2-state', 'storygen-v3'}:
            required.add('state')
        if plan.get('policy') == 'storygen-v3':
            required.add('audio')
            if self.read_json(plan['artifacts']['render_plan']).get('characters'):
                required.add('identity')
        owner = db.execute('SELECT job FROM candidates WHERE hash=?', (candidate,)).fetchone()
        if not owner or owner['job'] != job:
            raise Conflict('Wrong candidate owner')
        rows = {r['kind']: r['artifact'] for r in db.execute('SELECT * FROM evidence WHERE candidate=?', (candidate,))}
        if not required <= rows.keys():
            raise Conflict('Missing required evidence: ' + ','.join(sorted(required - rows.keys())))
        reports = {kind: self.read_json(artifact) for kind, artifact in rows.items()}
        for kind, report in reports.items():
            if report.get('subject') != candidate or report.get('kind') != kind:
                raise Conflict('Evidence subject/type mismatch')
        for kind in sorted(required):
            report = reports[kind]
            # not_run carries no observation claim. Acceptance/release handle it explicitly.
            if report.get('status') == 'not_run':
                continue
            if kind == 'state':
                from harness import story_state
                render_plan = self.read_json(plan['artifacts']['render_plan'])
                expected_views = {view+':'+rule['fact']: view
                                  for view, (shot, _) in story_state.probe_frames(render_plan).items()
                                  for rule in story_state.rules_for(render_plan, shot['id'])}
                if report.get('contract_audit', {}).get('status') != 'passed':
                    raise Conflict('State contract audit did not pass')
                if (set(report.get('coverage', [])) != set(expected_views) or report.get('scope') != 'actual_decoded_frames' or
                        report.get('contract_hash') != story_state.key(render_plan['state_contract'])):
                    raise Conflict('Incomplete or unbound state evidence')
                recomputed = story_state.assess(render_plan, report.get('observations', []))
                if recomputed['status'] != report.get('status'):
                    raise Conflict('State summary disagrees with visible fact evidence')
                technical = reports['technical']
                for observation in report['observations']:
                    sample = technical.get('samples', {}).get(expected_views[observation['id']])
                    if sample is None or observation.get('source_hash') != digest(sample):
                        raise Conflict('State evidence is not bound to the actual technical sample')
            if kind in {'visual', 'motion'} and set(report.get('coverage', [])) != set(plan['coverage']):
                raise Conflict('Incomplete observation coverage')
        for sha in plan['artifacts'].values():
            self.path(sha)
        return {'evidence': rows, 'reports': reports, 'required': required}

    def release(self, job, epoch, candidate):
        """Fail closed; listening=not_run binds honestly but can NEVER release."""
        plan = self.read_json(candidate)
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            self.check(db, job, epoch)
            bound = self.bind_evidence(job, candidate, db=db)
            failures = [kind for kind in sorted(bound['required']) if bound['reports'][kind].get('status') != 'passed']
            if failures:
                raise Conflict('Failed/unknown evidence: ' + ','.join(failures))
            manifest = self.put_json({'candidate': candidate, 'evidence': bound['evidence'], 'artifacts': plan['artifacts'],
                                      'trust_boundary': 'trusted-local-controller', 'monetary_cap': 'not_enforceable'})
            db.execute('INSERT OR IGNORE INTO releases VALUES(?,?,?,?)', (job, candidate, manifest, time.time()))
            self.event(db, job, 'released', {'manifest': manifest})
            return manifest
