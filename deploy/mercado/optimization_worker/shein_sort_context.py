"""Serial, request-scoped SHEIN sort check. No browser input or general bridge RPC."""
from contextlib import contextmanager
import os
import re
import select
from .native_collector_host import private_config, read_message, write_message
from .research_bridge_socket import Server

MODE = 'native-sort-v4'
SOCKET = 'shein-sort.sock'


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
    def __init__(self, lookup, peer, trace=lambda event: None):
        self.lookup, self.peer, self.trace = lookup, peer, trace
        self.bound = None
        self.started = False

    def handle(self, m):
        reject = dict(ok=False, reason='sort_binding_conflict')
        if (not isinstance(self.peer, str) or not re.fullmatch('[a-p]{32}', self.peer)
                or m.get('native_origin') != 'chrome-extension://' + self.peer + '/'
                or set(m) != {'operation','native_origin','phase','tab_id','window_id','document_id',
                              'term_id','offset','sort_code'}
                or m['operation'] != 'shein_sort_context'
                or m['phase'] not in ('attach','before_begin','resume')
                or any(type(m[k]) is not int or m[k] < 1 for k in ('tab_id','window_id'))
                or type(m['offset']) is not int or not isinstance(m['document_id'], str)
                or not 0 < len(m['document_id']) <= 128):
            return reject
        ctx = self.lookup()
        if not ctx or any(ctx[k] != m[k] for k in ('term_id','offset','sort_code')):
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
                step = 'armed'
        elif identity != self.bound:
            return reject
        elif m['phase'] == 'before_begin':
            if self.started:
                return reject
            self.started = True
            step = 'begin'
        elif not self.started:
            return reject
        else:
            step = 'resume'
        self.trace(step)
        return dict(ok=True, protocol=MODE, next=step)


class SortServer(Server):
    def serve_once(self):
        conn, _ = self.sock.accept()
        with conn, conn.makefile('rwb') as stream:
            conn.settimeout(2)
            try:
                response = self.bridge.handle(read_message(stream) or {})
            except Exception:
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
    with SortServer(private / SOCKET, SortGate(lookup, peer, trace)) as sort:
        def serve():
            ready, _, _ = select.select([server.sock, sort.sock], [], [], 1)
            for sock in ready:
                (sort if sock is sort.sock else server).serve_once()
        yield serve
