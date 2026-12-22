from urllib.parse import quote

import test_homepage_flow as flow_cases
import unittest


class Integration(unittest.TestCase):
    def test_two_sorts_one_term(self):
        for quick in (False, True):
            flow = flow_cases.Flow()
            self.addCleanup(flow.doCleanups)
            case = flow.make('global-pool-v2', quick=quick)
            first = case.step()
            q = quote(first['query'], safe='').replace('~', '%7E')
            self.assertEqual(first['fragment'], f"#codex-term={first['term_id']}~{q}~0~homepage~sort=popular")
            self.assertFalse(hasattr(case.bridge, 'sort_lookup'))
            self.assertEqual(case.store.inspect(case.id)['collector_plan']['sort_protocol'], 'marker-sort-v1')
            second = flow.send(case, first, 600)
            self.assertTrue(second['receipt']['terminal'])
            self.assertEqual(second['ack_fragment'], f"#codex-term-ack={first['term_id']}~1~{q}")
            self.assertNotEqual(first['term_id'], second['term_id'])
            self.assertEqual(second['fragment'], f"#codex-term={second['term_id']}~{q}~0~homepage~sort=rated")
            self.assertEqual(flow.send(case, first, 600), second)
            self.assertNotIn('sort_handoff', case.bridge.call(case.id,'binding_status',{})['binding'])
            end = flow.send(case, second, 700)
            self.assertEqual(end['ack_fragment'], f"#codex-term-ack={second['term_id']}~1~{q}")
