"""Work-order regression fixtures, NOT Mac/Metal, generated-picture or listening acceptance.

All state/visual observations below are scripted. Network, expensive media and fonts
are replaced only inside tests; production retains Mac-specific rendering/supervision.
"""
import asyncio
import concurrent.futures
import copy
import json
from pathlib import Path
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from PIL import Image

from harness import agent, assets, delivery, inspection, judgments, media, process, speech, story_state as state
from harness.pipeline import Pipeline
from harness.service import Production
from harness.store import Conflict, Store, digest
import test_agent_production as production_fixture
import test_state_patch as state_fixture


class ProtocolLedgerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.production = Production(self.root / 'store')
        self.store = self.production.store

    def job(self, key='job'):
        return self.store.admit(key, {'observer_mode': 'agent'})

    def test_01_entire_round_one_job_partial_receipts_and_requeue(self):
        job = self.job()
        epoch, _ = self.store.claim(job, 'fixture')
        for index in range(3):
            with self.assertRaises(assets.AssetPending):
                assets.request(self.store, job, epoch, f'image-{index}', 'fixture', [])
        assets.wait(self.store, job, epoch)
        other = self.job('other')
        other_epoch, _ = self.store.claim(other, 'fixture')
        with self.assertRaises(assets.AssetPending):
            assets.request(self.store, other, other_epoch, 'not-this-round', 'fixture', [])
        assets.wait(self.store, other, other_epoch)
        pending = [r for r in assets.pending(self.store) if r['job'] == job]
        answer = agent.next_action(self.store)
        self.assertEqual(answer['action'], 'answer_request')
        self.assertEqual(answer['pending_requests'], 3)
        self.assertEqual([r['id'] for r in answer['requests']], [r['id'] for r in pending])
        self.assertEqual(answer['request'], answer['requests'][0])
        self.assertIn('这一轮全部交完', answer['how'])
        image = production_fixture.picture(self.root/'new.png', 1)
        for request in answer['requests'][:2]:
            self.assertEqual(request['submit'], f'POST assets/{request["id"]}/complete')
            assets.complete(self.store, request['id'], image, 'fixture', None)
            self.assertEqual(self.production.status(job)['state'], 'WAITING_ASSET')
        answer = agent.next_action(self.store)
        self.assertEqual(answer['pending_requests'], 1)
        self.assertEqual(answer['requests'][0]['id'], pending[-1]['id'])
        assets.complete(self.store, pending[-1]['id'], image, 'fixture', None)
        self.assertEqual(self.production.status(job)['state'], 'QUEUED')
        self.assertEqual({r['job'] for r in agent.next_action(self.store)['requests']}, {other})

    def test_02_wait_is_derived_from_latest_fenced_phase(self):
        job = self.job()
        epoch, _ = self.store.claim(job, 'fixture')
        answer = agent.next_action(self.store)
        self.assertEqual((answer['action'], answer['stage'], answer['seconds']), ('wait', None, 20))
        for stage, seconds in agent.WAIT_SECONDS.items():
            self.store.set_phase(job, epoch, stage)
            answer = agent.next_action(Store(self.store.root))
            self.assertEqual((answer['stage'], answer['seconds']), (stage, seconds))
        self.assertEqual(self.production.status(job)['stage'], 'checking')
        with self.assertRaises(ValueError):
            self.store.set_phase(job, epoch, 'invented-phase')
        self.store.stop(job)
        self.store.resume(job)
        with self.assertRaises(Conflict):
            self.store.set_phase(job, epoch, 'rendering')

    def test_03_heartbeat_writes_at_most_every_five_seconds_and_keeps_full(self):
        pipeline = Pipeline(self.store, self.job())
        with mock.patch('harness.pipeline.time.monotonic', side_effect=[10., 10.25, 14.99, 15.01]), \
                mock.patch.object(self.store, 'heartbeat', wraps=self.store.heartbeat) as write:
            pipeline.tick()
            first = self.production.status(pipeline.job)['heartbeat']
            pipeline.tick()
            pipeline.tick()
            self.assertEqual(self.production.status(pipeline.job)['heartbeat'], first)
            self.assertEqual(write.call_count, 1)
            pipeline.tick()
            self.assertEqual(write.call_count, 2)
            self.assertGreater(self.production.status(pipeline.job)['heartbeat'], first)
        with self.store.connection() as db:
            self.assertEqual(db.execute('PRAGMA synchronous').fetchone()[0], 2)

    def test_03_heartbeat_shared_by_threads_and_cancellation_not_throttled(self):
        pipeline = Pipeline(self.store, self.job())
        with mock.patch('harness.pipeline.time.monotonic', return_value=12.), \
                mock.patch.object(self.store, 'heartbeat', wraps=self.store.heartbeat) as write:
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda _: pipeline.tick(), range(20)))
            self.assertEqual(write.call_count, 1)
            self.store.stop(pipeline.job)
            with self.assertRaises(Conflict):
                pipeline.tick()
            self.assertEqual(write.call_count, 1)

    def test_06_reference_bytes_rejected_before_receipt_and_new_portrait_accepted(self):
        job = self.job()
        epoch, _ = self.store.claim(job, 'fixture')
        reference = production_fixture.picture(self.root/'reference.png', 1)
        with self.assertRaises(assets.AssetPending):
            assets.request(self.store, job, epoch, 'image', 'fixture', [reference])
        request = assets.pending(self.store)[0]
        with self.assertRaisesRegex(ValueError, '这是参考图'):
            assets.complete(self.store, request['id'], reference, 'fixture')
        with self.store.connection() as db:
            self.assertIsNone(db.execute('SELECT receipt FROM asset_requests WHERE id=?', (request['id'],)).fetchone()[0])
        other = production_fixture.picture(self.root/'different.png', 2)
        receipt = assets.complete(self.store, request['id'], other, 'fixture')
        self.assertEqual(receipt['quality'], 'unreviewed')
        self.assertEqual(receipt['image_hash'], digest(other))

    def test_06_solid_color_and_existing_resolution_limits_still_rejected(self):
        for size in [(576, 1024), (288, 512), (1024, 1024)]:
            image = self.root/f'{size[0]}.png'
            Image.new('RGB', size, '#123456').save(image)
            with self.assertRaises(ValueError):
                judgments.check_image(image)

    def test_11_host_turn_admission_ignored_only_for_agent(self):
        for index, budget in enumerate([1, 0, -1, None, 'not a budget', False]):
            value = {'key': f'agent-{index}', 'kind': 'story', 'story': production_fixture.STORY,
                     'seconds': [10, 60], 'max_host_turns': budget}
            submitted = self.production.submit(value)
            self.assertNotIn('max_host_turns', submitted['spec'])
            self.assertEqual(submitted['budget']['revisions_used'], 0)
            self.assertEqual(submitted['budget']['revision_limit'], 3)
            again = self.production.submit(dict(value, max_host_turns=99))
            self.assertEqual(again['id'], submitted['id'])
        with self.assertRaisesRegex(ValueError, 'host-turn budget'):
            self.production.submit(dict(value, key='legacy', observer_mode='builtin', max_host_turns=0))


class MetalCacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root/'render.swift'
        self.source.write_text('// offline compiler fixture\n')
        self.calls = []
        self.lock = threading.Lock()

    def runner(self, args, directory, tick=lambda: None, **kwargs):
        with self.lock:
            self.calls.append([str(a) for a in args])
        if str(args[0]) == 'swiftc':
            Path(args[-1]).write_bytes(b'NOT AN EXECUTABLE: compiled test fixture')
        else:
            Path(args[-1]).write_bytes(b'NOT A VIDEO: media test fixture')
        return ''

    def test_04_same_source_hits_and_byte_change_misses(self):
        first = media.metal_binary(self.root, self.root, source=self.source, runner=self.runner)
        second = media.metal_binary(self.root, self.root/'another', source=self.source, runner=self.runner)
        self.assertEqual(first, second)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][:2], ['swiftc', '-O'])
        self.assertEqual(first.parent.parent, (self.root/'cache/metal-render').resolve())
        self.source.write_bytes(self.source.read_bytes()+b' ')
        third = media.metal_binary(self.root, self.root, source=self.source, runner=self.runner)
        self.assertNotEqual(first, third)
        self.assertEqual(len(self.calls), 2)

    def test_04_parallel_cache_creation_compiles_once(self):
        gate = threading.Barrier(4)
        def compile_once(_):
            gate.wait(timeout=5)
            return media.metal_binary(self.root, self.root, source=self.source, runner=self.runner)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            paths = list(pool.map(compile_once, range(4)))
        self.assertEqual(len(set(paths)), 1)
        self.assertEqual(len(self.calls), 1)

    def test_04_failed_compilation_never_publishes_partial_binary(self):
        def broken(args, *a, **kw):
            Path(args[-1]).write_bytes(b'partial')
            raise RuntimeError('injected compiler failure')
        with self.assertRaisesRegex(RuntimeError, 'injected'):
            media.metal_binary(self.root, self.root, source=self.source, runner=broken)
        self.assertFalse(list((self.root/'cache').glob('*/**/metal-render')))
        self.assertTrue(media.metal_binary(self.root, self.root, source=self.source, runner=self.runner).is_file())

    def test_04_two_render_directories_share_compilation_and_keep_video_copy(self):
        plan = state_fixture.make_plan(self.root)
        plan['title'] = ''  # No typography claim; leave the production subtitle implementation untouched.
        with mock.patch.object(media, 'subtitle', side_effect=lambda text, size, breaks=(): Image.new('RGBA', size)):
            media.render(plan, self.root/'attempt-one', cache_root=self.root, runner=self.runner)
            boundary = len(self.calls)
            media.render(plan, self.root/'attempt-two', cache_root=self.root, runner=self.runner)
        self.assertEqual(sum(c[0] == 'swiftc' for c in self.calls), 1)
        self.assertFalse(any(c[0] == 'swiftc' for c in self.calls[boundary:]))
        for command in [c for c in self.calls if c[0] == 'ffmpeg']:
            self.assertEqual(command[command.index('-c:v')+1], 'copy')


class SpeechDeadlineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def run_speech(self, events, exception=None):
        async def stream():
            if exception:
                raise exception
            for event in events:
                yield event
        constructor = mock.Mock(return_value=types.SimpleNamespace(stream=stream))
        with mock.patch.dict('sys.modules', {'edge_tts': types.SimpleNamespace(Communicate=constructor)}), \
                mock.patch.object(speech.asyncio, 'sleep', new_callable=mock.AsyncMock):
            try:
                asyncio.run(speech.synthesize('中文夹具', self.root))
                error = None
            except Exception as exc:
                error = exc
        return constructor, error

    def test_05_no_word_boundaries_is_one_attempt(self):
        constructor, error = self.run_speech([{'type': 'audio', 'data': b'x'*1100}])
        self.assertIsInstance(error, speech.InvalidSpeech)
        self.assertEqual(constructor.call_count, 1)
        self.assertFalse((self.root/'speech.mp3').exists())

    def test_05_short_audio_is_one_attempt(self):
        constructor, error = self.run_speech([{'type': 'audio', 'data': b'x'*999},
            {'type': 'WordBoundary', 'offset': 0, 'duration': 10000000, 'text': '中文夹具'}])
        self.assertIsInstance(error, speech.InvalidSpeech)
        self.assertEqual(constructor.call_count, 1)

    def test_05_connections_retry_three_times_other_errors_once(self):
        from aiohttp import ClientConnectionError
        for error, attempts in [(ConnectionError('offline'), 3), (ClientConnectionError('offline'), 3),
                                (ValueError('bad input'), 1)]:
            with self.subTest(error=type(error).__name__):
                constructor, raised = self.run_speech([], error)
                self.assertIsInstance(raised, type(error))
                self.assertEqual(constructor.call_count, attempts)

    def test_05_stream_timeout_is_sixty_seconds_and_bounded_three_attempts(self):
        async def stuck():
            await asyncio.Event().wait()
            yield  # async generator; it must never reach this line
        constructor = mock.Mock(return_value=types.SimpleNamespace(stream=stuck))
        actual_timeout = asyncio.timeout
        deadlines = []
        def fast_timeout(seconds):
            deadlines.append(seconds)
            return actual_timeout(.01)  # Inject time, not a different production deadline.
        with mock.patch.dict('sys.modules', {'edge_tts': types.SimpleNamespace(Communicate=constructor)}), \
                mock.patch.object(speech.asyncio, 'timeout', side_effect=fast_timeout), \
                mock.patch.object(speech.asyncio, 'sleep', new_callable=mock.AsyncMock):
            with self.assertRaises(TimeoutError):
                asyncio.run(speech.synthesize('中文夹具', self.root))
        self.assertEqual(deadlines, [60, 60, 60])
        self.assertEqual(constructor.call_count, 3)

    def test_05_good_stream_returns_audio_and_word_times(self):
        constructor, error = self.run_speech([{'type': 'audio', 'data': b'x'*1000},
            {'type': 'WordBoundary', 'offset': 10000000, 'duration': 5000000, 'text': '中文夹具'}])
        self.assertIsNone(error)
        self.assertEqual(constructor.call_count, 1)
        self.assertEqual(json.loads((self.root/'words.json').read_text())[0]['start'], 1.)


class VoiceConcurrencyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root/'store')
        self.job = self.store.admit('voice', {'observer_mode': 'agent', 'seconds': [10, 60]})
        self.pipeline = Pipeline(self.store, self.job)

    def test_05_three_isolated_voices_overlap_and_keep_outer_timeout(self):
        barrier = threading.Barrier(3)
        entries = []
        lock = threading.Lock()
        def run(args, directory, tick, timeout, name):
            with lock:
                entries.append((Path(directory), time.monotonic(), timeout, name))
            barrier.wait(timeout=5)
            (Path(directory)/'speech.mp3').write_bytes(str(directory).encode())
            (Path(directory)/'words.json').write_text('[]')
        with mock.patch.object(process, 'run', side_effect=run), \
                mock.patch.object(media, 'probe', return_value={'format': {'duration': '5'}}):
            voices, lengths = self.pipeline.voice_track({'shots': [{'text': str(i)} for i in range(3)]})
        self.assertEqual(lengths, [150]*3)
        self.assertEqual(len(voices), 3)
        self.assertEqual(len({d for d, *_ in entries}), 3)
        self.assertTrue(all(timeout == 300 and name == 'tts' for _, _, timeout, name in entries))
        self.assertEqual(self.store.phase(self.job), 'voicing')

    def test_05_no_more_than_four_voices_and_duration_checked_after_all(self):
        lock = threading.Lock()
        active = maximum = done = 0
        four_started = threading.Event()
        def voice(index, shot):
            nonlocal active, maximum, done
            with lock:
                active += 1
                maximum = max(active, maximum)
                if active == 4:
                    four_started.set()
            if not four_started.wait(timeout=5):
                raise AssertionError('Expected four active voices')
            time.sleep(.01)
            with lock:
                active -= 1
                done += 1
            return {'audio': str(index)}, 90
        with mock.patch.object(self.pipeline, 'voice_shot', side_effect=voice):
            voices, lengths = self.pipeline.voice_track({'shots': [{'text': str(i)} for i in range(8)]})
        self.assertEqual(maximum, 4)
        self.assertEqual(done, 8)
        self.assertEqual([v['audio'] for v in voices], list(map(str, range(8))))
        self.assertEqual(lengths, [90]*8)


class BoundPreviewTests(unittest.TestCase):
    """Synthetic evidence/bytes validate binding and verdict control, not visual quality."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root/'store')
        assets.initialize(self.store)
        self.plan = state_fixture.make_plan(self.root)
        self.job = self.store.admit('preview', {'observer_mode': 'agent', 'seconds': [0, 10]})
        self.epoch, _ = self.store.claim(self.job, 'fixture')
        fake_video = self.root/'not-a-video.mp4'
        fake_video.write_bytes(b'Not a video: binding fixture only')
        self.candidate = self.store.candidate(self.job, self.epoch, {
            'artifacts': {'render_plan': self.store.put_json(self.plan), 'video': self.store.put(fake_video)},
            'coverage': list(media.observations(self.plan)), 'policy': 'storygen-v3'})
        samples = {view: self.plan['shots'][0]['path'] for view in media.observations(self.plan)}
        observations = state_fixture.observed(self.plan)
        for observation in observations:
            observation['source_hash'] = digest(self.plan['shots'][0]['path'])
        state_report = state.assess(self.plan, observations)
        state_report.update(scope='actual_decoded_frames', contract_audit={'status': 'passed'})
        self.reports = {k: {'status': 'passed'} for k in ['asr', 'technical', 'motion', 'visual', 'audio']}
        self.reports.update(state=state_report, listening={'status': 'not_run', 'reason': 'No adapter'},
                            identity={'status': 'not_applicable'})
        self.reports['technical']['samples'] = samples
        self.reports['visual']['coverage'] = list(media.observations(self.plan))
        self.reports['motion']['coverage'] = list(media.observations(self.plan))

    def record(self):
        for kind, report in self.reports.items():
            self.store.record_evidence(self.job, self.epoch, self.candidate, kind,
                                       dict(report, kind=kind, subject=self.candidate))
        self.store.select(self.job, self.epoch, 'candidate-selection', {'artifacts': {'candidate': self.candidate}})

    def test_08_bound_preview_only_listening_blocks_release(self):
        self.record()
        result = delivery.export(self.store, self.job)
        self.assertEqual(result['binding']['status'], 'passed')
        self.assertEqual(result['acceptance']['status'], 'accepted_preview')
        self.assertEqual(result['release_blockers'], ['listening'])
        self.assertEqual(result['disposition'], 'preview')
        with self.assertRaisesRegex(Conflict, 'listening'):
            self.store.release(self.job, self.epoch, self.candidate)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM releases').fetchone()[0], 0)

    def test_08_preview_and_release_reject_same_sample_hash_error(self):
        self.reports['state']['observations'][0]['source_hash'] = '0'*64
        self.record()
        preview = delivery.export(self.store, self.job)
        self.assertNotEqual(preview['acceptance']['status'], 'accepted_preview')
        with self.assertRaises(Conflict) as caught:
            self.store.release(self.job, self.epoch, self.candidate)
        self.assertEqual(preview['binding']['reason'], str(caught.exception))
        self.assertIn('technical sample', preview['binding']['reason'])

    def test_08_preview_recomputes_state_instead_of_accepting_written_pass(self):
        self.reports['state']['observations'][0]['value'] = 'on'
        self.record()
        preview = delivery.export(self.store, self.job)
        self.assertNotEqual(preview['acceptance']['status'], 'accepted_preview')
        self.assertIn('visible fact', preview['binding']['reason'])

    def test_08_preview_rejects_missing_visual_coverage(self):
        self.reports['visual']['coverage'].pop()
        self.record()
        result = delivery.export(self.store, self.job)
        self.assertNotEqual(result['acceptance']['status'], 'accepted_preview')
        self.assertIn('coverage', result['binding']['reason'])

    def test_08_preview_rejects_missing_required_evidence(self):
        self.reports.pop('motion')
        self.record()
        result = delivery.export(self.store, self.job)
        self.assertEqual(result['binding']['status'], 'failed')
        self.assertIn('Missing required evidence: motion', result['binding']['reason'])

    def test_08_preview_and_release_share_subject_validation(self):
        self.record()
        # Inject corrupted ledger linkage, not an API capability. Both consumers must fail closed.
        malformed = self.store.put_json(dict(self.reports['state'], kind='state', subject='another-candidate'))
        with self.store.connection() as db:
            db.execute("UPDATE evidence SET artifact=? WHERE candidate=? AND kind='state'", (malformed, self.candidate))
        preview = delivery.export(self.store, self.job)
        with self.assertRaises(Conflict) as caught:
            self.store.release(self.job, self.epoch, self.candidate)
        self.assertEqual(preview['binding']['reason'], str(caught.exception))
        self.assertIn('subject/type', str(caught.exception))
        self.assertNotEqual(preview['acceptance']['status'], 'accepted_preview')

    def test_08_preview_rejects_incomplete_motion_coverage(self):
        self.reports['motion']['coverage'].pop()
        self.record()
        result = delivery.export(self.store, self.job)
        self.assertNotEqual(result['acceptance']['status'], 'accepted_preview')
        self.assertIn('coverage', result['binding']['reason'])

    def test_08_changed_decoded_bytes_cannot_reuse_old_state(self):
        samples = dict(self.reports['technical']['samples'])
        changed = production_fixture.picture(self.root/'changed-sample.png', 2)
        for view, (shot, _) in state.probe_frames(self.plan).items():
            if shot['id'] == 's0':
                samples[view] = str(changed)
        previous = {o['id']: o for o in self.reports['state']['observations']}
        expected_values = {o['id']: o['value'] for o in previous.values()}
        asked = []
        def observe(key, prompt, schema, images, validator, context, routing=None):
            asked.extend(context['expected'])
            return {'observations': [{'id': i, 'visibility': 'visible', 'value': expected_values[i],
                                     'bbox': [.3, .15, .7, .65], 'note': 'scripted fixture, not a quality verdict'}
                                    for i in context['expected']]}
        report = inspection.inspect_states(self.plan, self.root/'reobserve', observe,
                                            samples=samples, reuse=previous, reuse_shots=['s0', 's1'])
        self.assertTrue(asked)
        self.assertTrue(all(i.startswith('s0:') for i in asked))
        for row in report['observations']:
            view = row['id'].rsplit(':', 1)[0]
            self.assertEqual(row['source_hash'], digest(samples[view]))

    def test_09_high_similarity_asr_notes_reach_storyboard_and_get_next(self):
        self.reports['asr'] = {'status': 'uncertain', 'similarity': .94,
                              'edits': [{'expected': '周寻', 'observed': '周巡', 'source_span': [0, 2]}]}
        self.record()
        result = delivery.export(self.store, self.job)
        self.assertEqual(result['acceptance']['status'], 'accepted_preview')
        note = next(n for n in result['acceptance']['notes'] if n['kind'] == 'asr')
        self.assertEqual(note['similarity'], .94)
        self.assertTrue(note['edits'])
        self.assertIn('周寻→周巡', (Path(result['directory'])/'storyboard.md').read_text())
        self.store.finish(self.job, self.epoch, 'REVIEW_REQUIRED')
        answer = agent.next_action(self.store)
        self.assertEqual(answer['action'], 'idle')
        self.assertIn(note, answer['delivered'][0]['notes'])
        self.assertEqual(answer['delivered'][0]['verdict'], 'accepted_preview')

    def test_09_low_similarity_asr_has_both_note_and_reason(self):
        self.reports['asr'] = {'status': 'uncertain', 'similarity': .80,
                              'edits': [{'expected': '没有', 'observed': '有', 'source_span': [0, 2]}]}
        verdict = delivery.acceptance(self.reports, self.plan, [0, 10], False)
        self.assertEqual(verdict['status'], 'needs_revision')
        self.assertTrue(next(n for n in verdict['notes'] if n['kind'] == 'asr')['edits'])
        self.assertEqual(next(r for r in verdict['reasons'] if r['kind'] == 'asr')['action'], 'report_harness_problem')

    def test_09_uncertain_without_edits_is_incomplete_not_silently_accepted(self):
        self.reports['asr'] = {'status': 'uncertain', 'similarity': .94, 'edits': []}
        verdict = delivery.acceptance(self.reports, self.plan, [0, 10], False)
        self.assertEqual(verdict['status'], 'incomplete')
        self.assertIn('edit evidence', verdict['incomplete'][0]['reason'])

    def test_10_storyboard_scopes_with_original_method_and_scope(self):
        self.reports['motion'].update(method='fixture affine comparison', scope='sampled transforms only')
        self.reports['audio'].update(method='fixture loudness measurement')
        self.record()
        result = delivery.export(self.store, self.job)
        text = (Path(result['directory'])/'storyboard.md').read_text()
        for expected in [delivery.MOTION_SCOPE, delivery.AUDIO_SCOPE, 'fixture affine comparison',
                         'sampled transforms only', 'fixture loudness measurement']:
            self.assertIn(expected, text)

    def test_10_storyboard_scope_fallback_without_model_claims(self):
        self.record()
        result = delivery.export(self.store, self.job)
        text = (Path(result['directory'])/'storyboard.md').read_text()
        self.assertIn(delivery.MOTION_SCOPE, text)
        self.assertIn(delivery.AUDIO_SCOPE, text)


class AgentPathTests(unittest.TestCase):
    # Reuse setup helpers only; do not inherit/discover the original test methods again.
    setUp = production_fixture.AgentProductionTests.setUp
    submit = production_fixture.AgentProductionTests.submit
    drive = production_fixture.AgentProductionTests.drive
    _all_requests = production_fixture.AgentProductionTests._all_requests

    def parent(self):
        job = self.submit()
        self.drive(job)
        return job, delivery.export(self.store, job)

    def replacement(self, parent, seed=7):
        return self.production.revise(parent['candidate'], {'key': 'replacement', 'changes': [
            {'kind': 'replace_image', 'shot': 'shot-001', 'path': str(production_fixture.picture(self.root/'replacement.png', seed))}]})['id']

    def test_05_all_voices_finish_before_any_image_request(self):
        job = self.submit()
        done, lock = set(), threading.Lock()
        original_voice, original_request = Pipeline.voice_shot, assets.request
        def voice(pipeline, index, shot):
            result = original_voice(pipeline, index, shot)
            with lock:
                done.add(index)
            return result
        def request(*args, **kwargs):
            self.assertEqual(done, {0, 1}, 'image request overlapped an unfinished TTS')
            return original_request(*args, **kwargs)
        with mock.patch.object(Pipeline, 'voice_shot', new=voice), mock.patch.object(assets, 'request', side_effect=request):
            self.drive(job)
        self.assertGreater(self.agent.drawn, 0)

    def test_05_overlong_voice_never_requests_images(self):
        job = self.submit()
        with mock.patch.object(media, 'probe', return_value={'format': {'duration': '60'}}), \
                mock.patch.object(assets, 'request', side_effect=AssertionError('No drawing before duration gate')):
            _, result = self.drive(job)
        self.assertEqual(result['state'], 'FAILED')
        self.assertTrue(result['reason'].startswith('Brief violation:'))
        self.assertEqual(self.renders, 0)
        self.assertEqual(self.agent.drawn, 0)

    def test_05_authored_uses_same_duration_gate_before_render(self):
        planned = production_fixture.plan_answer()
        for index, shot in enumerate(planned['shots']):
            shot['image'] = str(production_fixture.picture(self.root/f'provided-{index}.png', index+1))
        authored = {k: planned[k] for k in ('title', 'facts', 'shots')}
        job = self.production.submit({'key': 'authored', 'kind': 'story', 'story': production_fixture.STORY,
                                      'seconds': [10, 60], 'authored': authored})['id']
        with mock.patch.object(media, 'probe', return_value={'format': {'duration': '60'}}), \
                mock.patch.object(media, 'render', side_effect=AssertionError('No render for overlong authored voice')):
            _, result = self.drive(job)
        self.assertEqual(result['state'], 'FAILED', result)
        self.assertEqual(result['reason'], 'Brief violation: the narration runs 120.0 s but the brief requires 10-60 s. '
                                         'Write a new story of the right length and submit it with a new key.')

    def test_06_identical_replacement_refused_without_child(self):
        _, parent = self.parent()
        plan = self.store.read_json(self.store.read_json(parent['candidate'])['artifacts']['render_plan'])
        count = len(self.store.list())
        with self.assertRaisesRegex(ValueError, '修订没有换图'):
            self.production.revise(parent['candidate'], {'key': 'unchanged', 'changes': [
                {'kind': 'replace_image', 'shot': 'shot-001', 'path': plan['shots'][1]['path']}]})
        self.assertEqual(len(self.store.list()), count)

    def test_07_failed_replacement_still_stops_metal_and_preserves_parent(self):
        parent_job, parent = self.parent()
        before = self.renders
        child = self.replacement(parent)
        original_answer = self.agent.answer
        def answer(request):
            response = original_answer(request)
            if request.get('validator') == 'state_facts' and request['prompt'].startswith('These are replacement still'):
                self.assertTrue(all(i.startswith('shot-001:') for i in request['context']['expected']))
                for row in response['output']['observations']:
                    row['value'] = 'closed'
            return response
        self.agent.answer = answer
        _, result = self.drive(child)
        self.assertEqual(result['state'], 'REVIEW_REQUIRED', result)
        self.assertEqual(self.renders, before)
        exported = delivery.export(self.store, child)
        self.assertEqual(exported['acceptance']['status'], 'needs_revision')
        self.assertIsNone(exported['video'])
        self.assertFalse((Path(exported['directory'])/'video.mp4').exists())
        self.assertTrue(all('静帧状态失败' in reason['detail'] for reason in exported['acceptance']['reasons']))
        self.assertEqual(delivery.export(self.store, parent_job)['candidate'], parent['candidate'])
        self.assertEqual(agent.next_action(self.store)['action'], 'revise')
        self.assertEqual(agent.next_action(self.store)['static_used'], 1)
        self.assertEqual(agent.next_action(self.store)['revisions_used'], 0)

    def test_07_passed_still_then_metal_and_decoded_observations(self):
        _, parent = self.parent()
        before = self.renders
        child = self.replacement(parent)
        self.drive(child)
        self.assertEqual(self.renders, before+1)
        requests = self._all_requests(child)
        still = [r for r in requests if r['prompt'].startswith('These are replacement still')]
        decoded = [r for r in requests if r.get('validator') == 'state_facts' and r not in still]
        self.assertTrue(still)
        self.assertTrue(decoded)
        self.assertTrue(all(i.startswith('shot-001:') for r in still for i in r['context']['expected']))
        for kind in ['visual', 'identity']:
            self.assertTrue([r for r in requests if r.get('validator') == kind])
        result = delivery.export(self.store, child)
        self.assertEqual(result['binding']['status'], 'passed')
        self.assertEqual(result['acceptance']['status'], 'accepted_preview')
        self.assertTrue({'technical', 'asr', 'motion', 'audio', 'state', 'visual', 'identity'} <= result['checks'].keys())

    def test_07_contract_only_carries_same_video_without_static_gate(self):
        _, parent = self.parent()
        plan = self.store.read_json(self.store.read_json(parent['candidate'])['artifacts']['render_plan'])
        # Same rules are a legal non-weakening revision; only the review is forked.
        before = self.renders
        child = self.production.revise(parent['candidate'], {'key': 'contract-only', 'changes': [
            {'kind': 'contract', 'value': plan['state_contract']}]})['id']
        self.drive(child)
        self.assertEqual(self.renders, before)
        self.assertFalse([r for r in self._all_requests(child) if r['prompt'].startswith('These are replacement still')])
        result = delivery.export(self.store, child)
        self.assertEqual(result['video_sha256'], parent['video_sha256'])
        self.assertEqual(self.store.read_json(result['evidence']['technical'])['reused_from'], parent['candidate'])

    def test_07_camera_and_caption_pixel_edits_get_scoped_static_gate(self):
        _, parent = self.parent()
        plan = self.store.read_json(self.store.read_json(parent['candidate'])['artifacts']['render_plan'])
        page = plan['captions'][0]
        for kind, shot, change in [
            ('camera', 'shot-001', {'kind': 'camera', 'shot': 'shot-001', 'camera': {'zoom': [1.02, 1.12], 'focus': [.5, .35]}}),
            ('caption', 'shot-000', {'kind': 'caption_timing', 'index': 0, 'start': page['start'], 'end': page['end']-1})]:
            with self.subTest(kind=kind):
                child = self.production.revise(parent['candidate'], {'key': 'pixel-'+kind, 'changes': [change]})['id']
                self.drive(child)
                still = [r for r in self._all_requests(child) if r['prompt'].startswith('These are replacement still')]
                self.assertTrue(still)
                self.assertTrue(all(i.startswith(shot+':') for r in still for i in r['context']['expected']))

    def test_07_failed_static_can_be_fixed_without_losing_parent_or_inventing_video(self):
        parent_job, parent = self.parent()
        child = self.replacement(parent)
        answer = self.agent.answer
        def wrong(request):
            result = answer(request)
            if request.get('validator') == 'state_facts' and request['prompt'].startswith('These are replacement still'):
                for row in result['output']['observations']:
                    row['value'] = 'closed'
            return result
        self.agent.answer = wrong
        _, result = self.drive(child)
        self.assertEqual(result['verdict'], 'needs_revision')
        failed = delivery.export(self.store, child)
        self.agent.answer = answer
        fixed = self.production.revise(failed['candidate'], {'key': 'fix-blocked', 'changes': [
            {'kind': 'replace_image', 'shot': 'shot-001', 'path': str(production_fixture.picture(self.root/'fixed-again.png', 6))}]})['id']
        _, result = self.drive(fixed)
        self.assertEqual(result['state'], 'REVIEW_REQUIRED', result)
        self.assertEqual(result['verdict'], 'accepted_preview')
        self.assertEqual(self.production.status(fixed)['budget']['revisions_used'], 1)
        self.assertEqual(self.production.status(fixed)['budget']['static_used'], 1)
        self.assertEqual(self.renders, 2)  # Original, then successful grandchild; failed child never rendered.
        self.assertIsNone(delivery.export(self.store, child)['video'])
        self.assertEqual(delivery.export(self.store, parent_job)['candidate'], parent['candidate'])

    def test_07_pending_still_survives_resume_without_render_or_duplicate_requests(self):
        _, parent = self.parent()
        child = self.replacement(parent)
        before = self.renders
        result = Pipeline(self.store, child).execute()  # contract audit
        for request in assets.pending(self.store):
            assets.complete_judgment(self.store, request['id'], self.agent.answer(request)['output'])
        result = Pipeline(self.store, child).execute()  # static observations outstanding
        self.assertEqual(result['state'], 'WAITING_ASSET')
        requests = agent.next_action(self.store)['requests']
        self.assertTrue(all(r['prompt'].startswith('These are replacement still') for r in requests))
        self.store.resume(child)
        result = Pipeline(self.store, child).execute()
        self.assertEqual(result['state'], 'WAITING_ASSET')
        self.assertEqual(agent.next_action(self.store)['requests'], requests)
        self.assertEqual(self.renders, before)

    def test_11_agent_never_enters_effects_budget_or_host_lock(self):
        job = self.production.submit({'kind': 'story', 'key': 'one-turn', 'story': production_fixture.STORY,
                                      'seconds': [10, 60], 'max_host_turns': 1})['id']
        original_resource = process.Resource
        def resource(path, *args, **kwargs):
            self.assertNotEqual(Path(path).name, 'host.lock')
            return original_resource(path, *args, **kwargs)
        with mock.patch.object(self.store, 'begin_effect', side_effect=AssertionError('legacy effects called')), \
                mock.patch.object(self.store, 'reserve_budget', side_effect=AssertionError('legacy budget called')), \
                mock.patch.object(self.store, 'close_budget', side_effect=AssertionError('legacy budget close called')), \
                mock.patch.object(process, 'Resource', side_effect=resource), \
                mock.patch('harness.host.Host.call', side_effect=AssertionError('Host called')):
            _, result = self.drive(job)
        self.assertEqual(result['state'], 'REVIEW_REQUIRED')
        self.assertGreater(len([r for r in self._all_requests(job) if r['kind'] == 'judgment']), 1)
        self.assertEqual(delivery.export(self.store, job)['acceptance']['status'], 'accepted_preview')
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM effects WHERE job=?', (job,)).fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM budget_holds WHERE job=?', (job,)).fetchone()[0], 0)
        self.assertEqual(agent.next_action(self.store)['delivered'][0]['revisions_used'], 0)

    def test_agent_asr_resume_keeps_media_and_does_not_reissue_observations(self):
        job = self.submit()
        run = process.run
        def fail_asr(*args, **kwargs):
            if kwargs.get('name', '').startswith('asr'):
                raise TimeoutError('fixture unavailable ASR')
            return run(*args, **kwargs)
        with mock.patch.object(process, 'run', side_effect=fail_asr):
            self.drive(job)
        previous = delivery.export(self.store, job)
        self.assertEqual(previous['acceptance']['status'], 'incomplete')
        self.assertEqual(agent.next_action(self.store)['action'], 'resume')
        count = len(self._all_requests(job))
        rendered = self.renders
        self.store.resume(job)
        with mock.patch.object(self.store, 'reserve_budget', side_effect=AssertionError('agent cannot reserve host budget')):
            rounds, result = self.drive(job)
        self.assertEqual(rounds, 0)
        self.assertEqual(result['verdict'], 'accepted_preview', result)
        current = delivery.export(self.store, job)
        self.assertNotEqual(current['candidate'], previous['candidate'])
        self.assertEqual(current['video_sha256'], previous['video_sha256'])
        self.assertEqual(len(self._all_requests(job)), count)
        self.assertEqual(self.renders, rendered)
        self.assertEqual(json.loads((Path(previous['directory'])/'manifest.json').read_text())['checks']['asr'], 'not_run')

    def test_11_retained_status_progress_and_delivery_agree_with_lineage(self):
        _, parent = self.parent()
        child = self.replacement(parent)
        answer = agent.next_action(self.store)
        self.assertEqual(answer['progress']['films_in_progress'][0]['revisions_used'], 0)
        self.assertEqual(answer['progress']['films_in_progress'][0]['static_used'], 1)
        pipeline = Pipeline(self.store, child)
        self.assertEqual(pipeline.retained('RUNNING', '')['budget']['static_used'], 1)
        result = pipeline.execute()
        self.assertEqual(result['budget']['static_used'], 1)
        for request in assets.pending(self.store):
            assets.complete_judgment(self.store, request['id'], self.agent.answer(request)['output'])
        self.drive(child)
        self.assertEqual(self.production.status(child)['budget']['revisions_used'], 1)
        self.assertEqual(self.production.status(child)['budget']['static_used'], 0)
        delivered = agent.next_action(self.store)['delivered'][0]
        self.assertEqual(delivered['revisions_used'], 1)
        self.assertEqual(delivered['revision_limit'], 3)

    def test_invariant_contract_cannot_be_weakened(self):
        _, parent = self.parent()
        plan = self.store.read_json(self.store.read_json(parent['candidate'])['artifacts']['render_plan'])
        contract = copy.deepcopy(plan['state_contract'])
        contract['shots'][0]['constraints'][0]['allowed'].append('open')
        with self.assertRaises(ValueError):
            self.production.revise(parent['candidate'], {'key': 'weaker', 'changes': [{'kind': 'contract', 'value': contract}]})


class SharedInstructionTests(unittest.TestCase):
    def test_frame_guidance_and_completion_rule_match_every_public_surface(self):
        root = Path(__file__).resolve().parents[1]
        for file in ['README.md', 'skills/storygen-production/SKILL.md']:
            text = (root/file).read_text()
            self.assertIn(agent.FRAME_GUIDANCE, text)
            self.assertIn('做完只看 verdict', text)
            self.assertIn(delivery.MOTION_SCOPE, text)
            self.assertIn(delivery.AUDIO_SCOPE, text)
            self.assertNotIn('GET next` 每次只给一件事', text)
        self.assertIn(agent.FRAME_GUIDANCE, agent.HOW['image'])

    def test_state_rpc_cannot_submit_handwritten_passed(self):
        value = {'observations': [{'id': 'shot:state-0:lamp', 'visibility': 'visible', 'value': 'on',
                                  'bbox': [.1, .1, .8, .8], 'note': 'fixture', 'status': 'passed'}]}
        with self.assertRaisesRegex(ValueError, 'outside the schema'):
            judgments.validate('state_facts', inspection.FACT_SCHEMA, value,
                               {'expected': ['shot:state-0:lamp'], 'vocabulary': {'shot:state-0:lamp': ['off', 'on']}})
