import unittest
from optimization_worker.shein_sort_context import SortGate, MODE, current_task, applies

PEER = 'a'*32
ORIGIN = 'chrome-extension://' + PEER + '/'
CLAIM = dict(id=21, company_id=7, input_hash='fixed', lease_epoch=1, snapshot_id=3)
CONTEXT = dict(query='dress',term_id='b'*64, sort_code='popular', offset=0, lease_epoch=1, query_index=0)
MSG = dict(query='dress',operation='shein_sort_context', phase='attach', tab_id=1, window_id=2, document_id='doc',
           term_id='b'*64, sort_code='popular', offset=0)


ATTEMPT='0f65a3d1-4821-4859-a3a3-e53ddb9176a1'


class SortTest(unittest.TestCase):
    def test_handoff_requires_current_bound_attempt_and_monotonic_state(self):
        ctx = dict(CONTEXT)
        gate = SortGate(lambda: ctx, PEER)
        msg = dict(MSG,native_origin=ORIGIN)
        def update(state, **kw):
            return gate.handle(dict(dict(msg,phase='handoff',attempt=ATTEMPT,state=state),**kw))['ok']
        self.assertFalse(update('bound_wait'))
        gate.handle(msg)
        self.assertFalse(update('switch'))
        self.assertTrue(update('bound_wait'))
        self.assertTrue(update('bound_wait'))
        for change in (dict(native_origin=''),dict(attempt='1'+ATTEMPT[1:]),dict(tab_id=3),dict(extra=1)):
            self.assertFalse(update('waiting_focus',**change))
        self.assertFalse(update('switch'))
        self.assertTrue(update('waiting_focus'))
        self.assertFalse(update('bound_wait'))
        self.assertTrue(update('switch'))
        self.assertFalse(gate.handle(dict(msg,phase='before_begin'))['ok'])
        self.assertTrue(update('blocked'))
        self.assertFalse(update('verifying'))
        self.assertFalse(update('switch'))
        self.assertEqual(gate.status(ctx)['state'],'blocked')
        ctx['lease_epoch']+=1
        self.assertIsNone(gate.status(ctx))
        self.assertFalse(update('blocked'))

    def test_arm_page_changed_reaches_terminal_blocked(self):
        gate = SortGate(lambda: CONTEXT, PEER)
        msg = dict(MSG,native_origin=ORIGIN)
        self.assertTrue(gate.handle(msg)['ok'])
        handoff = dict(msg,phase='handoff',attempt=ATTEMPT)
        for state in ('bound_wait','waiting_focus'):
            self.assertTrue(gate.handle(dict(handoff,state=state))['ok'])
        self.assertTrue(gate.handle(dict(handoff,state='blocked',reason='sort_changed'))['ok'])
        self.assertEqual(gate.status(CONTEXT)['reason'],'sort_changed')
        self.assertFalse(gate.handle(dict(handoff,state='switch'))['ok'])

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
                       dict(fragment='#forged'),dict(term_id='bad'),dict(offset=False),dict(tab_id=0),dict(extra=1)):
            self.assertFalse(send(**change)['ok'])
        self.assertEqual(send()['next'],'armed')
        self.assertEqual(send()['next'],'status')
        self.assertFalse(send(tab_id=2)['ok'])
        self.assertFalse(send(document_id='other')['ok'])
        for state in ('bound_wait','waiting_focus','verifying'):
            self.assertTrue(send(phase='handoff',attempt=ATTEMPT,state=state)['ok'])
        self.assertTrue(send(phase='before_begin')['ok'])
        self.assertFalse(send(phase='before_begin')['ok'])
        ctx.update(lease_epoch=2)
        self.assertFalse(send(phase='resume')['ok'])
        ctx.clear()
        self.assertFalse(send()['ok'])

    def test_discovery_does_not_inherit_previous_round_in_diagnostics(self):
        ctx = dict(CONTEXT, viewport=None, anchor=[], anchorY=None)
        events = []
        gate = SortGate(lambda: ctx, PEER, events.append)
        self.assertTrue(gate.handle(dict(MSG,native_origin=ORIGIN))['ok'])
        ctx.update(sort_code='rated', term_id='c'*64)
        msg = dict(operation='shein_sort_context',phase='discover',query='dress',
                   document_id='doc',tab_id=1,window_id=2,native_origin=ORIGIN)
        self.assertTrue(gate.handle(msg)['ok'])
        self.assertEqual(events[-2:],['q0_rated:discover_received','q0_rated:discover_matched'])

    def test_discovery_read_only_scoped_and_without_secrets(self):
        ctx = dict(CONTEXT, viewport=None, anchor=[], anchorY=None, lease_token='secret')
        gate = SortGate(lambda:ctx, PEER)
        message = dict(operation='shein_sort_context',phase='discover',query='  DRESS ',
                       document_id='doc', tab_id=1, window_id=2, native_origin=ORIGIN)
        for change in (dict(native_origin=''),dict(query='skirt'),dict(document_id=''),dict(window_id=False),
                       dict(term_id='b'*64),dict(fragment='#codex-term=x')):
            self.assertFalse(gate.handle(dict(message,**change))['ok'])
        self.assertNotIn('secret',str(gate.handle(message)))
        self.assertIsNone(gate.bound)
        self.assertTrue(gate.handle(dict(MSG,native_origin=ORIGIN))['ok'])
        self.assertFalse(gate.handle(dict(message,tab_id=2))['ok'])
        ctx.clear()
        self.assertFalse(gate.handle(message)['ok'])

    def test_resume_same_receipt_after_dispatcher_restart(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as root:
            def gate():
                return SortGate(lambda: CONTEXT, PEER, receipt=Path(root)/'start')
            msg = dict(MSG,native_origin=ORIGIN)
            original = gate()
            self.assertTrue(original.handle(msg)['ok'])
            for state in ('bound_wait','waiting_focus','verifying'):
                self.assertTrue(original.handle(dict(msg,phase='handoff',attempt=ATTEMPT,state=state))['ok'])
            self.assertTrue(original.handle(dict(msg,phase='before_begin'))['ok'])
            again = gate()
            self.assertFalse(again.handle(dict(msg,phase='resume',tab_id=44))['ok'])
            self.assertTrue(again.handle(dict(msg,phase='resume'))['ok'])
            self.assertEqual(again.handle(msg)['next'],'status')
            self.assertFalse(again.handle(dict(msg,phase='before_begin'))['ok'])
