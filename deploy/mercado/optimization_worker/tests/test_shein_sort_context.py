import unittest
from optimization_worker.shein_sort_context import SortGate, MODE, current_task, applies

PEER = 'a'*32
ORIGIN = 'chrome-extension://' + PEER + '/'
CLAIM = dict(id=21, company_id=7, input_hash='fixed', lease_epoch=1, snapshot_id=3)
CONTEXT = dict(term_id='b'*64, sort_code='popular', offset=0, lease_epoch=1, query_index=0)
MSG = dict(operation='shein_sort_context', phase='attach', tab_id=1, window_id=2, document_id='doc',
           term_id='b'*64, sort_code='popular', offset=0)


class SortTest(unittest.TestCase):
    def test_fresh_or_current_only(self):
        self.assertTrue(current_task(CLAIM, []))
        retry = dict(CLAIM, lease_epoch=2)
        old = dict(claim=CLAIM)
        self.assertFalse(current_task(retry, [old]))
        self.assertTrue(current_task(retry, [dict(old, sort_protocol=MODE)]))
        self.assertFalse(current_task(dict(retry, company_id=6), [dict(old, sort_protocol=MODE)]))
        self.assertTrue(current_task(dict(CLAIM,id=22), [old]))
        self.assertFalse(applies({}))

    def test_stale_context_rejected(self):
        ctx = dict(CONTEXT)
        gate = SortGate(lambda: ctx, PEER)
        def send(origin=ORIGIN, **update):
            return gate.handle(dict(MSG, native_origin=origin, **update))
        for change in (dict(origin=''),dict(phase='before_begin'),dict(sort_code='rated'),
                       dict(term_id='bad'),dict(offset=False),dict(tab_id=0),dict(extra=1)):
            self.assertFalse(send(**change)['ok'])
        self.assertEqual(send()['next'],'armed')
        self.assertEqual(send()['next'],'status')
        self.assertFalse(send(tab_id=2)['ok'])
        self.assertFalse(send(document_id='other')['ok'])
        self.assertTrue(send(phase='before_begin')['ok'])
        self.assertFalse(send(phase='before_begin')['ok'])
        ctx.update(lease_epoch=2)
        self.assertFalse(send(phase='resume')['ok'])
        ctx.clear()
        self.assertFalse(send()['ok'])
