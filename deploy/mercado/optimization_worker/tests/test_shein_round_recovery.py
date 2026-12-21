from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
import unittest
from unittest.mock import patch

from optimization_worker.research_service import process_candidate_import_step
from test_shein_round_submit import round_case


class RoundRecovery(unittest.TestCase):
    def test_late_manual_submit(self):
        case = round_case(self)
        data = case.page(case.step())
        case.step('search_term_save', data)
        with self.assertRaisesRegex(ValueError, 'Worker'):
            case.bridge.call(case.id, 'submit_staged', dict(observed_at=datetime.now(timezone.utc).isoformat()))
        self.assertEqual(case.client.create_research_artifact.call_count, 1)
        self.assertEqual(case.step()['query_index'], 1)

    def test_concurrent_submit_once(self):
        case = round_case(self)
        packet = case.page(case.step())
        # Separate connections, same terminal packet.
        case.client.create_research_artifact.side_effect = TimeoutError
        def run(_):
            try:
                return case.step('search_term_save', packet).get('round_submission')
            except ValueError:
                return 'rejected'
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertIn('reconcile', list(pool.map(run, range(2))))
        self.assertEqual(case.client.create_research_artifact.call_count, 1)
        self.assertEqual(case.store.inspect(case.id)['state'], 'collector_upload_unknown')

    def test_resume_after_each_boundary(self):
        for saved in (False, True):
            with self.subTest(saved=saved):
                case = round_case(self)
                original = case.client.create_research_artifact.side_effect
                def interrupt(*args, **kwargs):
                    receipt = original(*args, **kwargs)
                    case.client.research_intent.return_value = receipt
                    if not saved:
                        raise TimeoutError
                    return receipt
                case.client.create_research_artifact.side_effect = interrupt
                case.client.artifact.side_effect = TimeoutError
                packet = case.page(case.step())
                result = case.step('search_term_save', packet)
                self.assertEqual(result['round_submission'], 'reconcile')
                self.assertTrue(result['receipt']['terminal'])
                case.client.artifact.side_effect = None
                import sqlite3
                from contextlib import closing
                from optimization_worker.interactive_dispatcher import Dispatcher
                dispatcher = Dispatcher(case.path.parent / 'dispatch.sqlite', case.store)
                with closing(sqlite3.connect(dispatcher.journal)) as db, db:
                    db.execute("INSERT INTO invocations VALUES (?, 'active', 'unknown')", (case.id,))
                with patch.dict(os.environ, SHEIN_AUTO_ROUND_SUBMIT='off'):
                    self.assertTrue(process_candidate_import_step(case.store, case.client, 'unused', case.id,
                                                                 dispatcher=dispatcher))
                    with closing(sqlite3.connect(dispatcher.journal)) as db:
                        self.assertEqual(db.execute('SELECT status FROM invocations').fetchone(), ('reconciled',))
                    self.assertTrue(process_candidate_import_step(case.store, case.client, 'unused', case.id))
                self.assertEqual(case.step()['query_index'], 1)
                self.assertEqual(case.client.create_research_artifact.call_count, 1)
                self.assertEqual(case.client.research_intent.call_count, int(not saved))

    def test_original_observation_time(self):
        case = round_case(self)
        packet = case.page(case.step())
        with patch('optimization_worker.shein_round_submit.reserve_round', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                case.step('search_term_save', packet)
        observed, = case.db.execute('SELECT observed_at FROM shein_round_ready').fetchone()
        self.assertEqual(case.step()['round_submission'], 'continue')
        self.assertEqual(case.store.inspect(case.id)['auto_round']['observed_at'], observed)
        self.assertEqual(case.client.create_research_artifact.call_count, 1)

    def test_stale_claim_cannot_write(self):
        case = round_case(self)
        packet = case.page(case.step())
        with patch('optimization_worker.shein_round_submit.reserve_round', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                case.step('search_term_save', packet)
        stamp = datetime.now(timezone.utc)
        for invalid in [stamp - timedelta(hours=25), stamp + timedelta(hours=1), stamp.replace(tzinfo=None)]:
            with case.db:
                case.db.execute('UPDATE shein_round_ready SET observed_at=?', (invalid.isoformat(),))
            self.assertEqual(case.step()['round_submission'], 'blocked')
        self.assertFalse(case.client.create_research_artifact.called)

    def test_authorized_handoff_keeps_time_not_reservation(self):
        from optimization_worker.prepared_search_recovery import restore_search_checkpoint
        from optimization_worker.tab_receipt_store import TabReceiptStore
        case = round_case(self)
        packet = case.page(case.step())
        with patch('optimization_worker.shein_round_submit.reserve_round', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                case.step('search_term_save', packet)
        source_time, = case.db.execute('SELECT observed_at FROM shein_round_ready').fetchone()
        incoming = 'c' + case.id[1:]
        claim = dict(case.claim, lease_epoch=2, lease_token='new')
        case.store.enqueue(incoming, 'research.bestseller', claim['payload'], case.context)
        runs = [dict(claim=case.claim, done=True, request_id=case.id)]
        def permit(method, path, params):
            params.pop('lease_token')
            return dict(params, allowed=True, snapshot_id=claim['snapshot_id'], input_hash=claim['input_hash'])
        case.client.request.side_effect = permit
        self.assertTrue(restore_search_checkpoint(TabReceiptStore(str(case.path)), case.store, runs,
                                                 case.client, incoming, claim, lambda:True))
        record = case.store.inspect(incoming)
        self.assertEqual(record.get('auto_round_version'), 1)
        self.assertNotIn('auto_round', record)
        self.assertEqual(case.db.execute('SELECT observed_at FROM shein_round_ready WHERE lease_epoch=2').fetchone(),
                         (source_time,))

    def test_unknown_receipt_never_reposts(self):
        case = round_case(self)
        case.client.create_research_artifact.side_effect = TimeoutError
        case.client.research_intent.return_value = None
        packet = case.page(case.step())
        case.step('search_term_save', packet)
        process_candidate_import_step(case.store, case.client, 'unused', case.id)
        self.assertEqual(case.store.inspect(case.id)['state'], 'unknown')
        from optimization_worker.host_session import SessionUnknown
        from optimization_worker.prepared_search_recovery import restore_search_checkpoint
        from optimization_worker.tab_receipt_store import TabReceiptStore
        diagnostic = case.store.inspect(case.id)['dispatch_diagnostic']
        self.assertIn('round_receipt_unconfirmed', SessionUnknown(diagnostic).user_message())
        incoming = 'c' + case.id[1:]
        claim = dict(case.claim, lease_epoch=2, lease_token='new')
        case.store.enqueue(incoming, 'research.bestseller', claim['payload'], case.context)
        runs = [dict(claim=case.claim, done=True, request_id=case.id)]
        with self.assertRaisesRegex(ValueError, 'reconciliation'):
            restore_search_checkpoint(TabReceiptStore(str(case.path)), case.store, runs,
                                      case.client, incoming, claim, lambda:True)
        self.assertEqual(case.client.create_research_artifact.call_count, 1)

    def test_emergency_off_prevents_search_and_visual(self):
        case = round_case(self)
        packet = case.page(case.step())
        with patch.dict(os.environ, SHEIN_AUTO_ROUND_SUBMIT='off'):
            for op, data in [('search_term_save',packet), ('search_next',{}), ('visual_candidate_status',{})]:
                with self.assertRaisesRegex(ValueError, 'paused'):
                    case.bridge.call(case.id, op, data)
        self.assertFalse(case.client.create_research_artifact.called)
        self.assertEqual(case.step()['query_index'], 0)

    def test_lost_upload_and_heartbeat_preserves_receipt(self):
        from optimization_worker.client import APIError
        case = round_case(self)
        step = case.step()
        def outage(*args, **kwargs):
            if case.client.create_research_artifact.called:
                raise APIError(0)
        case.client.create_research_artifact.side_effect = APIError(0)
        from optimization_worker import host_session
        host_session.fence.side_effect = outage
        reply = case.step('search_term_save', case.page(step))
        self.assertEqual(reply['round_submission'], 'reconcile')
        self.assertTrue(reply['receipt']['terminal'])
        self.assertEqual(case.client.create_research_artifact.call_count, 1)

    def test_old_reads_do_not_get_fresh_observation(self):
        case = round_case(self)
        packet = case.page(case.step())
        with patch('optimization_worker.shein_round_submit.reserve_round', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                case.step('search_term_save', packet)
        with case.db:
            case.db.execute('UPDATE shein_direct_search_reads_v1 SET observed_at=?',
                            ((datetime.now(timezone.utc)-timedelta(hours=25)).isoformat(),))
            case.db.execute('DELETE FROM shein_round_ready')
        self.assertEqual(case.step()['round_submission'], 'blocked')
        self.assertFalse(case.client.create_research_artifact.called)
