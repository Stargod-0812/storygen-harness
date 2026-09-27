"""Regression coverage for rejected submissions and deterministic planning/export."""
import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from harness import client, creative, judgments, story_state, visual_contract, worker_client
import test_agent_production as film_fixture
from tools.storygen_replay_pack import write_excerpt
from test_astra_implementation import LocalRuntime
from harness.store import Conflict


class FourFixesTests(unittest.TestCase):
    def test_unknown_middle_time_still_propagates_order(self):
        value = json.loads((Path(__file__).resolve().parents[1]/
                            'fixtures/astra20260927/valid-flashback.json').read_text())
        events = {event['id']: event for event in value['creative']['events']}
        events['rebirth']['time'], events['record']['time'], events['play']['time'] = [1, 1], None, [0, 0]
        conflicts = creative.check_draft(value['story'], value['creative'])['conflicts']
        self.assertTrue(any(c['kind'] == 'inconsistent_chronology' for c in conflicts))
        events['play']['time'] = [2, 2]
        self.assertFalse(creative.check_draft(value['story'], value['creative'])['conflicts'])

    def test_required_design_cannot_be_vacuous(self):
        rule = {'fact': 'ring', 'presence': 'optional', 'allowed': ['on', 'off'], 'precision': 'fine'}
        plan = {'facts': [{'id': 'ring', 'values': ['on', 'off']}],
                'shots': [{'constraints': [rule]}], 'design_attributes': [
                    {'id': 'design', 'importance': 'required', 'fact': 'ring', 'shots': [0],
                     'reason': 'This ring identifies the heroine', 'precision': 'fine'}]}
        self.assertTrue(story_state.vacuous(rule, ['on', 'off']))
        with self.assertRaises(ValueError):
            visual_contract.validate_design(plan)
        rule['presence'] = 'required'
        visual_contract.validate_design(plan)
        self.assertFalse(story_state.vacuous(rule, ['on', 'off']))

    def test_full_plan_required_design_reaches_observation_targets(self):
        plan = film_fixture.plan_answer()
        rule = plan['shots'][0]['constraints'][0]
        rule.update(presence='optional', allowed=['open', 'closed'])
        plan['design_attributes'] = [{'id': 'umbrella_design', 'description': 'The identifying umbrella',
            'importance': 'required', 'fact': 'umbrella', 'shots': [0],
            'reason': 'The umbrella must be visible for recognition', 'precision': 'coarse'}]
        context = {'narration': film_fixture.STORY}
        with self.assertRaises(ValueError):
            judgments.story_plan(plan, context)
        rule['presence'] = 'required'
        judgments.story_plan(plan, context)
        contract = judgments.contract_from(plan)
        rules = story_state.rules_for({'state_contract': contract}, 'shot-000')
        self.assertTrue(any(item['fact'] == 'umbrella' for item in rules))

    def test_export_preserves_sparse_rowids_and_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp)/'source.sqlite', Path(tmp)/'excerpt.sqlite'
            db = sqlite3.connect(source)
            db.executescript("CREATE TABLE jobs(id TEXT PRIMARY KEY); INSERT INTO jobs VALUES('job');"
                             "CREATE TABLE asset_requests(id TEXT PRIMARY KEY,job TEXT);"
                             "INSERT INTO asset_requests(rowid,id,job) VALUES(8,'z','job'),(30,'a','job');"
                             "CREATE TABLE asset_routes(request_id TEXT);"
                             "INSERT INTO asset_routes(rowid,request_id) VALUES(9,'a'),(13,'z');"
                             "CREATE TABLE events(seq INTEGER PRIMARY KEY,job TEXT);"
                             "INSERT INTO events VALUES(20,'job');")
            db.close()
            before = source.read_bytes()
            write_excerpt(source, target, ['job'])
            with sqlite3.connect(target) as exported:
                self.assertEqual(exported.execute('SELECT rowid,id FROM asset_requests ORDER BY rowid').fetchall(),
                                 [(8, 'z'), (30, 'a')])
                self.assertEqual(exported.execute('SELECT rowid FROM asset_routes ORDER BY rowid').fetchall(),
                                 [(9,), (13,)])
                self.assertEqual(exported.execute('SELECT seq FROM events').fetchall(), [(20,)])
            self.assertEqual(before, source.read_bytes())
            with self.assertRaises(FileExistsError):
                write_excerpt(source, target, ['job'])


class SubmissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.receipt = {'status': 'pending', 'generation': 1}
        self.posts = 0
        self.mode = 'accept'
        self.patcher = patch.object(worker_client, 'call', self.call)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def call(self, directory, method, endpoint, payload=None, generation=None):
        if method == 'GET':
            return copy.deepcopy(self.receipt)
        self.posts += 1
        if self.mode == 'reject':
            raise client.ResponseError(409, 'Invalid observation')
        if self.mode == 'disconnect':
            raise ConnectionError('Request outcome unknown')
        self.receipt = {'status': 'received', 'generation': 1, 'receipt': {'output': payload['output']}}
        if self.mode == 'lost_response':
            raise ConnectionError('Response lost after commit')
        return payload['output']

    def complete(self, value, generation=1):
        return worker_client.complete(self.directory, 'abc123', generation, {'output': value})

    def test_rejected_payload_can_be_corrected_with_history_preserved(self):
        self.mode = 'reject'
        with self.assertRaises(client.ResponseError):
            self.complete('bad')
        self.mode = 'accept'
        self.assertEqual(self.complete('corrected'), 'corrected')
        records = list((self.directory/'outbox/abc123').glob('*-request.json'))
        self.assertEqual(len(records), 2)
        with self.assertRaises(ValueError):
            self.complete('different')
        self.assertEqual(self.posts, 2)

    def test_unknown_attempt_cannot_be_replaced(self):
        self.mode = 'disconnect'
        with self.assertRaises(ConnectionError):
            self.complete('first')
        self.mode = 'accept'
        with self.assertRaisesRegex(ValueError, 'unknown'):
            self.complete('replacement')
        self.assertEqual(self.posts, 1)
        self.assertEqual(self.complete('first'), 'first')

    def test_lost_response_reconciles_without_reposting(self):
        self.mode = 'lost_response'
        with self.assertRaises(ConnectionError):
            self.complete('first')
        self.assertEqual(self.complete('first'), 'first')
        self.assertEqual(self.posts, 1)

    def test_legacy_outbox_requires_recorded_rejection_before_correction(self):
        outbox = self.directory/'outbox'
        outbox.mkdir()
        (outbox/'abc123-1.json').write_text(json.dumps({'output': 'bad'}))
        with self.assertRaisesRegex(ValueError, 'Legacy'):
            self.complete('corrected')
        self.mode = 'reject'
        with self.assertRaises(client.ResponseError):
            self.complete('bad')
        self.mode = 'accept'
        self.assertEqual(self.complete('corrected'), 'corrected')

    def test_stale_generation_never_posts(self):
        with self.assertRaises(ValueError):
            self.complete('first', 0)
        self.assertEqual(self.posts, 0)


class ServiceSubmissionTests(LocalRuntime):
    def test_real_validator_rejection_then_correction(self):
        context = self.registered('reviewer', 'review')
        ident = self.judgment('frame')
        claim = self.store.claim_requests('reviewer', 'review')[0]
        generation = claim['generation']

        def dispatch(directory, method, endpoint, payload=None, generation=None):
            try:
                return self.production.dispatch(method, endpoint, payload, context, generation)
            except (ValueError, KeyError, Conflict, OSError) as exc:
                raise client.ResponseError(409, str(exc)) from exc

        with patch.object(worker_client, 'call', dispatch):
            with self.assertRaises(client.ResponseError):
                worker_client.complete(self.root/'identity', ident, generation, {'output': {'observations': []}})
            valid = self.answer(['frame'])
            self.assertEqual(worker_client.complete(self.root/'identity', ident, generation, {'output': valid}), valid)
            self.assertEqual(self.production.receipt(ident, 'reviewer', 'review')['status'], 'received')
