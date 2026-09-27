"""Agent-driven production end to end, with voice, render and transcription replaced by fixtures.

A scripted agent answers exactly what the service asks. These answers exercise the controller;
they are not claims about real image or audio quality.
"""
import json
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from PIL import Image, ImageDraw

from harness import agent, assets, audio_metrics, delivery, judgments, media, motion, process
from harness.pipeline import Pipeline
from harness.service import Production
from harness.store import Conflict

STORY = ('雨夜的车站只剩一盏灯，姐姐握着合拢的红伞，一直在灯下等弟弟回来。'
         '弟弟终于跑到灯下，姐姐撑开红伞，两个人一起慢慢走回了家。')
HALF = STORY.index('弟弟终于')


def picture(path, seed):
    image = Image.new('RGB', (576, 1024), (20+seed*30, 30, 50))
    draw = ImageDraw.Draw(image)
    draw.rectangle((150, 200, 420, 900), fill=(200, 60+seed*20, 60))
    draw.ellipse((230, 120, 350, 240), fill=(230, 200, 170))
    image.save(path)
    return path


def rule(value, anchor):
    return {'fact': 'umbrella', 'allowed': [value], 'presence': 'required', 'precision': 'coarse', 'anchor': anchor}


def plan_answer():
    return {'title': '灯下的红伞', 'style': 'cinematic narrative illustration, painterly rain light',
            'characters': [{'id': 'sister', 'description': 'young woman, short black bob, camel coat, red umbrella'},
                           {'id': 'brother', 'description': 'teenage boy, messy black hair, navy hoodie, grey backpack'}],
            'facts': [{'id': 'umbrella', 'entity': '红伞', 'values': ['open', 'closed']}],
            'shots': [{'text': STORY[:HALF], 'visual_prompt': 'The sister waits alone under the single station lamp in heavy rain.',
                       'expectation': '姐姐独自在灯下，红伞合拢', 'characters': ['sister'],
                       'camera': {'zoom': [1.02, 1.08], 'focus': [.5, .4]}, 'constraints': [rule('closed', '握着合拢的红伞')]},
                      {'text': STORY[HALF:], 'visual_prompt': 'The brother arrives; the sister opens the red umbrella over both of them.',
                       'expectation': '两人都在，红伞撑开', 'characters': ['sister', 'brother'],
                       'camera': {'zoom': [1.08, 1.02], 'focus': [.5, .35]}, 'constraints': [rule('open', '姐姐撑开红伞')]}]}


class ScriptedAgent:
    def __init__(self, root):
        self.root, self.drawn, self.identity, self.audits, self.fixes = Path(root), 0, {}, [], 0

    def answer(self, request):
        if request['kind'] == 'image':
            self.drawn += 1
            return {'path': str(picture(self.root/f'drawn-{self.drawn}.png', self.drawn % 5)), 'tool': 'fixture-painter', 'model': None}
        validator, context = request.get('validator'), request.get('context', {})
        if validator == 'story_plan':
            plan = plan_answer()
            if request['prompt'].startswith('The audit below'):
                self.fixes += 1
                for n in range(1, self.fixes+1):
                    plan['facts'].append({'id': f'lamp{n}', 'entity': '车站灯', 'values': ['on', 'off']})
                    for shot in plan['shots']:
                        shot['constraints'].append({'fact': f'lamp{n}', 'allowed': ['on', 'off'], 'presence': 'optional',
                                                    'precision': 'coarse', 'anchor': '雨夜的车站只剩一盏灯'})
            return {'output': plan}
        if validator == 'audit':
            if self.audits:
                return {'output': {'status': 'failed', 'issues': [self.audits.pop(0)]}}
            return {'output': {'status': 'passed', 'issues': []}}
        if validator == 'contract_fix':
            self.fixes += 1
            contract = json.loads(json.dumps(context['previous']))
            contract['facts'].append({'id': f'lamp{self.fixes}', 'entity': '车站灯', 'values': ['on', 'off']})
            for row in contract['shots']:
                row['constraints'].append({'fact': f'lamp{self.fixes}', 'allowed': ['on', 'off'], 'presence': 'optional',
                                           'precision': 'coarse', 'anchor': '雨夜的车站只剩一盏灯'})
            return {'output': contract}
        if validator == 'state_facts':
            wanted = {'shot-000': 'closed', 'shot-001': 'open'}
            return {'output': {'observations': [
                {'id': i, 'visibility': 'visible', 'bbox': [.25, .2, .75, .8], 'note': 'red umbrella',
                 'value': wanted[i.split(':')[0]] if i.endswith(':umbrella') else context['vocabulary'][i][0]}
                for i in context['expected']]}}
        if validator == 'visual':
            return {'output': {'observations': [
                {'id': i, 'status': 'passed', 'defect': 'rain, lamp and characters are clearly visible', 'repair': '',
                 'bbox': [], 'category': 'image'} for i in context['expected']]}}
        if validator == 'identity':
            return {'output': {'observations': [
                {'id': i, 'visibility': 'visible', 'match': self.identity.get(i, 'same'), 'evidence': 'face, hair and coat compared'}
                for i in context['expected']]}}
        raise AssertionError('unexpected request '+str(validator))


class AgentProductionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.production = Production(self.root/'runtime')
        self.store = self.production.store
        self.agent = ScriptedAgent(self.root)
        self.video = self.root/'render.mp4'
        self.video.write_bytes(b'fixture render, not a real video')
        self.renders, self.transcripts = 0, 0

        def run(args, directory, tick=lambda: None, timeout=1200, stdin=None, name='command'):
            Path(directory).mkdir(parents=True, exist_ok=True)
            if name == 'tts':
                text = Path(args[-2]).read_text()
                (Path(args[-1])/'speech.mp3').write_bytes(b'fixture voice')
                chars = media.normalize(text)
                (Path(args[-1])/'words.json').write_text(json.dumps(
                    [{'start': i*.2, 'end': i*.2+.18, 'text': c} for i, c in enumerate(chars)], ensure_ascii=False))
            elif name == 'assemble-voice':
                Path(args[-1]).write_bytes(b'fixture narration')
            elif name.startswith('asr'):
                self.transcripts += 1
                Path(args[-1]).write_text(json.dumps({'text': STORY}, ensure_ascii=False))
            return ''

        def render(plan, directory, tick=lambda: None, *, cache_root=None, runner=None):
            self.renders += 1
            output = self.root/f'render-{self.renders}.mp4'
            output.write_bytes(b'fixture render of '+json.dumps([s['path'] for s in plan['shots']]).encode())
            return output

        def technical(video, plan, directory, tick=lambda: None):
            frames = {}
            for i, (key, frame) in enumerate(media.observations(plan).items()):
                path = picture(self.root/f'frame-{i}.png', i % 5)
                owner = next(s for s in plan['shots'] if s['start'] <= frame < s['end'])
                marker = hashlib.sha256((key+owner['path']).encode()).digest()
                with Image.open(path) as opened:
                    image = opened.copy()
                for x, byte in enumerate(marker):
                    image.putpixel((x, 0), (byte, 0, 0))
                image.save(path)
                frames[key] = str(path)
            return {'status': 'passed', 'errors': [], 'samples': frames, 'frames': plan['frames'], 'dimensions': [1080, 1920]}
        # Typography is not under test in this fixture pipeline; production-font tests remain separate.
        patches = [mock.patch.object(media, 'subtitle', side_effect=lambda text, size, breaks=(): Image.new('RGBA', size)),
                   mock.patch.object(process, 'run', side_effect=run),
                   mock.patch.object(media, 'probe', return_value={'format': {'duration': '6.0'}}),
                   mock.patch.object(media, 'render', side_effect=render),
                   mock.patch.object(media, 'technical', side_effect=technical),
                   mock.patch.object(motion, 'verify', side_effect=lambda plan, samples: {
                       'status': 'passed', 'coverage': list(media.observations(plan)), 'fixture_only': True}),
                   mock.patch.object(audio_metrics, 'measure', return_value={'status': 'passed', 'fixture_only': True})]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def submit(self, key='film-v1', story=STORY):
        return self.production.submit({'kind': 'story', 'key': key, 'story': story, 'seconds': [10, 60]})['id']

    def drive(self, job, limit=12):
        """Run the worker, answer every open request, repeat. Returns the number of agent rounds."""
        rounds = 0
        while True:
            result = Pipeline(self.store, job).execute()
            if result['state'] != 'WAITING_ASSET':
                return rounds, result
            rounds += 1
            self.assertLessEqual(rounds, limit)
            for request in assets.pending(self.store):
                answer = self.agent.answer(request)
                if 'output' in answer:
                    assets.complete_judgment(self.store, request['id'], answer['output'])
                else:
                    assets.complete(self.store, request['id'], answer['path'], answer['tool'], answer['model'])
            self.assertEqual(self.production.status(job)['state'], 'QUEUED')

    def test_story_to_accepted_preview_in_few_rounds_without_codex(self):
        job = self.submit()
        with mock.patch('harness.host.Host.call', side_effect=AssertionError('Codex must not be called')):
            rounds, result = self.drive(job)
        # plan, audit, character sheets, shot images, all final observations
        self.assertEqual(rounds, 5)
        self.assertEqual(result['state'], 'REVIEW_REQUIRED')
        export = delivery.export(self.store, job)
        self.assertEqual(export['acceptance']['status'], 'accepted_preview', export['acceptance'])
        self.assertEqual(export['checks']['listening'], 'not_run')
        self.assertEqual(export['checks']['identity'], 'passed')
        self.assertTrue(Path(export['directory'], 'storyboard.md').read_text().startswith('# 灯下的红伞'))
        plan = self.store.read_json(self.store.read_json(export['candidate'])['artifacts']['render_plan'])
        self.assertEqual([c['id'] for c in plan['characters']], ['sister', 'brother'])
        self.assertEqual(plan['shots'][1]['camera'], {'zoom': [1.08, 1.02], 'focus': [.5, .35]})
        image_requests = [r for r in self._all_requests(job) if r['kind'] == 'image']
        self.assertEqual(len(image_requests), 4)
        shot_two = next(r for r in image_requests if 'brother arrives' in r['prompt'])
        self.assertEqual(len(shot_two['references']), 2)
        action = agent.next_action(self.store)
        self.assertEqual(action['action'], 'idle')
        self.assertEqual(action['delivered'][0]['verdict'], 'accepted_preview')

    def _all_requests(self, job):
        with self.store.connection() as db:
            return [json.loads(r['request']) for r in db.execute('SELECT request FROM asset_requests WHERE job=?', (job,))]

    def test_identity_drift_leads_to_one_targeted_revision(self):
        job = self.submit()
        self.agent.identity = {'shot-001:brother': 'different'}
        self.drive(job)
        export = delivery.export(self.store, job)
        self.assertEqual(export['acceptance']['status'], 'needs_revision')
        action = agent.next_action(self.store)
        self.assertEqual(action['action'], 'revise')
        self.assertEqual({r['shot'] for r in action['reasons']}, {'shot-001'})
        material = action['shots']['shot-001']
        self.assertIn('brother arrives', material['original_prompt'])
        self.assertEqual(len(material['reference_paths']), 2)
        self.assertTrue(all(Path(p).exists() for p in material['reference_paths']+[material['current_image']]))
        self.agent.identity = {}
        fixed = picture(self.root/'fixed.png', 3)
        child = self.production.revise(action['candidate'], {'key': 'film-v2', 'changes': [
            {'kind': 'replace_image', 'shot': 'shot-001', 'path': str(fixed)}]})['id']
        rounds, _ = self.drive(child)
        self.assertEqual(rounds, 3)  # contract audit, replacement-still gate, then decoded-frame observations
        verdict = delivery.export(self.store, child)['acceptance']
        self.assertEqual(verdict['status'], 'accepted_preview', verdict)
        action = agent.next_action(self.store)
        self.assertEqual(action['action'], 'idle')
        self.assertEqual([d['key'] for d in action['delivered']], ['film-v2'])

    def test_image_revision_only_asks_about_the_changed_shot(self):
        job = self.submit()
        self.agent.identity = {'shot-001:brother': 'different'}
        self.drive(job)
        parent = delivery.export(self.store, job)
        self.agent.identity = {}
        child = self.production.revise(parent['candidate'], {'key': 'film-redraw', 'changes': [
            {'kind': 'replace_image', 'shot': 'shot-001', 'path': str(picture(self.root/'redraw.png', 7))}]})['id']
        self.drive(child)
        export = delivery.export(self.store, child)
        self.assertEqual(export['acceptance']['status'], 'accepted_preview', export['acceptance'])
        plan = self.store.read_json(self.store.read_json(export['candidate'])['artifacts']['render_plan'])
        visual = self.store.read_json(export['evidence']['visual'])
        self.assertTrue(visual['carried_ids'])
        self.assertEqual({delivery._shot_of(plan, i) for i in visual['carried_ids']}, {'shot-000'})
        identity = self.store.read_json(export['evidence']['identity'])
        self.assertEqual(identity['carried_ids'], ['shot-000:sister'])
        asked = [i for r in self._all_requests(child) if r['kind'] == 'judgment' and r.get('validator') != 'audit'
                 for i in r['context'].get('expected', [])]
        self.assertTrue(asked)
        self.assertFalse([i for i in asked if delivery._shot_of(plan, i) == 'shot-000'], asked)

    def test_resending_an_answered_request_is_harmless_or_clearly_refused(self):
        job = self.submit()
        Pipeline(self.store, job).execute()
        request = assets.pending(self.store)[0]
        answer = self.agent.answer(request)['output']
        with self.assertRaisesRegex(ValueError, 'judgment request'):
            assets.submit(self.store, request['id'], {'path': '/tmp/x.png', 'tool': 'painter'})
        assets.submit(self.store, request['id'], {'output': answer})
        self.assertEqual(assets.submit(self.store, request['id'], {'output': answer}), answer)
        with self.assertRaisesRegex(Conflict, 'already answered'):
            assets.submit(self.store, request['id'], {'output': dict(answer, title='别的标题')})
        with self.assertRaisesRegex(Conflict, 'continue it through GET next'):
            self.production.submit({'kind': 'story', 'key': 'film-v1', 'story': STORY+'然后他们回家了。', 'seconds': [10, 60]})
        progress = agent.next_action(self.store)['progress']['films_in_progress']
        self.assertEqual([(f['key'], f['state']) for f in progress], [('film-v1', 'QUEUED')])

    def test_failed_audit_is_fixed_before_any_image_is_drawn(self):
        job = self.submit()
        self.agent.audits = ['shot-000 does not say the lamp is lit', 'shot-001 does not say the lamp is lit']
        rounds, _ = self.drive(job)
        # plan, audit, fix, audit, fix, audit, sheets, images, observations
        self.assertEqual(rounds, 9)
        self.assertEqual(self.agent.fixes, 2)
        export = delivery.export(self.store, job)
        self.assertEqual(export['acceptance']['status'], 'accepted_preview', export['acceptance'])
        plan = self.store.read_json(self.store.read_json(export['candidate'])['artifacts']['render_plan'])
        self.assertEqual([f['id'] for f in plan['state_contract']['facts']], ['umbrella', 'lamp1', 'lamp2'])
        # Optional rules that allow every value cannot fail, so no frame is observed for them.
        state = self.store.read_json(export['evidence']['state'])
        self.assertFalse([o for o in state['observations'] if o['fact'].startswith('lamp')])
        with self.store.connection() as db:
            order = [json.loads(r['request'])['kind'] for r in db.execute(
                'SELECT request FROM asset_requests WHERE job=? ORDER BY rowid', (job,))]
        self.assertEqual(order[:6], ['judgment'] * 6)

    def test_contract_only_revision_reuses_checks_of_the_same_video(self):
        job = self.submit()
        self.drive(job)
        candidate = delivery.export(self.store, job)['candidate']
        plan = self.store.read_json(self.store.read_json(candidate)['artifacts']['render_plan'])
        contract = json.loads(json.dumps(plan['state_contract']))
        contract['facts'].append({'id': 'lamp', 'entity': '车站灯', 'values': ['on', 'off']})
        for row in contract['shots']:
            row['constraints'].append({'fact': 'lamp', 'allowed': ['on'], 'presence': 'optional',
                                       'precision': 'coarse', 'anchor': '雨夜的车站只剩一盏灯'})
        before = (self.renders, self.transcripts)
        child = self.production.revise(candidate, {'key': 'film-contract', 'changes': [{'kind': 'contract', 'value': contract}]})['id']
        rounds, _ = self.drive(child)
        self.assertEqual((self.renders, self.transcripts), before)
        export = delivery.export(self.store, child)
        self.assertEqual(export['acceptance']['status'], 'accepted_preview', export['acceptance'])
        for kind in ('asr', 'audio', 'identity', 'technical', 'motion', 'visual'):
            self.assertEqual(self.store.read_json(export['evidence'][kind]).get('reused_from'), candidate, kind)
        self.assertIsNone(self.store.read_json(export['evidence']['state']).get('reused_from'))
        incomplete = json.loads(json.dumps(contract))
        incomplete['shots'][0]['constraints'].pop()
        with self.assertRaisesRegex(ValueError, 'Every shot must state every fact'):
            self.production.revise(candidate, {'key': 'film-incomplete', 'changes': [{'kind': 'contract', 'value': incomplete}]})

    def test_hidden_face_is_a_note_but_drift_is_a_revision(self):
        job = self.submit()
        self.agent.identity = {'shot-001:brother': 'unclear'}
        self.drive(job)
        verdict = delivery.export(self.store, job)['acceptance']
        # The brother appears only in shot-001, so nothing confirms him elsewhere.
        self.assertEqual(verdict['status'], 'needs_revision', verdict)
        second = self.submit('film-back-view')
        self.agent.identity = {'shot-001:sister': 'unclear'}
        self.drive(second)
        verdict = delivery.export(self.store, second)['acceptance']
        self.assertEqual(verdict['status'], 'accepted_preview', verdict)
        self.assertEqual([n['shot'] for n in verdict['notes']], ['shot-001'])

    def test_resume_reissues_identical_requests(self):
        job = self.submit()
        for _ in range(4):
            Pipeline(self.store, job).execute()
            for request in assets.pending(self.store):
                answer = self.agent.answer(request)
                if 'output' in answer:
                    assets.complete_judgment(self.store, request['id'], answer['output'])
                else:
                    assets.complete(self.store, request['id'], answer['path'], answer['tool'], answer['model'])
        first = Pipeline(self.store, job).execute()
        self.assertEqual(first['state'], 'WAITING_ASSET')
        before = sorted(r['id'] for r in assets.pending(self.store))
        # A second worker for the same open round must not change any request.
        self.store.resume(job)
        again = Pipeline(self.store, job).execute()
        self.assertEqual(again['state'], 'WAITING_ASSET')
        self.assertEqual(sorted(r['id'] for r in assets.pending(self.store)), before)
        self.assertEqual(self.renders, 1)

    def test_round_requeues_only_when_every_request_is_answered(self):
        job = self.submit()
        for _ in range(3):
            Pipeline(self.store, job).execute()
            for request in assets.pending(self.store):
                answer = self.agent.answer(request)
                if 'output' in answer:
                    assets.complete_judgment(self.store, request['id'], answer['output'])
                else:
                    assets.complete(self.store, request['id'], answer['path'], answer['tool'], answer['model'])
        Pipeline(self.store, job).execute()
        sheets = assets.pending(self.store)
        self.assertEqual(len(sheets), 2)
        first = self.agent.answer(sheets[0])
        assets.complete(self.store, sheets[0]['id'], first['path'], first['tool'], None)
        self.assertEqual(self.production.status(job)['state'], 'WAITING_ASSET')
        second = self.agent.answer(sheets[1])
        assets.complete(self.store, sheets[1]['id'], second['path'], second['tool'], None)
        self.assertEqual(self.production.status(job)['state'], 'QUEUED')

    def test_story_length_is_checked_before_any_work(self):
        with self.assertRaisesRegex(ValueError, 'Rewrite the story'):
            self.production.submit({'kind': 'story', 'key': 'short', 'story': '姐姐等弟弟。'})

    def test_exact_voice_length_outside_brief_fails_before_images(self):
        # The character-count estimate lets this through; the real voice track (12 s) does not.
        job = self.production.submit({'kind': 'story', 'key': 'long-voice', 'story': STORY, 'seconds': [10, 11.5]})['id']
        rounds, result = self.drive(job)
        self.assertEqual(rounds, 2)  # planning + audit precede the real voice duration gate
        self.assertEqual(result['state'], 'FAILED')
        self.assertTrue(result['reason'].startswith('Brief violation'))
        self.assertEqual(self.agent.drawn, 0)
        self.assertEqual(agent.next_action(self.store)['action'], 'rewrite_story')

    def test_revision_limit_is_enforced_by_the_service(self):
        job = self.submit()
        self.agent.identity = {'shot-001:brother': 'different'}
        self.drive(job)
        candidate = delivery.export(self.store, job)['candidate']
        for index in range(agent.MAX_REVISIONS):
            child = self.production.revise(candidate, {'key': f'film-r{index}', 'changes': [
                {'kind': 'replace_image', 'shot': 'shot-001', 'path': str(picture(self.root/f'r{index}.png', index+5))}]})['id']
            self.drive(child)
            candidate = delivery.export(self.store, child)['candidate']
            if index == 0:
                shot = agent.next_action(self.store)['shots']['shot-001']
                self.assertEqual(shot['redrawn_before'], 1)
                self.assertTrue(shot['must_fix'])
        with self.assertRaisesRegex(ValueError, 'limit'):
            self.production.revise(candidate, {'key': 'film-too-many', 'changes': [
                {'kind': 'replace_image', 'shot': 'shot-001', 'path': str(picture(self.root/'late.png', 1))}]})
        action = agent.next_action(self.store)
        self.assertEqual(action['action'], 'idle')
        self.assertEqual(action['delivered'][0]['verdict'], 'needs_revision')


class JudgmentValidationTests(unittest.TestCase):
    def test_plan_is_checked_against_narration_camera_cast_and_facts(self):
        judgments.story_plan(plan_answer(), {'narration': STORY})
        broken = plan_answer()
        broken['shots'][0]['text'] = broken['shots'][0]['text'][:-3]
        with self.assertRaisesRegex(ValueError, 'narration'):
            judgments.story_plan(broken, {'narration': STORY})
        broken = plan_answer()
        broken['shots'][0]['camera']['zoom'] = [1.0, 1.9]
        with self.assertRaisesRegex(ValueError, 'zoom'):
            judgments.story_plan(broken, {'narration': STORY})
        broken = plan_answer()
        broken['shots'][0]['characters'] = ['stranger']
        with self.assertRaisesRegex(ValueError, 'undefined'):
            judgments.story_plan(broken, {'narration': STORY})
        broken = plan_answer()
        broken['facts'][0]['values'] = ['递向弟弟', '在弟弟手中']
        with self.assertRaisesRegex(ValueError, 'snake_case'):
            judgments.story_plan(broken, {'narration': STORY})
        broken = plan_answer()
        broken['facts'][0]['values'] = ['present', 'absent']
        with self.assertRaisesRegex(ValueError, 'presence'):
            judgments.story_plan(broken, {'narration': STORY})
        # Whether someone appears is the rule's presence; one value is enough for such a fact.
        single = plan_answer()
        single['facts'].append({'id': 'brother_seen', 'entity': '弟弟', 'values': ['shown']})
        single['shots'][0]['constraints'].append({'fact': 'brother_seen', 'allowed': ['shown'], 'presence': 'absent',
                                                  'precision': 'coarse', 'anchor': '一直在灯下等弟弟回来'})
        single['shots'][1]['constraints'].append({'fact': 'brother_seen', 'allowed': ['shown'], 'presence': 'required',
                                                  'precision': 'coarse', 'anchor': '弟弟终于跑到灯下'})
        judgments.story_plan(single, {'narration': STORY})
        broken = plan_answer()
        broken['shots'][0]['constraints'][0]['anchor'] = '不存在的句子'
        with self.assertRaises(ValueError):
            judgments.story_plan(broken, {'narration': STORY})

    def test_state_answers_must_use_the_vocabulary_and_locate_what_they_saw(self):
        context = {'expected': ['a:umbrella'], 'vocabulary': {'a:umbrella': ['open', 'closed']}}
        good = {'observations': [{'id': 'a:umbrella', 'visibility': 'visible', 'value': 'open', 'bbox': [.1, .1, .5, .5], 'note': ''}]}
        judgments.state_facts(good, context)
        with self.assertRaisesRegex(ValueError, 'one of'):
            judgments.state_facts({'observations': [dict(good['observations'][0], value='递向弟弟')]}, context)
        with self.assertRaisesRegex(ValueError, 'bbox'):
            judgments.state_facts({'observations': [dict(good['observations'][0], bbox=[])]}, context)
        with self.assertRaisesRegex(ValueError, 'exactly'):
            judgments.state_facts({'observations': []}, context)

    def test_visual_and_identity_answers_cover_every_frame_with_a_description(self):
        row = {'id': 'shot-000:middle', 'status': 'passed', 'defect': '正常', 'repair': '', 'bbox': [], 'category': 'image'}
        with self.assertRaisesRegex(ValueError, 'concrete description'):
            judgments.visual({'observations': [row]}, {'expected': ['shot-000:middle']})
        with self.assertRaisesRegex(ValueError, 'exactly once'):
            judgments.visual({'observations': []}, {'expected': ['shot-000:middle']})
        failed = dict(row, status='failed', defect='two blue scarves are visible', repair='redraw shot', category='uncertain')
        with self.assertRaisesRegex(ValueError, 'category'):
            judgments.visual({'observations': [failed]}, {'expected': ['shot-000:middle']})
        with self.assertRaisesRegex(ValueError, 'exactly once'):
            judgments.identity({'observations': []}, {'expected': ['shot-000:sister']})

    @unittest.skipUnless(Path(media.FONT).is_file(), 'requires production macOS font')
    def test_two_line_captions_wrap_at_voice_word_boundaries(self):
        words = [{'start': i, 'end': i+.5, 'text': w} for i, w in enumerate(
            ['面还是', '热', '的', '他', '吃', '了', '一口', '眼泪', '掉', '进', '碗', '里', '哑', '着', '嗓子', '叫', '了', '一', '声'])]
        text = '面还是热的。他吃了一口，眼泪掉进碗里，哑着嗓子叫了一声'
        pages = media.caption_words(text, words, 0, 10**6)
        for page in pages:
            rows = media.subtitle_rows(page['text'], 1080, page['breaks'])
            joined = ''.join(rows)
            self.assertEqual(joined, page['text'])
            if len(rows) == 2:
                cut = len(rows[0])
                self.assertTrue(cut in page['breaks'] or page['text'][cut-1] in '，。', (rows, page['breaks']))
        self.assertNotIn('哑着嗓', [row for page in pages for row in media.subtitle_rows(page['text'], 1080, page['breaks'])])

    def test_images_must_be_vertical_large_enough_and_not_blank(self):
        with tempfile.TemporaryDirectory() as temp:
            square = Path(temp)/'square.png'
            Image.new('RGB', (1024, 1024), 'red').save(square)
            with self.assertRaisesRegex(ValueError, '9:16'):
                judgments.check_image(square)
            flat = Path(temp)/'flat.png'
            Image.new('RGB', (720, 1280), (30, 30, 30)).save(flat)
            with self.assertRaisesRegex(ValueError, 'blank'):
                judgments.check_image(flat)
            judgments.check_image(picture(Path(temp)/'ok.png', 1))


if __name__ == '__main__':
    unittest.main()
