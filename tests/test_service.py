"""Service boundaries: immutable edits, handoff receipts, concurrent export and HTTP."""
import concurrent.futures
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request

from harness import assets, client, delivery, inspection
from harness.service import Production, Scheduler
from harness.pipeline import Pipeline
from harness.host import BeforeDispatch, Host
from harness.store import Conflict, digest
from tests.test_state_patch import make_plan


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.plan = make_plan(self.root)
        self.production = Production(self.root/'runtime')
        self.store = self.production.store

    def admit(self, key='fixture'):
        return self.production.submit({'kind': 'plan', 'key': key, 'plan': self.plan, 'checks': 'technical',
                                      'image_mode': 'builtin', 'observer_mode': 'builtin'})['id']

    def candidate(self):
        job = self.admit()
        epoch, _ = self.store.claim(job, 'test')
        video = self.root/'media.mp4'
        video.write_bytes(b'fixture media, not a real render')
        candidate = self.store.candidate(job, epoch, {'artifacts': {'render_plan': self.store.put_json(self.plan),
            'video': self.store.put(video), 'audio': self.store.put(self.plan['audio'])}, 'coverage': [], 'policy': 'fixture'})
        self.store.record_evidence(job, epoch, candidate, 'technical', {'subject': candidate, 'kind': 'technical', 'status': 'passed'})
        self.store.select(job, epoch, 'candidate-selection', {'artifacts': {'candidate': candidate}})
        return job, candidate

    def test_admission_snapshots_paths_and_rejects_key_reuse(self):
        job = self.admit()
        self.assertEqual(self.admit(), job)
        row = self.production.status(job)
        saved = self.store.read_json(row['spec']['plan'])
        self.assertEqual(saved['shots'][0]['path'], digest(self.plan['shots'][0]['path']))
        changed = copy.deepcopy(self.plan)
        changed['title'] = 'different'
        with self.assertRaises(Conflict):
            self.production.submit({'kind': 'plan', 'key': 'fixture', 'plan': changed, 'checks': 'technical'})

    def test_external_image_resume_and_conflict_without_approval(self):
        job = self.admit()
        epoch, _ = self.store.claim(job, 'agent-a')
        with self.assertRaises(assets.AssetPending):
            assets.request(self.store, job, epoch, 'image-0', 'draw', [self.plan['shots'][0]['path']])
        request = assets.pending(self.store)[0]
        self.store.finish(job, epoch, 'WAITING_ASSET')
        receipt = assets.complete(self.store, request['id'], self.plan['shots'][0]['path'], 'agent-b-image-tool')
        self.assertEqual(receipt['quality'], 'unreviewed')
        self.assertIsNone(receipt['model'])
        epoch, _ = self.store.claim(job, 'agent-c')
        self.assertEqual(assets.request(self.store, job, epoch, 'image-0', 'draw', [self.plan['shots'][0]['path']]), receipt)
        with self.assertRaises(Conflict):
            assets.complete(self.store, request['id'], self.root/'off.png', 'different')
        self.assertFalse(assets.pending(self.store))

    def test_cancelled_asset_is_not_accepted(self):
        job = self.admit()
        epoch, _ = self.store.claim(job, 'agent-a')
        with self.assertRaises(assets.AssetPending):
            assets.request(self.store, job, epoch, 'image-0', 'draw', [])
        request = assets.pending(self.store)[0]
        self.store.cancel(job)
        with self.assertRaises(Conflict):
            assets.complete(self.store, request['id'], self.root/'off.png', 'tool')

    def test_concurrent_export_and_export_corruption_leave_cas_intact(self):
        job, candidate = self.candidate()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            outputs = list(pool.map(lambda _: delivery.export(self.store, job), range(4)))
        self.assertEqual(len({o['directory'] for o in outputs}), 1)
        video = Path(outputs[0]['video'])
        original_hash = outputs[0]['video_sha256']
        video.chmod(0o644)
        video.write_bytes(b'corrupted delivery')
        self.assertEqual(digest(self.store.path(original_hash)), original_hash)
        with self.assertRaises(ValueError):
            delivery.export(self.store, job)
        self.assertEqual(self.store.read_json(candidate)['artifacts']['video'], original_hash)

    def test_contract_revision_reuses_exact_video_but_no_evidence(self):
        job, candidate = self.candidate()
        contract = copy.deepcopy(self.plan['state_contract'])
        contract['shots'][0]['constraints'][0]['presence'] = 'required'
        result = self.production.revise(candidate, {'key': 'revised', 'changes': [{'kind': 'contract', 'value': contract}], 'checks': 'technical'})
        self.assertEqual(result['spec']['candidate_video'], self.store.read_json(candidate)['artifacts']['video'])
        self.assertIsNone(result['candidate'])
        self.assertNotEqual(result['id'], job)
        contract['shots'][0]['constraints'][0]['allowed'] = ['off', 'on']
        with self.assertRaises(ValueError):
            self.production.revise(candidate, {'key': 'weakened', 'changes': [{'kind': 'contract', 'value': contract}]})

    def test_image_revision_freezes_receipt_path_and_requires_new_render(self):
        _, candidate = self.candidate()
        result = self.production.revise(candidate, {'key': 'image-change', 'changes': [{'kind': 'replace_image', 'shot': 's0', 'path': str(self.root/'off.png')}], 'checks': 'technical'})
        self.assertNotIn('candidate_video', result['spec'])
        snapshot = self.store.read_json(result['spec']['plan'])
        self.assertEqual(snapshot['shots'][0]['path'], digest(self.root/'off.png'))
        self.assertEqual(snapshot['shots'][1]['path'], digest(self.root/'on.png'))

    def test_visual_response_reorder_missing_duplicate_and_unknown(self):
        def row(key):
            return {'id': key, 'status': 'passed', 'defect': '', 'repair': '', 'bbox': [], 'category': 'image'}
        result = inspection.align_visual({'observations': [row('b'), row('a')]}, ['a', 'b'])
        self.assertEqual([r['id'] for r in result], ['a', 'b'])
        self.assertTrue(all(r['status'] == 'passed' for r in result))
        result = inspection.align_visual({'observations': [row('b'), row('b'), row('alien')]}, ['a', 'b'])
        self.assertTrue(all(r['status'] == 'uncertain' for r in result))
        self.assertIn('unknown_observations', result[0])

    def test_receipt_before_wait_is_atomically_queued(self):
        job = self.admit()
        epoch, _ = self.store.claim(job, 'agent-a')
        with self.assertRaises(assets.AssetPending):
            assets.request(self.store, job, epoch, 'image-0', 'draw', [])
        request = assets.pending(self.store)[0]
        assets.complete(self.store, request['id'], self.root/'off.png', 'tool')
        self.assertEqual(assets.wait(self.store, job, epoch), 'QUEUED')
        # Recover records written by the old non-atomic implementation as well.
        with self.store.connection() as db:
            db.execute("UPDATE jobs SET state='WAITING_ASSET' WHERE id=?", (job,))
        Scheduler(self.production, 1).recover()
        self.assertEqual(self.production.status(job)['state'], 'QUEUED')

    def test_one_launch_failure_does_not_stop_other_queued_jobs(self):
        first, second = self.admit('one'), self.admit('two')
        scheduler = Scheduler(self.production, 2)
        scheduler.stopping = mock.Mock()
        scheduler.stopping.wait.side_effect = [False, True]
        with mock.patch('harness.service.process.spawn', side_effect=RuntimeError('watchdog timeout')):
            scheduler.run()
        self.assertEqual([self.production.status(j)['state'] for j in (first, second)], ['FAILED', 'FAILED'])

    def test_technical_profile_reserves_no_model_turns(self):
        job = self.admit()
        pipeline = Pipeline(self.store, job)
        self.assertEqual(pipeline.final_budget_size(self.plan), 0)

    def test_imported_release_candidate_reaches_actual_media_evaluation(self):
        video = self.root/'existing.mp4'
        video.write_bytes(b'input is checked later by actual decoder')
        job = self.production.submit({'kind': 'candidate', 'key': 'release-input', 'plan': self.plan,
            'video': str(video), 'goal': 'release', 'checks': 'technical'})['id']
        pipeline = Pipeline(self.store, job)
        plan, repairs = pipeline.prepare()
        self.assertEqual(plan['frames'], 120)
        self.assertEqual(repairs, 0)

    def test_only_proven_pre_dispatch_transport_errors_retry(self):
        host = Host()
        directory = self.root/'transport'
        directory.mkdir()
        (directory/'events.jsonl').write_text('{"transport_eof":true}\n')
        (directory/'dispatch.json').write_text('{"turn_start_sent_or_attempted":false}')
        with mock.patch.object(host, 'call_once', side_effect=[BeforeDispatch('sqlite startup'), {'output': 'ok'}]) as call, mock.patch('harness.host.time.sleep'):
            self.assertEqual(host.call('prompt', directory), {'output': 'ok'})
        self.assertEqual(call.call_count, 2)
        self.assertTrue((directory/'startup-failure-0/dispatch.json').is_file())
        with mock.patch.object(host, 'call_once', side_effect=RuntimeError('lost after dispatch')) as call:
            with self.assertRaises(RuntimeError):
                host.call('prompt', directory)
        self.assertEqual(call.call_count, 1)

    def test_native_continuity_uses_adjacent_actual_frames(self):
        samples = {'s0:middle': 'rendered-first', 's1:middle': 'rendered-second'}
        self.assertEqual(inspection.continuity_views(self.plan, samples, 's1:end'), {'s0:middle': 'rendered-first'})
        self.assertEqual(inspection.continuity_views(self.plan, samples, 's0:start'), {'s1:middle': 'rendered-second'})

    def test_state_response_alignment_preserves_valid_facts_without_filling_passes(self):
        rows = [{'id': key, 'visibility': 'visible', 'value': 'off', 'bbox': [], 'note': 'observed'} for key in ('b', 'a')]
        result = inspection._validate_observations({'observations': rows}, ['a', 'b'])
        self.assertEqual([r['id'] for r in result], ['a', 'b'])
        self.assertTrue(all(r['visibility'] == 'visible' for r in result))
        result = inspection._validate_observations({'observations': rows[:1]}, ['a', 'b'])
        self.assertEqual(result[0]['visibility'], 'unclear')
        self.assertEqual(result[1]['value'], 'off')

    def test_identical_media_in_separate_tasks_gets_separate_candidates(self):
        video = self.root/'same.mp4'
        video.write_bytes(b'synthetic media; decoder is mocked for identity test')
        candidates = []
        def transcribe(args, *unused, **kwargs):
            Path(args[-1]).write_text(json.dumps({'text': self.plan['narration']}))
        with mock.patch('harness.pipeline.media.technical', return_value={'status': 'passed', 'samples': {}}), mock.patch('harness.pipeline.process.run', side_effect=transcribe), mock.patch('harness.pipeline.motion.verify', return_value={'status': 'passed', 'coverage': []}):
            for key in ('same-media-one', 'same-media-two'):
                job = self.production.submit({'kind': 'candidate', 'key': key, 'plan': self.plan, 'video': str(video),
                    'checks': 'technical', 'max_host_turns': 1})['id']
                result = Pipeline(self.store, job).execute()
                self.assertEqual(result['state'], 'REVIEW_REQUIRED')
                candidates.append(result['candidate'])
        self.assertNotEqual(*candidates)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM candidates').fetchone()[0], 2)

    def test_crashed_running_task_is_fenced_without_losing_unknown_effect(self):
        job = self.admit()
        epoch, _ = self.store.claim(job, 'dead-worker')
        effect, _ = self.store.begin_effect(job, epoch, 'image-in-flight', 100)
        Scheduler(self.production, 1).recover()
        result = self.production.status(job)
        self.assertEqual(result['state'], 'QUEUED')
        with self.assertRaises(Conflict):
            self.store.heartbeat(job, epoch)
        next_epoch, _ = self.store.claim(job, 'replacement')
        with self.assertRaisesRegex(Conflict, 'outcome unknown'):
            self.store.begin_effect(job, next_epoch, 'image-in-flight', 100)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT state FROM effects WHERE id=?', (effect,)).fetchone()[0], 'SUBMITTING')

    def test_cancel_while_waiting_for_host_capacity_creates_no_unknown_effect(self):
        job = self.admit()
        pipeline = Pipeline(self.store, job)
        with mock.patch('harness.pipeline.process.Resource.__enter__', side_effect=Conflict('Cancelled while queued')):
            with self.assertRaises(Conflict):
                pipeline.host_call('not-dispatched', 'observe')
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM effects WHERE job=?', (job,)).fetchone()[0], 0)

    def test_agent_judgment_rejects_blank_pass_and_resumes(self):
        job = self.admit()
        epoch, _ = self.store.claim(job, 'agent')
        schema = {'type': 'object', 'properties': {'status': {'type': 'string', 'enum': ['passed', 'failed', 'uncertain']},
                                                    'issues': {'type': 'array', 'items': {'type': 'string'}}},
                  'required': ['status', 'issues'], 'additionalProperties': False}
        with self.assertRaises(assets.AssetPending):
            assets.request_judgment(self.store, job, epoch, 'audit', 'Look at the frames.', schema, [])
        pending = assets.pending(self.store)[0]
        self.assertEqual(pending['kind'], 'judgment')
        with self.assertRaises(ValueError):
            assets.complete_judgment(self.store, pending['id'], {'status': 'passed', 'issues': ['缺了围巾']})
        answer = assets.complete_judgment(self.store, pending['id'], {'status': 'failed', 'issues': ['缺了围巾交接']})
        self.assertEqual(assets.request_judgment(self.store, job, epoch, 'audit', 'Look at the frames.', schema, []), answer)
        visual = {'type': 'object', 'properties': {'observations': {'type': 'array', 'items': {'type': 'object', 'properties': {
            'id': {'type': 'string'}, 'status': {'type': 'string', 'enum': ['passed', 'failed', 'uncertain']},
            'defect': {'type': 'string'}, 'repair': {'type': 'string'}, 'bbox': {'type': 'array'},
            'category': {'type': 'string'}}, 'required': ['id', 'status', 'defect', 'repair', 'bbox', 'category'],
            'additionalProperties': False}}}, 'required': ['observations'], 'additionalProperties': False}
        with self.assertRaises(assets.AssetPending):
            assets.request_judgment(self.store, job, epoch, 'visual', 'Inspect.', visual, [])
        ident = assets.pending(self.store)[0]['id']
        with self.assertRaises(ValueError):
            assets.complete_judgment(self.store, ident, {'observations': [
                {'id': 'shot-000:middle', 'status': 'passed', 'defect': '正常', 'repair': '', 'bbox': [], 'category': 'image'}]})

    def test_agent_story_asks_for_plan_then_image_without_codex(self):
        story = '甲在灯下等。乙把蓝围巾交给甲。'
        job = self.production.submit({'kind': 'story', 'key': 'agent-story', 'story': story,
                                      'image_mode': 'external', 'observer_mode': 'agent'})['id']
        first = Pipeline(self.store, job).execute()
        self.assertEqual(first['state'], 'WAITING_ASSET')
        pending = assets.pending(self.store)
        self.assertEqual(pending[0]['kind'], 'judgment')
        plan = {'title': '灯下', 'style': 'cinematic still', 'facts': [], 'shots': [
            {'text': '甲在灯下等。', 'visual_prompt': '甲独自站在一盏灯下', 'expectation': '只有甲，灯亮着', 'constraints': []},
            {'text': '乙把蓝围巾交给甲。', 'visual_prompt': '乙把一条蓝围巾交到甲手上', 'expectation': '蓝围巾交给甲', 'constraints': []},
        ]}
        assets.complete_judgment(self.store, pending[0]['id'], plan)
        second = Pipeline(self.store, job).execute()
        self.assertEqual(second['state'], 'WAITING_ASSET')
        audit = assets.pending(self.store)[0]
        self.assertEqual(audit['kind'], 'judgment')
        assets.complete_judgment(self.store, audit['id'], {'status': 'passed', 'issues': []})
        third = Pipeline(self.store, job).execute()
        self.assertEqual(third['state'], 'WAITING_ASSET')
        image = assets.pending(self.store)[0]
        self.assertEqual(image['kind'], 'image')
        self.assertIn('甲', image['prompt'])

    def test_real_http_handoff_auth_and_controller_restart(self):
        root = self.root/'http-runtime'
        command = [sys.executable, '-m', 'harness.service', 'serve', '--root', str(root), '--port', '0']
        log = (self.root/'service.log').open('w')
        self.addCleanup(log.close)
        child = subprocess.Popen(command, stdout=log, stderr=log)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        def ready(previous=None):
            deadline = time.monotonic()+60
            while time.monotonic() < deadline:
                try:
                    info = client.request(root, 'GET', 'health')
                    if info['pid'] != previous:
                        return info
                except (OSError, ValueError):
                    pass
                time.sleep(.05)
            self.fail('HTTP controller did not become ready: '+(self.root/'service.log').read_text())
        first = ready()
        production = Production(root)
        job = production.store.admit('handoff', {'max_host_turns': 1})
        # A waiting receipt survives controller death and is visible to a new client.
        with production.store.connection() as db:
            db.execute("UPDATE jobs SET state='WAITING_ASSET' WHERE id=?", (job,))
        info = json.loads((root/'service.json').read_text())
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(info['url']+'/tasks')
        self.assertEqual(error.exception.code, 401)
        child.kill()
        child.wait(timeout=10)
        child = subprocess.Popen(command, stdout=log, stderr=log)
        ready(first['pid'])
        self.assertEqual(client.request(root, 'GET', 'tasks/'+job)['state'], 'WAITING_ASSET')
        self.assertEqual(client.request(root, 'POST', 'tasks/'+job+'/cancel')['state'], 'CANCELLED')
        child.terminate()
        child.wait(timeout=10)
