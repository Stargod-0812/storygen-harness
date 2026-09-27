"""Engineering regressions only. Synthetic observations never certify a new video."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from PIL import Image, ImageDraw
from harness import assets, creative, handoff, inspection, judgments, media, review_policy, story_state, visual_contract
from harness.pipeline import JUDGE_SCHEMA
from harness.service import Production
from harness.store import Conflict, canonical, digest
from test_astra_implementation import LocalRuntime
import test_agent_production as film_fixture

FIXTURES = Path(__file__).resolve().parents[1]/'fixtures/astra20260927'


def narrative(name='valid-flashback'):
    return json.loads((FIXTURES/(name+'.json')).read_text())


class CreativePreflightTests(unittest.TestCase):
    def test_actual_rebirth_day_vs_last_night_is_inconsistent(self):
        value = narrative('contradiction')
        result = creative.check_draft(value['story'], value['creative'])
        self.assertEqual(result['status'], 'conflicting_assertions')
        self.assertEqual(result['conflicts'][0]['first'], 'rebirth')
        self.assertEqual(result['conflicts'][0]['then'], 'record')

    def test_actual_corrected_story_allows_late_narrated_flashback(self):
        value = narrative()
        self.assertGreater(value['story'].index('重生后我做的第一件事'), value['story'].index('昨夜的录音响了'))
        result = creative.check_draft(value['story'], value['creative'])
        self.assertEqual(result['conflicts'], [])
        self.assertIn('not_certified', result['assurance'])

    def test_modified_opening_invalidates_frozen_creative_packet(self):
        value = narrative()
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            creative.check_draft('她举起酒杯。'+value['story'], value['creative'])

    def test_editorial_concern_is_not_an_objective_contradiction(self):
        value = narrative()
        value['creative']['review']['payoff'] = {'status':'concern','note':'编辑建议：结尾宣判可以更克制，并不是事实矛盾。'}
        result = creative.check_draft(value['story'], value['creative'])
        self.assertFalse(result['conflicts'])
        self.assertEqual(result['editorial_advisories'][0]['basis'], 'editorial_judgement')

    def test_assertion_requires_real_quotation_and_cycles_fail(self):
        value = narrative(); packet = value['creative']
        packet['events'][0]['anchor'] = '这句话并不存在'
        with self.assertRaises(ValueError): creative.check_draft(value['story'], packet)
        value = narrative(); packet = value['creative']
        packet['before'].append({'first':'play','then':'rebirth','anchor':'昨夜的录音响了'})
        self.assertTrue(any(c['kind']=='causal_cycle' for c in creative.check_draft(value['story'],packet)['conflicts']))

    def test_word_timing_not_a_fixed_thirty_second_deadline(self):
        value = narrative(); story = value['story']; chars = media.normalize(story)
        words = [{'text':ch,'start':i/10,'end':(i+1)/10} for i,ch in enumerate(chars)]
        report = creative.timed_beats(story, value['creative'], {'shots':[{'text':story}]}, [words], [len(chars)*3])
        anchor = value['creative']['beats']['agency']
        expected = len(media.normalize(story[:story.index(anchor)]))/10
        self.assertEqual(report['beats']['agency']['seconds'][0], expected)
        self.assertIsNone(report['fixed_deadline_seconds'])
        self.assertEqual(report['basis'], 'actual_TTS_word_intervals')

    def test_repeated_anchor_needs_occurrence_and_external_metrics_stay_empty(self):
        with self.assertRaises(ValueError): creative.anchor_span('回来，回来。','回来')
        self.assertEqual(creative.anchor_span('回来，回来。',{'quote':'回来','occurrence':1}), (3,5))
        value = creative.experiment_metadata({'topic':'重生','audience':'待测'})
        self.assertIsNone(value['platform_metrics'])
        with self.assertRaises(ValueError): creative.experiment_metadata({'attractiveness':9})

    def test_task_entry_rejects_conflict_before_admission(self):
        with tempfile.TemporaryDirectory() as tmp:
            production = Production(Path(tmp)/'runtime')
            value = narrative('contradiction')
            with self.assertRaisesRegex(ValueError, 'contradictory authored assertions'):
                production.submit({'key':'bad','kind':'story','story':value['story'],'creative':value['creative']})
            self.assertEqual(production.store.list(), [])
            value = narrative()
            good = production.submit({'key':'good','kind':'story','story':value['story'],'creative':value['creative']})
            spec = production.store.list()[0]['spec']
            if isinstance(spec, str): spec=json.loads(spec)
            self.assertEqual(spec['creative_mode'], 'checked_author_packet')


class NativeBatchAndVisibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.frame = self.root/'frame.png'
        image = Image.new('RGB',(540,960)); ImageDraw.Draw(image).rectangle((50,50,90,90),fill='white'); image.save(self.frame)
        self.caption = self.root/'caption.png'
        ImageDraw.Draw(image).rectangle((0,800,540,900),fill='white'); image.save(self.caption)

    def item(self, ident, path=None, shot='shot-000'):
        return {'id':ident,'shot':shot,'path':path or self.frame,'crop':None,'bbox':[], 'context':{'neighbor':self.frame}}

    def test_exact_bytes_share_attachments_not_target_verdicts(self):
        batches=review_policy.native_batches([self.item('a'),self.item('b'),self.item('c',self.caption)])
        batch=batches[0]
        self.assertEqual(len(batch['images']),2)
        self.assertEqual([r['id'] for r in batch['targets']],['a','b','c'])
        self.assertEqual(batch['targets'][0]['full_frame'],batch['targets'][1]['full_frame'])
        self.assertNotEqual(batch['targets'][1]['source_hash'],batch['targets'][2]['source_hash'])

    def test_batches_respect_shot_target_byte_limits_and_duplicate_ids_fail(self):
        values=[self.item(str(i)) for i in range(5)]+[self.item('other',shot='shot-001')]
        self.assertEqual([len(b['items']) for b in review_policy.native_batches(values,max_targets=2)],[2,2,1,1])
        self.assertEqual(len(review_policy.native_batches(values[:2],max_bytes=1)),2)
        with self.assertRaises(ValueError): review_policy.native_batches([self.item('x'),self.item('x')])

    def test_missing_duplicate_and_unknown_batch_rows_never_pass(self):
        row={'id':'a','status':'passed','defect':'Synthetic test frame observation','repair':'','bbox':[],'category':'image'}
        for rows in [[row],[row,row], [row,dict(row,id='b'),dict(row,id='unexpected')]]:
            aligned=inspection.align_visual({'observations':rows},['a','b'])
            self.assertIn('uncertain',{r['status'] for r in aligned})
            with self.assertRaises(ValueError):
                judgments.validate('visual',JUDGE_SCHEMA,{'observations':rows},{'expected':['a','b']})

    def test_policy_context_caption_and_hash_change_request_identity(self):
        keys=[]
        def call(key,*args,**kwargs): keys.append(key); return {}
        kw={'validator':'visual','context':{'expected':['a']},'routing':{'scope':'candidate'}}
        inspection.call_json(call,'test','same prompt',JUDGE_SCHEMA,[self.frame],**kw)
        inspection.call_json(call,'test','same prompt',JUDGE_SCHEMA,[self.caption],**kw)
        inspection.call_json(call,'test','same prompt',JUDGE_SCHEMA,[self.frame],**dict(kw,context={'expected':['b']}))
        with mock.patch.object(review_policy,'POLICY','changed-policy'):
            inspection.call_json(call,'test','same prompt',JUDGE_SCHEMA,[self.frame],**kw)
        self.assertEqual(len(set(keys)),4)

    def test_visibility_regions_and_occlusion_have_distinct_consistent_meanings(self):
        for basis,visibility in review_policy.VISIBILITY_BASES.items():
            row={'id':'x','visibility':visibility,'value':'on' if visibility=='visible' else '',
                 'bbox':[] if basis in {'out_of_frame','unresolved'} else [.2,.2,.4,.4], 'note':'Structured test, not a real observation','visibility_basis':basis}
            judgments.state_facts({'observations':[row]},{'expected':['x'],'vocabulary':{'x':['on']}})
            bad=dict(row,visibility='visible' if visibility!='visible' else 'absent')
            with self.assertRaises(ValueError): review_policy.validate_visibility(bad)
        unclear={'visibility':'unclear','value':'','level':'native','bbox':[.2,.2,.4,.4]}
        rule={'presence':'required','precision':'coarse','allowed':['on']}
        self.assertEqual(story_state.decide(rule,unclear)[0],'uncertain')
        self.assertEqual(story_state.decide(rule,dict(unclear,visibility='absent'))[0],'failed')

    def test_small_natural_prop_does_not_gain_detail_by_crop_or_inflation(self):
        report=visual_contract.readability([.4,.6,.43,.63],928,1648,'fine')
        self.assertTrue(report['native_first_suggested']);self.assertTrue(report['fine_detail_unresolvable_at_assumed_source'])
        self.assertEqual(visual_contract.scale_check(2.2,27,22,270,same_plane=True)['status'],'plausible_estimate')
        self.assertEqual(visual_contract.scale_check(2.2,27,110,180,same_plane=True)['status'],'inconsistent_authored_scale')
        self.assertEqual(visual_contract.scale_check(2.2,27,110,180)['status'],'needs_perspective_review')
        crop,pixels=inspection.native_crop(self.frame,[.4,.6,.43,.63],self.root/'crop.png')
        self.assertAlmostEqual(pixels,16.2)
        with Image.open(crop) as cropped:self.assertLess(cropped.width,540)


class LeaseAndSourceTests(LocalRuntime):
    def test_expired_observation_requires_next_renewal_but_received_retry_is_idempotent(self):
        ident=self.judgment('one'); self.registered('reviewer','review')
        claim=self.store.claim_requests('reviewer','review')[0]; self.expire(ident)
        with self.assertRaisesRegex(Conflict,'lease expired'):
            assets.complete_judgment(self.store,ident,self.answer(['one']),client='reviewer',generation=claim['generation'])
        renewed=self.store.claim_requests('reviewer','review')[0]
        self.assertEqual(renewed['generation'],claim['generation'])
        assets.complete_judgment(self.store,ident,self.answer(['one']),client='reviewer',generation=renewed['generation'])
        before=self.production.receipt(ident,'reviewer','review')
        self.expire(ident)
        assets.complete_judgment(self.store,ident,self.answer(['one']),client='reviewer',generation=renewed['generation'])
        after=self.production.receipt(ident,'reviewer','review')
        self.assertEqual(before,after)
        self.assertFalse(after['generation_authorized'])
        self.assertEqual(after['receipt']['submission']['registered_role'],'review')
        self.assertEqual(after['receipt']['submission']['observer_execution_identity'],'not_attested')

    def test_receipt_read_cannot_take_over_another_workers_result(self):
        ident=self.judgment('one');self.registered('review-a','review');self.registered('review-b','review')
        self.store.claim_requests('review-a','review')
        with self.assertRaises(Conflict):self.production.receipt(ident,'review-b','review')
        self.assertEqual(self.production.receipt(ident,'local','controller')['status'],'pending')
        with self.store.connection() as db:
            self.assertIsNone(db.execute('SELECT receipt FROM asset_requests WHERE id=?',(ident,)).fetchone()[0])

    def test_registered_role_is_not_a_model_supplied_identity(self):
        ident=self.judgment('one');self.registered('reviewer','review')
        claim=self.store.claim_requests('reviewer','review')[0]
        bad=self.answer(['one']);bad['observations'][0]['reviewer']='independent-supervisor'
        with self.assertRaises(ValueError):assets.complete_judgment(self.store,ident,bad,client='reviewer',generation=claim['generation'])
        with self.assertRaises(Conflict):self.store.register_client('reviewer','draw','different-credential-1234567890')

    def test_registration_replays_same_locally_persisted_credential_without_duplication(self):
        secret='local-test-credential-never-production-123456'
        first=self.store.register_client('reviewer','review',secret)
        self.assertEqual(first,self.store.register_client('reviewer','review',secret))
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM clients').fetchone()[0],1)

    def test_old_receipt_shape_is_preserved_on_identical_retry(self):
        ident=self.judgment('one');claim=self.store.claim_requests('local','controller',legacy=True)[0]
        output=self.answer(['one'])
        assets.complete_judgment(self.store,ident,output,client='local',generation=claim['generation'])
        old=self.store.put_json({'output':output,'route':'external-agent','quality':'unreviewed'})
        with self.store.connection() as db:
            db.execute('UPDATE asset_requests SET receipt=? WHERE id=?',(old,ident))
        assets.complete_judgment(self.store,ident,output,client='local',generation=claim['generation'])
        self.assertEqual(self.production.receipt(ident,'local','controller')['receipt_sha256'],old)


class DeliveryAndDesignTests(unittest.TestCase):
    def test_final_storyboard_uses_changed_description_and_keeps_scopes_and_notes(self):
        import test_state_patch as fixture
        from harness import delivery
        with tempfile.TemporaryDirectory() as tmp:
            plan=fixture.make_plan(tmp);plan['shots'][0]['expectation']='OBSOLETE TEN PERCENT RING'
            summary={'candidate':'c'*64,'checks':{'audio':'passed','motion':'passed','asr':'uncertain'},
                'acceptance':{'status':'accepted_preview','reasons':[],'notes':[{'kind':'asr','detail':'竟→已经 remains uncertain'}]},
                'delivery_details':{'shot_versions':[{'shot':'s0','image_sha256':'a'*64,'current_description':'Natural-size ring beside the shoe',
                    'description_basis':'revision_intent','changes':[{'intent':'restore plausible scale'}]}]}}
            text=handoff.storyboard(plan,summary)
            self.assertNotIn('OBSOLETE TEN PERCENT',text)
            self.assertIn('Natural-size ring',text)
            self.assertIn(delivery.MOTION_SCOPE,text);self.assertIn('竟→已经',text)
            summary['delivery_details']['shot_versions'][0]['current_description']=None
            text=handoff.storyboard(plan,summary)
            self.assertNotIn('OBSOLETE TEN PERCENT',text)
            self.assertIn('旧生成要求已归入历史',text)

    def test_asr_cues_use_actual_caption_windows_and_do_not_certify_listening(self):
        plan={'fps':30,'frames':300,'captions':[{'text':'他已经来了','start':30,'end':90},{'text':'她退后一步','start':120,'end':180}]}
        report={'asr':{'edits':[{'expected':'他','observed':'她','source_span':[0,1]}, {'expected':'竟','observed':'已经'}]},'listening':{'status':'not_run'}}
        result=handoff.human_review(plan,{'candidate':'c','video_sha256':'v'},report)
        self.assertEqual((result['cues'][0]['start_seconds'],result['cues'][0]['end_seconds']),(0.5,3.5))
        self.assertIsNone(result['cues'][1]['start_seconds'])
        self.assertEqual(result['listening_status'],'not_run')
        self.assertFalse(any(c['listened'] for c in result['cues']))

    def test_required_design_cannot_hide_in_coarse_or_optional_art_direction(self):
        plan={'facts':[{'id':'gem','entity':'ring','values':['square','oval']}],
              'shots':[{'constraints':[{'fact':'gem','presence':'required','precision':'coarse'}]}],
              'design_attributes':[{'id':'gem_shape','importance':'required','reason':'Story depends on matching this exact ring',
                                    'fact':'gem','shots':[0],'precision':'fine'}]}
        with self.assertRaises(ValueError):visual_contract.validate_design(plan)
        plan['shots'][0]['constraints'][0]['precision']='fine';visual_contract.validate_design(plan)
        plan['design_attributes'][0]['importance']='art_direction'
        with self.assertRaises(ValueError):visual_contract.validate_design(plan)

    def test_native_first_resolves_legible_fine_targets_without_thumbnail_roundtrip(self):
        import test_state_patch as fixture
        with tempfile.TemporaryDirectory() as tmp:
            plan=fixture.make_plan(tmp)
            for item in plan['state_contract']['shots']:item['constraints'][0]['precision']='fine'
            calls=[]
            def observe(key,prompt,schema,images,context=None,**kw):
                calls.append((key,images,kw))
                for path in images:
                    with Image.open(path) as im:self.assertEqual(im.size,(540,960))
                return {'observations':[{'id':i,'visibility':'visible','value':'off' if i.startswith('s0:') else 'on',
                    'bbox':[.2,.2,.5,.5],'note':'Synthetic callback for orchestration only'} for i in context['expected']]}
            result=inspection.inspect_states(plan,Path(tmp)/'review',observe)
            self.assertEqual(result['status'],'passed')
            self.assertEqual(len(calls),2)
            self.assertTrue(all(kw['routing']['stage']=='native' for _,_,kw in calls))
            self.assertTrue(all(o['native_first'] for o in result['observations']))


class IsolatedHTTPRecoveryTests(unittest.TestCase):
    def test_real_http_lost_reply_refusal_restart_and_image_reconciliation(self):
        import os
        import shutil
        import socket
        import subprocess
        import sys
        import time
        import urllib.error
        from harness import client, worker_client
        with tempfile.TemporaryDirectory(prefix='storygen-http-fault-lab-') as tmp:
            base=Path(tmp); runtime=base/'runtime'; production=Production(runtime); store=production.store
            job=store.admit('synthetic-fault-test',{'observer_mode':'agent'},controller='local')
            epoch,_=store.claim(job,'test-seed')
            for name in ['first','leave-pending-to-prevent-production']:
                with self.assertRaises(assets.AssetPending):assets.request(store,job,epoch,name,'Synthetic fixture only',[])
            assets.wait(store,job,epoch)
            log=(base/'service.log').open('w')
            processes=[]
            def start():
                proc=subprocess.Popen([sys.executable,'-m','harness.service','serve','--root',str(runtime),'--port','0'],
                    cwd=Path(__file__).resolve().parents[1],stdout=log,stderr=subprocess.STDOUT)
                processes.append(proc)
                for _ in range(100):
                    if proc.poll() is not None:raise AssertionError('Isolated service exited: '+(base/'service.log').read_text())
                    try:
                        info=json.loads((runtime/'service.json').read_text())
                        if info['pid']==proc.pid and client.request(runtime,'GET','health')['status']=='ready':return proc,info
                    except (OSError,ValueError,RuntimeError):pass
                    time.sleep(.05)
                raise AssertionError('Isolated service did not become ready')
            try:
                first_proc,info=start()
                identity=base/'draw-identity'
                worker_client.register(runtime,identity,'test-draw','draw')
                worker_client.register(runtime,identity,'test-draw','draw')
                claim=worker_client.call(identity,'GET','next')
                self.assertEqual(claim['pending_requests'],2)
                first=claim['requests'][0]
                self.assertFalse(first['reconcile_only'])
                image=film_fixture.picture(base/'synthetic-image.png',7)
                body=json.dumps({'path':str(image),'tool':'synthetic-test-fixture','model':None}).encode()
                token=(identity/'credential.token').read_text().strip()
                port=int(info['url'].rsplit(':',1)[1]);self.assertNotEqual(port,8778)
                # Send a real HTTP request and discard the TCP response. The server may already commit it.
                with socket.create_connection(('127.0.0.1',port),timeout=5) as connection:
                    head=(f"POST /assets/{first['id']}/complete HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                          f"Authorization: Bearer {token}\r\nX-StoryGen-Client: test-draw\r\nX-StoryGen-Role: draw\r\n"
                          f"X-StoryGen-Generation: {first['generation']}\r\nContent-Type: application/json\r\n"
                          f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode()
                    connection.sendall(head+body);connection.shutdown(socket.SHUT_WR)
                for _ in range(100):
                    receipt=worker_client.call(identity,'GET','assets/'+first['id'])
                    if receipt['status']=='received':break
                    time.sleep(.03)
                self.assertEqual(receipt['status'],'received')
                first_proc.terminate();first_proc.wait(timeout=10)
                with self.assertRaises((OSError,urllib.error.URLError)):
                    worker_client.call(identity,'GET','assets/'+first['id'])
                second_proc,second_info=start()
                after=worker_client.call(identity,'GET','assets/'+first['id'])
                self.assertEqual(after,receipt)
                with store.connection() as db:
                    pending_id=db.execute('SELECT id FROM asset_requests WHERE receipt IS NULL').fetchone()[0]
                    db.execute('UPDATE asset_requests SET dispatch_expires=0 WHERE id=?',(pending_id,))
                pending=worker_client.call(identity,'GET','next')
                self.assertEqual(pending['pending_requests'],1)
                self.assertTrue(pending['requests'][0]['reconcile_only'])
                worker_client.complete(identity,first['id'],first['generation'],{'path':str(image),'tool':'synthetic-test-fixture','model':None})
                self.assertEqual(worker_client.call(identity,'GET','assets/'+first['id']),receipt)
                with store.connection() as db:
                    counts={name:db.execute('SELECT count(*) FROM '+name).fetchone()[0] for name in ['asset_requests','effects','releases']}
                    received=db.execute("SELECT count(*) FROM events WHERE event='asset_received'").fetchone()[0]
                self.assertEqual(counts,{'asset_requests':2,'effects':0,'releases':0})
                self.assertEqual(received,1)
                second_proc.terminate();second_proc.wait(timeout=10)
                lifecycle=[json.loads(line) for line in (runtime/'lifecycle.jsonl').read_text().splitlines()]
                self.assertEqual(sum(r['event']=='service_started' for r in lifecycle),2)
                self.assertEqual(sum(r['event']=='service_stopped' for r in lifecycle),2)
                self.assertTrue(any(r['event']=='http_request' and r['path'].endswith('/complete') for r in lifecycle))
                if os.environ.get('STORYGEN_TEST_EVIDENCE'):
                    destination=Path(os.environ['STORYGEN_TEST_EVIDENCE']);destination.mkdir(parents=True,exist_ok=True)
                    shutil.copy2(runtime/'lifecycle.jsonl',destination/'isolated-http-lifecycle.jsonl')
                    (destination/'isolated-http-recovery.json').write_text(json.dumps({
                        'mode':'isolated_real_HTTP_with_synthetic_fixture_not_video_acceptance',
                        'first_pid':first_proc.pid,'second_pid':second_proc.pid,'job':job,
                        'lost_response_receipt_preserved':True,'connection_refused_observed_between_runs':True,
                        'expired_image_reconcile_only':True,'received_events':received,'counts':counts,
                        'observation_execution_identity':'not_attested','paid_generation_calls':0},indent=2))
            finally:
                for proc in processes:
                    if proc.poll() is None:proc.terminate();proc.wait(timeout=10)
                log.close()


class DesignCacheTests(unittest.TestCase):
    def test_design_change_invalidates_only_affected_image_stage(self):
        from types import SimpleNamespace
        from harness.pipeline import Pipeline
        pipeline=Pipeline.__new__(Pipeline);pipeline.store=SimpleNamespace(path=lambda sha:Path('/fixture-only')/sha)
        planned=film_fixture.plan_answer()
        planned['design_attributes']=[{'id':'fabric','description':'matte cloth','importance':'art_direction',
            'reason':'Illustration surface treatment only','fact':'','shots':[0],'precision':'coarse'}]
        def capture():
            keys={}
            def stage(name,key,call):
                keys[name]=copy.deepcopy(key)
                return {'artifacts':{'image':'synthetic-stage-id'}}
            with mock.patch.object(pipeline,'stage',side_effect=stage):pipeline.draw_images(planned)
            return keys
        before=capture();planned['design_attributes'][0]['description']='woven cloth';after=capture()
        self.assertNotEqual(before['image-0'],after['image-0'])
        self.assertEqual(before['image-1'],after['image-1'])
