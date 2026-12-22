import base64
import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from PIL import Image

from optimization_worker.gallery_diagnostics import bridge_detail
from optimization_worker.interactive_dispatcher import Dispatcher, _sort_events
from test_interactive_dispatcher import Store


def marker(name):
    return dict(type='item.completed', item=dict(type='agent_message', text='SHEIN_SORT:' + name))


def tool(action, blocks, is_error=False):
    item = dict(id='PRIVATE', type='mcp_tool_call', server='cua_repl', tool='js')
    return [dict(type='item.started', item=dict(item, arguments={'code': 'await app.'+action+'()'})),
            dict(type='item.completed', item=dict(item, status='completed', result=dict(
                content=blocks, isError=is_error)))]


def picture():
    buf = io.BytesIO()
    Image.frombytes('RGB', (256,256), os.urandom(256*256*3)).save(buf, 'PNG')
    return dict(type='image', mimeType='image/png', data=base64.b64encode(buf.getvalue()).decode())


class SortTests(unittest.TestCase):
    def test_marker_events_are_bounded(self):
        self.assertEqual(_sort_events('SHEIN_SORT:marker_checked\nSHEIN_SORT:private_url'),['marker_checked'])

    def dispatch(self, events):
        store = Store()
        payload = dict(collection_mode='card-only-v1', homepage_selection={'selection_mode':'text_sales'},
                       collection_config=dict(platform='shein-us', strategy='shein-home-v1', full_homepage=True, homepage_rounds=True))
        store.action.update(context=dict(snapshot=dict(payload=payload)), collector_plan={'queries':['dress']})
        def run(*args, **kwargs):
            for event in events:
                kwargs['stdout'].write((json.dumps(event)+'\n').encode())
            return subprocess.CompletedProcess(args[0], 0)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'journal'
            dispatcher = Dispatcher(path, store, runner=run, host_probe=lambda:True)
            dispatcher.tick()
            with closing(sqlite3.connect(path)) as db:
                self.assertNotIn('PRIVATE', str(list(db.iterdump())))
                return db.execute('SELECT stage,code FROM invocation_telemetry ORDER BY id').fetchall()

    def test_large_native_image_and_independent_agent_observations(self):
        block = picture()
        rows = self.dispatch([marker('capture_start'), *tool('getScreenshot', [block]),
            marker('model_visible'), marker('button_found'), marker('expand_start'),
            *tool('click', []), marker('menu_open'), marker('select_start'),
            *tool('click', [], True), marker('verify_unknown'), marker('terminal')])
        self.assertNotIn(('event_dropped','oversize'), rows)
        self.assertNotIn(block['data'][:64], str(rows))
        self.assertIn(('sort_capture','image_decoded'),rows)
        self.assertIn(('sort_mouse','expand:returned'),rows)
        self.assertIn(('sort_mouse','select:failed'),rows)
        self.assertEqual([v for k,v in rows if k=='agent_shein_sort'],
            ['capture_start','model_visible','button_found','expand_start','menu_open','select_start',
             'verify_unknown','terminal'])

    def test_native_expansion_records_keyboard_separately_without_requiring_image(self):
        rows = self.dispatch([marker('sort_page_ready'), marker('ax_target'), marker('expand_start'),
            *tool('click', []), marker('expand_sent'), marker('space_start'),
            *tool('pressKey', []), marker('menu_open'), marker('ax_target'), marker('select_start'),
            *tool('click', []), marker('select_sent'), marker('terminal')])
        self.assertIn(('sort_keyboard', 'expand:returned'), rows)
        self.assertEqual([v for k,v in rows if k=='sort_mouse'], ['expand:returned','select:returned'])
        self.assertNotIn('sort_capture', dict(rows))
        self.assertIn(('agent_shein_sort', 'ax_target'), rows)

    def test_tool_return_does_not_prove_visibility(self):
        rows = self.dispatch([marker('capture_start'), *tool('getScreenshot', [dict(type='text',text='PRIVATE')]),
            *tool('getScreenshot', [dict(type='image',mimeType='image/png',data='PRIVATE')]),
            *tool('getScreenshot', [picture()], True), marker('model_missing'), marker('terminal'),
            *tool('getScreenshot', [])])
        self.assertEqual([v for k,v in rows if k=='sort_capture'], ['no_image','image_invalid','tool_failed'])
        self.assertNotIn(('agent_shein_sort','model_visible'),rows)

    def test_context_and_failures_only_accept_known_tags(self):
        context = dict(sort_code='rated',query_index=2,term_id='PRIVATE')
        self.assertEqual(bridge_detail('binding_status', {}, dict(accepted=True,binding=dict(sort_context=context))),
                         'sort_q2_rated')
        self.assertEqual(_sort_events('SHEIN_SORT:menu_closed\nSHEIN_SORT:button_missing\n'
                                      'SHEIN_SORT:verify_mismatch PRIVATE'), ['menu_closed','button_missing'])

    def test_only_accepted_sort_proof_is_reported(self):
        packet = dict(batches=[dict(sort_proof=dict(sort_code='popular', refresh='changed', query='PRIVATE'))])
        self.assertIsNone(bridge_detail('search_term_save', dict(data=packet), dict(accepted=False)))
        self.assertEqual(bridge_detail('search_term_save', dict(data=packet), dict(accepted=True)),
                         'sort_proof_popular_changed')
        failure = dict(code='page_unreadable', diagnostic=dict(symptom='sort_refresh_unconfirmed'))
        self.assertEqual(bridge_detail('page_blocked',dict(data=failure),dict(accepted=True)),
                         'sort_refresh_unconfirmed')
        failure['diagnostic']['symptom'] = 'PRIVATE'
        self.assertEqual(bridge_detail('page_blocked',dict(data=failure),dict(accepted=True)), 'page_unreadable')

    def test_oversize_keeps_following_event_and_never_infers_visibility(self):
        from unittest.mock import patch
        with patch('optimization_worker.interactive_dispatcher.MAX_CAPTURE_EVENT', 70000):
            rows = self.dispatch([marker('capture_start'), *tool('getScreenshot', [picture()]),
                                  marker('model_missing'), marker('terminal')])
        self.assertIn(('sort_capture','event_oversize'),rows)
        self.assertIn(('agent_shein_sort','model_missing'),rows)

    def test_wrapped_image_and_text_claims(self):
        from optimization_worker.shein_sort_diagnostics import capture_status
        content = [dict(type='text',text=json.dumps({'content':[picture()]}))]
        self.assertEqual(capture_status(dict(content=content)), 'image_decoded')
        self.assertEqual(capture_status(dict(content=[dict(type='text', text='image_decoded')])), 'no_image')

class DirectSortTest(unittest.TestCase):
    def test_direct_markers(self):
        from optimization_worker.shein_sort_diagnostics import sort_events
        events = ['sort_page_ready','sort_value_checked','marker_checked','popup_ready',
                  'receipt_confirmed','cache_acknowledged']
        self.assertEqual(sort_events('\n'.join('SHEIN_SORT:'+k for k in events+['handoff_ready'])),events)

    def test_native_target_does_not_report_missing_screenshot(self):
        from optimization_worker.shein_sort_diagnostics import SortDiagnostics
        diag = SortDiagnostics()
        diag.observe('sort_page_ready')
        diag.observe('ax_target')
        self.assertIsNone(diag.interruption())
        diag.observe('space_start')
        diag.observe('menu_unknown')
        self.assertIsNone(diag.receipt(('browser_end','pressKey:returned:2'), {}))

    def test_sort_trace_942(self):
        from optimization_worker.shein_sort_diagnostics import SortDiagnostics
        diag = SortDiagnostics()
        diag.observe('sort_page_ready')
        self.assertEqual(diag.interruption(), 'stopped_before_capture')
        diag.observe('capture_start')
        self.assertEqual(diag.interruption(), 'capture_unconfirmed')
        diag.receipt(('browser_end','getScreenshot:returned:1'), dict(result=dict(content=[picture()])))
        self.assertEqual(diag.interruption(), 'model_visibility_unknown')
        diag.observe('model_visible')
        self.assertIsNone(diag.interruption())
        diag.observe('begin_sent')
        self.assertIsNone(diag.interruption())
