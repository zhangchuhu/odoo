"""Bounded per-request broker lifecycle; exceptions stop future challenges."""
import threading
import time
from .client import APIError

def _record_api_failure(diagnostic, exc):
    if isinstance(exc, APIError) and type(exc.status) is int and (exc.status == 0 or 100 <= exc.status <= 599):
        diagnostic('supervisor', 'broker_api_status', exc.status)

class NativeSupervisor:
    def __init__(self, factory, start_index=0, diagnostic=None, expansion_state=None, max_queries=6):
        if max_queries not in (6,9) or type(max_queries) is not int or type(start_index) is not int or not 0<=start_index<=max_queries: raise ValueError('Invalid resume index')
        self.factory=factory;self.start_index=start_index;self.stop=threading.Event();self.thread=None;self.error=None;self.failure_code=None;self.live_confirmed=False;self.confirmed_at=None;self.active_broker=None
        self.max_queries=max_queries
        self.diagnostic=diagnostic or (lambda *args: None)
        self.expansion_state=expansion_state
    def start(self):
        if self.thread is not None: raise ValueError('Supervisor already started')
        self.thread=threading.Thread(target=self.run,daemon=True);self.thread.start()
    def run(self):
        try:
            self.diagnostic('supervisor','started',None)
            index=self.start_index;rebind=False;target=3
            if index>3:
                state=self.expansion_state() if callable(self.expansion_state) else None
                if not state or state[1]!=index or not index<=state[0]<=self.max_queries: raise ValueError('Invalid expansion resume')
                target=state[0]
            while not self.stop.is_set():
                while index<target and not self.stop.is_set():
                    with self.factory(index,rebind=rebind,watch_only=False) as broker:
                        self.active_broker=broker
                        self.diagnostic('supervisor','broker_ready',None)
                        while not self.stop.is_set() and not broker.done and not getattr(broker,'rebind_requested',False): broker.serve_once()
                        self.active_broker=None
                        if getattr(broker,'rebind_requested',False): index=0;target=3;rebind=True
                        else:
                            index+=1;rebind=False
                            if index>=3 and callable(self.expansion_state):
                                state=self.expansion_state()
                                if state and state[0]==state[1]==index: target=index
                if self.stop.is_set(): return
                with self.factory(0,rebind=False,watch_only=True) as broker:
                    self.active_broker=broker
                    while not self.stop.is_set() and not getattr(broker,'rebind_requested',False):
                        broker.serve_once()
                        state=self.expansion_state() if callable(self.expansion_state) else None
                        if state and 3 <= state[1] < state[0] <= self.max_queries:
                            index=state[1];target=state[0]
                            break
                    self.active_broker=None
                    if self.stop.is_set(): return
                    if getattr(broker,'rebind_requested',False): index=0;target=3;rebind=True
        except Exception as exc:
            self.active_broker=None
            self.error=type(exc).__name__
            self.diagnostic('supervisor','broker_exception',self.error)
            _record_api_failure(self.diagnostic, exc)
    def close(self):
        self.stop.set()
        if self.thread: self.thread.join(10)
        if self.thread and self.thread.is_alive(): raise RuntimeError('Native broker did not stop')

    def operator_connection(self):
        broker=self.active_broker
        if self.failure_code=='browser_unavailable':
            return 'browser'
        if getattr(broker,'rebind_requested',False):
            return 'recovering'
        # Display polling reads local guard state. Authorization stays in the write RPC.
        if broker and (getattr(broker,'query_verified',False) or
                       (broker._tab_guard_connected() and (not broker.anchor_origin or broker._anchor_connected()))):
            return 'active'
        return getattr(self,'pending_connection','active')

    def fresh_confirmation(self):
        broker=self.active_broker
        return bool(broker and broker.guard_alive())

    def confirmed_task_target(self, request_id, lease_epoch):
        broker = self.active_broker
        if (not broker or broker.conflict or broker.rebind_requested or
                broker.challenge.get('platform') != 'shein-us' or
                broker.challenge.get('request_id') != request_id or
                broker.challenge.get('lease_epoch') != lease_epoch or not broker.fence() or
                not broker.guard_alive(broker.session) or not broker.anchor_guard_alive()):
            return None
        binding = broker.store.current_binding(request_id) or {}
        expected = dict(tab_id=broker.tab, window_id=broker.window, session_id=broker.session,
                        plan_digest=broker.challenge['plan_digest'])
        if any(binding.get(key) != value for key, value in expected.items()):
            return None
        return dict(tab_id=broker.tab, window_id=broker.window)

    def direct_read_action(self):
        """Identify the durable business step independently of the host symptom."""
        from contextlib import closing
        import sqlite3
        broker=self.active_broker
        if not broker:
            return None
        challenge=broker.challenge
        scope=tuple(challenge[k] for k in ('request_id','plan_digest','lease_epoch'))
        counts=[]
        with closing(sqlite3.connect(broker.store.path)) as db:
            db.execute('BEGIN')
            for table in ('card_v3_pages','card_v3_details','card_v3_visual'):
                exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()
                count=db.execute('SELECT count(*) FROM '+table+' WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchone()[0] if exists else 0
                counts.append(count)
        if broker is not self.active_broker:
            return None
        return [*scope,challenge['query_index'],*counts]

    def reread_landed_product(self, request_id, lease_epoch):
        target=self.confirmed_task_target(request_id,lease_epoch)
        broker=self.active_broker
        landing=getattr(broker,'last_detail_landing',None)
        if (not target or not landing or time.monotonic()>landing['deadline'] or
                landing['session_id']!=broker.session or any(landing[k]!=v for k,v in target.items())):
            return None
        from .collector_progress import handle_progress
        try:
            progress=handle_progress(broker,dict(operation='next_candidate',request_id=request_id,
                session_id=broker.session,native_origin=broker.peer_origin,**target))
        except ValueError:
            return None
        identity=(progress.get('candidate') or {}).get('identity')
        if identity!=landing['identity'] or self.active_broker is not broker or broker.last_detail_landing is not landing:
            return None
        broker.last_detail_landing=None
        return dict(identity=identity,**target)

    def anchor_active(self):
        broker=self.active_broker
        return bool(broker and broker.anchor_origin and broker.anchor_guard_alive())

    def window_selection_status(self):
        broker=self.active_broker
        empty={'registered':False,'window_id':None,'observation_seconds_remaining':0}
        try:
            if not broker or getattr(broker,'rebind_requested',False) or type(broker.window) is not int or broker.window<=0 or not broker.session or broker.fence() is not True:
                return empty
            remaining=max(0,15-(time.monotonic()-broker.started))
            return {'registered':True,'window_id':broker.window,'observation_seconds_remaining':round(remaining,1)}
        except Exception:
            return empty


class GallerySupervisor(NativeSupervisor):
    """Restore a gallery tab without reopening or replaying search pages."""
    def run(self):
        retries=0;rebind=False
        try:
            self.diagnostic('supervisor','started',None)
            while not self.stop.is_set():
                try:
                    with self.factory(0,rebind=rebind,watch_only=True) as broker:
                        self.active_broker=broker;self.diagnostic('supervisor','broker_ready',None)
                        while not self.stop.is_set() and not getattr(broker,'rebind_requested',False):
                            if callable(getattr(broker,'guard_alive',None)) and broker.guard_alive():retries=0
                            broker.serve_once()
                        self.active_broker=None
                        if self.stop.is_set():return
                        self.pending_connection='recovering'
                except OSError:
                    self.pending_connection='browser'
                    self.active_broker=None
                if retries>=3:raise ValueError('browser_unavailable')
                if self.stop.wait((2,5,10)[retries]):return
                retries+=1;rebind=True
        except Exception as exc:
            self.active_broker=None;self.error=type(exc).__name__
            if str(exc)=='browser_unavailable':self.failure_code='browser_unavailable'
            self.diagnostic('supervisor','broker_exception',self.error)
            _record_api_failure(self.diagnostic,exc)


class CardPageSupervisor(NativeSupervisor):
    """Choose the next durable page rather than advancing one whole query."""
    def __init__(self,factory,page_state,diagnostic=None,*,homepage=False,rebind_step=None,reserve_retry=None,clear_retry=None):
        super().__init__(factory,diagnostic=diagnostic,max_queries=9)
        if (not callable(page_state) or type(homepage) is not bool or any(x is not None and not callable(x) for x in (rebind_step,reserve_retry,clear_retry))):raise ValueError('Page state required')
        self.page_state=page_state;self.homepage=homepage;self.rebind_step=rebind_step
        self.reserve_retry=reserve_retry;self.clear_retry=clear_retry

    def _retry_delay(self,index,retries):
        if self.reserve_retry:return self.reserve_retry(index)
        from .home_retry_policy import next_retry
        decision=next_retry('binding_lost',retries)
        if decision['action']!='retry':raise ValueError('browser_unavailable')
        return decision['delay_seconds']

    def run(self):
        try:
            self.diagnostic('supervisor','started',None)
            rebind=False;retries=0
            while not self.stop.is_set():
                step=(0,0) if rebind and not self.homepage else self.page_state()
                if rebind and self.homepage and step is None:
                    if not callable(self.rebind_step):raise ValueError('browser_unavailable')
                    step=self.rebind_step()
                if step is not None:
                    if (not isinstance(step,tuple) or len(step)!=2 or type(step[0]) is not int or not 0<=step[0]<9
                            or type(step[1]) is not int or not -2<=step[1]<=3):raise ValueError('Invalid page state')
                    index,page=step
                    try:
                        with self.factory(index,rebind=rebind,watch_only=False) as broker:
                            broker.requested_page=page;self.active_broker=broker
                            self.diagnostic('supervisor','broker_ready',None)
                            while not self.stop.is_set() and not broker.done and not getattr(broker,'rebind_requested',False):broker.serve_once()
                            self.active_broker=None
                            if getattr(broker,'rebind_requested',False):
                                self.pending_connection='recovering'
                                if self.homepage:
                                    delay=self._retry_delay(index,retries)
                                    retries+=1
                                    if self.stop.wait(delay):return
                                rebind=True;continue
                            if callable(getattr(self.page_state,'invalidate',None)):self.page_state.invalidate()
                            if not self.stop.is_set() and (self.homepage or not rebind) and self.page_state()==step:raise ValueError('Page completion was not durable')
                            if self.homepage and self.clear_retry and not self.stop.is_set():self.clear_retry(index)
                            self.pending_connection='active'
                            rebind=False;retries=0
                    except OSError:
                        self.pending_connection='browser'
                        self.active_broker=None
                        if not self.homepage:raise
                        delay=self._retry_delay(index,retries);retries+=1
                        if self.stop.wait(delay):return
                        continue
                else:
                    try:
                        with self.factory(0,rebind=False,watch_only=True) as broker:
                            self.active_broker=broker
                            while not self.stop.is_set() and self.page_state() is None and not getattr(broker,'rebind_requested',False):broker.serve_once()
                            self.active_broker=None
                            if getattr(broker,'rebind_requested',False):
                                self.pending_connection='recovering'
                                if self.homepage:
                                    if not callable(self.rebind_step):raise ValueError('browser_unavailable')
                                    delay=self._retry_delay(self.rebind_step()[0],retries)
                                    retries+=1
                                    if self.stop.wait(delay):return
                                rebind=True
                    except OSError:
                        self.pending_connection='browser'
                        self.active_broker=None
                        if not self.homepage or not callable(self.rebind_step):raise
                        delay=self._retry_delay(self.rebind_step()[0],retries);retries+=1
                        if self.stop.wait(delay):return
        except Exception as exc:
            self.active_broker=None;self.error=type(exc).__name__
            if self.homepage and str(exc)=='browser_unavailable':self.failure_code='browser_unavailable'
            self.diagnostic('supervisor','broker_exception',self.error)
            _record_api_failure(self.diagnostic, exc)
