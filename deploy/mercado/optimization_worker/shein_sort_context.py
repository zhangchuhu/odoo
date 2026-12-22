"""Serial, request-scoped SHEIN sort check. No browser input or general bridge RPC."""
from contextlib import contextmanager
import json
import tempfile
import os
import re
import select
from .native_collector_host import private_config, read_message, write_message
from .research_bridge_socket import Server

MODE = 'native-sort-v5'
SOCKET = 'shein-sort.sock'
HANDOFF = {
    None: ('bound_wait',),
    'bound_wait': ('waiting_focus','blocked'),
    'waiting_focus': ('switch','verifying','blocked'),
    'switch': ('verifying','blocked'),
    'verifying': ('collecting','blocked'),
    'collecting': (),
    'blocked': (),
}
FOCUS_EVENTS = {'focus_fast','focus_recovered','focus_slow'} | {
    f'focus_{focus}_{window}_{kind}' for focus in ('focused','unfocused')
    for window in ('same','other') for kind in ('normal','other')
}
STOP_REASONS = ('sort_focus_timeout', 'sort_target_changed', 'sort_binding_conflict',
                'sort_action_unconfirmed', 'sort_refresh_unconfirmed', 'sort_unconfirmed',
                'verification_required', 'sort_wrong_page', 'sort_ambiguous', 'window_unavailable')


def applies(record):
    payload = record.get('context', {}).get('snapshot', {}).get('payload', {})
    config = payload.get('collection_config') or {}
    return (payload.get('collection_mode') == 'card-only-v1' and payload.get('search_group_schema') == 5
            and config.get('platform') == 'shein-us' and config.get('strategy') == 'shein-home-v1'
            and config.get('full_homepage') and config.get('homepage_rounds')
            and bool(payload.get('homepage_selection')))


def current_task(claim, history):
    previous = [r for r in history if r['claim']['id'] == claim['id']]
    if not previous:
        return claim['lease_epoch'] == 1
    return all(r.get('sort_protocol') == MODE and
               all(r['claim'].get(k) == claim[k] for k in ('input_hash','company_id','snapshot_id'))
               for r in previous)


class SortGate:
    def __init__(self, lookup, peer, trace=lambda event: None, receipt=None, receipts=None):
        self.receipts = receipts if receipts is not None else {}
        self.lookup, self.peer, self.trace = lookup, peer, trace
        self.bound = None
        self.started = False
        self.attempt = self.state = self.reason = None
        self.prefix = ''
        self.seen = set()
        self.receipt = receipt
        if receipt and receipt.exists():
            with receipt.open() as handle:
                self.bound = tuple(json.load(handle))
            if len(self.bound) != 7:
                raise ValueError('Invalid sort start receipt')
            self.started = True

    def save_start(self, identity):
        # Single serial search. Keep only the last start; no page text or lease secrets.
        if self.receipt:
            with tempfile.NamedTemporaryFile('w',dir=self.receipt.parent,delete=False) as temp:
                json.dump(identity,temp)
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temp.name,self.receipt)

    def record(self, step, prefix=None):
        event = (self.prefix if prefix is None else prefix) + step
        if event not in self.seen:
            self.seen.add(event)
            try:
                self.trace(event)
            except Exception:
                pass  # Telemetry must not change the result of an operation.

    def status(self, ctx):
        if (not self.bound or not self.state or not ctx or
                self.bound[:4] != tuple(ctx[k] for k in ('term_id','offset','sort_code','lease_epoch'))):
            return None
        result = dict(term_id=ctx['term_id'], offset=ctx['offset'], sort_code=ctx['sort_code'], state=self.state)
        if self.reason:
            result['reason'] = self.reason
        return result

    def handoff(self, m):
        state, attempt = m['state'], m['attempt']
        reason = m.get('reason')
        if (not isinstance(attempt, str) or not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',attempt)
                or not isinstance(state, str) or state not in HANDOFF
                or (self.attempt is not None and self.attempt != attempt)
                or (reason is not None and (state != 'blocked' or reason not in STOP_REASONS))
                or (state == self.state and reason != self.reason)
                or (state != self.state and state not in HANDOFF[self.state])
                or (state == 'collecting' and not self.started)
                or (self.started and self.state is None)):
            return dict(ok=False,reason='sort_binding_conflict')
        self.attempt, self.state, self.reason = attempt, state, reason
        self.record(state)
        if reason:
            self.record(reason)
        return dict(ok=True,protocol=MODE,next=state)

    def handle(self, m):
        reject = dict(ok=False, reason='sort_binding_conflict')
        if (not isinstance(self.peer, str) or not re.fullmatch('[a-p]{32}', self.peer)
                or not isinstance(m, dict) or m.get('native_origin') != 'chrome-extension://' + self.peer + '/'
                or 'operation' not in m):
            return reject
        if m['operation'] == 'shein_sort_context' and m.get('phase') == 'receipt':
            if (set(m) != {'operation','native_origin','phase','term_id','confirmed'}
                    or not isinstance(m['term_id'],str) or type(m['confirmed']) is not int):
                return reject
            return dict(ok=True, protocol=MODE, acknowledged=self.receipts.get(m['term_id']) == m['confirmed'])
        fields = {'operation','native_origin','phase','tab_id','window_id','document_id','query'}
        if (not fields.issubset(m) or any(type(m[k]) is not int or m[k] < 1 for k in ('tab_id','window_id'))
                or not isinstance(m['document_id'], str) or not 0 < len(m['document_id']) <= 128
                or not isinstance(m['query'], str) or not 0 < len(m['query']) <= 512):
            return reject
        if m['operation'] == 'shein_sort_context' and m['phase'] == 'discover':
            if set(m) != fields:
                return reject
            ctx = self.lookup()
            prefix = f"q{ctx['query_index']}_{ctx['sort_code']}:" if ctx else ''
            self.record('discover_received', prefix)
            if not ctx:
                return dict(ok=False, reason='sort_context_unavailable')
            if ' '.join(m['query'].lower().split()) != ' '.join(ctx['query'].lower().split()):
                return dict(ok=False, reason='sort_wrong_page')
            if (self.bound and self.bound[:2] == (ctx['term_id'],ctx['offset'])
                    and self.bound[3:] != (ctx['lease_epoch'],m['tab_id'],m['window_id'],m['document_id'])):
                return reject
            self.record('discover_matched', prefix)
            binding = dict(id=ctx['term_id'], query=ctx['query'], sort=ctx['sort_code'], offset=ctx['offset'],
                           viewport=ctx['viewport'], anchor=ctx['anchor'], anchorY=ctx['anchorY'], fullPage=True)
            return dict(ok=True, protocol=MODE, binding=binding)
        if m['operation'] == 'shein_sort_context' and m['phase'] == 'handoff':
            fields.update(('attempt','state'))
            if 'reason' in m:
                fields.add('reason')
        if set(m) != fields | {'term_id','offset','sort_code'} or type(m['offset']) is not int:
            return reject
        if m['operation'] == 'shein_sort_event':
            if (m['phase'] not in (*FOCUS_EVENTS, *STOP_REASONS, 'switch','initial','observed','verified','collecting','window_unavailable',
                                   'sort_action_unconfirmed','sort_changed','sort_wrong_page','sort_ambiguous',
                                   'sort_unconfirmed','sort_refresh_unconfirmed','verification_required')
                    or not self.bound or self.bound[:3] != (m['term_id'],m['offset'],m['sort_code'])
                    or self.bound[4:] != (m['tab_id'],m['window_id'],m['document_id'])):
                return reject
            self.record(m['phase'])
            return {'ok': True}
        if m['operation'] != 'shein_sort_context' or m['phase'] not in ('attach','handoff','before_begin','resume'):
            return reject
        ctx = self.lookup()
        if not ctx or any(ctx[k] != m[k] for k in ('term_id','offset','sort_code','query')):
            return reject
        identity = (ctx['term_id'], ctx['offset'], ctx['sort_code'], ctx['lease_epoch'],
                    m['tab_id'], m['window_id'], m['document_id'])
        if m['phase'] == 'attach':
            if self.bound and self.bound[:2] == identity[:2]:
                if identity != self.bound:
                    return reject
                step = 'status'
            else:
                self.bound, self.started = identity, False
                self.attempt = self.state = self.reason = None
                self.prefix = f"q{ctx['query_index']}_{ctx['sort_code']}:"
                self.seen.clear()
                step = 'armed'
        elif identity != self.bound:
            return reject
        elif m['phase'] == 'handoff':
            return self.handoff(m)
        elif m['phase'] == 'before_begin':
            if self.started or self.state != 'verifying':
                return reject
            self.save_start(identity)
            self.started = True
            step = 'begin'
        elif not self.started:
            return reject
        else:
            step = 'resume'
        self.record(step)
        return dict(ok=True, protocol=MODE, next=step)


class SortServer(Server):
    def serve_once(self):
        conn, _ = self.sock.accept()
        with conn, conn.makefile('rwb') as stream:
            conn.settimeout(2)
            try:
                response = self.bridge.handle(read_message(stream) or {})
                if not response.get('ok'):
                    self.bridge.record('context_rejected')
            except Exception:
                self.bridge.record('context_unavailable')
                response = dict(ok=False, reason='sort_context_unavailable')
            try:
                write_message(stream, response)
            except OSError:
                pass


@contextmanager
def serial_server(server, bridge, trace):
    lookup = getattr(bridge, 'sort_lookup', None)
    if not lookup or os.environ.get('SHEIN_VISUAL_NATIVE_SORT') != '1':
        yield server.serve_once
        return
    private = bridge.sort_private
    peer = private_config(private / 'collector-native.json')['peer_extension_id']
    gate = SortGate(lookup, peer, trace, private/'shein-sort-start.json', getattr(bridge,'sort_receipts',None))
    with SortServer(private / SOCKET, gate) as sort:
        def serve():
            ready, _, _ = select.select([server.sock, sort.sock], [], [], 1)
            for sock in ready:
                (sort if sock is sort.sock else server).serve_once()
        bridge.sort_handoff = gate.status
        try:
            yield serve
        finally:
            bridge.sort_handoff = None
