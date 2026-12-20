from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import unittest

from optimization_worker.interactive_dispatcher import Dispatcher
from optimization_worker.research_bridge_socket import Server, send
from test_interactive_dispatcher import Store


class GalleryDiagnostics(unittest.TestCase):
    def dispatch(self, events):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'dispatch'

            def runner(*args, **kwargs):
                for event in events:
                    kwargs['stdout'].write((json.dumps(event) + '\n').encode())
                return subprocess.CompletedProcess(args[0], 0)

            dispatcher = Dispatcher(path, Store(), runner=runner, host_probe=lambda: True)
            self.assertEqual(dispatcher.tick(), 'unknown')
            with closing(sqlite3.connect(path)) as db:
                signals = db.execute('SELECT stage,code FROM invocation_telemetry ORDER BY id').fetchall()
                failures = db.execute('SELECT error_class FROM invocation_tool_failures').fetchall()
                self.assertNotIn('PRIVATE', str(list(db.iterdump())))
            return signals, failures

    def test_failed_cua_has_operation_duration_and_specific_class(self):
        item = dict(type='mcp_tool_call', id='PRIVATE', server='cua_repl', tool='js',
                    arguments={'code':"let t = await cua.getTab('PRIVATE')", 'timeout_ms':90000})
        error = {'content':[{'type':'text','text':'PRIVATE'},
                            {'type':'text','text':'Tab not found PRIVATE'}], 'isError':True}
        signals, failures = self.dispatch([
            dict(type='item.started',item=item),
            dict(type='item.completed',item=dict(item,arguments=None,status='completed',result=error))])
        self.assertIn(('browser_start','getTab:90000'), signals)
        self.assertTrue(any(stage=='browser_end' and code.startswith('getTab:failed:') and code.split(':')[-1].isdigit()
                            for stage,code in signals))
        self.assertEqual(failures,[('tab_not_found',)])

    def test_tab_failure_then_native_success(self):
        events = []
        for index, code in enumerate(('await cua.getBrowser({url:"https://PRIVATE.test"})',
                                      'await cua.createBrowserTab("chrome","https://PRIVATE.test")',
                                      'let app = await cua.getApp("Google Chrome");')):
            item = dict(type='mcp_tool_call', id=str(index), server='cua_repl', tool='js',
                        arguments={'code': code, 'timeout_ms': 90000})
            result = {'isError': index < 2, 'content': [{'type': 'text', 'text':
                      'Browser unavailable PRIVATE-token' if index < 2 else 'Window: Google Chrome PRIVATE-page'}]}
            events.extend([dict(type='item.started', item=item),
                           dict(type='item.completed', item=dict(item, status='completed', result=result))])
        signals, failures = self.dispatch(events)
        ends = [code.rsplit(':', 1)[0] for stage, code in signals if stage == 'browser_end']
        self.assertEqual(ends, ['getBrowser:failed', 'createBrowserTab:failed', 'getApp:returned'])
        self.assertEqual(failures, [('browser_unavailable',), ('browser_unavailable',)])

    def test_large_result_cannot_hide_later_timeout(self):
        item = dict(type='mcp_tool_call', server='cua_repl', tool='js', id='a',
                    arguments={'code':'await app.getScreenshot()'})
        signals, failures = self.dispatch([
            dict(type='item.started',item=item),
            dict(type='item.completed',item=dict(item,result={'data':'PRIVATE'*16000})),
            dict(type='item.completed',item=dict(item,id='b',status='failed',
                 arguments={'code':'await app.getAXState()'},
                 error={'message':'js execution timed out; kernel reset, PRIVATE'}))])
        self.assertIn(('event_dropped','oversize'),signals)
        self.assertIn(('browser_end','getAXState:failed:unknown'),signals)
        self.assertEqual(failures,[('kernel_timeout',)])

    def test_bridge_differentiates_gallery_wait_and_product_failure(self):
        class Bridge:
            request_id='bound'
            def call(self,request,op,data):
                if op=='binding_status':
                    return {'accepted':True,'binding':{'gallery_step':{'identity':'PRIVATE','stage':'manifest'}}}
                if op=='page_blocked':
                    return {'accepted':True}
                return {'accepted':True,'failure':{'decision':'retry'}}

        events=[]
        with tempfile.TemporaryDirectory() as tmp:
            with Server(Path(tmp)/'s',Bridge(),on_event=lambda op,ok: events.append((op,ok))) as server:
                for op,data in [('binding_status',{}),('candidate_failure',{'code':'gallery_not_available'}),
                                ('page_blocked',{'code':'browser_unavailable'})]:
                    thread=threading.Thread(target=server.serve_once)
                    thread.start()
                    self.assertTrue(send(server.path,{'operation':op,'data':data})['accepted'])
                    thread.join(2)
        self.assertIn(('binding_status:gallery_manifest', True),events)
        self.assertIn(('candidate_failure:gallery_not_available:retry',True),events)
        self.assertIn(('page_blocked:browser_unavailable',True),events)
        self.assertNotIn('PRIVATE',str(events))

    def test_failure_summary_does_not_mix_requests_or_expose_tool_arguments(self):
        from scripts.report_gallery_diagnostics import timeline
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE invocation_telemetry(id INTEGER PRIMARY KEY,request_id,timestamp,stage,code)')
            db.execute('CREATE TABLE invocation_tool_failures(request_id,timestamp,server,error_class)')
            db.executemany("INSERT INTO invocation_telemetry(request_id,timestamp,stage,code) VALUES(?,?,?,?)", [
                ('ours','2026-12-20T02:31:06+00:00','browser_end','getTab:failed:3123'),
                ('ours','2026-12-20T02:31:07+00:00','unexpected','PRIVATE'),
                ('foreign','2026-12-20T02:31:08+00:00','bridge','candidate_failure:ok')])
            db.execute("INSERT INTO invocation_tool_failures VALUES ('ours','2026-12-20T02:31:06+00:00','cua_repl','unavailable')")
            rows = timeline(db, 'ours')
        self.assertEqual(len(rows),2)
        self.assertIn('getTab:failed:3123', str(rows))
        self.assertIn('unavailable', str(rows))
        self.assertNotIn('PRIVATE',str(rows))

    def test_recovery_does_not_flood_or_block_when_telemetry_is_unavailable(self):
        import time
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'dispatch'
            dispatcher=Dispatcher(path,Store(),host_probe=lambda: True)
            for code in ('probe_failed','probe_failed','reattached'):
                dispatcher.gallery_diagnostic('r','c',code,time.monotonic())
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('SELECT code FROM invocation_telemetry ORDER BY id').fetchall(),
                                 [('probe_failed',), ('reattached',)])
                db.execute('DROP TABLE invocation_telemetry')
            dispatcher.gallery_diagnostic('r','c','probe_failed',time.monotonic())

    def test_browser_operation_and_extension_hint_are_distinct(self):
        item = dict(type='mcp_tool_call', id='PRIVATE', server='cua_repl', tool='js',
                    arguments={'code':'await tab.playwright.domSnapshot()'})
        signals, failures = self.dispatch([
            dict(type='item.started',item=item),
            dict(type='item.completed',item=dict(item,status='completed')),
            dict(type='item.completed',item={'type':'agent_message','text':'gallery_thumbnail_only PRIVATE'})])
        self.assertIn(('browser_start','domSnapshot:unspecified'),signals)
        self.assertIn(('agent_stop_signal','gallery_thumbnail_only'),signals)
        self.assertFalse(failures)

    def test_completed_report_uses_compact_ranking_and_confirmed_receipts(self):
        from contextlib import nullcontext
        from unittest.mock import patch
        from scripts import report_gallery_diagnostics as diagnostics
        ranking = dict(task=871, snapshot=499, decision_count=50, k=10)
        record = dict(state='resolved', result=dict(ranking_manifest=ranking,
                      homepage_gallery_counts={'imported':10}),
                      candidate_image_receipts={'a':{'state':'confirmed'},'b':{'state':'unknown'}})
        archive = (None, ('request', 'plan', 1), record, dict(snapshot_id=499, lease_epoch=1))
        with tempfile.TemporaryDirectory() as tmp:
            with closing(sqlite3.connect(Path(tmp)/'research-scoped-dispatch.sqlite')):
                pass
            with patch.object(diagnostics,'archived_search',return_value=nullcontext(archive)), \
                 patch.object(diagnostics.ranked_pool,'state',return_value={'elapsed':3100,'policy':{'budget':1800},'extension':1800}), \
                 patch.object(diagnostics,'timeline',return_value=[]):
                result = diagnostics.report(tmp,871,1)
                self.assertEqual((result['pending_step'],result['processed'],result['confirmed'],
                                  result['confirmed_images'],result['budget_seconds']),('complete',50,10,1,3600))
                with self.assertRaises(ValueError):
                    diagnostics.report(tmp,872,1)
