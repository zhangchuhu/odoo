import threading
import unittest
import time
from optimization_worker.tab_receipt_supervisor import NativeSupervisor

class FakeBroker:
    def __init__(self): self.done=False
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def serve_once(self): self.done=True; time.sleep(.001)

class SupervisorTest(unittest.TestCase):
    def test_gallery_supervisor_rebinds_without_replaying_search(self):
        from optimization_worker.tab_receipt_supervisor import GallerySupervisor
        calls=[];ready=threading.Event()
        class Lost(FakeBroker):
            def serve_once(self):self.rebind_requested=True
        class Watch(FakeBroker):
            def serve_once(self):ready.set();time.sleep(.001)
        def factory(index,*,rebind=False,watch_only=False):
            calls.append((index,rebind,watch_only));return Lost() if len(calls)==1 else Watch()
        supervisor=GallerySupervisor(factory);supervisor.stop.wait=lambda delay:False
        supervisor.start();self.assertTrue(ready.wait(2));supervisor.close()
        self.assertEqual(calls[:2],[(0,False,True),(0,True,True)])
    def test_gallery_supervisor_retries_transient_broker_socket_failure(self):
        from optimization_worker.tab_receipt_supervisor import GallerySupervisor
        ready=threading.Event();calls=[]
        class Watch(FakeBroker):
            def serve_once(self):ready.set();time.sleep(.001)
        def factory(index,*,rebind=False,watch_only=False):
            calls.append((index,rebind,watch_only))
            if len(calls)==1:raise OSError('temporary socket error')
            return Watch()
        supervisor=GallerySupervisor(factory);supervisor.stop.wait=lambda delay:False
        supervisor.start();self.assertTrue(ready.wait(2));supervisor.close()
        self.assertEqual(calls[:2],[(0,False,True),(0,True,True)])
    def test_gallery_supervisor_resets_retry_budget_after_guard_recovers(self):
        from optimization_worker.tab_receipt_supervisor import GallerySupervisor
        delays=[];calls=[];ready=threading.Event()
        class Broker(FakeBroker):
            def __init__(self,n):super().__init__();self.n=n;self.calls=0
            def guard_alive(self):return self.n==2
            def serve_once(self):
                self.calls+=1
                if self.n<3:self.rebind_requested=True
                else:ready.set();time.sleep(.001)
        def factory(index,**kw):calls.append(index);return Broker(len(calls))
        supervisor=GallerySupervisor(factory);supervisor.stop.wait=lambda delay:delays.append(delay) or False
        supervisor.start();self.assertTrue(ready.wait(2));supervisor.close()
        self.assertEqual(delays[:2],[2,2])
    def test_home_supervisor_rebinds_current_query_without_replaying_older_queries(self):
        from optimization_worker.tab_receipt_supervisor import CardPageSupervisor
        seen=[];state={'pending':(2,1)}
        class Changed(FakeBroker):
            def serve_once(self):self.rebind_requested=True
        class Rebound(FakeBroker):
            def serve_once(self):state['pending']=None;self.done=True
        class Watch(FakeBroker):
            def serve_once(self):time.sleep(.001)
        def factory(i,*,rebind=False,watch_only=False):
            seen.append((i,rebind,watch_only))
            return Watch() if watch_only else Rebound() if rebind else Changed()
        supervisor=CardPageSupervisor(factory,lambda:state['pending'],homepage=True)
        supervisor.stop.wait=lambda delay:False
        supervisor.start()
        for _ in range(200):
            if state['pending'] is None:break
            time.sleep(.01)
        supervisor.close()
        self.assertEqual(seen[:2],[(2,False,False),(2,True,False)])
    def test_home_supervisor_stops_after_three_reconnect_attempts(self):
        from optimization_worker.tab_receipt_supervisor import CardPageSupervisor
        calls=[];delays=[]
        class Changed(FakeBroker):
            def serve_once(self):self.rebind_requested=True
        def factory(index,*,rebind=False,watch_only=False):
            calls.append((index,rebind));return Changed()
        supervisor=CardPageSupervisor(factory,lambda:(1,1),homepage=True)
        supervisor.stop.wait=lambda delay:delays.append(delay) or False
        supervisor.start();supervisor.thread.join(2)
        self.assertFalse(supervisor.thread.is_alive());self.assertEqual(delays,[2,5,10])
        self.assertEqual(len(calls),4);self.assertEqual(supervisor.error,'ValueError');self.assertEqual(supervisor.failure_code,'browser_unavailable')
    def test_home_supervisor_rebinds_last_query_when_detail_tab_is_lost(self):
        from optimization_worker.tab_receipt_supervisor import CardPageSupervisor
        seen=[];done={'bound':False}
        class Lost(FakeBroker):
            def serve_once(self):self.rebind_requested=True
        class Rebound(FakeBroker):
            def serve_once(self):done['bound']=True;self.done=True
        class Watch(FakeBroker):
            def serve_once(self):time.sleep(.001)
        def factory(index,*,rebind=False,watch_only=False):
            seen.append((index,rebind,watch_only))
            return (Watch() if done['bound'] else Lost()) if watch_only else Rebound()
        supervisor=CardPageSupervisor(factory,lambda:None,homepage=True,rebind_step=lambda:(2,0))
        supervisor.stop.wait=lambda delay:False
        supervisor.start()
        for _ in range(200):
            if done['bound']:break
            time.sleep(.01)
        supervisor.close()
        self.assertEqual(seen[:2],[(0,False,True),(2,True,False)])
    def test_home_supervisor_uses_durable_retry_and_clears_after_progress(self):
        from optimization_worker.tab_receipt_supervisor import CardPageSupervisor
        events=[];state={'pending':(1,1)}
        class Changed(FakeBroker):
            def serve_once(self):self.rebind_requested=True
        class Finished(FakeBroker):
            def serve_once(self):state['pending']=None;self.done=True
        class Watch(FakeBroker):
            def serve_once(self):time.sleep(.001)
        def factory(index,*,rebind=False,watch_only=False):return Watch() if watch_only else Finished() if rebind else Changed()
        supervisor=CardPageSupervisor(factory,lambda:state['pending'],homepage=True,
            reserve_retry=lambda index:events.append(('reserve',index)) or 2,
            clear_retry=lambda index:events.append(('clear',index)))
        supervisor.stop.wait=lambda delay:False;supervisor.start()
        for _ in range(200):
            if state['pending'] is None:break
            time.sleep(.01)
        supervisor.close();self.assertEqual(events,[('reserve',1),('clear',1)])
    def test_home_supervisor_retries_transient_socket_errors(self):
        from optimization_worker.tab_receipt_supervisor import CardPageSupervisor
        events=[];state={'pending':(1,1)}
        class Broken(FakeBroker):
            def serve_once(self):raise ConnectionError('temporary')
        class Finished(FakeBroker):
            def serve_once(self):state['pending']=None;self.done=True
        class Watch(FakeBroker):
            def serve_once(self):time.sleep(.001)
        def factory(index,*,rebind=False,watch_only=False):
            if watch_only:return Watch()
            events.append('open');return Broken() if events.count('open')==1 else Finished()
        supervisor=CardPageSupervisor(factory,lambda:state['pending'],homepage=True,
            reserve_retry=lambda index:events.append(('reserve',index)) or 2,
            clear_retry=lambda index:events.append(('clear',index)))
        supervisor.stop.wait=lambda delay:False;supervisor.start()
        for _ in range(200):
            if state['pending'] is None:break
            time.sleep(.01)
        supervisor.close();self.assertEqual(events,['open',('reserve',1),'open',('clear',1)])
    def test_page_supervisor_switches_only_after_durable_page_completion(self):
        from optimization_worker.tab_receipt_supervisor import CardPageSupervisor
        seen=[];pending=[(0,0),(1,1),(2,1),(0,-1),(0,2)]
        class Page(FakeBroker):
            def serve_once(self):
                seen.append((self.query,self.requested_page))
                pending.pop(0);self.done=True
        class Watch(FakeBroker):
            def serve_once(self):time.sleep(.001)
        def factory(index, *, rebind=False, watch_only=False):
            if watch_only:return Watch()
            page=Page();page.query=index;return page
        supervisor=CardPageSupervisor(factory,lambda:pending[0] if pending else None);supervisor.start()
        for _ in range(200):
            if not pending:break
            time.sleep(.01)
        supervisor.close()
        self.assertEqual(seen,[(0,0),(1,1),(2,1),(0,-1),(0,2)])

    def test_page_supervisor_rebinds_before_resuming_pages(self):
        from optimization_worker.tab_receipt_supervisor import CardPageSupervisor
        seen=[];state={'pending':(1,2)}
        class Changed(FakeBroker):
            def serve_once(self):self.rebind_requested=True
        class Rebound(FakeBroker):
            def serve_once(self):state['pending']=(1,0);self.done=True
        class Finished(FakeBroker):
            def serve_once(self):state['pending']=None;self.done=True
        def factory(i,*,rebind=False,watch_only=False):
            seen.append((i,rebind,watch_only))
            if watch_only:return type('Watch',(FakeBroker,),{'serve_once':lambda self:time.sleep(.001)})()
            return Changed() if len(seen)==1 else Rebound() if rebind else Finished()
        supervisor=CardPageSupervisor(factory,lambda:state['pending']);supervisor.start()
        for _ in range(200):
            if state['pending'] is None:break
            time.sleep(.01)
        supervisor.close()
        self.assertEqual(seen[:3],[(1,False,False),(0,True,False),(1,False,False)])
    def test_visual_v2_can_resume_after_nine_queries(self):
        s=NativeSupervisor(lambda *args,**kwargs: FakeBroker(),start_index=9,max_queries=9)
        self.assertEqual(s.start_index,9)
        with self.assertRaises(ValueError):NativeSupervisor(lambda *args,**kwargs: FakeBroker(),start_index=9)

    def test_sealed_expansion_switches_from_watch_to_ordered_search_and_back(self):
        seen=[]
        state={'expansion':False,'finished':False}
        class Watch(FakeBroker):
            def serve_once(self):
                if not state['finished']: state['expansion']=True
                time.sleep(.001)
        def factory(i, *, rebind=False, watch_only=False):
            seen.append((i,watch_only))
            if watch_only:return Watch()
            if i==4:state['finished']=True
            return FakeBroker()
        def expansion():
            return (5,5 if state['finished'] else 3) if state['expansion'] else None
        s=NativeSupervisor(factory,start_index=3,expansion_state=expansion);s.start()
        for _ in range(200):
            if len(seen)>=4: break
            time.sleep(.01)
        s.close()
        self.assertEqual(seen[:4],[(0,True),(3,False),(4,False),(0,True)])
    def test_broker_exception_records_safe_diagnostic(self):
        events=[]
        class Broken(FakeBroker):
            def serve_once(self): raise RuntimeError('secret credentials')
        s=NativeSupervisor(lambda *a, **k: Broken(), diagnostic=lambda *a: events.append(a))
        s.start();s.thread.join(2)
        self.assertEqual(s.error, 'RuntimeError')
        self.assertIn(('supervisor','broker_exception','RuntimeError'),events)
        self.assertNotIn('secret credentials',str(events))
    def test_broker_api_failure_records_http_status(self):
        from optimization_worker.client import APIError
        events=[]
        class Broken(FakeBroker):
            def serve_once(self): raise APIError(409)
        s=NativeSupervisor(lambda *a, **k: Broken(), diagnostic=lambda *a: events.append(a))
        s.start();s.thread.join(2)
        self.assertIn(('supervisor','broker_api_status',409),events)
    def test_window_selection_report_requires_live_fenced_broker(self):
        s=NativeSupervisor(lambda *args, **kwargs: None)
        class Broker:
            window=42; session='a'*32; started=time.monotonic(); fence=lambda self: True
        s.active_broker=Broker()
        result=s.window_selection_status()
        self.assertTrue(result['registered']); self.assertEqual(result['window_id'],42)
        self.assertGreater(result['observation_seconds_remaining'],0)
        s.active_broker.fence=lambda: False
        self.assertFalse(s.window_selection_status()['registered'])
        s.active_broker=None
        self.assertFalse(s.window_selection_status()['registered'])
    def test_confirmation_requires_current_live_guard(self):
        supervisor=NativeSupervisor(lambda *args, **kwargs: None)
        supervisor.live_confirmed=True; supervisor.confirmed_at=time.monotonic()
        self.assertFalse(supervisor.fresh_confirmation())
        class Guard:
            alive=True
            def guard_alive(self): return self.alive
        guard=Guard();supervisor.active_broker=guard
        self.assertTrue(supervisor.fresh_confirmation())
        guard.alive=False
        self.assertFalse(supervisor.fresh_confirmation())
        supervisor.active_broker=None
        self.assertFalse(supervisor.fresh_confirmation())
    def test_completed_receipts_watch_session_then_rebind(self):
        seen=[]
        class Changed(FakeBroker):
            def __init__(self): super().__init__();self.rebind_requested=False
            def serve_once(self): self.rebind_requested=True
        def factory(i, *, rebind=False, watch_only=False):
            seen.append((i,rebind,watch_only));return Changed() if len(seen)==1 else FakeBroker()
        s=NativeSupervisor(factory,start_index=3);s.start()
        for _ in range(200):
            if len(seen)>=5: break
            time.sleep(.01)
        s.close()
        self.assertEqual(seen,[(0,False,True),(0,True,False),(1,False,False),(2,False,False),(0,False,True)])
    def test_rebind_restarts_with_first_query(self):
        seen=[]
        class RebindBroker(FakeBroker):
            def __init__(self): super().__init__();self.rebind_requested=False
            def serve_once(self): self.rebind_requested=True
        def factory(i, *, rebind=False, watch_only=False):
            seen.append((i,rebind)); return RebindBroker() if len(seen)==1 else FakeBroker()
        s=NativeSupervisor(factory,start_index=2);s.start()
        for _ in range(200):
            if len(seen)>=5: break
            time.sleep(.01)
        s.close()
        self.assertEqual(seen,[(2,False),(0,True),(1,False),(2,False),(0,False)])
    def test_starts_three_brokers_in_order(self):
        seen=[]
        def factory(i, *, rebind=False, watch_only=False): seen.append(i);return FakeBroker()
        supervisor=NativeSupervisor(factory);supervisor.start()
        for _ in range(200):
            if len(seen)>=4: break
            time.sleep(.01)
        supervisor.close()
        self.assertEqual(seen,[0,1,2,0]); self.assertFalse(supervisor.thread.is_alive())

class ConfirmedTaskTargetTest(unittest.TestCase):
    def test_direct_read_requires_both_live_guards_and_exact_binding(self):
        from types import SimpleNamespace
        from optimization_worker.tab_receipt_supervisor import NativeSupervisor
        binding=dict(tab_id=17,window_id=8,session_id='s',plan_digest='d')
        broker=SimpleNamespace(challenge=dict(request_id='r',lease_epoch=2,platform='shein-us',plan_digest='d'),
                               tab=17,window=8,session='s',fence=lambda:True,conflict=False,rebind_requested=False,
                               guard_alive=lambda session:session=='s',anchor_guard_alive=lambda:True,
                               store=SimpleNamespace(current_binding=lambda request:binding))
        supervisor=NativeSupervisor(None)
        supervisor.active_broker=broker
        self.assertEqual(supervisor.confirmed_task_target('r',2),dict(tab_id=17,window_id=8))
        self.assertIsNone(supervisor.confirmed_task_target('r',1))
        binding['tab_id']=23
        self.assertIsNone(supervisor.confirmed_task_target('r',2))
        binding['tab_id']=17
        broker.anchor_guard_alive=lambda:False
        self.assertIsNone(supervisor.confirmed_task_target('r',2))

    def test_stale_search_report_rereads_only_the_current_landing_once(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import time
        from optimization_worker.tab_receipt_supervisor import NativeSupervisor
        supervisor=NativeSupervisor(None)
        target=dict(tab_id=3,window_id=4)
        landing=dict(**target,session_id='s',identity='shein-us:565481128',deadline=time.monotonic()+30,action='nonce')
        broker=SimpleNamespace(last_detail_landing=landing,session='s',peer_origin='peer')
        supervisor.active_broker=broker
        with patch.object(supervisor,'confirmed_task_target',return_value=target), \
             patch('optimization_worker.collector_progress.handle_progress') as current:
            current.return_value={'candidate':{'identity':'shein-us:other'}}
            self.assertIsNone(supervisor.reread_landed_product('r',1))
            current.return_value={'candidate':{'identity':landing['identity']}}
            self.assertEqual(supervisor.reread_landed_product('r',1),dict(identity=landing['identity'],**target))
            self.assertIsNone(supervisor.reread_landed_product('r',1))
