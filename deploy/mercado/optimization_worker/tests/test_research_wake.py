from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from optimization_worker.client import APIError, Client
from optimization_worker.domain import canonical_hash
from optimization_worker.host_session import SessionStore
from optimization_worker.journal import Journal
from optimization_worker.research_return_bridge import gallery_progress
from optimization_worker.research_service import continue_scoped_startup


class ResearchWakeTests(unittest.TestCase):
    def test_heartbeat_404_during_database_outage_is_not_lease_revocation(self):
        client = Client('http://localhost', 'test', research_ledger_enabled=True)
        claim = dict(id=7, lease_token='old', lease_epoch=5)
        for probe, expected in [(APIError(404), 0), (APIError(503), 0), (APIError(403), 404)]:
            client.request = Mock(side_effect=[APIError(404), probe])
            with self.assertRaises(APIError) as error:
                client.heartbeat(claim)
            self.assertEqual(error.exception.status, expected)
            self.assertEqual(client.request.call_args.args, ('GET', '/internal/meli-optimization/research-queue'))

    def test_heartbeat_rechecked_once_if_database_already_reconnected(self):
        client = Client('http://localhost', 'test', research_ledger_enabled=True)
        claim = dict(id=7, lease_token='old', lease_epoch=5)
        for status in (404, 409):
            client.request = Mock(side_effect=[APIError(404), {'claimable': False}, APIError(status)])
            with self.assertRaises(APIError) as error:
                client.heartbeat(claim)
            self.assertEqual(error.exception.status, status)
            self.assertEqual(client.request.call_count, 3)
            self.assertEqual(client.request.call_args_list[0], client.request.call_args_list[2])

    def test_previous_empty_gallery_does_not_mask_active_search(self):
        pending = {'result': {'candidates': []}}
        self.assertIsNone(gallery_progress(dict(state='prepared', completed_homepage_gallery=pending)))
        self.assertEqual(gallery_progress(dict(state='candidate_images_pending', collector_pending=pending))['total'], 0)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = SessionStore(Path(tmp.name) / 'host.sqlite', 'worker')
        self.journal = Journal(Path(tmp.name) / 'worker.sqlite', 'worker')
        self.addCleanup(self.journal.close)
        self.client = Mock(research_ledger_enabled=True)
        self.client.request.return_value = dict(task_id=7, scoped_worker=True, non_admin=True, legacy_artifact_denied=True)
        self.dispatcher = Mock()
        payload = {'collection_mode':'card-only-v1','collection_config':{'platform':'shein-us','strategy':'shein-home-v1'}}
        context = {'snapshot': {'snapshot_id':3,'case_id':2,'payload':payload}, 'artifacts':{'2':{'data':None,'digest':'artifact'}}}
        claim = dict(id=7, task_type='research.bestseller', company_id=1, snapshot_id=3,
                     payload={}, input_hash=canonical_hash({}), lease_token='old', lease_epoch=5)
        self.claim = claim
        self.store.enqueue('original', claim['task_type'], claim['payload'], context)
        plan = dict(request_id='original', company_id=1, snapshot_id=3, case_id=2,
                    input_hash=claim['input_hash'], plan={'strategy':'shein-home-v1'})
        with self.store._db() as db:
            host = self.store._get(db,'original')
            host.update(collector_plan=dict(plan,digest=canonical_hash(plan)),
                        completed_homepage_gallery={'artifact_id':'55'})
            self.store._put(db,host)
        self.store.synchronize([])
        self.row = dict(phase='host_pending', claim=claim, request_id='original', sequence=1,
                        done=True, outcome='lease_lost', lease_diagnostic={'source':'api','status':404}, context=context)
        self.journal.save(self.row)

    def resume(self):
        return continue_scoped_startup(self.client, None, self.store, self.journal, self.dispatcher)

    def test_restart_does_not_unlock_conflict_or_pending_import(self):
        from unittest.mock import patch
        self.row.update(done=False)
        self.journal.save(self.row)
        for conflict in (True,False):
            with self.store._db() as db:
                host=self.store._get(db,'original')
                host.pop('retired',None)
                pending=dict(ledger_v1=True,artifact_id='55',candidate_imports={})
                if not conflict:
                    pending['candidate_imports']['shein-us:123']=dict(state='unknown')
                host.update(collector_pending=pending,collector_artifact_id='55',state='candidate_images_pending')
                self.store._put(db,host)
            def guard(*a):
                if conflict:
                    with self.store._db() as db:
                        self.store._put(db,dict(host,state='waiting',reason='ranked_import_conflict'))
            with patch('optimization_worker.runtime.continue_registered_run'),patch(
                    'optimization_worker.frozen_gallery.guard_existing',side_effect=guard):
                self.assertTrue(self.resume())
                self.dispatcher.acknowledge_reconciliation.assert_not_called()

    def test_exact_recovery_retries_lost_ack_then_keeps_same_search(self):
        self.client.continue_registered_research.side_effect = [
            APIError(503),dict(request_id='original',claim=dict(self.claim,lease_token='new'))]
        with self.assertRaises(APIError):
            self.resume()
        self.assertFalse(self.journal.active())
        self.assertTrue(self.store.inspect('original')['retired'])
        self.assertTrue(self.resume())
        attempts = self.client.continue_registered_research.call_args_list
        self.assertEqual(attempts[0],attempts[1])
        restored, = self.journal.active()
        self.assertEqual(restored['claim'],dict(self.claim,lease_token='new'))
        self.assertNotIn('scoped_continue_intent',restored)
        host = self.store.inspect('original')
        self.assertFalse(host.get('retired'))
        self.assertEqual(host['completed_homepage_gallery'],{'artifact_id':'55'})
        self.dispatcher.acknowledge_reconciliation.assert_called_once_with('original')

    def test_do_not_revive_revoked_unconfirmed_or_blocked_requests(self):
        for changes in [dict(lease_diagnostic={'source':'api','status':403}),dict(pending={'operation':'wait'})]:
            self.journal.save(dict(self.row, **changes))
            self.assertFalse(self.resume())
        self.journal.save(self.row)
        for changes in [dict(state='waiting',reason='captcha_required'),dict(collector_pending={'artifact_id':'3'})]:
            with self.store._db() as db:
                host=self.store._get(db,'original')
                self.store._put(db,dict(host,**changes))
            self.assertFalse(self.resume())
            with self.store._db() as db:
                self.store._put(db,host)
        self.client.continue_registered_research.assert_not_called()
        self.client.continue_registered_research.side_effect=APIError(409)
        self.assertFalse(self.resume())
        self.assertFalse(self.journal.active())
        self.assertTrue(self.store.inspect('original')['retired'])
        self.dispatcher.acknowledge_reconciliation.assert_not_called()
