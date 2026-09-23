"""Regression checks for the three independently reproduced patch defects.

Synthetic observations exercise controller behavior, never media quality claims.
"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from harness import audio_metrics, inspection, media, motion, process, story_state as state
from harness.host import Host
from harness.pipeline import Pipeline
from harness.store import Conflict, Store
from test_state_patch import ScriptedHost, make_plan, observed


class PresenceAndContextTests(unittest.TestCase):
    def test_forbidden_visible_camera_does_not_need_attribute_value(self):
        with tempfile.TemporaryDirectory() as temp:
            plan = make_plan(temp, 2)
            plan['state_contract']['shots'][0]['constraints'][0]['presence'] = 'absent'
            for value in ('', 'unrecognized_attribute'):
                with self.subTest(value=value):
                    report = state.assess(plan, observed(plan, {'s0': value, 's1': 'returned'}))
                    self.assertEqual(report['status'], 'failed')
                    self.assertEqual(state.roots(report)[0]['shots'], ['s0'])
                    self.assertEqual(report['observations'][0]['reason'], 'forbidden_presence')
            uncertain = observed(plan, {'s0': '', 's1': 'returned'})
            for item in uncertain:
                if item['id'].startswith('s0:'):
                    item['visibility'] = 'unclear'
            self.assertEqual(state.assess(plan, uncertain)['status'], 'uncertain')

    def test_anonymous_fact_context_identifies_target_and_other_closed_prop(self):
        with tempfile.TemporaryDirectory() as temp:
            plan = make_plan(temp, 1)
            fact = plan['state_contract']['facts'][0]
            fact.update(id='f1', entity='银色怀表的后盖')
            plan['state_contract']['facts'].append({'id': 'f2', 'entity': '柜台旁行李箱的箱盖', 'values': ['open', 'closed']})
            for shot in plan['shots']:
                shot['expectation'] = '合拢怀表后盖，行李箱箱盖保持关闭。'
            for row in plan['state_contract']['shots']:
                row['constraints'][0]['fact'] = 'f1'
            report = state.assess(plan, observed(plan, {'s0': 'open', 's1': 'open'}))
            root = state.roots(report)[0]
            context = state.repair_context(plan, root)
            self.assertEqual(context['fact']['entity'], '银色怀表的后盖')
            self.assertEqual(context['observed']['value'], 'open')
            prompts = []
            def observe(key, prompt, **kwargs):
                prompts.append(prompt)
                return {'status': 'passed', 'reason': 'synthetic pair fixture'}
            inspection.preserve_pair(plan, plan, root, Path(temp)/'pair', observe)
            self.assertIn('银色怀表的后盖', prompts[0])
            self.assertIn('行李箱箱盖保持关闭', prompts[0])

    def test_generation_prompt_resolves_anonymous_fact_in_actual_preflight(self):
        with tempfile.TemporaryDirectory() as temp:
            plan = make_plan(temp)
            plan['state_contract']['facts'][0].update(id='f1', entity='柜台左侧铜色台灯的电源状态')
            for row in plan['state_contract']['shots']:
                row['constraints'][0]['fact'] = 'f1'
            store = Store(Path(temp)/'store')
            for shot in plan['shots']:
                shot['path'] = store.put(shot['path'])
            plan['audio'] = store.put(plan['audio'])
            job = store.admit('anonymous-target', {'plan': store.put_json(plan), 'max_host_turns': 100})
            host = ScriptedHost(temp)
            with mock.patch.object(Host, 'call', lambda _, *args, **kwargs: host.call(*args, **kwargs)):
                result = Pipeline(store, job).execute(preflight_only=True)
            self.assertEqual(result.get('preflight_status'), 'passed', result)
            prompt = next(call['prompt'] for call in host.calls if call['generate'])
            self.assertIn('柜台左侧铜色台灯的电源状态', prompt)
            self.assertIn('"observed"', prompt)
            self.assertIn('"shot_uses"', prompt)
            self.assertEqual(host.generations, 1)


class EvaluationRetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.plan = make_plan(root)
        self.store = Store(root/'ledger')
        self.job = self.store.admit('asr-retry', {'max_host_turns': 100})
        video = root/'fixture.bin'
        video.write_bytes(b'not a real video; evaluation protocol fixture')
        self.failure = RuntimeError('temporary ASR environment outage')
        self.asr_calls = 0
        def transcribe(argv, *args, **kwargs):
            self.asr_calls += 1
            if self.failure:
                raise self.failure
            Path(argv[-1]).write_text(json.dumps({'text': self.plan['narration']}))
        samples = {key: self.plan['shots'][0]['path'] for key in media.observations(self.plan)}
        patches = [
            mock.patch.object(media, 'render', return_value=video),
            mock.patch.object(media, 'technical', return_value={'status': 'passed', 'samples': samples}),
            mock.patch.object(process, 'run', side_effect=transcribe),
            mock.patch.object(Pipeline, 'visual_review', return_value={'status': 'passed', 'fixture_only': True}),
            mock.patch.object(inspection, 'inspect_states', return_value={'status': 'passed', 'fixture_only': True}),
            mock.patch.object(Pipeline, 'audit_contract', return_value={'status': 'passed', 'fixture_only': True}),
            mock.patch.object(motion, 'verify', return_value={'status': 'passed', 'fixture_only': True}),
            mock.patch.object(audio_metrics, 'measure', return_value={'status': 'passed', 'fixture_only': True}),
            mock.patch.object(Host, 'call', side_effect=AssertionError('Unexpected external request')),
        ]
        self.mocks = [patch.start() for patch in patches]
        for patch in patches:
            self.addCleanup(patch.stop)
        self.pipeline = Pipeline(self.store, self.job)

    def restart(self):
        self.store.stop(self.job)
        self.store.resume(self.job)
        self.pipeline = Pipeline(self.store, self.job)

    def test_recovered_asr_gets_new_evidence_without_render_or_provider_replay(self):
        first = self.pipeline.evaluate(self.plan, 0)
        self.failure = None
        # Calling twice in the same attempt must not create a retry loop.
        self.assertEqual(first, self.pipeline.evaluate(self.plan, 0))
        self.assertEqual(self.asr_calls, 1)
        self.restart()
        second = self.pipeline.evaluate(self.plan, 0)
        self.assertNotEqual(first[0], second[0])
        self.assertEqual(first[2], second[2])
        self.assertEqual(self.store.evidence_for(first[0], 'asr')['status'], 'not_run')
        self.assertEqual(self.store.evidence_for(second[0], 'asr')['status'], 'passed')
        self.assertEqual(self.store.evidence_for(second[0], 'visual')['reused_from'], first[0])
        self.assertEqual(self.mocks[0].call_count, 1)
        self.assertEqual(self.mocks[1].call_count, 1)
        self.assertEqual(self.mocks[3].call_count, 1)
        self.assertEqual(self.mocks[-1].call_count, 0)
        self.assertEqual(self.store.budget(self.job, 100)['reserved'], 0)
        with self.store.connection() as db:
            holds = list(db.execute('SELECT capacity,state FROM budget_holds ORDER BY capacity'))
        self.assertEqual(len(holds), 2)
        self.assertEqual(tuple(holds[0]), (0, 'CLOSED'))
        self.restart()
        self.assertEqual(second, self.pipeline.evaluate(self.plan, 0))
        self.assertEqual(self.asr_calls, 2)

    def test_interrupted_retry_resumes_same_candidate_and_hold(self):
        first = self.pipeline.evaluate(self.plan, 0)
        self.restart()
        self.failure = Conflict('fenced during local ASR')
        with self.assertRaises(Conflict):
            self.pipeline.evaluate(self.plan, 0)
        with self.store.connection() as db:
            candidates = list(db.execute('SELECT hash FROM candidates ORDER BY created'))
            holds_before = list(db.execute('SELECT key FROM budget_holds'))
        self.failure = None
        self.restart()
        second = self.pipeline.evaluate(self.plan, 0)
        with self.store.connection() as db:
            holds_after = list(db.execute('SELECT key FROM budget_holds'))
            count = db.execute('SELECT count(*) FROM candidates').fetchone()[0]
        self.assertNotEqual(first[0], second[0])
        self.assertEqual(candidates[-1][0], second[0])
        self.assertEqual(holds_before, holds_after)
        self.assertEqual(count, 2)
        self.assertEqual(self.mocks[0].call_count, 1)

    def test_unknown_image_submission_remains_quarantined_during_asr_retry(self):
        self.pipeline.evaluate(self.plan, 0)
        effect, _ = self.store.begin_effect(self.job, self.pipeline.epoch, 'image-unknown', 100)
        self.failure = None
        self.restart()
        self.pipeline.evaluate(self.plan, 0)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT state FROM effects WHERE id=?', (effect,)).fetchone()[0], 'SUBMITTING')
        self.assertEqual(self.store.budget(self.job, 100)['submitted_including_unknown'], 1)
        self.assertEqual(self.mocks[-1].call_count, 0)

    def test_persistent_local_failure_retries_once_per_explicit_resume(self):
        first = self.pipeline.evaluate(self.plan, 0)
        self.restart()
        second = self.pipeline.evaluate(self.plan, 0)
        self.assertNotEqual(first[0], second[0])
        self.assertEqual(self.pipeline.evaluate(self.plan, 0), second)
        self.assertEqual(self.asr_calls, 2)
        self.assertEqual(self.store.evidence_for(second[0], 'asr')['status'], 'not_run')
        self.assertEqual(self.mocks[0].call_count, 1)
        self.assertEqual(self.mocks[-1].call_count, 0)

    def test_transcription_disagreement_is_not_automatically_rejudged(self):
        self.failure = None
        with mock.patch('harness.pipeline.speech.compare', return_value={'status': 'uncertain', 'fixture_only': True}):
            first = self.pipeline.evaluate(self.plan, 0)
        self.restart()
        second = self.pipeline.evaluate(self.plan, 0)
        self.assertEqual(first, second)
        self.assertEqual(self.asr_calls, 1)
