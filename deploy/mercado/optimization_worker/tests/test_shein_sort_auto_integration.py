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
from test_shein_sort_context import ORIGIN, PEER, MSG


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
                    def send(step, phase='attach', op='shein_sort_context'):
                        msg = dict(MSG,fragment=step['fragment'],term_id=step['term_id'],sort_code=step['sort_code'],phase=phase,operation=op)
                        result = worker.submit(native.forward,root/SOCKET,msg,origin=ORIGIN)
                        serve()
                        return result.result()
                    first = case.step()
                    self.assertFalse(send(dict(first,fragment=first['fragment']+'~at=15'))['ok'])
                    self.assertEqual(send(first)['next'],'armed')
                    self.assertFalse(send(first,'begin','shein_sort_event')['ok'])
                    self.assertTrue(send(first,'switch','shein_sort_event')['ok'])
                    self.assertEqual(send(first,'before_begin')['next'],'begin')
                    second = flow.send(case,first,600)
                    self.assertEqual(second['sort_code'],'rated')
                    self.assertFalse(send(first)['ok'])
                    self.assertEqual(send(second)['next'],'armed')
                    with patch('time.time',return_value=10**11):
                        self.assertFalse(send(second,'before_begin')['ok'])
                    self.assertIn('q0_popular:switch',events)
                    self.assertIn('q0_rated:armed',events)
            self.assertFalse((root/SOCKET).exists())
