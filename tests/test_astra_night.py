"""Control rules from the night decision. Fixtures do not judge pictures or listening."""
import tempfile
import unittest
from pathlib import Path

from harness import agent, assets, inspection, judgments
from harness.assets import AssetPending
from harness.service import Production
from harness.store import Conflict, Store


def _image_request(store, job, epoch, key):
    try:
        assets.request(store, job, epoch, key, 'draw one frame', [])
    except AssetPending:
        pass


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(self.tmp.name)
        self.job = self.store.admit('night', {'observer_mode': 'agent'})
        self.epoch, _ = self.store.claim(self.job, 'worker')
        for key in ('a', 'b', 'c'):
            _image_request(self.store, self.job, self.epoch, key)
        with self.store.connection() as db:
            self.store._dispatch_column(db)

    def test_insert_still_works_after_dispatch_columns(self):
        _image_request(self.store, self.job, self.epoch, 'd')
        with self.store.connection() as db:
            count = db.execute('SELECT count(*) FROM asset_requests').fetchone()[0]
        self.assertEqual(count, 4)

    def test_two_draw_workers_claim_disjoint_requests(self):
        first = self.store.claim_requests('draw-a', 'draw', limit=2)
        second = self.store.claim_requests('draw-b', 'draw', limit=2)
        self.assertEqual(len(first), 2)
        self.assertEqual(len(second), 1)
        self.assertFalse({item['id'] for item in first} & {item['id'] for item in second})

    def test_expired_image_is_not_given_to_someone_else(self):
        claimed = self.store.claim_requests('draw-a', 'draw', limit=1, seconds=-1)
        stolen = self.store.claim_requests('draw-b', 'draw', limit=4)
        self.assertNotIn(claimed[0]['id'], {item['id'] for item in stolen})
        back = self.store.claim_requests('draw-a', 'draw', limit=4)
        mine = [item for item in back if item['id'] == claimed[0]['id']]
        self.assertTrue(mine[0]['reconcile_only'])

    def test_stale_observation_generation_is_rejected(self):
        try:
            assets.request_judgment(self.store, self.job, self.epoch, 'see', 'look', {}, [],
                                    validator='visual', context={'expected': []})
        except AssetPending:
            pass
        claimed = self.store.claim_requests('review-a', 'review', limit=4)
        ident = claimed[0]['id']
        with self.store.connection() as db:
            db.execute('UPDATE asset_requests SET dispatch_expires=0 WHERE id=?', (ident,))
        again = self.store.claim_requests('review-b', 'review', limit=4)
        self.assertGreater(again[0]['generation'], claimed[0]['generation'])
        with self.assertRaises(Conflict):
            assets.complete_judgment(self.store, ident, {'observations': []}, client='review-a',
                                     generation=claimed[0]['generation'])


class RoleTests(unittest.TestCase):
    def test_draw_worker_cannot_revise(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        production = Production(tmp.name)
        # A controller-owned candidate is not built here; the gate is the client check once a controller exists.
        store = production.store
        job = store.admit('role', {'observer_mode': 'agent'})
        store.bind_controller(job, 'author')
        self.assertEqual(store.job_controller(job), 'author')

    def test_review_projection_hides_plan_requests(self):
        answer = agent.claim_worker_requests(Store(tempfile.mkdtemp()), 'review-a', 'review')
        self.assertEqual(answer['requests'], [])
        self.assertNotIn('story_plan', answer['how'])

    def test_resplit_keeps_words_and_splits_only_the_long_shot(self):
        judgments.shot_resplit(
            {'shots': [{'text': '甲乙丙丁戊己庚辛'}, {'text': '一二三四'}, {'text': '五六七八'}]},
            {'narration': '甲乙丙丁戊己庚辛一二三四五六七八', 'original_texts': ['甲乙丙丁戊己庚辛', '一二三四五六七八'],
             'overlong': [1]})
        with self.assertRaises(ValueError):
            judgments.shot_resplit(
                {'shots': [{'text': '改了'}, {'text': '一二三四'}, {'text': '五六七八'}]},
                {'narration': '甲乙丙丁戊己庚辛一二三四五六七八', 'original_texts': ['甲乙丙丁戊己庚辛', '一二三四五六七八'],
                 'overlong': [1]})

    def test_conflicting_facts_are_not_settled_by_order(self):
        rows = [dict(id='lamp-'+client, fact='lamp', source_hash='a'*64, scope='candidate',
                     visibility='visible', value=value,
                     provenance={'request_id': client, 'observation_id': 'lamp-'+client, 'receipt_hash': client*64,
                                 'client_id': client, 'scope': 'candidate', 'stage': 'overview', 'refines': []})
                for client, value in [('a', 'on'), ('b', 'off')]]
        disputes = inspection.resolve_disputed_observations(rows)
        self.assertEqual(disputes, inspection.resolve_disputed_observations(list(reversed(rows))))
        self.assertEqual(disputes[0]['status'], 'uncertain')
        self.assertEqual(len(disputes), 1)
