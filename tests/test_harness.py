"""Fault-driven tests; no fixture verdict is used as production evidence."""
import concurrent.futures
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from harness import media, process, speech
from harness.store import Conflict, Store


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(self.temp.name)
        self.job = self.store.admit('first', {'source': 'fixture'})
        self.epoch, _ = self.store.claim(self.job, 'worker')

    def test_idempotency_rejects_changed_payload(self):
        self.assertEqual(self.job, self.store.admit('first', {'source': 'fixture'}))
        with self.assertRaises(Conflict):
            self.store.admit('first', {'source': 'changed'})

    def test_only_one_worker_can_claim(self):
        with self.assertRaises(Conflict):
            self.store.claim(self.job, 'another')

    def test_cancellation_fences_late_commit(self):
        self.store.cancel(self.job)
        with self.assertRaises(Conflict):
            self.store.stage(self.job, self.epoch, 'late', 'input', {})

    def test_live_resume_rejected(self):
        with self.assertRaises(Conflict):
            self.store.resume(self.job)

    def test_stale_resume_fences_old_worker(self):
        with self.store.connection() as db:
            db.execute('UPDATE jobs SET heartbeat=0 WHERE id=?', (self.job,))
        self.store.resume(self.job)
        epoch, _ = self.store.claim(self.job, 'replacement')
        self.assertGreater(epoch, self.epoch)
        with self.assertRaises(Conflict):
            self.store.heartbeat(self.job, self.epoch)

    def test_ambiguous_external_submission_never_repeats(self):
        self.store.begin_effect(self.job, self.epoch, 'image', 3)
        with self.assertRaisesRegex(Conflict, 'outcome unknown'):
            self.store.begin_effect(self.job, self.epoch, 'image', 3)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM effects').fetchone()[0], 1)

    def test_concurrent_budget_is_atomic(self):
        def reserve(index):
            try:
                self.store.begin_effect(self.job, self.epoch, str(index), 3)
                return True
            except Conflict:
                return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(reserve, range(16))), 3)

    def test_confirmed_receipt_survives_restart(self):
        effect, _ = self.store.begin_effect(self.job, self.epoch, 'image', 2)
        self.store.confirm_effect(self.job, self.epoch, effect, {'actual': 'receipt'})
        other = Store(self.temp.name)
        self.assertEqual(other.begin_effect(self.job, self.epoch, 'image', 2)[1], {'actual': 'receipt'})

    def test_cas_detects_corruption(self):
        sha = self.store.put_json({'immutable': True})
        path = self.store.path(sha)
        path.chmod(0o644)
        path.write_text('corrupt')
        with self.assertRaises(Conflict):
            self.store.path(sha)

    def test_cached_result_checks_referenced_artifacts(self):
        sha = self.store.put_json({'media': True})
        self.store.stage(self.job, self.epoch, 'render', 'input', {'artifacts': {'video': sha}})
        self.store.path(sha).unlink()
        with self.assertRaises(FileNotFoundError):
            self.store.cached(self.job, 'render', 'input')

    def test_missing_reviews_cannot_release(self):
        candidate = self.store.candidate(self.job, self.epoch, {'artifacts': {}, 'coverage': []})
        with self.assertRaisesRegex(Conflict, 'Missing required'):
            self.store.release(self.job, self.epoch, candidate)

    def test_generator_cannot_choose_empty_required_policy(self):
        candidate = self.store.candidate(self.job, self.epoch, {'artifacts': {}, 'coverage': [], 'required': []})
        with self.assertRaises(Conflict):
            self.store.release(self.job, self.epoch, candidate)

    def test_cross_candidate_evidence_is_rejected(self):
        candidate = self.store.candidate(self.job, self.epoch, {'artifacts': {}, 'coverage': ['shot']})
        with self.assertRaises(Conflict):
            self.store.record_evidence(self.job, self.epoch, candidate, 'visual', {'subject': 'other', 'kind': 'visual'})

    def test_incomplete_coverage_blocks_even_passed_review(self):
        candidate = self.store.candidate(self.job, self.epoch, {'artifacts': {}, 'coverage': ['shot']})
        for kind in ['technical', 'asr', 'visual', 'motion', 'listening']:
            self.store.record_evidence(self.job, self.epoch, candidate, kind,
                                       {'subject': candidate, 'kind': kind, 'status': 'passed', 'coverage': []})
        with self.assertRaisesRegex(Conflict, 'Incomplete'):
            self.store.release(self.job, self.epoch, candidate)

    def test_unknown_listening_blocks_release(self):
        candidate = self.store.candidate(self.job, self.epoch, {'artifacts': {}, 'coverage': []})
        for kind in ['technical', 'asr', 'visual', 'motion', 'listening']:
            self.store.record_evidence(self.job, self.epoch, candidate, kind,
                                       {'subject': candidate, 'kind': kind, 'status': 'not_run' if kind == 'listening' else 'passed', 'coverage': []})
        with self.assertRaisesRegex(Conflict, 'listening'):
            self.store.release(self.job, self.epoch, candidate)


class MediaTest(unittest.TestCase):
    def plan(self):
        return {'title': 'fixture', 'width': 540, 'height': 960, 'fps': 30, 'frames': 60,
                'shots': [{'id': 's1', 'path': 'fixture.png', 'start': 0, 'end': 60,
                           'camera': {'zoom': [1, 1.05], 'focus': [.5, .5]}, 'expectation': 'fixture'}],
                'captions': [{'text': '不是六点', 'start': 0, 'end': 30}, {'text': '是五点', 'start': 30, 'end': 60}],
                'narration': '不是六点，是五点。', 'audio': 'fixture.wav', 'music': None}

    def test_every_subtitle_page_and_shot_endpoint_is_observed(self):
        plan = self.plan()
        media.validate(plan)
        self.assertEqual(set(media.observations(plan)), {'s1:start', 's1:middle', 's1:end', 'caption-0000', 'caption-0001'})

    def test_unsupported_camera_is_rejected(self):
        plan = self.plan()
        plan['shots'][0]['camera']['rotate'] = 90
        with self.assertRaises(ValueError):
            media.validate(plan)

    def test_gap_is_rejected(self):
        plan = self.plan()
        plan['shots'][0]['start'] = 1
        with self.assertRaises(ValueError):
            media.validate(plan)

    def test_subtitle_loss_is_rejected(self):
        plan = self.plan()
        plan['captions'].pop()
        with self.assertRaises(ValueError):
            media.validate(plan)

    def test_number_and_negation_are_not_normalized_away(self):
        result = speech.compare('不是六点，是五点。', '是六点，是五点。')
        self.assertEqual(result['status'], 'uncertain')
        self.assertEqual(result['edits'][0]['expected'], '不')
        self.assertEqual(speech.compare('六点', '五点')['status'], 'uncertain')

    def test_homophone_name_is_uncertain_not_autocorrect(self):
        self.assertEqual(speech.compare('周寻来了', '周巡来了')['status'], 'uncertain')

    def test_punctuation_does_not_fail_asr(self):
        self.assertEqual(speech.compare('走吧！', '走吧')['status'], 'passed')

    def test_caption_overflow_is_rejected(self):
        with self.assertRaises(ValueError):
            media.subtitle('字' * 200, (540, 960))


class ProcessTest(unittest.TestCase):
    def test_deadline_terminates_worker(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(TimeoutError):
                process.run([sys.executable, '-c', 'import time; time.sleep(30)'], temp, timeout=.2)

    def test_heartbeat_failure_cancels_process(self):
        def tick():
            raise Conflict('cancelled')
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(Conflict):
                process.run([sys.executable, '-c', 'import time; time.sleep(30)'], temp, tick)


if __name__ == '__main__':
    unittest.main()

class RepairTest(unittest.TestCase):
    def test_targeted_image_repair_preserves_other_inputs(self):
        from harness import repair
        plan = MediaTest().plan()
        before = json.dumps(plan, sort_keys=True)
        updated, invalidates = repair.apply(plan, {'kind': 'replace_image', 'shot': 's1', 'path': 'new.png'})
        self.assertEqual(json.dumps(plan, sort_keys=True), before)
        self.assertEqual(updated['narration'], plan['narration'])
        self.assertEqual(updated['audio'], plan['audio'])
        self.assertNotIn('tts', invalidates)
        self.assertNotEqual(updated['shots'][0]['path'], plan['shots'][0]['path'])

    def test_policy_relaxation_is_not_repair(self):
        from harness import repair
        with self.assertRaises(ValueError):
            repair.apply(MediaTest().plan(), {'kind': 'lower_threshold'})

    def test_repair_regression_blocks_acceptance(self):
        from harness import repair
        before = {'observations': [{'id': 'a', 'status': 'failed'}, {'id': 'b', 'status': 'passed'}]}
        after = {'observations': [{'id': 'a', 'status': 'passed'}, {'id': 'b', 'status': 'uncertain'}]}
        with self.assertRaises(Conflict):
            repair.accept(before, after, ['a'])

    def test_observed_target_resolution_is_accepted(self):
        from harness import repair
        before = {'observations': [{'id': 'a', 'status': 'failed'}]}
        after = {'observations': [{'id': 'a', 'status': 'passed'}]}
        self.assertTrue(repair.accept(before, after, ['a'])['accepted'])

class ReviewRegressionTest(unittest.TestCase):
    def test_semantic_number_symbols_survive_comparison(self):
        for before, after in [('金额为1.5元', '金额为15元'), ('温度为-5度', '温度为5度'), ('利率5%', '利率5')]:
            self.assertEqual(speech.compare(before, after)['status'], 'uncertain')

    def test_identical_plan_jobs_have_separate_candidate_owners(self):
        with tempfile.TemporaryDirectory() as temp:
            store = Store(temp)
            candidates = []
            for name in ['one', 'two']:
                job = store.admit(name, {})
                epoch, _ = store.claim(job, name)
                candidate = store.candidate(job, epoch, {'artifacts': {}, 'coverage': []})
                store.record_evidence(job, epoch, candidate, 'technical',
                                      {'subject': candidate, 'kind': 'technical', 'status': 'passed'})
                candidates.append(candidate)
            self.assertNotEqual(*candidates)

    def test_host_notifications_before_rpc_reply_are_retained(self):
        from unittest import mock
        from harness.host import Host
        with tempfile.TemporaryDirectory() as temp:
            executable = Path(temp) / 'fake-host'
            executable.write_text('#!' + sys.executable + '\n' + '''import json,sys
for line in sys.stdin:
    value=json.loads(line)
    method=value['method']
    if method=='initialized': continue
    result={}
    if method=='thread/start': result={'thread':{'id':'fixture-thread'}}
    if method=='turn/start':
        print(json.dumps({'method':'item/completed','params':{'item':{'type':'agentMessage','text':'{"observed":true}'}}}),flush=True)
        print(json.dumps({'method':'turn/completed','params':{'turn':{'status':'completed'}}}),flush=True)
    print(json.dumps({'id':value['id'],'result':result}),flush=True)
''')
            executable.chmod(0o755)
            with mock.patch.dict(os.environ, {'STORYGEN_CODEX': str(executable)}):
                receipt = Host().call('fixture', Path(temp) / 'attempt', timeout=30)
            self.assertTrue(receipt['output']['observed'])

class DecoderRegressionTest(unittest.TestCase):
    def test_balanced_selection_handles_full_film_coverage(self):
        import subprocess
        expression = media.selection_expression(range(400))
        result = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=32x32:r=30:d=0.1',
                                 '-vf', "select='" + expression + "'", '-f', 'null', '-'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

class CrashRecoveryTest(unittest.TestCase):
    def test_killed_controller_cannot_leave_encoder_writing(self):
        self.check_killed_controller(False)

    def test_killed_controller_group_cannot_leave_encoder_writing(self):
        self.check_killed_controller(True)

    def check_killed_controller(self, entire_group):
        import signal
        import subprocess
        import time
        with tempfile.TemporaryDirectory() as temp:
            ready = Path(temp) / 'ready'
            late = Path(temp) / 'late'
            code = f"from pathlib import Path; import time; Path({str(ready)!r}).write_text('ready'); time.sleep(2); Path({str(late)!r}).write_text('orphan wrote')"
            parent_code = f"from harness.process import run; import sys; run([sys.executable,'-c',{code!r}],{temp!r})"
            controller = subprocess.Popen([sys.executable, '-c', parent_code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                deadline = time.monotonic() + 30
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertTrue(ready.exists(), 'worker never started')
                # Allow kqueue registration before injecting SIGKILL.
                time.sleep(.15)
                (os.killpg if entire_group else os.kill)(controller.pid, signal.SIGKILL)
                controller.wait(timeout=5)
                time.sleep(2.1)
                self.assertFalse(late.exists(), 'orphan encoder survived controller death')
            finally:
                if controller.poll() is None:
                    controller.kill()
                    controller.wait()

    def test_caption_mapping_keeps_original_punctuation(self):
        words = [{'text': '最后', 'start': 0, 'end': .5}, {'text': '一件', 'start': .5, 'end': 1}]
        captions = media.caption_words('最后，一件。', words, 0, 30)
        self.assertEqual(''.join(c['text'] for c in captions), '最后，一件。')

class RepairResumeIntegrationTest(unittest.TestCase):
    def test_resume_does_not_regenerate_confirmed_repair(self):
        from unittest import mock
        from harness.pipeline import Pipeline
        from harness.host import Host
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / 'ledger')
            asset = Path(temp) / 'asset.bin'
            asset.write_bytes(b'fixture asset')
            original = store.put(asset)
            changed = Path(temp) / 'changed.bin'
            changed.write_bytes(b'fixture replacement')
            plan = MediaTest().plan()
            plan['audio'] = original
            plan['shots'][0]['path'] = original
            job = store.admit('repair-resume', {'plan': store.put_json(plan), 'max_host_turns': 2})
            submissions = []
            def host_call(_self, prompt, directory, schema=None, images=(), generate=False, timeout=900):
                submissions.append(prompt)
                directory.mkdir(parents=True, exist_ok=True)
                (directory/'events.jsonl').write_text('{"fixture":true}\n')
                return {'output': {'path': str(changed), 'native_item': 'fixture-only'}, 'fixture': True}
            def evaluate(pipeline, current, revision):
                candidate = store.candidate(job, pipeline.epoch, {'artifacts': {}, 'coverage': ['s1:middle'], 'epoch': pipeline.epoch, 'revision': revision})
                observation = {'id': 's1:middle', 'status': 'failed' if revision == 0 else 'passed',
                               'category': 'image', 'defect': 'fixture broken prop', 'repair': 'replace prop'}
                return candidate, {'observations': [observation]}, asset
            with mock.patch.object(Host, 'call', host_call), mock.patch.object(Pipeline, 'evaluate', evaluate):
                first = Pipeline(store, job).execute()
                self.assertEqual(first['state'], 'REVIEW_REQUIRED')
                store.resume(job)
                second = Pipeline(store, job).execute()
                self.assertEqual(second['state'], 'REVIEW_REQUIRED')
                self.assertEqual(store.read_json(second['candidate'])['revision'], 1)
            self.assertEqual(len(submissions), 1, 'confirmed repair generated twice after resume')

class MotionSafetyTest(unittest.TestCase):
    def test_missing_small_clock_cannot_pass_global_error_check(self):
        from PIL import Image
        from harness import motion
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'gray.png'
            Image.new('RGB', (540, 960), '#888888').save(path)
            plan = MediaTest().plan()
            plan['shots'][0]['path'] = str(path)
            plan['shots'][0]['camera']['clock'] = {'center': [270, 400], 'radius': 50, 'seconds': 21600}
            samples = {key: str(path) for key in media.observations(plan)}
            self.assertNotEqual(motion.verify(plan, samples)['status'], 'passed')

class CaptionPunctuationTest(unittest.TestCase):
    def test_closing_punctuation_never_starts_line(self):
        from unittest import mock
        from PIL import ImageDraw
        lines = []
        original = ImageDraw.ImageDraw.text
        def draw(instance, xy, text, *args, **kwargs):
            lines.append(text)
            return original(instance, xy, text, *args, **kwargs)
        with mock.patch.object(ImageDraw.ImageDraw, 'text', draw):
            media.subtitle('别急着告别，明天还会有人来读书。', (540, 960))
        self.assertEqual(''.join(lines), '别急着告别，明天还会有人来读书。')
        self.assertTrue(all(line[0] not in '，。！？：；、' for line in lines))
