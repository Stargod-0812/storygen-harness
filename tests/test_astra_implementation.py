
"""Offline control regressions. No generated image, network speech or Metal production."""
import concurrent.futures
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from PIL import Image
from harness import agent, assets, client, delivery, inspection, judgments, media, process, speech, story_state
from harness.pipeline import Pipeline, PLAN_SCHEMA, JUDGE_SCHEMA, NeedsReview
from harness.service import Production
from harness.store import Conflict, Store, canonical, digest
import test_agent_production as film_fixture
import test_state_patch as state_fixture


class LocalRuntime(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.production = Production(self.root/'runtime')
        self.store = self.production.store
        self.job = self.store.admit('private-story-key', {'observer_mode': 'agent'}, controller='local')
        self.epoch, _ = self.store.claim(self.job, 'fixture-worker')

    def registered(self, name, role):
        record = self.store.register_client(name, role)
        return self.production.authenticate({'Authorization': 'Bearer '+record['token'],
                                            'X-StoryGen-Client': name, 'X-StoryGen-Role': role}, 'master-fixture')

    def image(self, name):
        with self.assertRaises(assets.AssetPending):
            assets.request(self.store, self.job, self.epoch, name, 'Draw one full-frame illustration', [])
        return next(r for r in assets.pending(self.store) if r['kind'] == 'image' and r['id'])

    def judgment(self, name, validator='visual', route=None, ids=None, prompt='Look at actual pixels only'):
        ids = ids or [name]
        schema = JUDGE_SCHEMA if validator == 'visual' else inspection.FACT_SCHEMA
        context = {'expected': ids, 'vocabulary': {i: ['off', 'on'] for i in ids}, 'hidden_plan': 'NEVER_LEAK_THIS_STORY'}
        with self.assertRaises(assets.AssetPending):
            assets.request_judgment(self.store, self.job, self.epoch, name, prompt, schema, [],
                                    validator=validator, context=context, routing=route)
        with self.store.connection() as db:
            return db.execute('SELECT id FROM asset_requests WHERE job=? AND key=?', (self.job, name)).fetchone()['id']

    def answer(self, ids):
        return {'observations': [{'id': i, 'status': 'passed', 'defect': 'Fixture reports only the supplied frame',
                                 'repair': '', 'bbox': [], 'category': 'image'} for i in ids]}

    def expire(self, ident):
        with self.store.connection() as db:
            db.execute('UPDATE asset_requests SET dispatch_expires=0 WHERE id=?', (ident,))


class DispatchBoundaries(LocalRuntime):
    def test_draw_caps_inflight_at_four_under_concurrency(self):
        for i in range(12):
            self.image(str(i))
        barrier = threading.Barrier(2)
        def claim(name):
            barrier.wait(timeout=5)
            return self.store.claim_requests(name, 'draw', limit=999)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            a, b = list(pool.map(claim, ['a', 'b']))
        self.assertEqual((len(a), len(b)), (4, 4))
        self.assertFalse({r['id'] for r in a} & {r['id'] for r in b})
        again = self.store.claim_requests('a', 'draw', limit=999)
        self.assertEqual({r['id'] for r in a}, {r['id'] for r in again})
        self.assertTrue(all(r['reconcile_only'] for r in again))

    def test_image_expiry_never_reauthorizes_even_after_renewal(self):
        self.image('one')
        first = self.store.claim_requests('a', 'draw')[0]
        self.expire(first['id'])
        self.assertEqual(self.store.claim_requests('b', 'draw'), [])
        for _ in range(3):
            restored = self.store.claim_requests('a', 'draw')[0]
            self.assertTrue(restored['reconcile_only'])
            self.assertEqual(restored['generation'], first['generation'])
        image = film_fixture.picture(self.root/'new.png', 6)
        assets.complete(self.store, first['id'], image, 'fixture', client='a', generation=first['generation'])
        self.assertEqual(self.store.claim_requests('b', 'draw'), [])

    def test_image_identical_retry_still_requires_owner_and_generation(self):
        self.image('one')
        first = self.store.claim_requests('a', 'draw')[0]
        image = film_fixture.picture(self.root/'new.png', 6)
        kw = {'client': 'a', 'generation': first['generation']}
        receipt = assets.complete(self.store, first['id'], image, 'fixture', **kw)
        with self.store.connection() as db:
            count = db.execute('SELECT count(*) FROM events').fetchone()[0]
        self.assertEqual(assets.complete(self.store, first['id'], image, 'fixture', **kw), receipt)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM events').fetchone()[0], count)
        for bad in ({'client': 'b', 'generation': first['generation']}, {'client': 'a'}, {}):
            with self.assertRaises(Conflict):
                assets.complete(self.store, first['id'], image, 'fixture', **bad)

    def test_observation_aba_generation_and_late_duplicate(self):
        ident = self.judgment('frame')
        first = self.store.claim_requests('a', 'review')[0]
        self.expire(ident)
        second = self.store.claim_requests('b', 'review')[0]
        self.expire(ident)
        third = self.store.claim_requests('a', 'review')[0]
        self.assertEqual([first['generation'], second['generation'], third['generation']], [1, 2, 3])
        output = self.answer(['frame'])
        for name, generation in [('a', 1), ('b', 2), ('a', None)]:
            with self.assertRaises(Conflict):
                assets.complete_judgment(self.store, ident, output, client=name, generation=generation)
        assets.complete_judgment(self.store, ident, output, client='a', generation=3)
        with self.assertRaises(Conflict):
            assets.complete_judgment(self.store, ident, output, client='a', generation=1)
        self.assertEqual(assets.complete_judgment(self.store, ident, output, client='a', generation=3), output)

    def test_same_observer_can_renew_without_generation_change(self):
        self.judgment('frame')
        first = self.store.claim_requests('a', 'review')[0]
        self.expire(first['id'])
        second = self.store.claim_requests('a', 'review')[0]
        self.assertEqual(first['generation'], second['generation'])

    def test_insertion_after_migration_keeps_explicit_columns(self):
        self.judgment('first')
        self.store.claim_requests('a', 'review')
        self.image('after-migration')
        self.assertEqual(len(assets.pending(self.store)), 2)
        with self.store.connection() as db:
            self.assertEqual(db.execute('PRAGMA synchronous').fetchone()[0], 2)

    def test_review_gets_only_known_observation_families_and_no_private_fields(self):
        for validator in ('story_plan', 'audit', 'contract_fix', 'shot_resplit', 'preservation'):
            self.judgment(validator, validator, prompt='NEVER_LEAK_THIS_STORY')
        self.judgment('frame')
        review = self.registered('reader', 'review')
        answer = self.production.dispatch('GET', '/next', {}, review)
        self.assertEqual([r['validator'] for r in answer['requests']], ['visual'])
        self.assertNotIn('NEVER_LEAK_THIS_STORY', canonical(answer))
        for endpoint in ('/assets', '/tasks', '/tasks/'+self.job):
            projected = self.production.dispatch('GET', endpoint, {}, review)
            text = canonical(projected)
            for forbidden in ('NEVER_LEAK_THIS_STORY', 'private-story-key', 'hidden_plan', 'story_plan'):
                self.assertNotIn(forbidden, text)
        self.assertFalse((self.store.root/'deliveries').exists())

    def test_unknown_or_legacy_judgment_is_not_claimable_by_review(self):
        self.judgment('unknown', validator=None)
        self.assertEqual(self.store.claim_requests('a', 'review'), [])

    def test_registered_role_cannot_be_changed_by_headers_or_shared_master(self):
        entry = self.store.register_client('reader', 'review')
        for headers in ({'Authorization': 'Bearer '+entry['token'], 'X-StoryGen-Role': 'controller'},
                        {'Authorization': 'Bearer master-fixture', 'X-StoryGen-Client': 'reader'},
                        {'Authorization': 'Bearer master-fixture', 'X-StoryGen-Role': 'review'}):
            with self.assertRaises(PermissionError):
                self.production.authenticate(headers, 'master-fixture')
        with self.assertRaises(Conflict):
            self.store.register_client('reader', 'controller')

    def test_worker_cannot_write_control_endpoints(self):
        review = self.registered('reader', 'review')
        for endpoint in ('/tasks', '/clients', '/tasks/'+self.job+'/cancel', '/candidates/'+'a'*64+'/revise'):
            with self.assertRaises(Conflict):
                self.production.dispatch('POST', endpoint, {}, review)

    def test_atomic_idempotency_key_does_not_transfer_controller(self):
        def admit(name):
            try:
                return self.store.admit('shared-key', {'observer_mode': 'agent'}, controller=name)
            except Conflict:
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            values = list(pool.map(admit, ['author-a', 'author-b']))
        self.assertEqual(sum(v is not None for v in values), 1)
        job = next(v for v in values if v)
        owner = self.store.job_controller(job)
        with self.assertRaises(Conflict):
            self.store.bind_controller(job, 'another-author')
        self.assertEqual(self.store.job_controller(job), owner)

    def test_raw_parent_submission_cannot_bypass_revision_validation(self):
        with self.assertRaises(Conflict):
            self.production.submit({'key': 'shortcut', 'kind': 'story', 'story': film_fixture.STORY,
                                    'seconds': [10, 60], 'parent': 'a'*64, 'changes': []})


class ResplitRecovery(LocalRuntime):
    def setUp(self):
        super().setUp()
        self.store.finish(self.job, self.epoch, 'REVIEW_REQUIRED')
        self.store.resume(self.job)
        self.pipeline = Pipeline(self.store, self.job)
        self.epoch = self.pipeline.epoch
        self.pipeline.spec['seconds'] = [10, 60]
        self.original_plan = film_fixture.plan_answer()
        self.corrected = copy.deepcopy(self.original_plan)
        last = self.corrected['shots'].pop()
        cut = len(last['text'])//2
        self.corrected['shots'] += [dict(copy.deepcopy(last), text=last['text'][:cut]),
                                    dict(copy.deepcopy(last), text=last['text'][cut:])]
        self.context = {'narration': film_fixture.STORY, 'original_texts': [s['text'] for s in self.original_plan['shots']],
                        'overlong': [1], 'original_plan': self.original_plan}
        self.calls = []
        self.child_frames = 180

    def voice(self, index, shot):
        self.calls.append(shot['text'])
        path = self.root/('voice-'+hashlib.sha256(shot['text'].encode()).hexdigest())
        path.write_bytes(b'fixture audio '+shot['text'].encode())
        frames = 600 if shot['text'] == self.original_plan['shots'][1]['text'] else (
                 150 if shot['text'] == self.original_plan['shots'][0]['text'] else self.child_frames)
        return {'audio': self.store.put(path), 'words': self.store.put_json([{'text': shot['text'], 'start': 0, 'end': frames/30}])}, frames

    def drive(self, audit='passed'):
        planned = copy.deepcopy(self.original_plan)
        for _ in range(5):
            try:
                result = self.pipeline.voice_track(planned)
                return planned, result
            except assets.AssetPending:
                for req in assets.pending(self.store):
                    self.assertIn(req.get('validator'), {'shot_resplit', 'audit'})
                    output = self.corrected if req['validator'] == 'shot_resplit' else {
                        'status': audit, 'issues': [] if audit == 'passed' else ['Fixture audit rejects the new shot contract']}
                    assets.complete_judgment(self.store, req['id'], output)
        self.fail('resplit did not converge within its fixed request set')

    def test_mapping_keeps_untouched_shots_and_contract(self):
        self.assertEqual(judgments.shot_resplit(self.corrected, self.context), [0, 1, 1])
        altered = copy.deepcopy(self.corrected)
        altered['shots'][0]['camera']['zoom'] = [1.1, 1.2]
        with self.assertRaisesRegex(ValueError, 'unchanged'):
            judgments.shot_resplit(altered, self.context)

    def test_resplit_cannot_weaken_rules_or_change_characters(self):
        altered = copy.deepcopy(self.corrected)
        altered['shots'][1]['constraints'][0]['allowed'] = ['open', 'closed']
        with self.assertRaisesRegex(ValueError, 'widened'):
            judgments.shot_resplit(altered, self.context)
        altered = copy.deepcopy(self.corrected)
        altered['characters'][0]['description'] += ' changed'
        with self.assertRaisesRegex(ValueError, 'characters'):
            judgments.shot_resplit(altered, self.context)

    def test_resplit_requires_contiguous_exact_text(self):
        altered = copy.deepcopy(self.corrected)
        altered['shots'][1]['text'] += '。'
        with self.assertRaisesRegex(ValueError, 'exactly'):
            judgments.shot_resplit(altered, self.context)

    def test_only_new_segments_are_voiced_and_mapping_is_durable(self):
        with mock.patch.object(self.pipeline, 'voice_shot', side_effect=self.voice):
            planned, (voices, lengths) = self.drive()
        self.assertEqual(planned, self.corrected)
        self.assertEqual(lengths, [150, 180, 180])
        self.assertEqual(self.calls.count(self.original_plan['shots'][0]['text']), 1)
        self.assertEqual(self.calls.count(self.original_plan['shots'][1]['text']), 1)
        self.assertEqual(len(self.calls), 4)
        with self.store.connection() as db:
            stages = {r['name'] for r in db.execute('SELECT name FROM stages WHERE job=?', (self.job,))}
        self.assertTrue({'voice-track-original', 'shot-resplit-mapping', 'voice-track-resplit'} <= stages)
        self.assertNotIn('resplit_used', self.pipeline.spec)
        with mock.patch.object(self.pipeline, 'voice_shot', side_effect=AssertionError('No cached voice may run again')):
            _, again = self.drive()
        self.assertEqual(again, (voices, lengths))

    def test_failed_resplit_audit_stops_before_child_voice_or_images(self):
        with mock.patch.object(self.pipeline, 'voice_shot', side_effect=self.voice):
            with self.assertRaises(NeedsReview):
                self.drive(audit='failed')
        self.assertEqual(len(self.calls), 2)
        with self.store.connection() as db:
            requests = [json.loads(r['request']) for r in db.execute('SELECT request FROM asset_requests')]
        self.assertFalse([r for r in requests if r['kind'] == 'image'])

    def test_second_overlong_result_stops_and_resume_keeps_all_audio(self):
        self.child_frames = 600
        with mock.patch.object(self.pipeline, 'voice_shot', side_effect=self.voice):
            with self.assertRaisesRegex(NeedsReview, '仅允许一轮'):
                self.drive()
        self.assertEqual(len(self.calls), 4)
        self.store.finish(self.job, self.epoch, 'REVIEW_REQUIRED', 'single resplit exhausted')
        self.store.resume(self.job)
        self.pipeline = Pipeline(self.store, self.job)
        self.pipeline.spec['seconds'] = [10, 60]
        with mock.patch.object(self.pipeline, 'voice_shot', side_effect=AssertionError('No retry of accepted voices')):
            with self.assertRaises(NeedsReview):
                self.drive()
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM asset_requests').fetchone()[0], 2)
        action = agent.next_action(self.store)
        self.assertNotEqual(action.get('action'), 'rewrite_story')

    def test_identical_lines_share_one_voice_call(self):
        with mock.patch.object(self.pipeline, 'voice_shot', side_effect=self.voice):
            voices, lengths = self.pipeline._record_voices({'shots': [self.original_plan['shots'][0]]*4})
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(voices, [voices[0]]*4)

    def test_legacy_index_tts_cache_reused_by_exact_inputs(self):
        shot = self.original_plan['shots'][0]
        voice, _ = self.voice(0, shot)
        inputs = {'text': shot['text'], 'voice': speech.VOICE, 'boundary': speech.BOUNDARY}
        self.store.stage(self.job, self.epoch, 'tts-7', story_state.key(inputs), {'artifacts': voice})
        with mock.patch.object(process, 'run', side_effect=AssertionError('Must reuse legacy TTS')),              mock.patch.object(media, 'probe', return_value={'format': {'duration': '5'}}):
            result, frames = self.pipeline.voice_shot(7, shot)
        self.assertEqual(result, voice)
        self.assertEqual(frames, 150)

    def test_voice_configuration_change_cannot_hit_legacy_cache(self):
        shot = self.original_plan['shots'][0]
        voice, _ = self.voice(0, shot)
        inputs = {'text': shot['text'], 'voice': speech.VOICE, 'boundary': speech.BOUNDARY}
        self.store.stage(self.job, self.epoch, 'tts-0', story_state.key(inputs), {'artifacts': voice})
        with mock.patch.object(speech, 'VOICE', 'fixture-other-voice'),              mock.patch.object(process, 'run', side_effect=RuntimeError('New configuration requested')):
            with self.assertRaisesRegex(RuntimeError, 'New configuration'):
                self.pipeline.voice_shot(0, shot)


    def test_resplit_first_shot_reuses_shifted_following_audio_and_rebuilds_timeline(self):
        first, following = copy.deepcopy(self.original_plan['shots'])
        cut = len(first['text'])//2
        self.corrected['shots'] = [dict(copy.deepcopy(first), text=first['text'][:cut]),
                                   dict(copy.deepcopy(first), text=first['text'][cut:]), following]
        def voice(index, shot):
            value, _ = self.voice(index, shot)
            length = 600 if shot['text'] == first['text'] else (150 if shot['text'] == following['text'] else 180)
            return value, length
        with mock.patch.object(self.pipeline, 'voice_shot', side_effect=voice):
            planned, (voices, lengths) = self.drive()
        self.assertEqual(lengths, [180, 180, 150])
        self.assertEqual(self.calls.count(following['text']), 1)
        self.assertEqual(len(self.calls), 4)
        source = self.root/'source.txt'
        source.write_text(film_fixture.STORY)
        self.pipeline.spec['source'] = self.store.put(source)
        image = self.store.put(film_fixture.picture(self.root/'timeline.png', 6))
        refs = {c['id']: image for c in planned['characters']}
        with mock.patch.object(media, 'caption_words', side_effect=lambda text, words, offset, frames:
                [{'text': text, 'start': offset, 'end': offset+frames}]),              mock.patch.object(media, 'subtitle', return_value=Image.new('RGBA', (1, 1))),              mock.patch.object(process, 'run', side_effect=lambda args, *a, **kw: Path(args[-1]).write_bytes(b'fixture concatenation')),              mock.patch.object(self.pipeline, 'write_bed', side_effect=lambda path, *args: Path(path).write_bytes(b'fixture music')):
            assembled = self.pipeline.assemble_plan(planned, voices, lengths, refs, [image]*3)
        self.assertEqual([(s['start'], s['end']) for s in assembled['shots']], [(0, 180), (180, 360), (360, 510)])
        self.assertEqual([(c['start'], c['end']) for c in assembled['captions']], [(0, 180), (180, 360), (360, 510)])
        self.assertEqual(assembled['frames'], 510)
        self.assertEqual([r['shot'] for r in assembled['state_contract']['shots']], ['shot-000', 'shot-001', 'shot-002'])

    def test_resplit_rechecks_total_duration_without_drawing(self):
        self.pipeline.spec['seconds'] = [10, 30]
        self.child_frames = 510  # Each child fits 18s; total 39s violates the original brief.
        with mock.patch.object(self.pipeline, 'voice_shot', side_effect=self.voice):
            with self.assertRaisesRegex(ValueError, 'Brief violation'):
                self.drive()
        self.assertEqual(len(self.calls), 4)
        with self.store.connection() as db:
            self.assertFalse([r for r in db.execute('SELECT request FROM asset_requests')
                              if json.loads(r['request'])['kind'] == 'image'])


class ProtocolEndToEnd(unittest.TestCase):
    def fixture(self):
        case = film_fixture.AgentProductionTests('test_story_to_accepted_preview_in_few_rounds_without_codex')
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def test_no_role_local_get_next_completes_the_existing_flow(self):
        case = self.fixture()
        context = case.production.authenticate({'Authorization': 'Bearer fixture-master'}, 'fixture-master')
        self.assertEqual((context['client_id'], context['role'], context['cooperative']), ('local', 'controller', False))
        job = case.submit()
        for _ in range(10):
            result = Pipeline(case.store, job).execute()
            if result['state'] != 'WAITING_ASSET':
                break
            action = case.production.dispatch('GET', '/next', {}, context)
            self.assertEqual(action['action'], 'answer_request')
            for request in action['requests']:
                case.production.dispatch('POST', '/assets/'+request['id']+'/complete', case.agent.answer(request), context)
        else:
            self.fail('Legacy local flow did not complete')
        self.assertEqual(delivery.export(case.store, job)['acceptance']['status'], 'accepted_preview')
        self.assertEqual(delivery.export(case.store, job)['checks']['listening'], 'not_run')

    def test_cooperative_controller_draw_review_complete_without_leaking_plan(self):
        case = self.fixture()
        contexts = {}
        for name, role in [('writer', 'controller'), ('painter', 'draw'), ('reviewer', 'review')]:
            record = case.store.register_client(name, role)
            contexts[role] = case.production.authenticate({'Authorization': 'Bearer '+record['token']}, 'master')
        job = case.production.submit({'kind': 'story', 'key': 'cooperative', 'story': film_fixture.STORY,
                                      'seconds': [10, 60]}, client_id='writer')['id']
        for _ in range(12):
            result = Pipeline(case.store, job).execute()
            if result['state'] != 'WAITING_ASSET':
                break
            for role, context in contexts.items():
                action = case.production.dispatch('GET', '/next', {}, context)
                for request in action.get('requests', []):
                    if role == 'review':
                        self.assertIn(request['validator'], assets.REVIEW_VALIDATORS)
                        self.assertNotIn(film_fixture.STORY, canonical(request))
                    payload = dict(case.agent.answer(request), generation=request['generation'])
                    case.production.dispatch('POST', '/assets/'+request['id']+'/complete', payload, context)
        else:
            self.fail('Cooperative fixture did not complete')
        exported = delivery.export(case.store, job)
        self.assertEqual(exported['acceptance']['status'], 'accepted_preview', exported['acceptance'])
        self.assertEqual(case.store.job_controller(job), 'writer')
        fixed = film_fixture.picture(case.root/'fixed-owner.png', 7)
        change = {'key': 'child', 'changes': [{'kind': 'replace_image', 'shot': 'shot-001', 'path': str(fixed)}]}
        for owner in (None, 'painter', 'reviewer', 'stranger'):
            with self.assertRaises(Conflict):
                case.production.revise(exported['candidate'], change, client_id=owner)
        child = case.production.revise(exported['candidate'], change, client_id='writer')
        self.assertEqual(case.store.job_controller(child['id']), 'writer')
        with self.assertRaises(Conflict):
            case.store.assert_controller(child['id'], 'local')


class FactualConflictIntegration(LocalRuntime):
    def setUp(self):
        super().setUp()
        self.plan = state_fixture.make_plan(self.root)
        self.sample = str(self.root/'on.png')
        self.samples = {i: self.sample for i in media.observations(self.plan)}
        video = self.root/'fixture.mp4'
        video.write_bytes(b'Not a video: evidence-protocol fixture')
        self.candidate = self.store.candidate(self.job, self.epoch, {
            'artifacts': {'render_plan': self.store.put_json(self.plan), 'video': self.store.put(video),
                          'audio': self.store.put(self.plan['audio'])},
            'coverage': list(media.observations(self.plan)), 'policy': 'storygen-v3'})
        self.pipeline = object.__new__(Pipeline)
        self.pipeline.store, self.pipeline.job, self.pipeline.epoch = self.store, self.job, self.epoch
        self.pipeline.spec = {'observer_mode': 'agent', 'max_visual_escalations': 12}
        self.pipeline.directory = self.root/'pipeline'
        self.pipeline.directory.mkdir()
        self.registered('observer-a', 'review')
        self.registered('observer-b', 'review')
        self.registered('observer-c', 'review')

    def inspect(self):
        return inspection.inspect_states(self.plan, self.root/'state', self.pipeline.host_call,
                                         samples=self.samples, scope=self.candidate)

    def finish_facts(self, claimed, value, visibility='visible'):
        request = claimed['request']
        output = {'observations': [{'id': i, 'visibility': visibility, 'value': value,
                                   'bbox': [.3, .15, .7, .65] if visibility == 'visible' else [],
                                   'note': 'Scripted fact for control testing, not a real visual verdict'}
                                  for i in request['context']['expected']]}
        assets.complete_judgment(self.store, claimed['id'], output,
                                 client=claimed['row']['dispatch_client'], generation=claimed['generation'])

    def prepare_dispute(self):
        with self.assertRaises(assets.AssetPending):
            self.inspect()
        first = self.store.claim_requests('observer-a', 'review', limit=1)[0]
        second = self.store.claim_requests('observer-b', 'review', limit=1)[0]
        self.finish_facts(first, 'off')
        self.finish_facts(second, 'on')
        with self.assertRaises(assets.AssetPending):
            self.inspect()
        pending = assets.pending(self.store)
        self.assertEqual(len(pending), 1)
        with self.store.connection() as db:
            route = json.loads(db.execute('SELECT metadata FROM asset_routes WHERE request_id=?', (pending[0]['id'],)).fetchone()[0])
        self.assertEqual(route['stage'], 'dispute')
        self.assertEqual(route['exclude_clients'], ['observer-a', 'observer-b'])
        self.assertEqual(self.store.claim_requests('observer-a', 'review'), [])
        self.assertEqual(self.store.claim_requests('observer-b', 'review'), [])
        self.assertEqual(self.store.note_dispatch([pending[0]['id']], 'local'), [])
        return pending[0]

    def confirm(self, value='on', visibility='visible'):
        request = self.prepare_dispute()
        claimed = self.store.claim_requests('observer-c', 'review')[0]
        self.assertEqual(claimed['id'], request['id'])
        self.finish_facts(claimed, value, visibility)
        return self.inspect()

    def record(self, state_report):
        reports = {'state': dict(state_report, contract_audit={'status': 'passed'}),
                   'technical': {'status': 'passed', 'samples': self.samples},
                   'visual': {'status': 'passed', 'coverage': list(self.samples), 'observations': []},
                   'motion': {'status': 'passed', 'coverage': list(self.samples)},
                   'asr': {'status': 'passed'}, 'audio': {'status': 'passed'},
                   'identity': {'status': 'not_applicable'}, 'listening': {'status': 'not_run'}}
        for kind, report in reports.items():
            self.store.record_evidence(self.job, self.epoch, self.candidate, kind,
                                      dict(report, subject=self.candidate, kind=kind))
        self.store.select(self.job, self.epoch, 'candidate-selection', {'artifacts': {'candidate': self.candidate}})

    def test_same_frame_dispute_requires_another_client_then_changes_derived_verdict(self):
        report = self.confirm()
        self.assertEqual(report['status'], 'failed')
        self.assertTrue(all(o['dispute']['status'] == 'resolved' for o in report['observations']))
        self.assertEqual({o['provenance']['client_id'] for o in report['observations']}, {'observer-c'})
        self.assertEqual({o['shot'] for o in report['observations'] if o['status'] == 'failed'}, {'s0'})
        self.assertEqual({r['shots'][0] for r in story_state.roots(report)}, {'s0'})
        self.record(report)
        self.store.bind_evidence(self.job, self.candidate)
        with self.assertRaises(Conflict):
            self.store.release(self.job, self.epoch, self.candidate)

    def test_unclear_confirmation_stays_uncertain_even_for_optional_props(self):
        report = self.confirm('', 'unclear')
        self.assertEqual(report['status'], 'uncertain')
        self.assertTrue(all(o['status'] == 'uncertain' and o['disputed'] for o in report['observations']))
        self.assertFalse(story_state.roots(report))
        self.record(report)
        preview = delivery.export(self.store, self.job)
        self.assertNotEqual(preview['acceptance']['status'], 'accepted_preview')
        self.assertTrue(all(r['action'] == 'resolve_observation' for r in preview['acceptance']['reasons'] if r['kind'] == 'state'))
        self.assertEqual(preview['binding']['status'], 'passed')

    def test_one_confirmation_is_reused_without_a_new_observation_loop(self):
        first = self.confirm('', 'unclear')
        with self.store.connection() as db:
            count = db.execute('SELECT count(*) FROM asset_requests').fetchone()[0]
        second = self.inspect()
        self.assertEqual(first, second)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM asset_requests').fetchone()[0], count)
            self.assertEqual(count, 3)

    def test_origin_and_confirmation_tampering_rejected_by_shared_gate(self):
        report = self.confirm()
        original_receipts = {}
        with self.store.connection() as db:
            original_receipts = {r['id']: r['receipt'] for r in db.execute('SELECT id,receipt FROM asset_requests')}
        for field, value in [('client_id', 'observer-a'), ('generation', 999), ('receipt_hash', 'f'*64)]:
            changed = copy.deepcopy(report)
            changed['observations'][0]['provenance'][field] = value
            changed.update(subject=self.candidate, kind='state')
            with self.store.connection() as db, self.assertRaises(Conflict):
                assets.bind_observations(self.store, changed, db=db)
        changed = copy.deepcopy(report)
        changed['observations'][0]['value'] = 'off'
        changed.update(subject=self.candidate, kind='state')
        with self.store.connection() as db, self.assertRaises(Conflict):
            assets.bind_observations(self.store, changed, db=db)
        with self.store.connection() as db:
            self.assertEqual({r['id']: r['receipt'] for r in db.execute('SELECT id,receipt FROM asset_requests')}, original_receipts)

    def test_unclaimed_or_original_client_cannot_fill_dispute_answer(self):
        request = self.prepare_dispute()
        output = {'observations': [{'id': request['context']['expected'][0], 'visibility': 'visible', 'value': 'off',
                                    'bbox': [.2, .2, .8, .8], 'note': 'A scripted unauthorized answer'}]}
        for name in (None, 'observer-a', 'observer-b', 'local'):
            with self.assertRaises(Conflict):
                assets.complete_judgment(self.store, request['id'], output, client=name)
        self.assertEqual(len(assets.pending(self.store)), 1)

    def test_reordered_receipts_produce_the_same_dispute_identity(self):
        self.prepare_dispute()
        observations = []
        with self.store.connection() as db:
            keys = [r['key'] for r in db.execute('SELECT key FROM asset_requests WHERE receipt IS NOT NULL')]
        for key in keys:
            with self.store.connection() as db:
                receipt = db.execute('SELECT receipt FROM asset_requests WHERE key=?', (key,)).fetchone()[0]
            output = self.store.read_json(receipt)['output']
            observations += assets.with_origin(self.store, self.job, key, output)['observations']
        self.assertEqual(inspection.resolve_disputed_observations(observations),
                         inspection.resolve_disputed_observations(list(reversed(observations))))

    def test_native_refinement_is_not_a_peer_dispute(self):
        origin = {'request_id': 'overview', 'observation_id': 'a', 'receipt_hash': 'a'*64,
                  'client_id': 'a', 'scope': 'scope', 'stage': 'overview', 'refines': []}
        rows = [{'id': 'a', 'fact': 'lamp', 'source_hash': 'b'*64, 'visibility': 'visible', 'value': 'on', 'provenance': origin},
                {'id': 'b', 'fact': 'lamp', 'source_hash': 'b'*64, 'visibility': 'visible', 'value': 'off',
                 'provenance': dict(origin, request_id='native', observation_id='b', stage='native', refines=[origin])}]
        self.assertEqual(inspection.resolve_disputed_observations(rows), [])
        rows[1]['provenance']['refines'] = []
        self.assertEqual(len(inspection.resolve_disputed_observations(rows)), 1)
        rows[1]['fact'] = 'watch'
        self.assertEqual(inspection.resolve_disputed_observations(rows), [])

    def test_free_text_and_untrusted_identity_labels_are_not_comparable_facts(self):
        rows = [{'id': 'x', 'source_hash': 'a'*64, 'status': status, 'defect': label,
                 'client_id': client_id, 'fact': 'lamp', 'value': value, 'visibility': 'visible'}
                for status, label, client_id, value in [('passed', 'looks fine', 'a', 'on'), ('failed', 'different words', 'b', 'off')]]
        self.assertEqual(inspection.resolve_disputed_observations(rows), [])

    def test_identity_dispute_is_not_hidden_by_another_confirmed_face(self):
        reports = {k: {'status': 'passed'} for k in ('technical', 'motion', 'audio', 'asr', 'visual', 'state')}
        reports['state']['contract_audit'] = {'status': 'passed'}
        reports['identity'] = {'status': 'uncertain', 'observations': [
            {'id': 's0:person', 'shot': 's0', 'character': 'person', 'status': 'passed', 'match': 'same', 'evidence': 'Confirmed elsewhere'},
            {'id': 's1:person', 'shot': 's1', 'character': 'person', 'status': 'uncertain', 'disputed': True,
             'match': 'unclear', 'evidence': 'Unresolved factual disagreement'}]}
        verdict = delivery.acceptance(reports, self.plan, [0, 10], False)
        self.assertEqual(verdict['status'], 'needs_revision')
        self.assertEqual(verdict['reasons'][0]['action'], 'resolve_observation')

    def test_native_visual_requests_are_parallel_blind_and_single_reviewer_can_finish(self):
        with self.assertRaises(assets.AssetPending):
            self.pipeline.visual_review(self.candidate, self.plan, {'samples': self.samples})
        requested = self.store.claim_requests('observer-a', 'review')
        failed = set(list(media.observations(self.plan))[:9])
        for request in requested:
            observations = self.answer(request['request']['context']['expected'])['observations']
            for row in observations:
                if row['id'] in failed:
                    row.update(status='uncertain', defect='PREVIOUS_DEFECT_MUST_NOT_ENTER_NATIVE_PROMPT', bbox=[.2, .2, .6, .6])
            assets.complete_judgment(self.store, request['id'], {'observations': observations},
                                     client='observer-a', generation=request['generation'])
        with self.assertRaises(assets.AssetPending):
            self.pipeline.visual_review(self.candidate, self.plan, {'samples': self.samples})
        native = assets.pending(self.store)
        self.assertEqual(len(native), 3)  # Nine observations, now in bounded per-shot batches.
        self.assertEqual({i for r in native for i in r['context']['expected']}, failed)
        self.assertEqual(sum(len(r['context']['expected']) for r in native), 9)
        for request in native:
            self.assertNotIn('PREVIOUS_DEFECT_MUST_NOT_ENTER_NATIVE_PROMPT', request['prompt'])
            self.assertNotIn(self.plan['narration'], request['prompt'])
            with Image.open(request['reference_paths'][0]) as opened:
                self.assertEqual(opened.size, (540, 960))
            with self.store.connection() as db:
                route = json.loads(db.execute('SELECT metadata FROM asset_routes WHERE request_id=?', (request['id'],)).fetchone()[0])
            self.assertEqual(route['stage'], 'native')
            self.assertTrue(route['parents'])
            self.assertEqual(route['prefer_other'], ['observer-a'])
        # Ordinary native review has a soft preference, not a hard exclusion.
        for _ in range(2):
            claimed = self.store.claim_requests('observer-a', 'review', limit=8)
            for request in claimed:
                assets.complete_judgment(self.store, request['id'], self.answer(request['request']['context']['expected']),
                                         client='observer-a', generation=request['generation'])
        report = self.pipeline.visual_review(self.candidate, self.plan, {'samples': self.samples})
        self.assertEqual(report['status'], 'passed')
        self.assertFalse(assets.pending(self.store))


class SchedulingAndMigration(LocalRuntime):
    def test_completed_overview_dependency_is_required_and_body_stays_immutable(self):
        parent_id = self.judgment('parent')
        initial = self.store.claim_requests('a', 'review', limit=1)[0]
        self.judgment('child', route={'stage': 'native', 'parents': [{'request_id': parent_id, 'receipt_hash': 'f'*64}]})
        with self.store.connection() as db:
            snapshot = {r['id']: r['request'] for r in db.execute('SELECT id,request FROM asset_requests')}
        self.assertEqual(self.store.claim_requests('b', 'review'), [])
        self.expire(parent_id)
        reassigned = self.store.claim_requests('b', 'review')[0]
        self.assertEqual(reassigned['id'], parent_id)
        assets.complete_judgment(self.store, parent_id, self.answer(['parent']), client='b', generation=reassigned['generation'])
        self.assertEqual(self.store.claim_requests('c', 'review'), [])  # Incorrect receipt cannot satisfy a dependency.
        with self.store.connection() as db:
            self.assertEqual({r['id']: r['request'] for r in db.execute('SELECT id,request FROM asset_requests')}, snapshot)
        self.assertNotEqual(initial['generation'], reassigned['generation'])

    def test_native_soft_preference_chooses_other_overview_first(self):
        origins = {}
        for name in ('a', 'b'):
            self.judgment(name, route={'targets': {name: {'source_hash': 'f'*64}}})
            picked = self.store.claim_requests(name, 'review', limit=1)[0]
            output = self.answer([name])
            assets.complete_judgment(self.store, picked['id'], output, client=name, generation=picked['generation'])
            origins[name] = assets.with_origin(self.store, self.job, name, output)['observations'][0]['provenance']
        a = self.judgment('native-a', route={'stage': 'native', 'parents': [origins['a']], 'prefer_other': ['a']})
        b = self.judgment('native-b', route={'stage': 'native', 'parents': [origins['b']], 'prefer_other': ['b']})
        self.assertEqual(self.store.claim_requests('a', 'review', limit=1)[0]['id'], b)
        self.assertEqual(self.store.claim_requests('b', 'review', limit=1)[0]['id'], a)

    def test_get_assets_does_not_reauthorize_an_already_issued_image(self):
        self.image('one')
        draw = self.registered('painter', 'draw')
        first = self.production.dispatch('GET', '/next', {}, draw)['requests'][0]
        self.assertFalse(first['reconcile_only'])
        readonly = self.production.dispatch('GET', '/assets', {}, draw)[0]
        self.assertTrue(readonly['reconcile_only'])
        self.assertEqual(readonly['generation'], first['generation'])

    def test_missing_historical_image_dispatch_is_not_assumed_unsubmitted(self):
        spec = canonical({'kind': 'image', 'prompt': 'historical unknown image intent', 'references': []})
        with self.store.connection() as db:
            db.execute('INSERT INTO asset_requests(id,job,key,request) VALUES(?,?,?,?)',
                       ('historical', self.job, 'legacy', spec))
        self.assertEqual(self.store.claim_requests('painter', 'draw'), [])
        local = self.store.note_dispatch(['historical'], 'local')
        self.assertEqual(len(local), 1)
        self.assertTrue(local[0]['reconcile_only'])
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT request FROM asset_requests WHERE id=?', ('historical',)).fetchone()[0], spec)

    def test_late_image_can_be_saved_while_resumed_job_is_queued(self):
        self.image('one')
        claimed = self.store.claim_requests('painter', 'draw')[0]
        self.store.stop(self.job)
        self.store.resume(self.job)
        image = film_fixture.picture(self.root/'late.png', 6)
        receipt = assets.complete(self.store, claimed['id'], image, 'fixture', client='painter', generation=claimed['generation'])
        self.assertEqual(receipt['image_hash'], digest(image))
        self.assertEqual(self.production.status(self.job)['state'], 'QUEUED')
        self.assertEqual(self.store.claim_requests('another', 'draw'), [])

    def test_boolean_or_missing_cooperative_generation_is_not_accepted(self):
        ident = self.judgment('frame')
        review = self.registered('reader', 'review')
        self.production.dispatch('GET', '/next', {}, review)
        for generation in (True, None, 'bad'):
            with self.assertRaises((ValueError, Conflict)):
                self.production.dispatch('POST', '/assets/'+ident+'/complete',
                                         {'output': self.answer(['frame']), 'generation': generation}, review)

    def test_code_fingerprint_is_stable_after_running_and_detects_changed_literals(self):
        from harness.pipeline import code_fingerprint
        namespace = {}
        exec(compile("def observe(x):\n    return {'sample': str(x), 'kind': 'overview'}\n", 'fixture.py', 'exec'), namespace)
        fn = namespace['observe']
        before = code_fingerprint(fn.__code__)
        for i in range(200):
            fn(i)
        self.assertEqual(code_fingerprint(fn.__code__), before)
        exec(compile("def observe(x):\n    return {'sample': str(x), 'kind': 'native'}\n", 'fixture.py', 'exec'), namespace)
        self.assertNotEqual(code_fingerprint(namespace['observe'].__code__), before)

    def test_service_client_worker_cannot_fall_back_to_master_token(self):
        directory = self.root/'client'
        directory.mkdir()
        (directory/'service.json').write_text(json.dumps({'url': 'http://127.0.0.1:1',
                                                        'token_file': str(directory/'do-not-read-master')}))
        with mock.patch('harness.client.urllib.request.urlopen', side_effect=AssertionError('No network')):
            with self.assertRaisesRegex(ValueError, 'own token file'):
                client.request(directory, 'GET', 'next', client_id='reader', role='review')
