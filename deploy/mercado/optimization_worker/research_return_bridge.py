"""In-process, request-scoped collector return bridge; no network listener.

The embedding process owns the Odoo credential. This class does not isolate a
same-user Codex process from that credential; use a separate OS security boundary.
"""
import hashlib
from .domain import homepage_diagnostics
from .research_result_candidates import all_candidates
import json
import os
import re
import stat
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

def expansion_progress_event(broker, request_id, queries):
    origin = broker.peer_origin if broker.challenge['platform'] == 'shein-us' else broker.anchor_origin
    return dict(operation='seal_expansion',request_id=request_id,window_id=broker.window,
                session_id=broker.session,tab_id=broker.tab,native_origin=origin,queries=queries)

_UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
_FIELDS = {'generate_search_terms':{'source_artifact_id','viewed_source_sha256','profile'},
           'visual_batch_next':set(),'visual_batch_save':{'items','batch_id'},'search_next':set(), 'search_term_pending':{'term_id','confirmed'}, 'search_term_save':{'term_id','first_batch','batches','reason','final_count'}, 'search_save':{'operation_id','observation','screenshot'}, 'direct_visual_photo': {'identity','photo','observation'}, 'direct_visual_unavailable': {'identity','attempt_id'}, 'direct_gallery_manifest': {'identity','observation'}, 'direct_gallery_image': {'identity','order'}, 'detail_next': set(), 'detail_save': {'operation_id','observation'}, 'candidate_failure': {'identity','stage','code'}, 'prepare_suggestions': {'source_artifact_id','viewed_source_sha256','category','anchor'}, 'record_suggestions': {'page_url','prefix','visible_input','state','suggestions','screenshot'}, 'suggestions_unavailable': {'reason'}, 'seal_suggestions': {'profile'}, 'home_expansion_options': set(), 'reserve_captcha_attempt': {'stage','action_id'}, 'captcha_attempt_diagnostic': {'action_id','event'}, 'arm_home_verification': {'stage'}, 'visual_candidate_status': set(), 'submit_visual_verdict': {'submission_id','receipts','status','reason','category','match_level','features'}, 'page_blocked': {'code'}, 'window_blocked': {'code'}, 'gallery_advance': set(), 'binding_status': set(), 'seal_expansion': {'queries'}, 'prior_lease_status': {'request_id'}, 'plan': None, 'submit': None, 'submit_staged': {'observed_at'}, 'manifest': {'identity','manifest','screenshot'},
           'image_saved': {'identity','order'}, 'image': {'identity','file','screenshot','source','order'}, 'finish': set(),
           'reconcile_image': {'identity','artifact_id','order'}, 'reconcile_evidence': {'artifact_id'}}
_PAGE_DIAGNOSTIC = {
    'stage': {'search','pagination','detail','visual','gallery','binding','unknown'},
    'symptom': {'results_not_visible','search_input_missing','page_loading','page_error','access_blocked','captcha','login','tab_mismatch','extension_error','navigation_failed','computer_browser_enumeration_unavailable','unknown', *homepage_diagnostics.PAGE_REASONS},
    'page_type': {'search','detail','extension','other','unknown'},
    'tab_match': {'yes','no','unknown'},
}
_EXTENSION_DIAGNOSTIC = {
    'extension_stage': {'binding_tab','binding_session','binding_status','binding_anchor','binding_select','binding_confirm','binding_guard','binding_wait','binding_activate','binding_window','binding_task_tab','query_challenge','query_tab_get','query_page_extract','query_receipt','query_submit','collector_action','unknown'},
    'extension_code': {'anchor_control_not_ready','anchor_control_missing','anchor_pinned_missing','anchor_both_missing','term_protocol_mismatch','term_handoff_pending','home_page_binding_mismatch','home_content_unavailable','home_end_not_stable','home_finish_submit_unknown','home_finish_rejected','home_batch_unconfirmed','home_receipt_unconfirmed','home_tab_unavailable','home_capture_failed','home_capture_oversize','home_cards_changed','home_batch_submit_unknown','home_batch_rejected','session_timeout','status_timeout','select_timeout','anchor_recovery_timeout','anchor_recovery_unavailable','anchor_rebind_pending','anchor_select_pending','broker_identity_unavailable','window_timeout','tab_timeout','session_changed_reopen','task_tab_landing_timeout','guard_ack_timeout','guard_binding_changed','receipt_query_mismatch','receipt_page_url_mismatch','receipt_page_extract_error','content_receiver_missing','evidence_not_staged','visual_page_unverified','visual_photo_slot_invalid','visual_photo_receipt_invalid','visual_decision_conflict','visual_photo_unverified','visual_photo_mismatch','visual_detail_changed','visual_invalid_input','visual_not_pending','visual_unknown','error','type_error','other_error','unknown'},
}

def window_blocker_safe(supervisor, broker=None):
    """Permit a known pause only before any target tab has been observed."""
    if supervisor is None:
        return False
    broker = broker or supervisor.active_broker
    if not broker or broker.initial_tab is not None or broker.done or broker.conflict or broker.candidates:
        return False
    try:
        if broker.fence() is not True:
            return False
        anchor_guard = getattr(broker, 'anchor_guard_alive', None)
        if callable(anchor_guard) and anchor_guard():
            return False
    except Exception:
        return False
    if broker.window is None and broker.session is None:
        return True
    if type(broker.window) is not int or not broker.session:
        return False
    import time
    return time.monotonic() - broker.started >= 15

def close_for_window_blocker(supervisor):
    if supervisor is None:
        return None
    broker = supervisor.active_broker
    if not window_blocker_safe(supervisor, broker):
        return None
    # Join the broker before rechecking; late observations cannot cross this fence.
    supervisor.close()
    return broker if window_blocker_safe(supervisor, broker) else None


def gallery_wait_reason(record, code):
    """Retry Chrome once for a frozen ranking, then require an audited operator resume."""
    if (code != 'browser_unavailable' or record.get('state') != 'candidate_images_pending'
            or not (record.get('collector_plan') or {}).get('ranked_policy')
            or not (record.get('collector_pending') or {}).get('ledger_v1')):
        return code
    step = next_gallery_step(record)
    if not step or step['stage'] not in ('manifest', 'image'):
        return code
    marker = [step['identity'], step['stage'], step.get('order')]
    if record.get('ranked_browser_checkpoint') == marker:
        return 'ranked_browser_wait'
    record['ranked_browser_checkpoint'] = marker
    return 'ranked_browser_retry'


def public_gallery_step(step, mode):
    """Expose only the data required for the current browser operation."""
    if mode == 'legacy':
        return step
    stage = step['stage']
    if stage == 'manifest':
        url = 'gallery_url' if step.get('gallery_url') else 'detail_url'
        return dict(stage=stage, identity=step['identity'], **{url: step[url]},
                    **{key: step[key] for key in ('selected_variant', 'gallery_retry', 'export_prefix',
                                                  'primary_source', 'attempt_id') if key in step})
    if stage in ('image', 'reconcile_image'):
        return dict(stage=stage, identity=step['identity'], order=step['order'])
    if stage in ('import', 'reconcile_import'):
        return dict(stage=stage, identity=step['identity'])
    if stage in ('finish', 'complete'):
        return dict(stage=stage)
    if stage == 'paused':
        return dict(stage=stage, reason=step['reason'])
    raise ValueError('Unsupported gallery step')


def next_gallery_step(record):
    """Describe the next gallery operation using only committed host receipts."""
    state = record.get('state')
    if state == 'resolved':
        return {'stage': 'complete'}
    if state != 'candidate_images_pending':
        return None
    pending = record['collector_pending']
    uploads = pending.get('candidate_uploads', {})
    manifests = pending.get('gallery_manifests', {})
    from .research_result_candidates import gallery_candidates
    candidates=gallery_candidates(pending)
    primary=record.get('primary_imports',{})
    candidates.sort(key=lambda c:primary.get(c['platform']+':'+c['item_id'],{}).get('state')!='needs_detail')
    for candidate in candidates:
        identity = candidate['platform'] + ':' + candidate['item_id']
        if identity in pending.get('gallery_recoveries', {}):
            continue
        target = {'identity': identity, 'detail_url': candidate['url']}
        manifest = manifests.get(identity)
        if manifest is None:
            payload = record.get('context', {}).get('snapshot', {}).get('payload', {})
            if payload.get('collection_mode') == 'card-only-v1' and candidate.get('raw_url'):
                from .collector_import import _identity
                pid, canonical = _identity(candidate['raw_url'], candidate['platform'])
                if pid != candidate['item_id'] or canonical != candidate['url']:
                    raise ValueError('Card link does not identify the gallery candidate')
                target['detail_url'] = candidate['raw_url']
            if payload.get('collection_mode') == 'card-only-v1' and candidate['platform'] in ('mercado-libre-mx','shein-us'):
                # Keep the card's variant query, replacing only the search tracking fragment.
                target['gallery_url'] = target['detail_url'].partition('#')[0] + '#codex-gallery=' + candidate['item_id']
                prefix = 'shein' if candidate['platform']=='shein-us' else 'mercado'
                target['export_prefix'] = prefix + '-gallery-' + candidate['item_id'] + '-'
            return dict(target, stage='manifest')
        for order, source in enumerate(manifest['images']):
            upload = uploads.get(f'{identity}:{order}')
            if upload is None:
                return dict(target, stage='image', order=order, source=source)
            if upload.get('state') != 'confirmed':
                return dict(target, stage='reconcile_image', order=order)
        if pending.get('candidate_import_v1') is True:
            receipt=pending.get('candidate_imports',{}).get(identity)
            if receipt is None: return dict(target,stage='import')
            if receipt.get('state')!='confirmed': return dict(target,stage='reconcile_import')
            if type(receipt.get('library_id')) is not int or receipt['library_id']<1: raise ValueError('Invalid candidate import receipt')
    return {'stage': 'finish'}


def captcha_progress_checkpoint(db,record):
    """Fingerprint confirmed work, without using browser state or claimed stage."""
    plan=record.get('collector_plan') or {}
    digest=plan.get('digest')
    facts={'plan':digest}
    if record.get('state')=='candidate_images_pending':
        pending=record.get('collector_pending') or {}
        facts['manifests']=len(pending.get('gallery_manifests') or {})
        facts['confirmed_images']=sum(1 for row in (pending.get('candidate_uploads') or {}).values() if row.get('state')=='confirmed')
        facts['imports']=sum(1 for row in (pending.get('candidate_imports') or {}).values() if row.get('state')=='confirmed')
        facts['skips']=len(pending.get('gallery_skips') or [])
    if isinstance(digest,str) and digest:
        for table,column in (('query_cards','query_index'),('collector_details','detail_index')):
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                # Inherited/replayed receipts do not add progress for the same index.
                facts[table]=db.execute(f'SELECT count(DISTINCT {column}) FROM {table} WHERE plan_digest=?',(digest,)).fetchone()[0]
    return json.dumps(facts,sort_keys=True,separators=(',',':'))


def gallery_progress(record):
    if record.get('state') == 'prepared' and record.get('completed_homepage_gallery'):
        pending = record['completed_homepage_gallery']
        if not all_candidates(pending['result']):
            return None  # Empty prior round must not replace live search progress.
    elif record.get('state') == 'candidate_images_pending':
        pending = record['collector_pending']
    else:
        return None
    from .research_result_candidates import gallery_candidates
    if pending['result'].get('ranking_manifest'):
        rows=gallery_candidates(pending)
        skips=set()  # Replaced candidates are outside the active K slots.
    else:
        rows=all_candidates(pending['result'])
        skips={row['identity'] for row in pending.get('gallery_skips',[])}
    manifests=pending.get('gallery_manifests',{}); uploads=pending.get('candidate_uploads',{})
    completed=0
    for row in rows:
        identity=row['platform']+':'+row['item_id']; manifest=manifests.get(identity) or {}; images=manifest.get('images') or []
        gallery_done=identity not in skips and images and all(uploads.get(identity+':'+str(i),{}).get('state')=='confirmed' for i in range(len(images)))
        if identity in pending.get('gallery_recoveries', {}) and identity not in skips:
            completed += 1
            continue
        if gallery_done and (not pending.get('candidate_import_v1') or pending.get('candidate_imports',{}).get(identity,{}).get('state')=='confirmed'): completed+=1
    step=next_gallery_step(record) or {}; current=step.get('identity') or ''
    progress={'total':len(rows),'completed':completed,'skipped':len(skips),'current':current,
              'stage':step.get('stage') or 'finish','retry':min(len(pending.get('gallery_failures',{}).get(current,[])),1)}
    if pending.get('candidate_import_v1') is True:
        if pending.get('candidate_imports', {}).get(current, {}).get('attempts'):
            progress['retry'] = 1
        reasons={row['identity']:row['reason'] for row in pending.get('gallery_skips',[])}; items=[]
        for row in rows:
            identity=row['platform']+':'+row['item_id']; receipt=pending.get('candidate_imports',{}).get(identity) or {}
            state='skipped' if identity in skips else 'imported' if receipt.get('state')=='confirmed' else 'reconciling' if receipt.get('state')=='unknown' else 'processing' if identity==current else 'pending'
            if receipt.get('state') == 'deferred':
                state = 'deferred'
                reasons[identity] = receipt['reason']
            items.append({'identity':identity,'state':state,'library_id':receipt.get('library_id') if state=='imported' else None,'reason':reasons.get(identity,'')})
        progress['items']=items
    return progress


def gallery_save_path(directory, step):
    key = json.dumps([step['identity'], step['order'], step['source']], ensure_ascii=False).encode()
    suffix = Path(urlsplit(step['source']).path).suffix.lower()
    suffix = suffix if suffix in ('.png', '.jpg', '.jpeg', '.webp') else '.jpg'
    return Path(directory) / ('original-' + hashlib.sha256(key).hexdigest()[:24] + suffix)


def read_saved_original(path):
    # Do not follow a redirected filename or block on a special file.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or not 0 < info.st_size <= 8 * 1024 * 1024):
            raise ValueError('Invalid saved original')
        raw = stream.read(8 * 1024 * 1024 + 1)
        if len(raw) != info.st_size or os.fstat(fd).st_mtime_ns != info.st_mtime_ns:
            raise ValueError('Saved original changed during read')
        return raw


def _sort_context(db, scope, policy, terms, now):
    """Attest only an already issued round. Never advance or recover a search."""
    from .ranked_rounds import child, pool, WHERE
    data = pool.state(db, scope)
    if (not data.get('active_sort') or data['policy'] != policy or data.get('frozen')
            or 'tick' not in data or data.get('phase') != 'search'):
        return None
    elapsed = data['elapsed'] + max(0, now - data['tick'])
    if elapsed >= policy['budget'] + data.get('extension', 0):
        return None
    index, code, query = data['active_sort']
    if (index != data['term'] or not 0 <= index < len(terms) or terms[index]['text'] != query
            or code not in ('popular', 'rated') or code not in policy['sorts']):
        return None
    key = child(scope, code)
    rows = db.execute('SELECT term_id,query_index,start_batch,confirmed,reason FROM shein_term_runs'
                      + WHERE + " AND (reason IS NULL OR reason='pending_recovery')", key).fetchmany(2)
    if len(rows) != 1:
        return None
    token, issued, start, offset, reason = rows[0]
    if issued != index or reason or not 0 <= start <= offset or not re.fullmatch('[0-9a-f]{64}', token):
        return None
    prefix = db.execute('SELECT batch_index FROM shein_direct_search_reads_v1' + WHERE
                        + ' AND query_index=? ORDER BY batch_index', (*key, index)).fetchall()
    if len(prefix) != offset or any(row != (i,) for i, row in enumerate(prefix)):
        return None
    return dict(term_id=token, query_index=index, sort_code=code, offset=offset, lease_epoch=scope[2])


class ReturnBridge:
    def __init__(self, request_id, claim_loader, fence, handlers, write_guard=None):
        if not isinstance(request_id,str) or not _UUID.fullmatch(request_id): raise ValueError('Invalid request')
        self.request_id,self.claim_loader,self.fence,self.handlers = request_id,claim_loader,fence,dict(handlers)
        self._close = lambda: None
        self.write_guard = write_guard
        self.save_directory = None

    def close(self):
        self._close()

    def call(self, request_id, operation, data):
        if request_id != self.request_id or operation not in _FIELDS or operation not in self.handlers or not isinstance(data,dict):
            raise ValueError('Unauthorized operation')
        fields=_FIELDS[operation]
        visual_v2_fields={'submission_id','receipts','candidate_primary','secondary','styles','occasions','critical_conflict','features'}
        visual_v3_fields=visual_v2_fields-{'critical_conflict'}
        if operation == 'candidate_failure' and 'attempt_id' in data:
            if not isinstance(data['attempt_id'], str) or not re.fullmatch('[a-f0-9]{32}', data['attempt_id']):
                raise ValueError('Invalid gallery attempt')
            fields = fields | {'attempt_id'}
        if operation=='search_term_save' and data.get('reason')=='sort_unavailable':
            fields=fields|{'menu_labels'}
        if operation == 'search_term_save' and 'diagnostic' in data:
            fields = fields | {'diagnostic'}
        if fields is not None and set(data)!=fields and not (operation=='submit_visual_verdict' and set(data) in (visual_v2_fields,visual_v3_fields)) and not (operation=='page_blocked' and set(data)=={'code','diagnostic'}):
            raise ValueError('Invalid fields')
        if operation == 'window_blocked' and data.get('code') != 'window_registration_failed': raise ValueError('Invalid blocker')
        if operation == 'candidate_failure' and (data['stage'] not in ('detail','gallery','image') or data['code'] not in ('gallery_navigation_failed','gallery_not_available','product_not_available','gallery_image_failed')): raise ValueError('Invalid candidate failure')
        if operation == 'page_blocked' and data['code'] not in ('captcha_required', 'login_required', 'page_unreadable', 'browser_unavailable'):
            raise ValueError('Invalid page blocker')
        if operation == 'page_blocked' and 'diagnostic' in data:
            diag=data['diagnostic']
            if (not isinstance(diag,dict) or set(diag) not in (set(_PAGE_DIAGNOSTIC), set(_PAGE_DIAGNOSTIC)|set(_EXTENSION_DIAGNOSTIC))
                    or any(not isinstance(diag[k],str) or diag[k] not in choices for k,choices in _PAGE_DIAGNOSTIC.items())
                    or any(k in diag and (not isinstance(diag[k],str) or diag[k] not in choices) for k,choices in _EXTENSION_DIAGNOSTIC.items())):
                raise ValueError('Invalid page diagnostic')
            if diag['symptom'] in homepage_diagnostics.PAGE_REASONS and (
                    data['code'] != 'page_unreadable' or diag['stage'] != 'search'
                    or diag['page_type'] not in ('search', 'extension')):
                raise ValueError('Invalid search diagnostic')
        if 'artifact_id' in data and not (operation in ('reconcile_image', 'reconcile_evidence') and data['artifact_id'] is None) and (not isinstance(data['artifact_id'],str) or not data['artifact_id'].isdigit()):
            raise ValueError('Invalid artifact identifier')
        if operation=='prior_lease_status' and (not isinstance(data['request_id'],str) or not _UUID.fullmatch(data['request_id']) or data['request_id']==self.request_id):
            raise ValueError('Distinct prior request required')
        self.fence()
        claim=self.claim_loader()
        if not isinstance(claim,dict) or claim.get('task_type')!='research.bestseller': raise ValueError('Inactive research lease')
        payload=dict(data)
        for key in ('file','screenshot'):
            if key in payload and (type(payload[key]) is not bytes or not 0<len(payload[key])<=8*1024*1024):
                raise ValueError('Invalid image bytes')
        if operation in ('plan','submit') and len(json.dumps(data,ensure_ascii=False,allow_nan=False).encode()) > (65536 if operation=='plan' else 5*1024*1024):
            raise ValueError('Input too large')
        with tempfile.TemporaryDirectory(prefix='research-bridge-') as tmp:
            for key in ('file','screenshot'):
                if key in payload:
                    path=Path(tmp)/key
                    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                    with os.fdopen(fd,'wb') as f: f.write(payload[key])
                    payload[key]=str(path)
            if operation in ('submit','submit_staged','manifest','image','image_saved','finish') and self.write_guard is not None:
                self.write_guard()
            result=self.handlers[operation](claim,payload)
        if operation == 'page_blocked' and isinstance(result,dict) and result.get('action') == 'read_bound_tab':
            return {'accepted':False,'recovery':result}
        if operation in ('visual_batch_next','visual_batch_save','visual_candidate_status','submit_visual_verdict'):
            if not isinstance(result,dict): raise ValueError('Invalid visual response')
            return {'accepted':True,'visual':result}
        if operation in ('seal_suggestions','generate_search_terms'):
            if not isinstance(result,dict) or set(result)!={'queries'} or not isinstance(result['queries'],list) or not 1<=len(result['queries'])<=4:
                raise ValueError('Invalid suggestion selection')
            return {'accepted':True,'selection':result}
        if operation=='home_expansion_options':
            if not isinstance(result,dict) or set(result)!={'queries'} or not isinstance(result['queries'],list) or len(result['queries'])>3 or any(not isinstance(q,str) or not q.strip() for q in result['queries']):
                raise ValueError('Invalid expansion options')
            return {'accepted':True,'expansion':result}
        if operation=='reserve_captcha_attempt':
            if not isinstance(result,dict) or set(result)!={'attempt'} or type(result['attempt']) is not int or result['attempt'] not in (1,2,3):raise ValueError('Invalid verification reservation')
            return {'accepted':True,'captcha':result}
        if operation=='arm_home_verification':
            if not isinstance(result,dict) or set(result)!={'stage'} or result['stage'] not in ('search','detail','gallery'):raise ValueError('Invalid verification watch')
            return {'accepted':True,'watch':result}
        if operation=='candidate_failure':
            if not isinstance(result,dict) or result.get('decision') not in ('retry','skipped'): raise ValueError('Invalid candidate failure result')
            return {'accepted':True,'failure':result}
        if operation in ('search_next','search_save','search_term_save','search_term_pending','detail_next','detail_save'):
            return {'accepted': True, 'step': result}
        if operation == 'gallery_advance':
            return {'accepted':True, 'gallery':result}
        if operation=='binding_status':
            if not isinstance(result,dict): raise ValueError('Invalid binding status')
            return {'accepted':True,'binding':result}
        if operation=='prior_lease_status':
            if not isinstance(result,dict) or set(result)!={'inactive'} or type(result['inactive']) is not bool: raise ValueError('Invalid status')
            return {'accepted':True,'inactive':result['inactive']}
        if operation=='submit_staged' and result=={'complete':True}:
            return {'accepted':True,'complete':True}
        return {'accepted':True}


def v4_progress_terms(selection, queries):
    tiers = selection['search_tiers']
    if (queries != [row['text'] for row in tiers[:len(queries)]]
            or any(row.get('source') not in ('platform_suggestion', 'image_fallback')
                   for row in tiers[:len(queries)])):
        raise ValueError('Progress does not match sealed SHEIN queries')
    return [dict(text=row['text'], source=row['source']) for row in tiers[:len(queries)]]


def _auto_browser_handlers(handlers, store, request_id):
    # Pin one browser invocation to its initial phase and at most one item.
    # Derive closure from committed state, including when the response was lost.
    initial = store.inspect(request_id)
    gallery = initial['state'] == 'candidate_images_pending'
    first = next_gallery_step(initial) if gallery else None
    allowed = {'binding_status', 'direct_gallery_manifest', 'candidate_failure',
               'page_blocked', 'window_blocked', 'arm_home_verification', 'reserve_captcha_attempt',
               'captcha_attempt_diagnostic'}
    forbidden = {'gallery_advance', 'direct_gallery_image', 'direct_gallery_manifest',
                 'candidate_failure', 'manifest', 'image', 'image_saved', 'reconcile_image', 'finish'}

    def guard(operation, handler):
        def invoke(c, data):
            current = store.inspect(request_id)
            if current.get('retired'):
                raise ValueError('Retired browser request')
            if gallery:
                step = next_gallery_step(current)
                closed = (first.get('stage') != 'manifest' or not step or step.get('stage') != 'manifest'
                          or step['identity'] != first['identity']
                          or current['collector_plan'] != initial['collector_plan']
                          or current['collector_pending'].get('gallery_failure_intent'))
            else:
                closed = current['state'] == 'candidate_images_pending'
            if closed:
                if operation == 'binding_status':
                    return {'anchor_required':False, 'gallery_step':{'stage':'worker'}}
                raise ValueError('Browser handoff already committed')
            return handler(c, data)
        return invoke
    return {op:guard(op, handler) for op,handler in handlers.items()
            if (op in allowed if gallery else op not in forbidden)}


def build_bridge(request_id, client, store, journal, *, ledger_path_override=None, progress_only=False):
    import uuid
    attempt_id=uuid.uuid4().hex
    from .host_session import worker_records, fence
    from .collector_cli import bind_plan, import_evidence, reconcile_evidence
    from .candidate_image_upload import bind_gallery, send, finish, reconcile
    from .tab_receipt_store import TabReceiptStore
    from .tab_receipt_factory import build_native_broker
    from .tab_receipt_supervisor import NativeSupervisor,CardPageSupervisor,GallerySupervisor
    from .native_collector_host import trace_supervisor
    private = Path(__file__).resolve().parents[3] / '.local/optimization-codex-worker'
    ledger_path = Path(ledger_path_override) if ledger_path_override is not None else private / 'collector-bindings.sqlite'
    socket_path = private / 'collector-native.sock'
    supervisor = None
    last_progress = None
    def renew(expected=None): fence(client,journal,request_id,expected_claim=expected)
    def home_options(binding):
        options = {'sales_known_target':binding.get('collection_config',{}).get('sales_known_target',100)}
        if binding.get('search_group_digest'):
            options['verified_v5']=True
        if binding.get('collection_config',{}).get('homepage_rounds'):
            options['homepage_rounds'] = True
        if (binding.get('plan') or {}).get('strategy')=='shein-home-v1':
            options.update(platform='shein-us',threshold=binding['collection_config']['min_sold'])
        return options
    from .shein_four_groups import source_only, MissingSearchEvidence

    def require_legacy():
        if source_only(store.inspect(request_id)):
            raise ValueError('Platform suggestions disabled')

    def prepare_suggestions(c,data):
        require_legacy()
        from .home_suggestion_bootstrap import bind_bootstrap
        record=store.inspect(request_id)
        config=record.get('context',{}).get('snapshot',{}).get('payload',{}).get('collection_config',{})
        if not isinstance(config,dict) or config.get('strategy') not in ('card-home-v4','shein-home-v1'):
            raise ValueError('Homepage suggestion strategy required')
        bind_bootstrap(store,request_id,c,data['source_artifact_id'],data['viewed_source_sha256'],
                       data['category'],data['anchor'],fence=lambda:(renew() or True))
    def select_terms(c, data, *, direct):
        from contextlib import closing
        import sqlite3
        from .home_suggestion_bootstrap import generate_search_terms, seal_suggestion_plan
        from .home_suggestion_checkpoint import initialize

        def active():
            renew(c)
            return True

        try:
            if direct:
                selected = generate_search_terms(store, request_id, c, data, fence=active)
            else:
                require_legacy()
                with closing(sqlite3.connect(str(ledger_path))) as db, db:
                    initialize(db)
                    selected = seal_suggestion_plan(store, request_id, c, db, data['profile'], fence=active)
        except MissingSearchEvidence:
            renew(c)
            with store._db() as host_db:
                row = store._get(host_db, request_id)
                if (row.get('state') == 'prepared' and not row.get('collector_plan')
                        and not row.get('retired') and not row.get('suggestion_selection')):
                    row.update(state='waiting', reason='missing_search_evidence', resume_state='prepared')
                    store._put(host_db, row)
            raise
        return {'queries': selected}

    def suggestions_unavailable(c,data):
        require_legacy()
        from .home_suggestion_bootstrap import mark_suggestions_unavailable
        mark_suggestions_unavailable(store,request_id,c,data['reason'],fence=lambda:(renew() or True))
    def record_suggestions(c,data):
        require_legacy()
        from contextlib import closing
        import sqlite3
        from .home_suggestion_bootstrap import validate_bootstrap
        from .home_suggestion_checkpoint import initialize,reads
        from .home_suggestion_ingest import ingest
        record=store.inspect(request_id);draft=record.get('suggestion_bootstrap')
        if record.get('state')!='prepared' or record.get('retired') or not validate_bootstrap(draft,c,request_id):
            raise ValueError('Current suggestion bootstrap required')
        if data.get('state')=='blocked':raise ValueError('Blocked page evidence must not be stored as suggestions')
        raw=Path(data['screenshot']).read_bytes();sha=hashlib.sha256(raw).hexdigest()
        stored=Path(store._file(raw))
        body={k:v for k,v in data.items() if k!='screenshot'}
        with closing(sqlite3.connect(str(ledger_path))) as db,db:
            initialize(db)
            scope=(request_id,draft['digest'],c['lease_epoch'])
            previous=next((row for row in reads(db,scope) if row['prefix']==body.get('prefix')),None)
            stamp=previous['observed_at'] if previous and previous['evidence_sha256']==sha else datetime.now(timezone.utc).isoformat()
            ingest(db,scope,body,sha,stamp,platform='shein-us' if draft.get('version')=='shein-home-v1' else 'mercado-libre-mx',
                   fence=lambda:(renew() or True),verify=lambda digest:digest==sha and stored.is_file() and hashlib.sha256(stored.read_bytes()).hexdigest()==digest)
    def claim():
        rows=[r for r in worker_records(journal, active_only=True) if r.get('request_id')==request_id and not r.get('done')]
        if len(rows)!=1: raise ValueError('Active lease required')
        return rows[0]['claim']
    from .direct_collection_mode import is_direct_collection

    def ensure_supervisor():
        nonlocal supervisor
        if supervisor is not None or is_direct_collection(store.inspect(request_id)): return
        renew()
        current=claim()
        record=store.inspect(request_id)
        binding=record.get('collector_plan') or {}
        plan=binding.get('plan') or {}
        from .research_result_candidates import all_candidates
        direct_gallery = (record.get('state')=='candidate_images_pending' and getattr(client,'research_ledger_enabled',False) is True
                          and all_candidates(record.get('collector_pending',{}).get('result') or {'candidates':[]}))
        ledger=TabReceiptStore(str(ledger_path))
        staged=plan.get('strategy')=='staged-v1'
        visual=plan.get('strategy')=='visual-v2'
        card_v3=plan.get('strategy')=='card-visual-v3'
        card_home=plan.get('strategy') in ('card-home-v4','shein-home-v1')
        if card_home and not direct_gallery:
            ledger.card_home_state(request_id,binding['digest'],current['lease_epoch'],plan['queries'],lambda:(renew() or True),**home_options(binding))
            def read_home_page_state():
                state=ledger.card_home_state(request_id,binding['digest'],current['lease_epoch'],plan['queries'],lambda:(renew() or True),**home_options(binding))
                if state['next_page'] is None and not ledger.current_binding(request_id):return (state['anchor_index'],0)
                return state['next_page']
            from .home_page_state_cache import HomePageStateCache
            home_page_state=HomePageStateCache(read_home_page_state)
            def home_rebind_step():
                state=ledger.card_home_state(request_id,binding['digest'],current['lease_epoch'],plan['queries'],lambda:(renew() or True),**home_options(binding))
                return (state['anchor_index'],0)
            def home_retry(index,clear=False):
                import sqlite3
                from contextlib import closing
                from .home_retry_checkpoint import initialize,reserve_retry,clear_retry
                with closing(sqlite3.connect(str(ledger_path))) as db,db:
                    db.execute('BEGIN IMMEDIATE');initialize(db)
                    scope=(request_id,binding['digest'],current['lease_epoch'])
                    return (clear_retry if clear else reserve_retry)(db,scope,index,fence=lambda:(renew() or True))
            supervisor=CardPageSupervisor(lambda number,rebind=False,watch_only=False:build_native_broker(socket_path,ledger_path,request_id,number,store,client,journal,rebind=rebind,watch_only=watch_only,dedicated_required=True),home_page_state,
                diagnostic=lambda phase,code,exception:trace_supervisor(private/'collector-window-trace.jsonl',request_id,phase,code,exception),homepage=True,rebind_step=home_rebind_step,
                reserve_retry=lambda index:home_retry(index),clear_retry=lambda index:home_retry(index,clear=True))
            supervisor.start()
            return
        if card_v3 and not direct_gallery:
            ledger.card_v3_state(request_id,binding['digest'],current['lease_epoch'],plan['queries'],lambda:(renew() or True))
            def page_state():
                return ledger.card_v3_resume_step(request_id,binding['digest'],current['lease_epoch'],plan['queries'])
            supervisor=CardPageSupervisor(lambda number,rebind=False,watch_only=False:build_native_broker(socket_path,ledger_path,request_id,number,store,client,journal,rebind=rebind,watch_only=watch_only,dedicated_required=True),page_state,
                diagnostic=lambda phase,code,exception:trace_supervisor(private/'collector-window-trace.jsonl',request_id,phase,code,exception))
            supervisor.start()
            return
        def expansion_state():
            extra=ledger.sealed_queries(request_id,binding['digest'],current['lease_epoch'],lambda: (renew() or True))
            if not extra:return None
            queries=plan['queries']+extra
            index=ledger.next_query_index(request_id,binding['digest'],queries,current['lease_epoch'],staged=True)
            if index>=3 and ledger.budget_elapsed(request_id,binding['digest'],current['lease_epoch'],lambda: (renew() or True))>=3600:
                return index,index
            return len(queries),index
        def visual_state():
            queries=ledger.visual_v2_queries(request_id,binding['digest'],current['lease_epoch'],lambda: (renew() or True))
            if not queries:
                queries=ledger.seal_visual_v2_queries(request_id,binding['digest'],current['lease_epoch'],plan['queries'],lambda: (renew() or True))
            index=ledger.next_query_index(request_id,binding['digest'],queries,current['lease_epoch'],visual_v2=True)
            return len(queries),index
        if direct_gallery:
            supervisor=GallerySupervisor(lambda number,rebind=False,watch_only=True:build_native_broker(socket_path,ledger_path,request_id,number,store,client,journal,rebind=rebind,watch_only=watch_only,dedicated_required=True),diagnostic=lambda phase,code,exception: trace_supervisor(private/'collector-window-trace.jsonl',request_id,phase,code,exception))
            supervisor.start()
            return
        elif visual:
            index=visual_state()[1]
        elif staged:
            state=expansion_state()
            index=state[1] if state else ledger.next_query_index(request_id,binding.get('digest'),plan['queries'],current.get('lease_epoch'),staged=True)
        else:
            index=ledger.next_query_index(request_id,binding.get('digest'),plan['queries'],current.get('lease_epoch'))
        options={'max_queries':9} if visual else {}
        supervisor=NativeSupervisor(lambda number, rebind=False, watch_only=False: build_native_broker(socket_path,ledger_path,request_id,number,store,client,journal,rebind=rebind,watch_only=watch_only,dedicated_required=True),start_index=index,diagnostic=lambda phase,code,exception: trace_supervisor(private/'collector-window-trace.jsonl',request_id,phase,code,exception),expansion_state=(visual_state if visual else expansion_state if staged else None) if not direct_gallery else None,**options)
        supervisor.start()
    def drain_primaries(c,identity=None):
        from .primary_candidate import drain,enabled
        from .collector_cli import task_config
        from .visual_candidate import VisualCandidate
        record=store.inspect(request_id)
        binding=record.get('collector_plan') or {}
        plan=binding.get('plan') or {}
        if record.get('state')!='prepared' or not enabled(c,plan) or record['context']['snapshot']['payload'].get('collection_mode')=='card-only-v1':
            return {}
        if getattr(client,'research_ledger_enabled',False) is not True:
            raise ValueError('Primary imports require scoped research artifacts')
        review=VisualCandidate(ledger_path,(request_id,binding['digest'],c['lease_epoch']),plan,
                               task_config(record['context']['snapshot'],plan),c)
        return drain(review,store,client,renew,identity=identity)

    def submit(c,data, *, from_direct_ledger=False, reservation=None):
        # Caller must supply its actual observation timestamp in the evidence.
        if not from_direct_ledger and (supervisor is None or not supervisor.fresh_confirmation()):
            raise ValueError('Current browser session requires fresh verification')
        if set(data)!={'evidence','observed_at'} or not isinstance(data['observed_at'],str): raise ValueError('Observation time required')
        observed=datetime.fromisoformat(data['observed_at'].replace('Z','+00:00'))
        now=datetime.now(timezone.utc)
        if observed.utcoffset()!=timedelta(0) or not now-timedelta(hours=24)<=observed<=now: raise ValueError('Invalid observation time')
        receipts = TabReceiptStore(str(ledger_path))
        binding = store.inspect(request_id).get('collector_plan') or {}
        strategy=(binding.get('plan') or {}).get('strategy')
        if strategy not in ('visual-v2','card-visual-v3','card-home-v4','shein-home-v1'):
            receipts.require_checkpoint_evidence(request_id, binding.get('digest'), c['lease_epoch'], data['evidence'],staged=strategy=='staged-v1')
        if store.inspect(request_id).get('state')=='candidate_images_pending':
            raise ValueError('Research evidence is already archived for this request')
        if any(row['state']=='unknown' for row in drain_primaries(c).values()):
            raise ValueError('Primary imports require reconciliation')
        count=import_evidence(store,request_id,c,data['evidence'],observed.isoformat(),client,renew,tab_receipts=receipts, **({"reservation": reservation, "on_round_event": round_event} if reservation else {}))
        if count == 0 and getattr(client,'research_ledger_enabled',False) is True:
            require_live_guard()
            return finish_round(c)
        if count and getattr(client,'research_ledger_enabled',False) is True:
            after_reconcile()
        return count
    def finish_round(c):
        from .direct_collection_mode import worker_manages_gallery
        current = store.inspect(request_id)
        if worker_manages_gallery(current) and (current.get('collector_pending') or {}).get('candidate_import_v1'):
            raise ValueError('Worker owns finalization')
        if (store.inspect(request_id).get('collector_plan') or {}).get('search_group_digest'):
            poll_progress()
        return finish(store,request_id,c,lambda:renew(c),require_manifest=True,client=client)

    def plan(c,data):
        from .homepage_policy import HomepageUnavailable
        try:
            result=bind_plan(store,request_id,c,data)
        except HomepageUnavailable:
            renew(c)
            page_blocked(c,dict(code='homepage_profile_closed'))
            raise
        budget(store.inspect(request_id),c)
        ensure_supervisor()
        return result
    def submit_staged(c,data, *, reservation=None):
        import sqlite3
        from contextlib import closing
        from .direct_collection_mode import is_direct_collection
        record = store.inspect(request_id)
        if record.get('auto_round_version') and not reservation:
            raise ValueError('Worker owns round submission')
        if is_direct_collection(record):
            from .collector_cli import collector_id, task_config
            from .visual_candidate import VisualCandidate
            from .visual_v3_finalize import prepare_stage
            binding = record.get('collector_plan') or {}
            if (record.get('retired') or record.get('state') != 'prepared'
                    or binding.get('request_id') != request_id or binding.get('snapshot_id') != c['snapshot_id']):
                raise ValueError('Active direct collection plan required')
            plan = binding['plan']
            key = (request_id, binding['digest'], c['lease_epoch'])
            config = task_config(record['context']['snapshot'], plan)
            if binding.get('ranked_policy'):
                config=dict(config,ranked_policy=binding['ranked_policy'])
            review = VisualCandidate(ledger_path, key, plan, config, c)
            with closing(review.open()) as db:
                db.execute('BEGIN')
                evidence = prepare_stage(db, key, review.scope, plan, config, collector_id(request_id),
                                         data['observed_at'], lambda name, sha: review.photo(store.files, name, sha), direct=True)
            count=submit(c, dict(evidence=evidence, observed_at=data['observed_at']), from_direct_ledger=True, reservation=reservation)
            # An empty final round can seal the request inside submit. A subsequent
            # binding_status would then be rejected by the retired lease fence.
            if (binding.get('ranked_policy') or binding.get('search_group_digest')) and count==0 and store.inspect(request_id).get('state')=='resolved':
                return {'complete':True}
            return count
        with closing(sqlite3.connect(str(ledger_path))) as db:
            row=db.execute('SELECT body FROM staged_evidence WHERE request_id=? AND lease_epoch=?',(request_id,c['lease_epoch'])).fetchone()
        if not row: raise ValueError('No evidence staged for current lease')
        return submit(c,{'evidence':json.loads(row[0]),'observed_at':data['observed_at']})
    def seal_expansion(c,data):
        if (store.inspect(request_id).get('collector_plan') or {}).get('search_group_digest'):
            raise ValueError('V5 expansion forbidden')
        from .collector_progress import handle_progress
        broker=supervisor.active_broker if supervisor else None
        if not broker or not broker.watch_only or not supervisor.fresh_confirmation():
            raise ValueError('Current browser session requires fresh verification')
        event=expansion_progress_event(broker,request_id,data['queries'])
        return handle_progress(broker,event)
    def home_expansion_options(c,data):
        broker=supervisor.active_broker if supervisor else None
        if not broker or not broker.watch_only or not supervisor.fresh_confirmation() or not callable(getattr(broker,'home_expansion_candidates',None)):
            raise ValueError('Current homepage browser session required')
        record=store.inspect(request_id);binding=record.get('collector_plan') or {};plan=binding.get('plan') or {}
        if plan.get('strategy') not in ('card-home-v4','shein-home-v1'):raise ValueError('Homepage strategy required')
        state=TabReceiptStore(str(ledger_path)).card_home_state(request_id,binding['digest'],c['lease_epoch'],plan['queries'],lambda:(renew() or True),**home_options(binding))
        if state['next_page'] is not None or state['known_products']>=binding.get('collection_config',{}).get('sales_known_target',100) or len(state['queries'])>=9:
            raise ValueError('Expansion not needed or not ready')
        return {'queries':broker.home_expansion_candidates(state['queries'])[:min(3,9-len(state['queries']))]}
    def reserve_captcha_attempt(c,data):
        from contextlib import closing
        import sqlite3
        from .captcha_attempt_checkpoint import initialize,reserve_attempt,current_challenge,record_attempt_diagnostic
        record=store.inspect(request_id);config=record.get('context',{}).get('snapshot',{}).get('payload',{}).get('collection_config',{})
        if (record.get('retired') or record.get('state') not in ('prepared','candidate_images_pending')
                or not isinstance(config,dict) or config.get('strategy') not in ('card-home-v4','shein-home-v1')
                or data['stage'] not in ('suggestions','search','detail','visual','gallery')):
            raise ValueError('Active homepage verification required')
        task=(c['company_id'],c['id'],c['snapshot_id'])
        with closing(sqlite3.connect(str(ledger_path))) as db,db:
            db.execute('BEGIN IMMEDIATE');initialize(db)
            challenge=current_challenge(db,task,captcha_progress_checkpoint(db,record),fence=lambda:claim()==c)
            attempt=reserve_attempt(db,task,challenge,data['action_id'],fence=lambda:(renew() or True))
            record_attempt_diagnostic(db,task,challenge,data['action_id'],'attempt_reserved',fence=lambda:claim()==c,request_id=request_id,lease_epoch=c['lease_epoch'])
        return {'attempt':attempt}
    def captcha_attempt_diagnostic(c,data):
        from contextlib import closing
        import sqlite3
        from .captcha_attempt_checkpoint import initialize,record_attempt_diagnostic,mark_verified
        if data['event'] in ('attempt_reserved','action_not_started_unknown'):raise ValueError('Host-managed diagnostic')
        record=store.inspect(request_id);config=record.get('context',{}).get('snapshot',{}).get('payload',{}).get('collection_config',{})
        if (record.get('retired') or record.get('state') not in ('prepared','candidate_images_pending')
                or not isinstance(config,dict) or config.get('strategy') not in ('card-home-v4','shein-home-v1')):
            raise ValueError('Active homepage verification required')
        task=(c['company_id'],c['id'],c['snapshot_id'])
        with closing(sqlite3.connect(str(ledger_path))) as db,db:
            db.execute('BEGIN IMMEDIATE');initialize(db)
            rows=db.execute('SELECT challenge_id FROM captcha_attempt_reservations WHERE company_id=? AND task_id=? AND snapshot_id=? AND action_id=?',(*task,data['action_id'])).fetchall()
            if len(rows)!=1:raise ValueError('Unique reserved attempt required')
            challenge=rows[0][0]
            # ReturnBridge.call already fenced the request remotely; this is
            # diagnostic-only and must not hold the ledger lock across HTTP.
            record_attempt_diagnostic(db,task,challenge,data['action_id'],data['event'],fence=lambda:claim()==c,request_id=request_id,lease_epoch=c['lease_epoch'])
            if data['event']=='page_cleared':
                key=(*task,challenge,data['action_id'])
                if db.execute("SELECT 1 FROM captcha_attempt_diagnostics WHERE company_id=? AND task_id=? AND snapshot_id=? AND challenge_id=? AND action_id=? AND event='action_started'",key).fetchone():
                    mark_verified(db,task,fence=lambda:claim()==c,challenge=challenge)
        return {}
    def arm_home_verification(c,data):
        import sqlite3
        from contextlib import closing
        from .home_verification_watch import initialize,arm
        broker=supervisor.active_broker if supervisor else None
        stage=data['stage']
        if (stage not in ('search','detail','gallery') or not broker or broker.challenge.get('version') not in (5,6)
                or not broker.anchor_guard_alive() or broker.fence() is not True):raise ValueError('Current homepage browser required')
        if stage=='search':
            if not broker.query_verified or broker.watch_only:raise ValueError('Verified current search required')
            expected={'query':broker.challenge['query']}
        elif stage=='gallery':
            if not broker.watch_only or not broker.guard_alive(broker.session):raise ValueError('Verified current gallery required')
            record=store.inspect(request_id)
            step=next_gallery_step(record) or {}
            identity=step.get('identity')
            if not isinstance(identity,str) or not identity.startswith(broker.challenge['platform']+':'):
                raise ValueError('Current gallery candidate required')
            expected={'product_id':identity.split(':',1)[1]}
        else:
            from .collector_progress import handle_progress
            if not broker.watch_only or not broker.guard_alive(broker.session):raise ValueError('Verified current detail required')
            result=handle_progress(broker,dict(operation='next_candidate',request_id=request_id,window_id=broker.window,
                session_id=broker.session,tab_id=broker.tab,native_origin=broker.peer_origin if broker.challenge.get('version')==6 else broker.anchor_origin))
            candidate=result.get('candidate') or {};identity=candidate.get('identity')
            if result.get('stage') not in ('detail','visual') or not isinstance(identity,str) or not identity.startswith(broker.challenge['platform']+':'):
                raise ValueError('Verified current detail required')
            expected={'product_id':identity.split(':',1)[1]}
        if broker.challenge.get('version')==6:expected['platform']='shein-us'
        if stage=='gallery' and expected.get('platform')=='shein-us':
            from .home_resume_policy import shein_gallery_checkpoint
            expected['checkpoint']=shein_gallery_checkpoint(record,step)
        task=(c['company_id'],c['id'],c['snapshot_id'],c['lease_epoch'])
        browser={'tab_id':broker.tab,'window_id':broker.window,'session_id':broker.session}
        with closing(sqlite3.connect(str(ledger_path))) as db,db:
            db.execute('BEGIN IMMEDIATE');initialize(db);arm(db,request_id,task,stage,expected,browser,fence=lambda:(renew() or True),supersede=stage=='gallery')
        return {'stage':stage}
    def card_progress_report(c,current_record,item,card_state,queries,collection_stage,current_identity,snapshot=None):
        from .direct_collection_mode import uses_continuous_search
        plan=item['plan']
        card_home=plan.get('strategy') in ('card-home-v4','shein-home-v1')
        saved_groups=(sum(card_state['progress']['completed_pages']) if card_home else
                      sum(n is not None for n in card_state['progress']['selected_per_query']))
        cp=card_state['progress'];stage=(collection_stage or {}).get('stage')
        stage='finished' if stage=='finished' else 'visual' if stage in ('visual','detail') else 'search'
        keys=('known_products','completed_pages','selected_per_query','threshold_met','supplemental','excluded','visual_required','visual_done','visual_threshold_passed','visual_supplemental_passed')
        if plan.get('strategy')=='shein-home-v1':keys+=('reviews_met','reviews_below','reviews_unknown')
        progress=dict(stage=stage,queries=saved_groups,reviewed=cp['detail_count'],qualified=min(cp['visual_threshold_passed'],plan['result_limit']),target=plan['result_limit'],card_v3={k:cp[k] for k in keys})
        if card_home:
            selected=(current_record.get('suggestion_selection') or {}).get('queries')
            if (not isinstance(selected,list) or len(selected)!=(len(plan['queries']) if item.get('search_group_digest') else 3) or any(not isinstance(row,dict) for row in selected)
                    or [row.get('text') for row in selected]!=plan['queries']
                    or any(row.get('source') not in ('category_anchor','platform_suggestion','image_fallback') for row in selected)):
                raise ValueError('Original search sources required')
            progress['strategy']=plan['strategy']
            progress['end_reason']=card_state['end_reason']
            selection = current_record['suggestion_selection']
            if selection.get('search_term_version') == 5:
                from .shein_four_groups import verify_binding
                verify_binding(current_record,c)
                if queries!=plan['queries']:
                    raise ValueError('V5 search rows changed')
                progress['search_terms']=selected
            elif selection.get('search_term_version') == 4:
                from .home_suggestion_bootstrap import validate_v4_selection
                validate_v4_selection(selection, current_record, c)
                progress['search_terms'] = v4_progress_terms(selection, queries)
            else:
                progress['search_terms']=[{'text':row['text'],'source':row['source']} for row in selected]
                sources = {row['text']: row['source'] for row in (current_record.get('suggestion_selection') or {}).get('search_tiers',[])}
                progress['search_terms'] += [{'text':term,'source':sources.get(term,'platform_suggestion')} for term in queries[3:]]
            if current_record.get('context', {}).get('snapshot', {}).get('payload', {}).get('collection_mode') == 'card-only-v1':
                from contextlib import closing, nullcontext
                import sqlite3
                from .card_only import progress as card_filter_progress
                from .collector_cli import task_config
                config = task_config(current_record['context']['snapshot'], plan)
                reader = nullcontext(snapshot) if snapshot is not None else closing(sqlite3.connect(ledger_path.resolve().as_uri()+'?mode=ro',uri=True))
                with reader as db:
                    if snapshot is None:
                        db.execute('BEGIN')
                    scope = tuple(current_record.get('ranked_transfer',{}).get('source_scope') or (request_id,item['digest'],c['lease_epoch']))
                    if item.get('ranked_policy'):
                        from .ranked_pool import ranking_progress
                        stats = ranking_progress(db,scope)
                        progress['ranking_progress'] = stats
                        reviewed, passed = stats['evaluated_count'], stats['qualified_count']
                        progress.update(reviewed=reviewed, qualified=min(passed,stats['k']),
                                        end_reason=stats['stop_reason'])
                        if stats.get('selection_mode') == 'text_sales':
                            reviewed, passed = 0, 0
                        progress['card_filter'] = dict(seen=stats['unique_count'], numeric_passed=stats['unique_count'],
                                                       visual_reviewed=reviewed, visual_passed=passed)
                        progress['card_v3'].update(threshold_met=stats['unique_count'],visual_required=reviewed,
                            visual_done=reviewed,visual_threshold_passed=passed)
                    else:
                        progress['card_filter'] = card_filter_progress(db,scope,config)
                    if selection.get('search_term_version') == 5:
                        from .search_term_metrics import live_groups
                        progress['search_groups_v5'] = live_groups(
                            db,scope,selection,config,cp['completed_pages'],item.get('ranked_policy'),
                            bool(progress.get('end_reason')) or stage=='finished')
            gallery=gallery_progress(current_record)
            if gallery is not None: progress['gallery']=gallery
            if plan['strategy']=='shein-home-v1':
                import sqlite3
                from contextlib import closing, nullcontext
                from .collector_progress import shein_operator_progress
                from .visual_candidate import VisualCandidate
                scope=(request_id,item['digest'],c['lease_epoch'])
                try:
                    review=VisualCandidate(str(ledger_path),scope,plan,{},c)
                    connection=supervisor.operator_connection() if supervisor else 'browser'
                    reader=nullcontext(snapshot) if snapshot is not None else closing(sqlite3.connect(ledger_path.resolve().as_uri()+'?mode=ro',uri=True,timeout=0.25))
                    with reader as db:
                        if snapshot is None:db.execute('BEGIN')
                        progress['operator']=shein_operator_progress(db,scope,review.scope,current_record,
                            gallery['stage'] if gallery and current_record.get('state')=='candidate_images_pending' else (collection_stage or {}).get('stage',stage),
                            gallery['current'] if gallery else current_identity,connection)
                        if uses_continuous_search(current_record):
                            progress['queries']=len(progress['operator']['items'].get('search',{}))
                        if not gallery and not collection_stage:
                            effective_stage=progress['operator']['stage']
                            progress['stage']='visual' if effective_stage in ('detail','visual') else effective_stage
                except (sqlite3.Error, KeyError, ValueError, TypeError):
                    # A legacy or unreadable display checkpoint cannot block collection.
                    pass
        if item.get('search_group_digest') and item.get('ranked_policy',{}).get('sorts',['default'])!=['default']:
            from .search_term_metrics import sync_ranked_pages
            sync_ranked_pages(progress)
        return progress

    def publish_card_progress(c,progress):
        nonlocal last_progress
        if progress!=last_progress:
            try:
                client.research_progress(c,request_id,progress);last_progress=progress
            except Exception:
                pass

    def budget(record,c,waiting=False,*,preview=False):
        import sqlite3
        import time
        from contextlib import closing
        from .ranked_gallery import heartbeat
        item=record.get('collector_plan') or {}
        if not item.get('ranked_policy'):
            return False
        key=(request_id,item['digest'],c['lease_epoch'])
        if preview:
            with closing(sqlite3.connect(ledger_path.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
                return heartbeat(db,key,record.get('ranked_resume'),time.time(),fence=lambda:claim()==c,preview=True)
        with closing(sqlite3.connect(ledger_path,timeout=1)) as db,db:
            db.execute('BEGIN IMMEDIATE')
            from .ranked_pool import initialize
            initialize(db,key,item['ranked_policy'],fence=lambda:claim()==c)
            return heartbeat(db,key,record.get('ranked_resume'),time.time(),fence=lambda:claim()==c,waiting=waiting)

    def poll_progress():
        # Called serially with bridge commands. Never start a broker or renew a lease here.
        import sqlite3
        from contextlib import closing
        from .card_sales_v3_pipeline import progress as checkpoint_counts
        record=store.inspect(request_id)
        binding=record.get('collector_plan') or {}
        plan=binding.get('plan') or {}
        card_only = record.get('context', {}).get('snapshot', {}).get('payload', {}).get('collection_mode') == 'card-only-v1'
        if ((plan.get('strategy')!='shein-home-v1' and not card_only) or not binding.get('digest')
                or record.get('retired') or record.get('state') not in ('prepared','candidate_images_pending')):
            return
        c=claim()
        scope=tuple(record.get('ranked_transfer',{}).get('source_scope') or (request_id,binding['digest'],c['lease_epoch']))
        budget(record,c)
        with closing(sqlite3.connect(ledger_path.resolve().as_uri()+'?mode=ro',uri=True,timeout=0.25)) as db:
            db.execute('BEGIN')
            queries=[q for q, in db.execute('SELECT query FROM card_v3_queries WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY query_index',scope)]
            if (queries if binding.get('search_group_digest') else queries[:3])!=plan['queries']:
                return
            counts=checkpoint_counts(db,scope,homepage_only=True,platform=plan['platform'] if card_only else 'shein-us',threshold=binding['collection_config']['min_sold'],homepage_rounds=binding['collection_config'].get('homepage_rounds',False))
            from .home_collection_policy import end_reason
            state={'progress':counts,'end_reason':end_reason(db,scope)}
            report=card_progress_report(c,record,binding,state,queries,None,'',snapshot=db)
        publish_card_progress(c,report)

    def direct_search(c, data):
        step = search_step(c, data)
        if not progress_only and step.get('stage') == 'paused':
            from .domain import homepage_selection as hp
            policy = store.inspect(request_id)['collector_plan'].get('ranked_policy')
            if hp.enabled(policy):
                code = ('homepage_budget_exhausted' if step.get('reason') == 'ranked_budget_exhausted'
                        else step['reason'] if step.get('reason') in ('homepage_evidence_expired','homepage_pool_expired')
                        else 'homepage_no_eligible' if step.get('reason') == 'homepage_no_candidates'
                        else 'page_unreadable')
                page_blocked(c,dict(code=code))
        if progress_only or step.get('stage') != 'round_end':
            return step
        result = maybe_submit_round(c, step)
        if result.get('reason') in ('homepage_evidence_expired','homepage_pool_expired'):
            page_blocked(c,dict(code=result['reason']))
        return result

    def round_event(index, name):
        try:
            if bridge.on_round_event:
                bridge.on_round_event(index, name)
        except Exception:
            # A diagnostic sink cannot influence submission or replay.
            pass

    def maybe_submit_round(c, step):
        from .homepage_submit import submit_ready
        return submit_ready(store, store.inspect(request_id), c, step, client=client, ledger_path=ledger_path,
                            require_live_guard=require_live_guard, renew=renew, submit_staged=submit_staged,
                            round_event=round_event)

    def search_step(c, data):
        import sqlite3
        from contextlib import closing
        from .direct_collection_mode import is_direct_collection
        from .direct_collection_mode import uses_continuous_search
        from .direct_search import run_search
        from .home_suggestion_bootstrap import available_expansion
        from .domain import canonical_hash
        record = store.inspect(request_id)
        item = record.get('collector_plan') or {}
        if (not is_direct_collection(record) or record.get('state') != 'prepared' or record.get('retired')
                or item.get('plan', {}).get('strategy') not in ('shein-home-v1','card-home-v4')
                or item.get('snapshot_id') != c['snapshot_id'] or item.get('request_id') != request_id
                or item.get('company_id') != c['company_id'] or item.get('input_hash') != c['input_hash']
                or item.get('digest') != canonical_hash({k:v for k,v in item.items() if k!='digest'})):
            raise ValueError('Active direct search plan required')
        scope = (request_id,item['digest'],c['lease_epoch'])
        continuous = uses_continuous_search(record)
        selection = record.get('suggestion_selection') or {}
        if item.get('search_group_digest'):
            from .shein_four_groups import verify_binding
            verify_binding(record,c)
        if selection.get('search_term_version') == 4:
            from .home_suggestion_bootstrap import validate_v4_selection
            validate_v4_selection(selection, record, c)
            if item['plan']['queries'] != [r['text'] for r in selection['queries']]:
                raise ValueError('Search binding does not match sealed terms')
        with closing(sqlite3.connect(str(ledger_path))) as db:
            fence = lambda: claim()==c
            tiers = [r['text'] for r in (record.get('suggestion_selection') or {}).get('search_tiers', [])]
            if continuous:
                if data and 'term_id' not in data:
                    raise ValueError('Continuous search snapshot requires a term packet')
                from .direct_search import run_term
                config = dict(item['collection_config'],card_only=record['context']['snapshot']['payload'].get('collection_mode')=='card-only-v1')
                if item.get('search_group_digest'):
                    config['search_term_version']=5
                    from .shein_sort_context import MODE
                    if item.get('sort_protocol') == MODE:
                        config['marker_sort'] = True
                if record.get('auto_round_version') == 1:
                    config['auto_round'] = True
                if item.get('ranked_policy'):
                    config['ranked_policy']=item['ranked_policy']
                    if item['ranked_policy'].get('platform') == 'mercado-libre-mx':
                        from .mercado_homepage import verify_round
                        verify_round(record,c,dict(query_index=0))
                    if item['ranked_policy']['sorts']!=['default']:
                        from .ranked_rounds import run as run_term
                completed = record.get('completed_homepage_gallery')
                if config.get('homepage_rounds') and completed:
                    from .card_only import advance_homepage_round,known_ids
                    index = completed['homepage_round']['index']
                    with db:
                        db.execute('BEGIN IMMEDIATE')
                        current, = db.execute('SELECT max(query_index) FROM shein_search_rounds WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchone()
                        if current == index:
                            if not fence():
                                raise ValueError('Current homepage lease required')
                            from .domain import homepage_selection as hp
                            if hp.enabled(config.get('ranked_policy')):
                                from .homepage_gallery import close_page
                                close_page(db,scope,index,completed,fence=fence)
                            else:
                                advance_homepage_round(db,scope,tiers,config,index,len(known_ids(db,scope,config)),fence)
                            if not fence():
                                raise ValueError('Current homepage lease required')
                return run_term(db,scope,item['plan']['queries'],config,data or None,
                                fence,lambda raw: Path(store._file(raw)).name,tiers=tiers)
            if 'term_id' in data:
                raise ValueError('Snapshot does not support term packets')
            payload = (data['operation_id'],data['observation'],Path(data['screenshot']).read_bytes()) if data else None
            def expand(used):
                return [row['text'] for row in available_expansion(store,request_id,c,db,used,fence=fence)]
            return run_search(db,scope,item['plan']['queries'],item['collection_config'],payload,
                              fence,lambda raw: Path(store._file(raw)).name,expand,
                              tiers=tiers)

    def pending_term(c, data):
        return direct_search(c, dict(term_id=data['term_id'],first_batch=data['confirmed'],
                                     batches=[],reason='pending_recovery',final_count=data['confirmed']))

    def direct_step(c, data):
        import sqlite3
        from contextlib import closing
        from .direct_detail import process
        from .domain import canonical_hash
        record = store.inspect(request_id)
        snapshot = record.get('context', {}).get('snapshot', {})
        item = record.get('collector_plan') or {}
        if (snapshot.get('payload', {}).get('collection_mode')=='card-only-v1' or snapshot.get('payload', {}).get('detail_mode') != 'codex-v1'
                or record.get('state') != 'prepared' or record.get('retired')
                or item.get('plan', {}).get('strategy') != 'shein-home-v1'
                or item.get('snapshot_id') != c['snapshot_id'] or item.get('request_id') != request_id
                or item.get('company_id') != c['company_id'] or item.get('input_hash') != c['input_hash']
                or item.get('digest') != canonical_hash({k:v for k,v in item.items() if k!='digest'})):
            raise ValueError('Direct detail pilot requires a current SHEIN snapshot')
        with closing(sqlite3.connect(str(ledger_path))) as db:
            step = process(db, (request_id,item['digest'],c['lease_epoch']),
                           item['collection_config'], data or None, lambda: claim()==c)
        if step['stage']=='finished' and (record.get('suggestion_selection') or {}).get('search_tiers'):
            return direct_search(c,{})
        return step

    def active_sort_context(c, record):
        import sqlite3
        import time
        from contextlib import closing
        from .domain import canonical_hash
        item = record['collector_plan']
        policy = item.get('ranked_policy') or {}
        if (policy.get('platform') != 'shein-us' or record.get('retired')
                or record.get('state') != 'prepared' or item.get('request_id') != request_id
                or any(item.get(k) != c[k] for k in ('snapshot_id', 'company_id', 'input_hash'))
                or item.get('digest') != canonical_hash({k:v for k,v in item.items() if k != 'digest'})
                or not ledger_path.is_file()):
            return None
        scope = (request_id, item['digest'], c['lease_epoch'])
        terms = (record.get('suggestion_selection') or {}).get('search_tiers', [])
        renew(c)
        with closing(sqlite3.connect(ledger_path.resolve().as_uri()+'?mode=ro', uri=True, timeout=1)) as db:
            db.execute('BEGIN')
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ranked_state'").fetchone():
                return None
            if not db.execute('SELECT 1 FROM ranked_state WHERE request=? AND plan=? AND epoch=?',scope).fetchone():
                return None
            context = _sort_context(db, scope, policy, terms, time.time())
        latest = store.inspect(request_id)
        if (context and claim() == c and latest.get('state') == 'prepared' and not latest.get('retired')
                and latest.get('collector_plan') == item):
            return context

    def binding_status(c,data):
        nonlocal last_progress
        current_record = store.inspect(request_id)
        from .direct_collection_mode import gallery_mode
        mode = gallery_mode(current_record)
        if mode != 'legacy' and (current_record.get('retired') or current_record.get('state') not in ('prepared','candidate_images_pending')):
            stage = 'complete' if current_record.get('state') == 'resolved' else 'paused'
            return dict(anchor_required=False, gallery_step=dict(stage=stage))
        if is_direct_collection(current_record) and current_record.get('state') == 'prepared':
            # The direct collector has no native broker or window anchor. Report
            # the request's durable step, including a prior accepted suggestion read.
            draft = current_record.get('suggestion_bootstrap')
            selection = current_record.get('suggestion_selection')
            status = {'anchor_required': False, 'gallery_step': None}
            if current_record.get('collector_plan'):
                status['next_operation'] = 'search_next'
                context = active_sort_context(c, current_record)
                if context:
                    status['sort_context'] = context
            elif selection:
                status.update(next_operation='plan', queries=selection['queries'])
                if selection.get('search_term_version')==5:
                    from .shein_four_groups import validate_v5_selection
                    validate_v5_selection(selection,current_record,c)
                    status['visual_profile']=selection['profile']
            elif source_only(current_record):
                status['next_operation'] = 'generate_search_terms'
            elif current_record.get('suggestion_unavailable'):
                status['next_operation'] = 'seal_suggestions'
            elif draft:
                status['next_operation'] = 'record_suggestions'
                if draft.get('digest') and ledger_path.is_file():
                    import sqlite3
                    from contextlib import closing
                    from .home_suggestion_checkpoint import reads
                    with closing(sqlite3.connect(ledger_path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
                        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='home_suggestion_reads'").fetchone():
                            if reads(db, (request_id, draft['digest'], c['lease_epoch'])):
                                status['next_operation'] = 'seal_suggestions'
            else:
                status['next_operation'] = 'prepare_suggestions'
            return status
        if is_direct_collection(current_record) and current_record.get('state') == 'candidate_images_pending':
            step=next_gallery_step(current_record)
            if current_record['collector_pending'].get('gallery_failure_intent'):
                return {'anchor_required':False, 'gallery_step':{'stage':'worker','identity':step['identity']}}
            if step and step.get('stage') in ('manifest','image','import') and budget(current_record,c,preview=mode != 'legacy'):
                page_blocked(c,dict(code='ranked_budget_exhausted'))
                return {'anchor_required':False,'gallery_step':{'stage':'paused','reason':'ranked_budget_exhausted'}}
            if step and step.get('stage')=='manifest' and current_record.get('collector_evidence'):
                from .direct_gallery import reviewed_target
                step['selected_variant'],step['primary_source']=reviewed_target(current_record,step['identity'])
                if step['identity'].startswith('shein-us:'):
                    failures=current_record['collector_pending'].get('gallery_failures',{})
                    step['gallery_retry']=bool(failures.get(step['identity']))
            from .gallery_executor import owns_step
            if mode in ('worker', 'worker_auto') and step['stage'] == 'manifest':
                from .research_result_candidates import gallery_attempt
                step['attempt_id'] = gallery_attempt(current_record, step)
                step['gallery_retry'] = bool(current_record['collector_pending'].get('gallery_failures', {}).get(step['identity']))
            if owns_step(current_record, step):
                status = {'stage':'worker'}
                if 'identity' in step:
                    status['identity'] = step['identity']
                return {'anchor_required':False, 'gallery_step':status}
            return {'anchor_required':False, 'gallery_step':public_gallery_step(step, mode)}
        item=current_record.get('collector_plan') or {}
        plan=item.get('plan') or {};queries=plan.get('queries')
        ledger=TabReceiptStore(str(ledger_path));binding=ledger.current_binding(request_id)
        staged=plan.get('strategy')=='staged-v1'
        visual=plan.get('strategy')=='visual-v2'
        card_v3=plan.get('strategy')=='card-visual-v3'
        card_home=plan.get('strategy') in ('card-home-v4','shein-home-v1')
        card_state=None
        if card_home and isinstance(queries,list) and (item.get('search_group_digest') or len(queries)==3):
            card_state=ledger.card_home_state(request_id,item['digest'],c['lease_epoch'],queries,lambda:(renew() or True),**home_options(item))
            queries=card_state['queries'];completed=sum(card_state['progress']['completed_pages'])
            card_state['resume_step']=card_state['next_page'] or ((card_state.get('anchor_index',len(queries)-1),0) if not binding else None)
            card_state['resume_url']=None
        elif card_v3 and isinstance(queries,list) and len(queries)==3:
            card_state=ledger.card_v3_state(request_id,item['digest'],c['lease_epoch'],queries,lambda:(renew() or True))
            queries=card_state['queries']
            completed=ledger.resume_index(request_id,item['digest'],queries,c['lease_epoch'],card_v3=True)
            card_state['resume_step']=ledger.card_v3_resume_step(request_id,item['digest'],c['lease_epoch'],plan['queries'])
            card_state['resume_url']=ledger.card_v3_resume_url(request_id,item['digest'],c['lease_epoch'],card_state['resume_step'])
        elif visual and isinstance(queries,list) and len(queries)==3:
            queries=ledger.visual_v2_queries(request_id,item['digest'],c['lease_epoch'],lambda: (renew() or True)) or queries
            completed=ledger.resume_index(request_id,item.get('digest'),queries,c.get('lease_epoch'),visual_v2=True)
        elif staged and isinstance(queries,list) and len(queries)==3:
            queries=queries+ledger.sealed_queries(request_id,item['digest'],c['lease_epoch'],lambda: (renew() or True))
            completed=ledger.resume_index(request_id,item.get('digest'),queries,c.get('lease_epoch'),staged=True)
        else:
            completed=ledger.resume_index(request_id,item.get('digest'),queries,c.get('lease_epoch')) if isinstance(queries,list) and len(queries)==3 else 0
        search_sealed=bool(card_state and plan.get('strategy')=='shein-home-v1' and card_state.get('end_reason')=='sales_target_reached')
        matches=bool(binding and (completed>0 or search_sealed) and binding.get('plan_digest')==item.get('digest'))
        selection=supervisor.window_selection_status() if supervisor else {'registered':False,'window_id':None,'observation_seconds_remaining':0}
        gallery_step = next_gallery_step(current_record)
        if (current_record.get('state')=='candidate_images_pending' and getattr(client,'research_ledger_enabled',False) is True
                and all_candidates(current_record.get('collector_pending',{}).get('result') or {'candidates':[]})):
            active = supervisor.active_broker if supervisor else None
            gallery = getattr(active,'gallery_binding',None)
            matches = bool(gallery and gallery.tab_matches(active) is True)
            binding = dict(tab_id=active.tab,window_id=active.window) if matches else None
        if gallery_step and gallery_step['stage'] == 'image' and bridge.save_directory:
            gallery_step['save_path'] = str(gallery_save_path(bridge.save_directory, gallery_step))
        collection_stage=None
        current_identity=''
        active=supervisor.active_broker if supervisor else None
        if (staged or visual or card_v3 or card_home) and active and active.watch_only and supervisor.fresh_confirmation():
            from .collector_progress import handle_progress, CollectorProgressError
            try:
                progress=handle_progress(active,dict(operation='next_candidate',request_id=request_id,
                    window_id=active.window,session_id=active.session,tab_id=active.tab,
                    native_origin=active.peer_origin if plan.get('strategy')=='shein-home-v1' else active.anchor_origin))
                current_identity=(progress.get('candidate') or {}).get('identity') or ''
                collection_stage={k:progress[k] for k in ('stage','action','reason','requires_expansion') if k in progress}
            except (CollectorProgressError, ValueError):
                pass
        if card_state:
            cp=card_state['progress']
            details={'saved':cp['detail_count'],'qualified':cp['threshold_met'],'supplemental':cp['supplemental']}
            saved_groups=sum(value is not None for value in cp['selected_per_query'])
        else:
            details=ledger.detail_status(request_id,item.get('digest'),c.get('lease_epoch'))
            saved_groups=(ledger.next_query_index(request_id,item.get('digest'),queries,c.get('lease_epoch'),visual_v2=True)
                      if visual else ledger.completed_card_index(request_id,item.get('digest'),c.get('lease_epoch'),**({'staged':True} if staged else {})))
        if staged or visual:
            stage=(collection_stage or {}).get('stage') or ('expanded' if staged and len(queries)>3 and saved_groups>=3 else 'search')
            progress=dict(stage=stage,queries=saved_groups,reviewed=details['saved'],qualified=details['qualified'],target=plan['result_limit'])
            if progress != last_progress:
                try:
                    client.research_progress(c,request_id,progress)
                    last_progress=progress
                except Exception:
                    pass # Display-only progress must not interrupt authenticated collection.
        elif card_state:
            publish_card_progress(c,card_progress_report(c,current_record,item,card_state,queries,collection_stage,current_identity))
        failure=getattr(supervisor,'failure_code',None) if supervisor else None
        return {'tab_id':binding.get('tab_id') if matches else None,'window_id':binding.get('window_id') if matches else None,
                'binding_matches_plan':matches,'completed_queries':completed,'queries':queries if isinstance(queries,list) else [],
                'window_selection':selection,
                'anchor_required':True,'anchor_active':bool(supervisor and supervisor.anchor_active() is True),
                'gallery_step': gallery_step,
                'details': details,
                'saved_query_groups': saved_groups,'card_v3':card_state,
                'guard_active':bool(supervisor and supervisor.fresh_confirmation()),'collection_stage':collection_stage,
                'failure_code':failure if failure=='browser_unavailable' else None}
    def after_reconcile():
        nonlocal supervisor
        if not callable(getattr(store,'inspect',None)): return
        current=store.inspect(request_id)
        if current.get('state') not in ('prepared','candidate_images_pending'): return
        pending=current.get('collector_pending') or {}
        uploads=pending.get('candidate_uploads') or {}
        if not isinstance(uploads,dict) or any(not isinstance(v,dict) or v.get('state')!='confirmed' for v in uploads.values()): return
        if supervisor is not None:
            supervisor.close()
            supervisor=None
        ensure_supervisor()
    def reconcile_original_evidence(c,d):
        result=reconcile_evidence(store,request_id,c,d['artifact_id'],client)
        after_reconcile()
        return result
    def reconcile_original_image(c,d):
        result=reconcile(store,request_id,c,d['identity'],d['artifact_id'],client,lambda:renew(c),order=d['order'])
        after_reconcile()
        return result
    def window_blocked(c, data):
        nonlocal supervisor
        current=store.inspect(request_id)
        if current.get('state') != 'prepared' or current.get('collector_pending') or current.get('collector_artifact_id'):
            raise ValueError('Existing research progress requires reconciliation')
        old_supervisor=supervisor
        try:
            broker=close_for_window_blocker(old_supervisor)
        finally:
            # Never retain a stopped broker as if it were active. A rejected
            # blocker preserves the request as unknown for reconciliation.
            if old_supervisor is not None and old_supervisor.stop.is_set():
                supervisor=None
        if broker is None or TabReceiptStore(str(ledger_path)).current_binding(request_id):
            raise ValueError('Window registration status changed; reconcile original request')
        with store._db() as db:
            record=store._get(db, request_id)
            if record.get('retired') or record.get('state') != 'prepared': raise ValueError('Request is not prepared')
            record.update(state='waiting', reason='window_registration_failed', resume_state='prepared')
            store._put(db, record)
    def image_saved(c, data):
        current = store.inspect(request_id)
        step = next_gallery_step(current)
        if (not bridge.save_directory or not step or step['stage'] != 'image'
                or type(data['order']) is not int or data['order'] != step['order'] or data['identity'] != step['identity']):
            raise ValueError('Original does not match the next gallery image')
        raw = read_saved_original(gallery_save_path(bridge.save_directory, step))
        manifest = current['collector_pending']['gallery_manifests'][step['identity']]
        screenshot = None
        if not manifest.get('gallery_evidence'):
            screenshot = manifest['screenshot_path']
            if hashlib.sha256(Path(screenshot).read_bytes()).hexdigest() != manifest['screenshot_sha256']:
                raise ValueError('Original gallery screenshot changed')
        with tempfile.TemporaryDirectory(prefix='research-original-') as directory:
            source_file = Path(directory) / 'image'
            source_file.write_bytes(raw)
            return send(store, request_id, c, step['identity'], source_file, screenshot, client, lambda: renew(c),
                        source=step['source'], order=step['order'])

    def page_blocked(c, data):
        diagnostic = data.get('diagnostic') or {}
        budget(store.inspect(request_id),c,waiting=True)
        target=None
        if (data['code'] in ('page_unreadable','browser_unavailable') and supervisor and
                diagnostic.get('symptom') == 'computer_browser_enumeration_unavailable'):
            target = supervisor.confirmed_task_target(request_id,c['lease_epoch'])
        if (data['code']=='page_unreadable' and supervisor and diagnostic.get('page_type')=='search'
                and diagnostic.get('stage') in ('detail','visual','binding')
                and diagnostic.get('symptom') in ('tab_mismatch','navigation_failed','results_not_visible')):
            target=supervisor.reread_landed_product(request_id,c['lease_epoch'])
        action=supervisor.direct_read_action() if target else None
        attempt_counts = None
        if data['code']=='captcha_required':
            import sqlite3
            from contextlib import closing
            from .captcha_attempt_checkpoint import initialize,finalize_unstarted_attempts,request_attempt_counts
            try:
                with closing(sqlite3.connect(str(ledger_path))) as ledger,ledger:
                    ledger.execute('BEGIN IMMEDIATE');initialize(ledger)
                    finalize_unstarted_attempts(ledger,(c['company_id'],c['id'],c['snapshot_id']),request_id,c['lease_epoch'],fence=lambda:claim()==c)
                    attempt_counts = request_attempt_counts(ledger,request_id,c['lease_epoch'])
            except (OSError,sqlite3.Error,KeyError,TypeError,ValueError):
                import logging
                logging.getLogger(__name__).warning('captcha_no_action_diagnostic_unavailable')
        with store._db() as db:
            record = store._get(db, request_id)
            state = record.get('state')
            if record.get('retired') or state not in ('prepared', 'candidate_images_pending'):
                raise ValueError('An active collection stage is required')
            if action:
                gallery=next_gallery_step(record) if state=='candidate_images_pending' else None
                step=[action,state,[gallery.get(key) for key in ('identity','stage','order')] if gallery else None]
                if record.get('bound_tab_reread_step')!=step:
                    record['bound_tab_reread_step']=step
                    store._put(db,record)
                    return dict(action='read_bound_tab',**target)
            pending = record.get('collector_pending') or {}
            if any(upload.get('state') != 'confirmed' for upload in pending.get('candidate_uploads', {}).values()):
                raise ValueError('Pending image receipt requires reconciliation')
            record.update(state='waiting', reason=gallery_wait_reason(record, data['code']), resume_state=state)
            record['page_block_diagnostic']={'timestamp':datetime.now(timezone.utc).isoformat(),
                'reported':data.get('diagnostic'), 'prior_state':state,
                'plan_bound':bool(record.get('collector_plan')), 'source':'host_report'}
            if data['code'] in ('page_unreadable', 'browser_unavailable') and record.get('collector_plan'):
                from .card_sales_v3_checkpoints import blocked_search_progress
                record['page_block_diagnostic']['last_search_page'] = blocked_search_progress(
                    ledger_path, request_id, c['lease_epoch'])
            if attempt_counts is not None:
                record['page_block_diagnostic']['verification_actions'] = attempt_counts
            store._put(db, record)

    def direct_gallery_context(c):
        from .direct_collection_mode import is_direct_collection
        from .domain import canonical_hash
        record = store.inspect(request_id)
        binding = record.get('collector_plan') or {}
        if (not is_direct_collection(record) or record.get('retired')
                or binding.get('request_id') != request_id
                or any(binding.get(k) != c[k] for k in ('company_id','input_hash','snapshot_id'))
                or binding.get('digest') != canonical_hash({k:v for k,v in binding.items() if k!='digest'})):
            raise ValueError('Current direct SHEIN collection required')
        return record, binding

    def direct_review(c):
        from .visual_candidate import VisualCandidate
        from .collector_cli import task_config
        record,binding = direct_gallery_context(c)
        if record.get('state') != 'prepared':
            raise ValueError('No active visual review')
        plan=binding['plan']
        review=VisualCandidate(ledger_path,(request_id,binding['digest'],c['lease_epoch']),plan,
                               task_config(record['context']['snapshot'],plan),c)
        return review

    def direct_visual_photo(c,d):
        from .direct_gallery import store_visual_photo
        if store.inspect(request_id)['context']['snapshot']['payload'].get('collection_mode')=='card-only-v1':
            raise ValueError('Visual evidence must come from the saved search card')
        store_visual_photo(direct_review(c),store,d,lambda:renew(c))

    def direct_visual_unavailable(c,d):
        from .direct_detail import queue_state
        from .shein_navigation_failure import record as record_failure
        from contextlib import closing
        review=direct_review(c)
        with closing(review.open()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            _,queue,details,eligible,done=queue_state(db,review.key,review.config)
            event=dict(stage='visual',identity=d['identity'],attempt_id=d['attempt_id'],
                       code='content_unavailable',duration_ms=0)
            config=dict(review.config,card_only=store.inspect(request_id)['context']['snapshot']['payload'].get('collection_mode')=='card-only-v1')
            record_failure(db,review.key,event,queue,details,eligible,done,config,review.scope)
            renew(c)

    def require_gallery_budget(c,record):
        if record.get('state')!='candidate_images_pending':
            raise ValueError('Active gallery required')
        if budget(record,c):
            budget(record,c,waiting=True)
            page_blocked(c,dict(code='ranked_budget_exhausted'))
            raise ValueError('Ranked gallery budget exhausted')

    def direct_gallery_manifest(c,d):
        from .direct_gallery import gallery_event, verify_reviewed_gallery
        from .candidate_image_upload import bind_gallery_v2
        record,_=direct_gallery_context(c)
        require_gallery_budget(c,record)
        step = next_gallery_step(record) or {}
        if (record['collector_pending'].get('gallery_failure_intent')
                or step.get('stage') != 'manifest' or step['identity'] != d['identity']):
            raise ValueError('Recheck the current gallery manifest')
        event=gallery_event(d['identity'],d['observation'])
        verify_reviewed_gallery(record,event)
        return bind_gallery_v2(store,request_id,c,event,lambda:renew(c))

    def direct_gallery_image(c,d):
        from .gallery_executor import owns_step, send_current_image
        record,_ = direct_gallery_context(c)
        require_gallery_budget(c,record)
        step = next_gallery_step(record) or {}
        if (step.get('stage') != 'image' or step['identity'] != d['identity'] or
                type(d['order']) is not int or step['order'] != d['order'] or owns_step(record,step)):
            raise ValueError('Recheck the current gallery step')
        return send_current_image(store, client, request_id, c, step, ledger_path,
                                  lambda: renew(c), lambda r: require_gallery_budget(c,r))

    def gallery_advance(c, data):
        import time
        from .gallery_executor import advance_gallery_step
        record, _ = direct_gallery_context(c)
        intent = record['collector_pending'].get('gallery_failure_intent')
        if intent:
            candidate_failure(c, intent)
            step = next_gallery_step(store.inspect(request_id))
            return {'stage': 'worker' if step['stage'] not in ('manifest','finish') else step['stage']}
        return advance_gallery_step(store, client, journal, request_id, deadline=time.monotonic()+60,
                                    claim=c, ledger=ledger_path, renew=lambda: renew(c),
                                    check_budget=lambda r: require_gallery_budget(c,r))

    def require_gallery_identity(data):
        record = store.inspect(request_id)
        if (record.get('state')=='candidate_images_pending' and (record.get('collector_pending') or {}).get('ledger_v1') is True
                and getattr(client,'research_ledger_enabled',False) is True):
            active = supervisor.active_broker if supervisor else None
            gallery = getattr(active,'gallery_binding',None)
            if not gallery or not gallery.ready(active) or gallery.confirmed[0] != data['identity']:
                raise ValueError('Current verified gallery candidate required')

    def manifest(c,d):
        require_gallery_budget(c,store.inspect(request_id))
        require_gallery_identity(d)
        return bind_gallery(store,request_id,c,d['identity'],d['manifest'],d['screenshot'],renew)

    def candidate_failure(c,d):
        from .research_result_candidates import record_candidate_failure, reserve_failure
        from .direct_collection_mode import is_direct_collection, worker_manages_gallery
        record=store.inspect(request_id)
        if is_direct_collection(record):
            direct_gallery_context(c)
            step=next_gallery_step(record) or {}
            if step.get('identity')!=d['identity'] or step.get('stage') not in ('manifest','image'):
                raise ValueError('Candidate failure outside the current gallery step')
        else:
            require_gallery_identity(d)
        pending = record['collector_pending']
        result = pending['result']
        reserved = worker_manages_gallery(record) or bool(pending.get('gallery_failure_intent'))
        if not pending.get('gallery_failure_intent'):
            require_gallery_budget(c,record)
        if reserved:
            if not d.get('attempt_id'):
                raise ValueError('Re-read current attempt')
            prior = reserve_failure(store, request_id, d)
            if prior:
                return {'decision':prior}
        elif 'attempt_id' in d:
            raise ValueError('Unexpected attempt')
        token = d['attempt_id'] if reserved else attempt_id
        if (result.get('ranking_manifest') or {}).get('proof_version') == 2:
            receipt = client.request('POST','/internal/meli-optimization/tasks/%s/homepage-failure' % c['id'],
                dict(lease_token=c['lease_token'],lease_epoch=c['lease_epoch'],request_id=request_id,
                     evidence=result['evidence'][0]['source'],failure=dict(identity=d['identity'],
                     stage=d['stage'],code=d['code'],attempt_id=token)))
            if receipt != dict(identity=d['identity'],attempt_id=token):
                raise ValueError('Unconfirmed gallery failure')
        if reserved:
            renew(c)
        return {'decision':record_candidate_failure(store,request_id,d['identity'],d['stage'],d['code'],token,reserved=reserved)}

    def image(c,d):
        require_gallery_budget(c,store.inspect(request_id))
        require_gallery_identity(d)
        return send(store,request_id,c,d['identity'],d['file'],d['screenshot'],client,lambda:renew(c),source=d['source'],order=d['order'])

    def batch(c,data):
        from .visual_batch import dispatch
        if not bridge.save_directory or not store.inspect(request_id)['collector_plan'].get('ranked_policy'):
            raise ValueError('Ranked visual unavailable')
        require_live_guard()
        result = dispatch(direct_review(c),store,bridge.save_directory,data,fence=lambda:claim()==c)
        if result.get('reason') in ('homepage_budget_exhausted','homepage_pool_expired'):
            page_blocked(c,dict(code=result['reason']))
        return result

    def visual(c, data):
        if store.inspect(request_id).get('collector_plan',{}).get('ranked_policy'):
            raise ValueError('Use ranked visual batch')
        from .collector_cli import task_config
        from .visual_candidate import InvalidCandidateVerdict,VisualCandidate
        record = store.inspect(request_id)
        binding = record.get('collector_plan') or {}
        plan = binding.get('plan') or {}
        if (record.get('state') != 'prepared' or record.get('retired') or
                not (plan.get('platform')=='mercado-libre-mx' or (plan.get('platform')=='shein-us' and plan.get('strategy')=='shein-home-v1'))):
            raise ValueError('Active supported candidate review required')
        key = (request_id,binding['digest'],c['lease_epoch'])
        review = VisualCandidate(ledger_path,key,plan,task_config(record['context']['snapshot'],plan),c)
        card_only = record['context']['snapshot']['payload'].get('collection_mode')=='card-only-v1'
        if card_only:
            review.config=dict(review.config,card_only=True)
        if data:
            if card_only or plan.get('strategy') != 'shein-home-v1':
                return review.submit(data,store,renew)
            def verify_page(identity,variant,sources):
                from .direct_collection_mode import is_direct_collection
                if is_direct_collection(record):
                    # verified_submission_page checks the current candidate, ordered file receipts and variant.
                    direct_gallery_context(c)
                    return True
                active = supervisor.active_broker if supervisor else None
                return bool(active and active.verify_visual_page(identity,variant,sources))
            try:
                verdict=review.submit(data,store,renew,verify_page=verify_page)
                if verdict.get('status')=='qualified':
                    drain_primaries(c,verdict['identity'])
                return verdict
            except InvalidCandidateVerdict as exc:
                from .collector_cli import validate_source
                validate_source(record,c,plan)
                try:
                    result = review.recover_invalid_shein_verdict(data,store,renew,verify_page=verify_page,reason=exc.reason)
                except ValueError as failure:
                    if str(failure) != 'Invalid card-v3 verdict':
                        raise
                    result = dict(decision='wait',code='visual_invalid_input')
                if result['decision']=='wait':
                    renew()
                    page_blocked(c,{'code':'page_unreadable','diagnostic':dict(stage='visual',symptom='extension_error',
                        tab_match='yes' if result.get('identity') else 'unknown',page_type='detail' if result.get('identity') else 'unknown',
                        extension_stage='collector_action',extension_code=result['code'])})
                return result
        if not bridge.save_directory:
            raise ValueError('Missing private image directory')
        drain_primaries(c)
        if card_only:
            review.stage_card_photo(store,lambda:renew(c))
        return review.status(store,bridge.save_directory)

    handlers={
        'direct_visual_unavailable':direct_visual_unavailable, 'direct_visual_photo':direct_visual_photo, 'direct_gallery_manifest':direct_gallery_manifest,
        'gallery_advance':gallery_advance, 'direct_gallery_image':direct_gallery_image, 'candidate_failure':candidate_failure,
        'prepare_suggestions':prepare_suggestions, 'record_suggestions':record_suggestions, 'suggestions_unavailable':suggestions_unavailable, 'seal_suggestions':lambda c,d:select_terms(c,d,direct=False),
        'generate_search_terms':lambda c,d:select_terms(c,d,direct=True), 'home_expansion_options':home_expansion_options, 'reserve_captcha_attempt':reserve_captcha_attempt, 'captcha_attempt_diagnostic':captcha_attempt_diagnostic, 'arm_home_verification':arm_home_verification, 'window_blocked':window_blocked, 'page_blocked': page_blocked,
        'binding_status':binding_status, 'search_next':direct_search,'search_save':direct_search,'search_term_save':direct_search,'search_term_pending':pending_term,'detail_next':direct_step, 'detail_save':direct_step,
        'seal_expansion':seal_expansion,
        'visual_batch_next':batch,'visual_batch_save':batch,
        'visual_candidate_status':visual,
        'submit_visual_verdict':visual,
        'prior_lease_status':lambda c,d: client.request('POST','/internal/meli-optimization/prior-research-lease',{'task_id':c['id'],'lease_token':c['lease_token'],'lease_epoch':c['lease_epoch'],'old_request_id':d['request_id']}),
        'plan': plan,
        'submit':submit,
        'submit_staged':submit_staged, 'image_saved':image_saved,
        'manifest':manifest,
        'image':image,
        'finish':lambda c,d: finish_round(c),
        'reconcile_evidence':reconcile_original_evidence,
        'reconcile_image':reconcile_original_image,
    }
    def legacy_gallery_write(handler):
        def run(c, data):
            from .direct_collection_mode import worker_manages_gallery
            if os.environ.get('OPTIMIZATION_SHEIN_GALLERY_MODE') in ('worker', 'worker_auto') and worker_manages_gallery(store.inspect(request_id)):
                raise ValueError('Worker owns gallery writes')
            return handler(c, data)
        return run

    for op in ('image', 'image_saved', 'manifest', 'reconcile_image'):
        handlers[op] = legacy_gallery_write(handlers[op])

    def guarded_search(handler):
        def run(c, data):
            from .shein_round_submit import auto_round_scope
            record = store.inspect(request_id)
            if (auto_round_scope() != 'v5' and record.get('auto_round_version')
                    and record.get('collector_plan',{}).get('ranked_policy',{}).get('platform') != 'mercado-libre-mx'):
                raise ValueError('Automatic round paused')
            return handler(c, data)
        return run

    for op in ('search_next', 'search_save', 'search_term_save', 'search_term_pending',
               'visual_candidate_status', 'submit_visual_verdict', 'visual_batch_next',
               'visual_batch_save', 'direct_visual_photo', 'direct_visual_unavailable'):
        handlers[op] = guarded_search(handlers[op])

    def require_live_guard():
        record = store.inspect(request_id)
        if is_direct_collection(record):
            from .domain import canonical_hash
            c = claim()
            renew(c)
            binding = record.get('collector_plan') or {}
            if (record.get('retired') or record.get('state') not in ('prepared','candidate_images_pending')
                    or binding.get('request_id') != request_id or binding.get('company_id') != c['company_id']
                    or binding.get('snapshot_id') != c['snapshot_id'] or binding.get('input_hash') != c['input_hash']
                    or binding.get('digest') != canonical_hash({k:v for k,v in binding.items() if k!='digest'})):
                raise ValueError('Current direct collection scope required')
        elif supervisor is None or not supervisor.fresh_confirmation():
            raise ValueError('Current browser session requires fresh verification')
        current=store.inspect(request_id)
        if current.get('state')=='collector_upload_unknown':
            raise ValueError('Evidence upload requires reconciliation')
        pending=current.get('collector_pending') or {}
        uploads=pending.get('candidate_uploads') or {}
        if not isinstance(uploads,dict) or any(not isinstance(v,dict) or v.get('state')=='unknown' for v in uploads.values()):
            raise ValueError('Image upload requires reconciliation')
    if not progress_only and os.environ.get('OPTIMIZATION_SHEIN_GALLERY_MODE') == 'worker_auto':
        from .direct_collection_mode import gallery_mode
        if gallery_mode(store.inspect(request_id)) == 'worker_auto':
            handlers = _auto_browser_handlers(handlers, store, request_id)
    bridge=ReturnBridge(request_id,claim,renew,handlers,write_guard=require_live_guard)
    bridge.on_round_event = None
    bridge.poll_progress=poll_progress
    if progress_only:
        return bridge
    bridge._close=lambda: supervisor.close() if supervisor is not None else None
    if getattr(client, 'research_ledger_enabled', False) is True:
        active_claim = claim()
        if active_claim['lease_epoch'] > 1 and store.inspect(request_id).get('ranked_transfer',{}).get('phase')=='applied':
            bridge.restored_plan = store.inspect(request_id)['collector_plan']
        elif active_claim['lease_epoch'] > 1:
            from .prepared_search_recovery import restore_search_checkpoint
            restored = restore_search_checkpoint(TabReceiptStore(str(ledger_path)), store,
                worker_records(journal), client, request_id, active_claim, renew)
            if restored:
                # A V5 checkpoint may contain only the selected search terms.
                recovered = store.inspect(request_id)
                if 'collector_plan' in recovered:
                    bridge.restored_plan = recovered['collector_plan']
                elif (recovered.get('suggestion_selection') or {}).get('search_term_version') != 5:
                    raise ValueError('Missing restored plan or V5 search terms')
        if active_claim.get('shein_collection_policy')=='primary-v1':
            drain_primaries(active_claim)
    if callable(getattr(store,'inspect',None)) and store.inspect(request_id).get('collector_plan'):
        ensure_supervisor()
    return bridge
