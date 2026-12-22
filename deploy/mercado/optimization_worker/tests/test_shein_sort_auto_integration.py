from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch
import test_homepage_flow as flow_cases
from optimization_worker import native_collector_host as native
from optimization_worker.research_bridge_socket import Server
from optimization_worker.shein_sort_context import MODE, SOCKET, serial_server
from test_shein_sort_context import ORIGIN, PEER, MSG, ATTEMPT


class Integration(unittest.TestCase):
    def test_two_sorts_one_term(self):
        flow = flow_cases.Flow()
        self.addCleanup(flow.doCleanups)
        case = flow.make('global-pool-v2', quick=True)
        bridge = case.bridge
        self.assertEqual(case.store.inspect(case.id)['collector_plan']['sort_protocol'], MODE)
        events = []
        with tempfile.TemporaryDirectory(dir='/tmp') as d, ThreadPoolExecutor(1) as worker:
            bridge.sort_private = root = Path(d)
            config = root / 'collector-native.json'
            config.write_text(json.dumps(dict(peer_extension_id=PEER)))
            config.chmod(0o600)
            with Server(root/'control', bridge) as control:
                with patch.dict('os.environ', SHEIN_VISUAL_NATIVE_SORT='0'), serial_server(control,bridge,events.append):
                    self.assertFalse((root/SOCKET).exists())
                with patch.dict('os.environ', SHEIN_VISUAL_NATIVE_SORT='1'), serial_server(control,bridge,events.append) as serve:
                    def send(step, phase='attach', op='shein_sort_context',state=None):
                        msg = dict(MSG,query=step['query'],term_id=step['term_id'],sort_code=step['sort_code'],phase=phase,operation=op)
                        if state:
                            msg.update(attempt=ATTEMPT,state=state)
                        if phase=='discover':
                            del msg['term_id'],msg['offset'],msg['sort_code']
                        result = worker.submit(native.forward,root/SOCKET,msg,origin=ORIGIN)
                        serve()
                        return result.result()
                    def acknowledged(term_id, confirmed):
                        msg = dict(operation='shein_sort_context', phase='receipt', term_id=term_id, confirmed=confirmed)
                        result = worker.submit(native.forward,root/SOCKET,msg,origin=ORIGIN)
                        serve()
                        return result.result()['acknowledged']
                    self.assertIsNone(bridge.sort_lookup())
                    first = case.step()
                    self.assertFalse(acknowledged(first['term_id'],1))
                    self.assertNotIn('fragment',first)
                    self.assertFalse(send(dict(first,query='wrong'),'discover')['ok'])
                    binding = send(first,'discover')['binding']
                    self.assertEqual(binding, dict(id=first['term_id'], query=first['query'], sort='popular',
                        offset=0, viewport=None, anchor=[], anchorY=None, fullPage=True))
                    self.assertFalse(send(dict(first,query='wrong'))['ok'])
                    self.assertEqual(send(first)['next'],'armed')
                    self.assertFalse(send(first,'begin','shein_sort_event')['ok'])
                    self.assertTrue(send(first,'switch','shein_sort_event')['ok'])
                    def status():
                        return bridge.call(case.id,'binding_status',{})['binding'].get('sort_handoff')
                    self.assertIsNone(status())  # telemetry does not authorize input
                    for state in ('bound_wait','waiting_focus','switch','verifying'):
                        self.assertTrue(send(first,'handoff',state=state)['ok'])
                        self.assertEqual(status(),dict(term_id=first['term_id'],offset=0,sort_code='popular',state=state))
                    self.assertEqual(send(first,'before_begin')['next'],'begin')
                    self.assertTrue(send(first,'handoff',state='collecting')['ok'])
                    second = flow.send(case,first,600)
                    self.assertEqual(second['sort_code'],'rated')
                    self.assertIsNone(status())
                    self.assertFalse(send(first,'handoff',state='switch')['ok'])
                    self.assertTrue(acknowledged(first['term_id'],1))
                    self.assertFalse(acknowledged(first['term_id'],2))
                    self.assertFalse(acknowledged(second['term_id'],1))
                    self.assertEqual(send(second,'discover')['binding']['sort'],'rated')
                    self.assertFalse(send(first)['ok'])
                    self.assertEqual(send(second)['next'],'armed')
                    with patch('time.time',return_value=10**11):
                        self.assertFalse(send(second,'before_begin')['ok'])
                    self.assertIn('q0_popular:switch',events)
                    self.assertIn('q0_rated:armed',events)
            self.assertFalse((root/SOCKET).exists())
