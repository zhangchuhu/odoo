import os
import unittest
from unittest.mock import patch

from test_shein_four_groups import v5case


def enable(test):
    gate = patch.dict(os.environ, SHEIN_AUTO_ROUND_SUBMIT='v5', OPTIMIZATION_RESEARCH_LEDGER_V1='1')
    gate.start()
    test.addCleanup(gate.stop)


class RoundScope(unittest.TestCase):
    def test_new_scoped_v5_only(self):
        enable(self)
        case = v5case(self)
        case.bind(case.seal())
        record = case.store.inspect(case.id)
        self.assertEqual(record.get('auto_round_version'), 1)
        from optimization_worker.shein_round_submit import eligible_round
        self.assertTrue(eligible_round(record, case.claim, scoped=True))
        self.assertFalse(eligible_round(record, case.claim, scoped=False))
        for invalid in ('off', 'all', ''):
            with patch.dict(os.environ, SHEIN_AUTO_ROUND_SUBMIT=invalid):
                self.assertFalse(eligible_round(record, case.claim, scoped=True))

    def test_gate_does_not_retrofit(self):
        case = v5case(self)
        with patch.dict(os.environ, SHEIN_AUTO_ROUND_SUBMIT='off'):
            selection = case.seal()
            digest = case.bind(selection)
        enable(self)
        self.assertEqual(case.bind(selection), digest)
        self.assertNotIn('auto_round_version', case.store.inspect(case.id))

    def test_invalid_binding_rejected(self):
        enable(self)
        case = v5case(self)
        case.bind(case.seal())
        from optimization_worker.shein_round_submit import eligible_round
        for field in ('digest', 'company_id', 'snapshot_id', 'request_id', 'search_group_digest'):
            record = case.store.inspect(case.id)
            record['collector_plan'][field] = 'changed'
            with self.assertRaises(ValueError):
                eligible_round(record, case.claim, scoped=True)


def round_case(test, limit=10, gate="v5"):
    import base64
    import hashlib
    from unittest.mock import Mock
    from test_term_search import TermSearchTests
    from optimization_worker.research_return_bridge import build_bridge
    enable(test)
    case = v5case(test)
    with case.store._db() as db:
        record = case.store._get(db, case.id)
        record['context']['snapshot']['payload']['collection_config']['result_limit'] = limit
        case.store._put(db, record)
    with patch.dict(os.environ, SHEIN_AUTO_ROUND_SUBMIT=gate):
        case.bind(case.seal(), result_limit=limit)
    packet = TermSearchTests()
    packet.setUp()
    test.addCleanup(packet.doCleanups)

    def page(step, sold=600):
        data = packet.packet(step, [[12345 + step['query_index']]], 'end')
        obs = data['batches'][0]['observation']
        obs.update(end=True, checkpoint=dict(pagination_visible=True, last_card_visible=True))
        obs['observations'][0]['sales_text'] = f'{sold} sold'
        obs['observations'][0]['thumbnail_url'] = 'https://img.ltwebstatic.com/abc.jpg'
        return data

    def upload(claim, request, key, *, data, mime_type):
        # The search ledger must no longer be write-locked.
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(case.path, timeout=0)) as ledger:
            ledger.execute('BEGIN IMMEDIATE')
        digest = hashlib.sha256(data).hexdigest()
        client.artifact.return_value = dict(company_id=7, case_id=4, mime_type=mime_type,
                                            digest=digest, data=base64.b64encode(data))
        return dict(artifact_id=client.create_research_artifact.call_count, digest=digest)

    client = Mock(research_ledger_enabled=True)
    client.ranked_checkpoint.side_effect = lambda c,r,proposal=None: (
        dict(state='frozen',**proposal) if proposal else dict(state='absent'))
    client.create_research_artifact.side_effect = upload
    client.seal_research_manifest.side_effect = lambda c,r,ids: dict(request_id=r, intent_count=len(ids), coverage='unknown')
    for name, value in [('worker_records',[dict(request_id=case.id, claim=case.claim)]), ('fence', None)]:
        p = patch('optimization_worker.host_session.' + name, return_value=value)
        p.start()
        test.addCleanup(p.stop)
    case.bridge = build_bridge(case.id, client, case.store, 'unused', ledger_path_override=case.path)
    test.addCleanup(case.bridge.close)
    case.client = client
    case.page = page
    case.step = lambda op='search_next', data=None: case.bridge.call(case.id, op, data or {})['step']
    return case


class RoundFlow(unittest.TestCase):
    def test_inline_submit(self):
        case = round_case(self)
        step = case.step()
        self.assertEqual(step['stage'], 'search')
        self.assertFalse(case.client.create_research_artifact.called)
        result = case.step('search_term_save', case.page(step))
        self.assertEqual(result.get('round_submission'), 'continue')
        self.assertEqual(case.client.create_research_artifact.call_count, 1)
        self.assertEqual(result['receipt'], dict(term_id=step['term_id'], confirmed=1, terminal=True))
        self.assertEqual(case.step()['query_index'], 1)

    def test_no_premature_submit(self):
        case = round_case(self)
        result = case.step('search_term_save', case.page(case.step(), 5000))
        self.assertEqual(result['stage'], 'visual')
        self.assertNotIn('round_submission', result)
        self.assertFalse(case.client.create_research_artifact.called)

    def test_round_outcomes(self):
        case = round_case(self)
        for i in range(4):
            step = case.step()
            self.assertEqual(step['query_index'], i)
            result = case.step('search_term_save', case.page(step))
            self.assertEqual(result.get('round_submission'), 'complete' if i == 3 else 'continue')
        self.assertEqual(case.store.inspect(case.id)['state'], 'resolved')
        self.assertEqual(case.client.create_research_artifact.call_count, 4)
        case.client.seal_research_manifest.assert_called_once()
