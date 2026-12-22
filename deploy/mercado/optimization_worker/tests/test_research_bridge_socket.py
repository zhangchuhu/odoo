import json
import tempfile
import threading
import unittest
from pathlib import Path
from optimization_worker.research_bridge_socket import Server, send

class Tests(unittest.TestCase):
    def test_captcha_diagnostic_reaches_scoped_bridge(self):
        seen=[]
        class Bridge:
            request_id='bound'
            def call(self,request,op,data):seen.append((op,data));return {'accepted':True}
        with tempfile.TemporaryDirectory() as tmp:
            with Server(Path(tmp)/'s',Bridge()) as server:
                thread=threading.Thread(target=server.serve_once);thread.start()
                self.assertEqual(send(server.path,{'operation':'captcha_attempt_diagnostic','data':{'action_id':'a','event':'action_started'}}),{'accepted':True})
                thread.join(2)
        self.assertEqual(seen,[('captcha_attempt_diagnostic',{'action_id':'a','event':'action_started'})])
    def test_candidate_failure_decision_reaches_child(self):
        class Bridge:
            request_id='bound'
            def call(self, request, op, data): return {'accepted':True,'failure':{'decision':'retry'}}
        with tempfile.TemporaryDirectory() as tmp:
            with Server(Path(tmp)/'s',Bridge()) as server:
                thread=threading.Thread(target=server.serve_once);thread.start()
                self.assertEqual(send(server.path,{'operation':'candidate_failure','data':{}}),{'accepted':True,'failure':{'decision':'retry'}})
                thread.join(2)
    def test_diagnostics_only_record_operation_and_outcome(self):
        events=[]
        class Bridge:
            request_id='bound'
            def call(self,request,op,data): return {'accepted':True}
        with tempfile.TemporaryDirectory() as tmp:
            with Server(Path(tmp)/'s',Bridge(),on_event=lambda op,accepted: events.append((op,accepted))) as server:
                thread=threading.Thread(target=server.serve_once);thread.start()
                self.assertEqual(send(server.path,{'operation':'page_blocked','data':{'code':'private-value'}}),{'accepted':True})
                thread.join(2)
        self.assertEqual(events,[('page_blocked',True)])

    def test_visual_rejection_returns_safe_diagnostic(self):
        class Bridge:
            request_id='bound'
            def call(self,request,op,data):raise ValueError('Existing visual decision conflicts with current candidate')
        with tempfile.TemporaryDirectory() as tmp:
            with Server(Path(tmp)/'s',Bridge()) as server:
                thread=threading.Thread(target=server.serve_once);thread.start()
                result=send(server.path,{'operation':'submit_visual_verdict','data':{}})
                thread.join(2)
                self.assertEqual(result,{'accepted':False,'code':'visual_decision_conflict'})

    def test_search_diagnostic_records_the_stage_and_known_interruption_reason(self):
        events = []
        class Bridge:
            request_id = 'bound'
            def call(self, request, op, data):
                return {'accepted': True, 'step': {'stage': 'interrupted', 'reason': 'read_failure',
                                                   'query': 'private-value'}}
        with tempfile.TemporaryDirectory() as tmp:
            with Server(Path(tmp)/'s', Bridge(), on_event=lambda op, accepted: events.append((op, accepted))) as server:
                thread = threading.Thread(target=server.serve_once)
                thread.start()
                send(server.path, {'operation': 'search_next', 'data': {}})
                thread.join(2)
        self.assertEqual(events, [('search_next', True), ('search_next:stage_interrupted', True),
                                  ('search_next:reason_read_failure', True)])
    def test_home_protocol_responses_reach_the_child(self):
        responses = {
            'search_next': {'accepted':True,'step':{'stage':'search'}},
            'search_term_pending': {'accepted':True,'step':{'stage':'awaiting_term'}},
            'search_term_save': {'accepted':True,'step':{'stage':'detail'}},
            'search_save': {'accepted':True,'step':{'stage':'detail'}},
            'detail_next': {'accepted':True,'step':{'stage':'detail'}},
            'detail_save': {'accepted':True,'step':{'stage':'visual','saved':'threshold_met'}},
            'seal_suggestions': {'accepted': True, 'selection': {'queries': [{'query': 'a'}, {'query': 'b'}, {'query': 'c'}]}},
            'home_expansion_options': {'accepted': True, 'expansion': {'queries': ['d']}},
            'reserve_captcha_attempt': {'accepted': True, 'captcha': {'attempt': 1}},
            'arm_home_verification': {'accepted': True, 'watch': {'stage': 'search'}},
        }
        for operation, expected in responses.items():
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as tmp:
                class Bridge:
                    request_id = 'bound'
                    def call(self, request, op, data): return expected
                with Server(Path(tmp)/'s', Bridge()) as server:
                    thread=threading.Thread(target=server.serve_once); thread.start()
                    self.assertEqual(send(server.path, {'operation': operation, 'data': {}}), expected)
                    thread.join(2)

    def test_prior_lease_status_roundtrip(self):
        class Bridge:
            request_id='bound'
            def call(self,request,op,data): return {'accepted':True,'inactive':False}
        with tempfile.TemporaryDirectory() as tmp:
            with Server(Path(tmp)/'s',Bridge()) as server:
                thread=threading.Thread(target=server.serve_once);thread.start()
                response=send(server.path,{'operation':'prior_lease_status','data':{'request_id':'12345678-1234-4234-8234-123456789abc'}})
                thread.join(2);self.assertEqual(response,{'accepted':True,'inactive':False})
    def test_binding_status_roundtrip(self):
        class Bridge:
            request_id='bound'
            def call(self,request,op,data):
                assert request=='bound' and op=='binding_status' and data=={}
                return {'accepted':True,'binding':{'tab_id':123,'window_id':4,'completed_queries':1,'queries':['a','b','c'],'binding_matches_plan':True,'guard_active':False}}
        with tempfile.TemporaryDirectory() as tmp:
            with Server(Path(tmp)/'s',Bridge()) as server:
                thread=threading.Thread(target=server.serve_once);thread.start()
                response=send(server.path,{'operation':'binding_status','data':{}})
                thread.join(2)
                self.assertEqual(response['binding']['tab_id'],123)
                self.assertEqual(response['binding']['completed_queries'],1)
    def test_roundtrip_is_bound_and_sanitized(self):
        class Bridge:
            request_id='bound'
            def call(self, request, op, data):
                self.request, self.operation=request,op
                return {'accepted': True}
        with tempfile.TemporaryDirectory() as tmp:
            bridge=Bridge(); server=Server(Path(tmp)/'s',bridge)
            with server:
                thread=threading.Thread(target=server.serve_once);thread.start()
                self.assertEqual(send(server.path, {'operation':'finish','data':{}}), {'accepted':True})
                thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertEqual((bridge.request,bridge.operation),('bound','finish'))
            self.assertFalse(server.path.exists())

    def test_socket_refuses_existing_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'s';path.write_text('preserve')
            with self.assertRaises(FileExistsError):
                with Server(path,object()): pass
            self.assertEqual(path.read_text(),'preserve')

    def test_bad_message_rejected(self):
        class Bridge:
            request_id='bound'
            def call(self,*args): raise AssertionError()
        with tempfile.TemporaryDirectory() as tmp:
            server=Server(Path(tmp)/'s',Bridge())
            with server:
                thread=threading.Thread(target=server.serve_once);thread.start()
                result=send(server.path, {'operation':'finish','data':{},'request_id':'other'})
                thread.join(2)
                self.assertEqual(result,{'accepted':False})

class ChildProcessTests(unittest.TestCase):
    def test_child_cli_uses_socket_without_credentials(self):
        import os
        import subprocess
        import sys
        class Bridge:
            request_id='bound'
            def call(self, request, op, data): return {'accepted':True}
        with tempfile.TemporaryDirectory() as tmp:
            with Server(Path(tmp)/'s',Bridge()) as server:
                thread=threading.Thread(target=server.serve_once);thread.start()
                env={k:os.environ[k] for k in ('PATH','PYTHONPATH') if k in os.environ}
                process=subprocess.run([sys.executable,'-m','optimization_worker.research_bridge_socket','--socket',str(server.path)],input='{"operation":"finish","data":{}}',text=True,capture_output=True,env=env,timeout=5)
                thread.join(2)
                self.assertEqual(process.returncode,0)
                self.assertEqual(json.loads(process.stdout),{'accepted':True})

class ShortcutTests(unittest.TestCase):
    def test_fixed_bridge_shortcuts(self):
        import os
        import shlex
        import subprocess
        import sys
        seen = []

        class Bridge:
            request_id = 'bound'
            def call(self, request, op, data):
                seen.append((request, op, data))
                if op == 'binding_status':
                    return {'accepted': True, 'binding': {'next_operation': 'search_next'}}
                if op == 'search_next':
                    return {'accepted': True, 'step': {'stage': 'search'}}
                return {'accepted': False}

        with tempfile.TemporaryDirectory() as tmp, Server(Path(tmp)/'s', Bridge()) as server:
            cmd = shlex.join([sys.executable, '-m', 'optimization_worker.research_bridge_socket',
                              '--socket', str(server.path)])
            data = {'profile': {'text': """O'Neil "中" $(false)"""}}
            packet = json.dumps({'operation': 'seal_suggestions', 'data': data}, ensure_ascii=False)
            for command, accepted in [(cmd+' --operation binding_status', True),
                                      (cmd+' --operation search_next', True),
                                      ("printf '%s' "+shlex.quote(packet)+" | "+cmd, False)]:
                thread = threading.Thread(target=server.serve_once)
                thread.start()
                run = subprocess.run(['zsh', '-f', '-c', command], input='invalid', text=True,
                                     capture_output=True, timeout=5, env=dict(os.environ, TMPDIR='/dev/null'))
                thread.join(2)
                self.assertEqual(run.returncode, 0 if accepted else 1, run.stderr)
                self.assertIs(json.loads(run.stdout)['accepted'], accepted)
            self.assertEqual(seen, [('bound','binding_status',{}), ('bound','search_next',{}),
                                    ('bound','seal_suggestions',data)])

    def test_single_gallery_failure_shortcut(self):
        import io
        from unittest.mock import patch
        from optimization_worker import research_bridge_socket as cli
        with patch.object(cli,'send',return_value={'accepted':True}) as send, patch('sys.stdout',io.StringIO()):
            with patch('sys.argv',['cli','--socket','x','--gallery-unavailable','shein-us:123']):
                self.assertEqual(cli.main(),0)
            send.assert_called_once_with('x',dict(operation='candidate_failure',
                data=dict(identity='shein-us:123',stage='gallery',code='gallery_not_available')))
            with patch('sys.argv',['cli','--socket','x','--gallery-unavailable','other:321']):
                self.assertEqual(cli.main(),1)
            self.assertEqual(send.call_count,1)

    def test_reject_invalid_operation_before_send(self):
        from unittest.mock import patch
        from optimization_worker import research_bridge_socket as cli
        import io
        with patch.object(cli, 'send') as send, patch('sys.stderr', io.StringIO()):
            with patch('sys.argv', ['cli','--socket','x','--operation','finish']), self.assertRaises(SystemExit):
                cli.main()
            with patch('sys.argv',['cli','--socket','x']), patch.object(cli,'_MAX',5), \
                    patch('sys.stdin',io.TextIOWrapper(io.BytesIO(b'{"x":0}'))), patch('sys.stdout',io.StringIO()):
                self.assertEqual(cli.main(), 1)
            send.assert_not_called()
