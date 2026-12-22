import unittest
from optimization_worker.shein_sort_context import MODE, current_task, applies
from optimization_worker.term_search import ack_fragment

CLAIM = dict(id=21, company_id=7, input_hash='fixed', lease_epoch=1, snapshot_id=3)


class SortTest(unittest.TestCase):
    def test_ack_encoding(self):
        token = 'b' * 64
        self.assertEqual(ack_fragment(token, 12, 'one ~ +%'), '#codex-term-ack='+token+'~12~one%20%7E%20%2B%25')

    def test_old_protocol_cannot_resume(self):
        self.assertFalse(current_task(dict(CLAIM, lease_epoch=2), [dict(claim=CLAIM, sort_protocol='native-sort-v5')]))

    def test_fresh_or_current_only(self):
        self.assertTrue(current_task(CLAIM, []))
        retry = dict(CLAIM, lease_epoch=2)
        old = dict(claim=CLAIM)
        self.assertFalse(current_task(retry, [old]))
        self.assertTrue(current_task(retry, [dict(old, sort_protocol=MODE)]))
        self.assertFalse(current_task(dict(retry, company_id=6), [dict(old, sort_protocol=MODE)]))
        self.assertTrue(current_task(dict(CLAIM,id=22), [old]))
        self.assertFalse(applies({}))

