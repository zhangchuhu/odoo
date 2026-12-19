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
