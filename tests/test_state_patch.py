"""Synthetic fault/integration tests; these are NOT real model quality claims."""
import concurrent.futures
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import wave

from PIL import Image, ImageDraw

from harness import inspection, listening, media, motion, story_state as state
from harness.host import Host
from harness.pipeline import Pipeline, AUDIT_SCHEMA
from harness.store import Conflict, Store, canonical, digest

CASES = json.loads((Path(__file__).parent/'fixtures/state_cases.json').read_text())['cases']


def rule(fact='lamp.power', allowed='off', presence='optional', precision='coarse', anchor='小林拧亮开关'):
    return {'fact': fact, 'allowed': [allowed], 'presence': presence, 'precision': precision, 'anchor': anchor}


def make_image(path, on):
    image = Image.new('RGB', (540, 960), (190, 170, 100) if on else (40, 50, 65))
    draw = ImageDraw.Draw(image)
    draw.rectangle((190, 160, 350, 600), fill=(230, 220, 190) if on else (30, 35, 40))
    draw.rectangle((410, 300, 480, 700), fill=(110, 115, 120))  # unchanged unrelated object
    image.save(path)
    return path


def make_plan(directory, case=0, both_wrong=False):
    directory = Path(directory)
    on = make_image(directory/'on.png', True)
    make_image(directory/'off.png', False)
    audio = directory/'audio.wav'
    with wave.open(str(audio), 'wb') as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(16000)
        f.writeframes(b'\0\0'*16000*4)
    c = CASES[case]
    facts = [{'id': c['fact'], 'entity': c['entity'], 'values': c['values']}]
    second_fact = c['fact']
    if both_wrong:
        second_fact = 'lamp.other_power'
        facts.append({'id': second_fact, 'entity': '另一盏灯', 'values': c['values']})
    return {'title': 'fixture', 'width': 540, 'height': 960, 'fps': 30, 'frames': 120,
            'narration': c['story'], 'audio': str(audio), 'music': None,
            'captions': [{'text': c['story'], 'start': 0, 'end': 120}],
            'shots': [{'id': f's{i}', 'path': str(on), 'start': i*60, 'end': (i+1)*60,
                       'camera': {'zoom': [1., 1.], 'focus': [.5, .5]}, 'expectation': c['story']}
                      for i in range(2)],
            'state_contract': {'version': 1, 'facts': facts, 'shots': [
                {'shot': 's0', 'constraints': [rule(c['fact'], c['before'], anchor=c['anchor'])]},
                {'shot': 's1', 'constraints': [rule(second_fact, c['before'] if both_wrong else c['after'], anchor=c['anchor'])]}]}}


def observed(plan, values=None, visibility='visible', level='native'):
    result = []
    for view, (shot, _) in state.probe_frames(plan).items():
        for r in state.rules_for(plan, shot['id']):
            value = (values or {}).get(shot['id'], r['allowed'][0])
            result.append({'id': view+':'+r['fact'], 'visibility': visibility, 'value': value,
                           'bbox': [.3, .15, .7, .65], 'note': 'synthetic assertion', 'level': level, 'roi_pixels': 216})
    return result


class StateContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.plan = make_plan(self.temp.name)

    def test_early_lamp_controller_fails_even_if_observer_writes_passed(self):
        observations = observed(self.plan, {'s0': 'on', 's1': 'on'})
        for o in observations:
            o['status'] = 'passed'  # ignored, not an authority
        result = state.assess(self.plan, observations)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(len(state.roots(result)), 1)
        self.assertEqual(state.roots(result)[0]['shots'], ['s0'])

    def test_open_watch_after_closure_is_a_state_error(self):
        plan = make_plan(self.temp.name, 1)
        report = state.assess(plan, observed(plan, {'s0': 'open', 's1': 'open'}))
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(state.roots(report)[0]['fact'], 'watch.back_cover')

    def test_absent_camera_is_allowed_but_premature_return_is_not(self):
        plan = make_plan(self.temp.name, 2)
        plan['state_contract']['shots'][0]['constraints'][0]['presence'] = 'absent'
        report = state.assess(plan, observed(plan, {'s0': 'returned', 's1': 'returned'}))
        self.assertEqual(state.roots(report)[0]['reason'], 'forbidden_presence')

    def test_illustrative_omission_does_not_require_narrated_action(self):
        r = rule(presence='optional')
        self.assertEqual(state.decide(r, {'visibility': 'absent', 'level': 'native'})[0], 'passed')
        # optional forbids only a visibly wrong state; a state a native view cannot determine is not visibly wrong.
        self.assertEqual(state.decide(r, {'visibility': 'unclear', 'level': 'native'})[0], 'passed')
        self.assertEqual(state.decide(r, {'visibility': 'unclear', 'level': 'overview'})[0], 'uncertain')
        self.assertEqual(state.decide(rule(presence='required'), {'visibility': 'unclear', 'level': 'native'})[0], 'uncertain')
        self.assertEqual(state.decide(rule(presence='absent'), {'visibility': 'unclear', 'level': 'native'})[0], 'uncertain')
        self.assertEqual(state.decide(rule(presence='required'), {'visibility': 'absent', 'level': 'native'})[0], 'failed')

    def test_unrefined_absence_is_unknown(self):
        self.assertEqual(state.decide(rule(), {'visibility': 'absent', 'level': 'overview'})[0], 'uncertain')

    def test_tiny_missing_hand_cannot_be_declared_missing(self):
        r = rule('clock.second_hand', 'present', 'required', 'fine')
        obs = {'visibility': 'absent', 'level': 'native', 'bbox': [.4,.4,.41,.41], 'roi_pixels': 5}
        self.assertEqual(state.decide(r, obs)[0], 'uncertain')
        obs['roi_pixels'] = 100
        self.assertEqual(state.decide(r, obs)[0], 'failed')

    def test_unknown_vocabulary_is_uncertain_not_regenerate(self):
        report = state.assess(self.plan, observed(self.plan, {'s0': 'looks-good'}))
        self.assertEqual(report['status'], 'uncertain')
        self.assertFalse(state.roots(report))

    def test_missing_or_duplicate_coverage_is_rejected(self):
        obs = observed(self.plan)
        with self.assertRaises(Conflict):
            state.assess(self.plan, obs[:-1])
        with self.assertRaises(Conflict):
            state.assess(self.plan, obs[:-1]+[obs[0]])

    def test_unknown_approval_fields_not_part_of_contract(self):
        self.plan['state_contract']['shots'][0]['constraints'][0]['state_correct'] = True
        with self.assertRaises(ValueError):
            state.validate(self.plan)

    def test_unanchored_rule_rejected(self):
        self.plan['state_contract']['shots'][0]['constraints'][0]['anchor'] = '编造的原文'
        with self.assertRaises(ValueError):
            state.validate(self.plan)

    def test_every_shot_must_be_in_contract(self):
        self.plan['state_contract']['shots'].pop()
        with self.assertRaises(ValueError):
            state.validate(self.plan)

    def test_reuse_conflict_is_a_warning_until_actual_use_observed(self):
        warnings = state.reuse_conflicts(self.plan)
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]['status'], 'requires_use_observation')

    def test_three_observations_and_two_uses_can_share_one_root(self):
        self.plan['state_contract']['shots'][1]['constraints'] = [rule()]
        report = state.assess(self.plan, observed(self.plan, {'s0':'on','s1':'on'}))
        root = state.roots(report)
        self.assertEqual(len(root), 1)
        self.assertEqual(len(root[0]['targets']), 6)
        self.assertEqual(root[0]['shots'], ['s0','s1'])

    def test_repair_forks_only_wrong_usage_of_shared_base(self):
        old = state.assess(self.plan, observed(self.plan, {'s0':'on','s1':'on'}))
        root = state.roots(old)[0]
        proposal = state.replace(self.plan, root, Path(self.temp.name)/'off.png')
        invariants = state.invariants(self.plan, proposal, root['shots'])
        self.assertEqual(proposal['shots'][1], self.plan['shots'][1])
        self.assertEqual(invariants['preserved_assets']['s1'], digest(self.plan['shots'][1]['path']))
        new = state.assess(proposal, observed(proposal))
        self.assertTrue(state.accept(old, new, root['targets'])['accepted'])

    def test_same_pixels_not_a_repair(self):
        with self.assertRaises(state.RepairRejected):
            state.invariants(self.plan, copy.deepcopy(self.plan), ['s0'])

    def test_changing_unrelated_audio_rejected(self):
        new = copy.deepcopy(self.plan)
        new['shots'][0]['path'] = str(Path(self.temp.name)/'off.png')
        new['audio'] = 'different.wav'
        with self.assertRaises(state.RepairRejected):
            state.invariants(self.plan, new, ['s0'])

    def test_unknown_to_failure_is_regression(self):
        oldobs = observed(self.plan, {'s0':'on'})
        for o in oldobs:
            if o['id'].startswith('s1:'):
                o['visibility'] = 'unclear'
        old = state.assess(self.plan, oldobs)
        new = state.assess(self.plan, observed(self.plan, {'s1':'off'}))
        with self.assertRaisesRegex(state.RepairRejected, 'regression'):
            state.accept(old, new, state.roots(old)[0]['targets'])

    def test_contract_cannot_be_relaxed_to_accept_repair(self):
        old = state.assess(self.plan, observed(self.plan, {'s0':'on'}))
        altered = copy.deepcopy(self.plan)
        altered['state_contract']['shots'][0]['constraints'][0]['allowed'] = ['on','off']
        new = state.assess(altered, observed(altered))
        with self.assertRaises(state.RepairRejected):
            state.accept(old, new, state.roots(old)[0]['targets'])


class NativeObservationTests(unittest.TestCase):
    def test_crop_is_original_pixels_not_enlarged_thumbnail(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_image(Path(tmp)/'source.png', True)
            crop, pixels = inspection.native_crop(path, [.4,.4,.5,.5], Path(tmp)/'crop.png')
            self.assertAlmostEqual(pixels, 54)
            with Image.open(crop) as im:
                self.assertLess(im.width, 100)
                self.assertLess(im.height, 150)

    def test_native_escalation_receives_full_source_and_remains_unknown_if_tiny(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = make_plan(tmp)
            for row in plan['state_contract']['shots']:
                row['constraints'][0]['precision'] = 'fine'
            calls = []
            def callback(key, prompt, schema=None, images=(), **checks):
                calls.append((key, images))
                if key.startswith('state-overview'):
                    start = prompt.index('[{"fact"')
                    descriptors, _ = json.JSONDecoder().raw_decode(prompt[start:])
                    ids = [x['id'] for x in descriptors]
                else:
                    text = prompt.split('ignore the other ids listed above: ')[1]
                    ids, _ = json.JSONDecoder().raw_decode(text)
                    with Image.open(images[0]) as full:
                        self.assertEqual(full.size, (540,960))
                return {'observations':[{'id':i,'visibility':'visible','value':'off' if i.startswith('s0:') else 'on',
                                         'bbox':[.4,.4,.405,.405],'note':'fixture claims readable'} for i in ids]}
            report = inspection.inspect_states(plan, Path(tmp)/'review', callback)
            self.assertEqual(report['status'], 'uncertain')
            # One native request per shot carries all three of its views.
            self.assertEqual(sum(k.startswith('state-native') for k,_ in calls), 2)
            self.assertFalse(state.roots(report))

    def test_clock_local_mask_detects_omitted_hands(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = make_plan(tmp)
            shot = plan['shots'][0]
            shot['camera']['clock'] = {'center':[270,400], 'radius':90, 'seconds':21600, 'rate':0}
            no_clock = copy.deepcopy(shot)
            no_clock['camera'].pop('clock')
            wrong = Path(tmp)/'missing-hands.png'
            motion.expected_frame(plan, no_clock, 30).save(wrong)
            result = motion.clock_detail(plan, shot, 30, wrong)
            self.assertEqual(result['status'],'failed')
            self.assertGreater(result['masked_error_expected'],25)
            self.assertLess(result['masked_error_no_hands'],6)

    def test_correct_clock_pixels_do_not_certify_semantic_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = make_plan(tmp)
            shot = plan['shots'][0]
            shot['camera']['clock'] = {'center':[270,400], 'radius':90, 'seconds':21600}
            path = Path(tmp)/'correct.png'
            motion.expected_frame(plan, shot, 30).save(path)
            self.assertEqual(motion.clock_detail(plan, shot, 30, path)['status'],'uncertain')

    def test_low_resolution_clock_is_unknown_not_upsampled_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = make_plan(tmp)
            shot = plan['shots'][0]
            shot['camera']['clock'] = {'center':[270,400], 'radius':90, 'seconds':21600}
            path = Path(tmp)/'thumb.png'
            motion.expected_frame(plan, shot, 30).resize((270,480)).save(path)
            self.assertEqual(motion.clock_detail(plan, shot, 30, path)['status'],'uncertain')


class BudgetAndRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(self.tmp.name)
        self.job = self.store.admit('job',{})
        self.epoch,_ = self.store.claim(self.job,'worker')

    def test_protected_verification_cannot_be_spent_by_other_generation(self):
        self.store.reserve_budget(self.job,self.epoch,'repair',3,4)
        self.store.begin_effect(self.job,self.epoch,'other',4)
        with self.assertRaises(Conflict):
            self.store.begin_effect(self.job,self.epoch,'steal',4)
        self.store.begin_effect(self.job,self.epoch,'repair-image',4,reservation='repair')
        self.assertEqual(self.store.budget(self.job,4)['reserved'],2)

    def test_budget_insufficient_before_any_submission(self):
        with self.assertRaisesRegex(Conflict,'verification budget'):
            self.store.reserve_budget(self.job,self.epoch,'repair',4,3)
        self.assertEqual(self.store.budget(self.job,3)['submitted_including_unknown'],0)

    def test_competing_repair_envelopes_are_atomic(self):
        def reserve(i):
            try:
                self.store.reserve_budget(self.job,self.epoch,str(i),3,5)
                return 1
            except Conflict:
                return 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(reserve,range(8))),1)

    def test_unknown_stays_counted_and_cannot_repeat_after_restart(self):
        self.store.reserve_budget(self.job,self.epoch,'repair',3,3)
        effect,_ = self.store.begin_effect(self.job,self.epoch,'image',3,reservation='repair')
        self.store.stop(self.job)
        self.store.resume(self.job)
        epoch,_ = self.store.claim(self.job,'new')
        again = Store(self.tmp.name)
        again.reserve_budget(self.job,epoch,'repair',3,3)
        with self.assertRaisesRegex(Conflict,'outcome unknown'):
            again.begin_effect(self.job,epoch,'image',3,reservation='repair')
        self.assertEqual(again.budget(self.job,3)['reserved'],2)
        self.assertEqual(again.budget(self.job,3)['submitted_including_unknown'],1)
        self.assertTrue(effect)

    def test_confirmed_replay_at_full_quota_even_after_hold_closed(self):
        self.store.reserve_budget(self.job,self.epoch,'repair',1,1)
        effect,_ = self.store.begin_effect(self.job,self.epoch,'image',1,reservation='repair',request_hash='request')
        self.store.confirm_effect(self.job,self.epoch,effect,{'output':{'hash':'fixture'}})
        self.store.close_budget(self.job,self.epoch,'repair')
        self.assertIsNotNone(self.store.begin_effect(self.job,self.epoch,'image',1,reservation='repair',request_hash='request')[1])

    def test_same_effect_key_changed_prompt_rejected_not_resent(self):
        effect,_ = self.store.begin_effect(self.job,self.epoch,'image',10,request_hash='original')
        self.store.confirm_effect(self.job,self.epoch,effect,{'output':{}})
        with self.assertRaisesRegex(Conflict,'identity changed'):
            self.store.begin_effect(self.job,self.epoch,'image',10,request_hash='changed')
        self.assertEqual(self.store.budget(self.job,10)['submitted_including_unknown'],1)

    def test_best_selection_survives_cancelled_stale_writer(self):
        best = {'artifacts':{'plan':self.store.put_json({'good':True})},'revision':1}
        head = self.store.select(self.job,self.epoch,'best',best)
        self.store.stop(self.job)
        self.store.resume(self.job)
        with self.assertRaises(Conflict):
            self.store.select(self.job,self.epoch,'best',{'bad':True},expected=head)
        other = Store(self.tmp.name)
        self.assertEqual(other.selection(self.job,'best'),(head,best))

    def test_wrong_predecessor_cannot_roll_back_best(self):
        self.store.select(self.job,self.epoch,'best',{'revision':2})
        with self.assertRaises(Conflict):
            self.store.select(self.job,self.epoch,'best',{'revision':1},expected='older')
        self.assertEqual(self.store.selection(self.job,'best')[1]['revision'],2)

    def test_stage_completion_replay_is_idempotent(self):
        self.store.stage(self.job,self.epoch,'x','a',{})
        self.store.stage(self.job,self.epoch,'x','a',{})
        with self.assertRaises(Conflict):
            self.store.stage(self.job,self.epoch,'x','a',{'different':True})


class ScriptedHost:
    """Reads synthetic color markers. This is deliberately NOT an AI verifier."""
    def __init__(self, directory, mode='repair', fail_generation=None):
        self.directory = Path(directory)
        self.mode = mode
        self.fail_generation = fail_generation
        self.generations = 0
        self.calls = []

    def call(self, prompt, directory, schema=None, images=(), generate=False, timeout=900):
        directory = Path(directory)
        directory.mkdir(parents=True,exist_ok=True)
        (directory/'events.jsonl').write_text('{"fixture":true}\n')
        self.calls.append({'generate':generate,'prompt':prompt})
        if generate:
            self.generations += 1
            if self.generations == self.fail_generation:
                raise TimeoutError('Injected interruption after submission, no receipt')
            output = {'path':str(self.directory/('off.png' if self.mode=='repair' else 'on.png')), 'native_item':'fixture-only'}
        elif schema == AUDIT_SCHEMA:
            output = {'status':'passed','issues':[]}
        elif schema == inspection.PAIR_SCHEMA:
            output = {'status':'passed','reason':'Synthetic unchanged rectangle (not a real AI observation)'}
        elif schema == inspection.FACT_SCHEMA:
            descriptors,_ = json.JSONDecoder().raw_decode(prompt[prompt.index('[{"fact"'):])
            ids = [d['id'] for d in descriptors]
            if 'only for these ids: ' in prompt:
                ids,_ = json.JSONDecoder().raw_decode(prompt.split('only for these ids: ')[1])
            with Image.open(images[0]) as im:
                value = 'on' if im.convert('RGB').getpixel((100,100))[0]>100 else 'off'
            output = {'observations':[{'id':i,'visibility':'visible','value':value,'bbox':[.3,.15,.7,.65],
                                        'note':'Synthetic color-marker classifier'} for i in ids]}
        else:
            raise AssertionError('Unexpected host call in offline integration test')
        return {'output':output, 'fixture':True}


class StateLoopIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root/'store')

    def admit(self, plan, budget=100):
        plan = copy.deepcopy(plan)
        for shot in plan['shots']:
            shot['path'] = self.store.put(shot['path'])
        plan['audio'] = self.store.put(plan['audio'])
        return self.store.admit('test',{'plan':self.store.put_json(plan),'max_host_turns':budget})

    def execute(self, job, host):
        with mock.patch.object(Host,'call',lambda _,*a,**kw:host.call(*a,**kw)):
            return Pipeline(self.store,job).execute(preflight_only=True)

    def test_actual_loop_repairs_early_lamp_and_reuses_accepted_head_on_resume(self):
        plan = make_plan(self.root)
        job = self.admit(plan)
        host = ScriptedHost(self.root)
        first = self.execute(job,host)
        self.assertEqual(first.get('preflight_status'),'passed',first)
        self.assertEqual(host.generations,1)
        head,selected = self.store.selection(job,'working-plan')
        accepted = self.store.read_json(selected['artifacts']['plan'])
        self.assertEqual(digest(accepted['shots'][0]['path']),digest(self.root/'off.png'))
        self.assertEqual(digest(accepted['shots'][1]['path']),digest(self.root/'on.png'))
        self.store.resume(job)
        calls = len(host.calls)
        second = self.execute(job,host)
        self.assertEqual(second.get('preflight_status'),'passed',second)
        self.assertEqual(len(host.calls),calls,'resume called the host instead of retaining accepted evidence')
        self.assertEqual(self.store.selection(job,'working-plan')[0],head)

    def test_low_budget_never_submits_repair_image_or_full_render(self):
        job = self.admit(make_plan(self.root),budget=10)
        host = ScriptedHost(self.root)
        with mock.patch.object(Pipeline,'render_stage',side_effect=AssertionError('must not render')):
            result = self.execute(job,host)
        self.assertEqual(result['state'],'REVIEW_REQUIRED',result)
        self.assertEqual(host.generations,0)
        self.assertIsNotNone(result['best_working_plan'])

    def test_unknown_second_repair_keeps_first_accepted_version(self):
        job = self.admit(make_plan(self.root,both_wrong=True))
        host = ScriptedHost(self.root,fail_generation=2)
        first = self.execute(job,host)
        self.assertEqual(first['state'],'FAILED',first)
        head,selected = self.store.selection(job,'working-plan')
        self.assertEqual(selected['repairs'],1)
        accepted = self.store.read_json(selected['artifacts']['plan'])
        self.assertEqual(digest(accepted['shots'][0]['path']),digest(self.root/'off.png'))
        self.assertEqual(digest(accepted['shots'][1]['path']),digest(self.root/'on.png'))
        self.store.resume(job)
        second = self.execute(job,host)
        self.assertEqual(second['state'],'BLOCKED',second)
        self.assertEqual(host.generations,2,'unknown submission was resent')
        self.assertEqual(self.store.selection(job,'working-plan')[0],head)

    def test_non_improving_repair_has_round_limit_and_retains_baseline(self):
        job = self.admit(make_plan(self.root))
        host = ScriptedHost(self.root,mode='no-change')
        for _ in range(3):
            result = self.execute(job,host)
            self.assertEqual(result['state'],'REVIEW_REQUIRED',result)
            self.store.resume(job)
        self.assertEqual(host.generations,2)
        selected = self.store.selection(job,'working-plan')[1]
        self.assertEqual(selected['repairs'],2)
        plan = self.store.read_json(selected['artifacts']['plan'])
        self.assertEqual(digest(plan['shots'][0]['path']),digest(self.root/'on.png'))

    def test_independent_contract_audit_can_stop_generator(self):
        job = self.admit(make_plan(self.root))
        host = ScriptedHost(self.root)
        original = host.call
        def call(prompt,directory,schema=None,images=(),generate=False,**kw):
            result = original(prompt,directory,schema,images,**kw)
            if schema == AUDIT_SCHEMA:
                result['output']={'status':'uncertain','issues':['Missing consequential transition']}
            return result
        host.call=call
        result = self.execute(job,host)
        self.assertEqual(result['state'],'REVIEW_REQUIRED',result)
        self.assertEqual(host.generations,0)


class ListeningAdmissionTests(unittest.TestCase):
    def test_unavailable_is_honest_and_not_enabled(self):
        report = listening.probe(None,None,'unused')
        self.assertEqual(report['status'],'not_run')
        self.assertFalse(report['production_enabled'])
        self.assertFalse(report['asr_or_metering_substitute'])

    def test_transcript_is_not_a_listening_report(self):
        with self.assertRaises(ValueError):
            listening.validate_answer({'text':'小林进店'},10)

    def test_empty_and_repeated_response_rejected(self):
        for text in ['', '没有问题'*100]:
            with self.assertRaises(ValueError):
                listening.validate_answer({'quality':'usable','heard_description':text,'issues':[]},10)

    def test_unbound_time_interval_rejected(self):
        with self.assertRaises(ValueError):
            listening.validate_answer({'quality':'unusable','heard_description':'有严重的削波失真',
                                       'issues':[{'kind':'clipping','start':0,'end':100,'description':'distortion'}]},2)

    def test_failed_real_audio_probe_cannot_qualify_mock_listener(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = []
            for index, category in enumerate(sorted(listening.CATEGORIES)):
                audio = root/(category+'.wav')
                with wave.open(str(audio),'wb') as wav:
                    wav.setnchannels(1)
                    wav.setsampwidth(2)
                    wav.setframerate(16000)
                    wav.writeframes(index.to_bytes(2,'little')*16000)
                cases.append({'id':category,'category':category,'path':audio.name,'sha256':digest(audio)})
            path = root/'manifest.json'
            path.write_text(canonical({'independent_labels':True,'cases':cases}))
            class EmptyAdapter:
                identity = {'id':'fixture','version':'0'}
                def observe(self,*args):
                    return {}
            report = listening.probe(path,EmptyAdapter(),root/'probe')
            self.assertEqual(report['probe_status'],'failed')
            self.assertFalse(report['production_enabled'])
            self.assertEqual(len(report['results']),12)


class StateReleaseGateTests(unittest.TestCase):
    """Release protocol fixtures only. No real quality verdict is asserted."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.plan = make_plan(self.tmp.name)
        self.store = Store(Path(self.tmp.name)/'gate')
        self.job = self.store.admit('gate', {})
        self.epoch, _ = self.store.claim(self.job, 'fixture')
        self.candidate = self.store.candidate(self.job,self.epoch, {
            'artifacts': {'render_plan':self.store.put_json(self.plan)},
            'coverage': list(media.observations(self.plan)), 'policy':'storygen-v2-state'})
        self.samples = {view: self.plan['shots'][0]['path'] for view in state.probe_frames(self.plan)}
        for kind in ('technical','asr','visual','motion','listening'):
            self.record(kind, {'status':'passed', 'coverage':list(media.observations(self.plan)),
                               'samples':self.samples} if kind == 'technical' else {
                                  'status':'passed', 'coverage':list(media.observations(self.plan))})

    def record(self,kind,report):
        self.store.record_evidence(self.job,self.epoch,self.candidate,kind,dict(report,subject=self.candidate,kind=kind))

    def state_report(self):
        observations = observed(self.plan)
        for obs in observations:
            obs['source_hash'] = digest(self.plan['shots'][0]['path'])
        result = state.assess(self.plan,observations)
        result.update(scope='actual_decoded_frames',contract_audit={'status':'passed','fixture':True})
        return result

    def test_old_five_reviews_no_longer_release_new_state_policy(self):
        with self.assertRaisesRegex(Conflict,'state'):
            self.store.release(self.job,self.epoch,self.candidate)

    def test_prerender_pass_cannot_substitute_final_media_check(self):
        report = self.state_report()
        report['scope'] = 'pre_render_composed_views'
        self.record('state',report)
        with self.assertRaisesRegex(Conflict,'unbound'):
            self.store.release(self.job,self.epoch,self.candidate)

    def test_top_level_pass_cannot_hide_contradictory_fact(self):
        report = self.state_report()
        report['observations'][0]['value'] = 'on'
        self.record('state',report)
        with self.assertRaisesRegex(Conflict,'visible fact'):
            self.store.release(self.job,self.epoch,self.candidate)

    def test_state_evidence_must_match_actual_sample_hash(self):
        report = self.state_report()
        report['observations'][0]['source_hash'] = '0'*64
        self.record('state',report)
        with self.assertRaisesRegex(Conflict,'technical sample'):
            self.store.release(self.job,self.epoch,self.candidate)

    def test_replayed_release_does_not_duplicate_or_replace_manifest(self):
        self.record('state',self.state_report())
        first = self.store.release(self.job,self.epoch,self.candidate)
        second = self.store.release(self.job,self.epoch,self.candidate)
        self.assertEqual(first,second)
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM releases').fetchone()[0],1)


class EvaluationRecoveryTests(unittest.TestCase):
    def test_completed_evaluation_survives_closed_hold_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = make_plan(tmp)
            store = Store(Path(tmp)/'store')
            job = store.admit('evaluate',{'max_host_turns':100})
            pipeline = Pipeline(store,job)
            candidate = store.put_json({'fixture_only':True})
            # Stand-in bytes test durable stage replay, NOT a successful media render.
            media_file = Path(tmp)/'fixture-video-bytes'
            media_file.write_bytes(b'NOT_A_VIDEO')
            calls = []
            def evaluate(actual_plan, revision):
                calls.append(revision)
                return candidate, {'fixture_only':True}, media_file
            pipeline._evaluate = evaluate
            first = pipeline.evaluate(plan,0)
            store.stop(job)
            store.resume(job)
            pipeline = Pipeline(store,job)
            pipeline._evaluate = lambda *a: self.fail('rerender/rejudge of completed candidate')
            second = pipeline.evaluate(plan,0)
            self.assertEqual(first,second)
            self.assertEqual(calls,[0])

    def test_host_inputs_are_immutable_and_byte_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = make_plan(tmp)
            store = Store(Path(tmp)/'store')
            job = store.admit('host',{'max_host_turns':10})
            pipeline = Pipeline(store,job)
            pipeline.host = ScriptedHost(tmp)
            output = pipeline.host_call('audit-fixture', 'fixture only', AUDIT_SCHEMA, [plan['shots'][0]['path']])
            self.assertEqual(output['status'],'passed')
            with store.connection() as db:
                request_hash = db.execute('SELECT fingerprint FROM effect_requests').fetchone()[0]
            request = store.read_json(request_hash)
            self.assertEqual(request['prompt'],'fixture only')
            self.assertEqual(request['images'],[digest(plan['shots'][0]['path'])])
            self.assertTrue(store.path(request['images'][0]).is_file())


class ReceiptRecoveryBoundaryTests(unittest.TestCase):
    def test_read_only_observer_cannot_import_an_image_effect(self):
        from harness.host import extract_output
        with self.assertRaisesRegex(ValueError,'Read-only'):
            extract_output([{'type':'imageGeneration','id':'unexpected'}],False)

    def test_two_image_effects_are_rejected_even_if_only_one_saved_file(self):
        from harness.host import extract_output
        with tempfile.TemporaryDirectory() as tmp:
            image = make_image(Path(tmp)/'image.png',True)
            with self.assertRaisesRegex(ValueError,'exactly one'):
                extract_output([{'type':'imageGeneration','id':'one','savedPath':str(image)},
                                {'type':'imageGeneration','id':'two'}],True)

    def test_unknown_reconciles_only_exact_completed_native_receipt(self):
        from harness.reconcile import reconcile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root/'store')
            job = store.admit('reconcile',{})
            epoch,_ = store.claim(job,'fixture')
            request = store.put_json({'generate':True,'fixture':True})
            effect,_ = store.begin_effect(job,epoch,'repair-image-fixture',10,request_hash=request)
            store.stop(job)
            image = make_image(root/'image.png',True)
            folder = store.root/'attempts'/job/'original-attempt'/('host-'+effect)
            folder.mkdir(parents=True)
            events = [{'method':'item/completed','params':{'item':{'type':'imageGeneration','id':'native-id','savedPath':str(image)}}},
                      {'method':'turn/completed','params':{'threadId':'fixture-thread','turn':{'status':'completed'}}}]
            (folder/'events.jsonl').write_text('\n'.join(canonical(e) for e in events)+'\n')
            result = reconcile(store,job)
            self.assertEqual(result[0]['state'],'CONFIRMED')
            store.resume(job)
            epoch,_ = store.claim(job,'new')
            recovered = store.begin_effect(job,epoch,'repair-image-fixture',10,request_hash=request)[1]
            self.assertEqual(recovered['output']['image_hash'],digest(image))
            self.assertEqual(store.budget(job,10)['submitted_including_unknown'],1)
