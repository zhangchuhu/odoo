"""Chrome native-messaging transport. The broker owns challenges and lease fencing.

Chrome supplies the extension origin; this boundary does not defend against a
malicious process running as the same macOS user. Never start the broker from here.
"""
import errno
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import stat
import struct
import sys
import time
import secrets
from contextlib import closing
from datetime import datetime, timezone

def trace_native(path, operation, stage, request_id=None, unused=None, *, code='ok', message='', transport_error=None, attempt_id=None, elapsed_ms=None):
    allowed={'broker_cycle','guard_open','gallery_binding_challenge','gallery_binding_confirm','gallery_download_next','gallery_download_saved','visual_photo_start','visual_photo_saved','gallery_capture','checkpoint_detail','collector_progress','collector_completion','next_candidate','query_cards_complete','stage_evidence','binding_status','anchor_challenge','anchor_confirm','anchor_guard_open','task_tab_challenge','task_tab_confirm','activation_challenge','activation_confirm'}
    if operation not in allowed or stage not in {'received','forwarded','failed','guard_response','guard_connect','guard_sent','guard_delivered','guard_delivery_failed','guard_input_closed','broker_received','broker_result','broker_processed'}: return
    checkpoint_codes = {'checkpoint_binding_invalid', 'checkpoint_identity_changed', 'checkpoint_anchor_pending', 'checkpoint_index_invalid', 'checkpoint_cards_missing',
                        'checkpoint_guard_pending', 'detail_index_invalid', 'detail_checkpoint_conflict',
                        'detail_validation_failed', 'checkpoint_size_exceeded', 'detail_phase_unavailable',
                        'gallery_capture_invalid','gallery_screenshot_invalid','gallery_candidate_invalid','gallery_image_invalid','gallery_evidence_invalid',
                        'gallery_download_mismatch','gallery_download_file_invalid','gallery_download_reconcile','gallery_binding_invalid','gallery_phase_invalid','gallery_manifest_conflict','gallery_capture_unavailable',
                        'activation_binding_invalid', 'detail_guard_pending', 'detail_candidate_unverified', 'guard_open_rejected',
                        'visual_photo_unavailable','visual_photo_binding_invalid','visual_photo_candidate_invalid',
                        'visual_photo_variant_invalid','visual_photo_conflict','visual_photo_download_invalid',
                        'gallery_download_filename_mismatch','host_verified_source','visual_photo_source_invalid',
                        'visual_photo_source_http','visual_photo_source_timeout','visual_photo_source_transport'}
    anchor_codes={'rejected_request_invalid','rejected_marker_changed','rejected_rebind_unverified',
                  'rejected_proof_invalid','rejected_challenge_mismatch','rejected_challenge_expired',
                  'rejected_lease_invalid','rejected_anchor_unverified','rejected_proof_rejected','rejected_unknown'}
    stage_codes={'stage_gallery_active','stage_request_invalid','stage_watch_not_ready','stage_request_changed',
                 'stage_window_changed','stage_session_changed','stage_lease_invalid','stage_guard_inactive',
                 'stage_evidence_invalid','stage_scope_missing','stage_photo_verifier_missing','stage_staged_conflict',
                 'stage_search_screenshot_mismatch','stage_detail_mismatch','stage_detail_identity_mismatch',
                 'stage_photo_receipt_missing','stage_photo_receipt_mismatch','stage_image_evidence_mismatch',
                 'stage_source_design_changed','stage_price_invalid','stage_validation_failed','stage_unknown'}
    stage_codes.update({'stage_detail_review_incomplete','stage_visual_review_incomplete','stage_candidates_not_frozen',
                        'stage_visual_source_missing','stage_visual_observation_missing','stage_visual_identity_mismatch',
                        'stage_visual_decision_mismatch','stage_shein_evidence_mismatch','stage_shein_qualification_mismatch'})
    if code not in checkpoint_codes | anchor_codes | stage_codes | {'ok','broker_unavailable','rejected','rebind_required','task_tab_reused','task_tab_pending'}:
        code = 'rejected'
    message = message[:200] if code in checkpoint_codes and isinstance(message, str) else ''
    if stage in ('failed','guard_delivery_failed') and code == 'broker_unavailable' and transport_error is not None:
        error_name = errno.errorcode.get(getattr(transport_error, 'errno', None))
        message = type(transport_error).__name__
        if error_name:
            message += f' ({error_name})'
        elif isinstance(transport_error, ValueError):
            reason = {'Broker disconnected':'broker_disconnected', 'Unsafe broker socket':'unsafe_broker_socket',
                      'Truncated frame':'truncated_frame', 'Invalid frame size':'invalid_frame_size',
                      'Invalid message':'invalid_message', 'Unknown operation':'unknown_operation',
                      'Native origin required':'native_origin_required', 'Unsafe configuration':'unsafe_configuration'}.get(str(transport_error))
            if reason: message += f' ({reason})'
    request_id=request_id if isinstance(request_id,str) and re.fullmatch(r'[A-Za-z0-9-]{1,80}',request_id) else None
    row={'timestamp':datetime.now(timezone.utc).isoformat(),'stage':('broker.' if stage.startswith('broker_') else 'native.')+stage.removeprefix('broker_'),'operation':operation,'request_id':request_id,'code':code,'message':message}
    if isinstance(attempt_id,str) and re.fullmatch(r'[a-f0-9]{16}',attempt_id):row['attempt_id']=attempt_id
    if type(elapsed_ms) is int and 0<=elapsed_ms<=3600000:row['elapsed_ms']=elapsed_ms
    try:
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_APPEND|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'a') as out: out.write(json.dumps(row,separators=(',',':'))+'\n')
    except OSError: pass

MAX_FRAME=1024*1024

def trace_supervisor(path, request_id, phase, code, exception_type=None):
    if phase != 'supervisor' or code not in {'started','broker_ready','broker_exception','broker_api_status'}: return
    status = exception_type if code == 'broker_api_status' and type(exception_type) is int and (exception_type == 0 or 100 <= exception_type <= 599) else None
    if code == 'broker_api_status' and status is None: return
    exception_type = exception_type if isinstance(exception_type,str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}',exception_type) else None
    row={'timestamp':datetime.now(timezone.utc).isoformat(),'stage':phase,'code':code,
         'request_id':request_id if isinstance(request_id,str) and re.fullmatch(r'[A-Za-z0-9-]{1,80}',request_id) else None,
         'exception_type':exception_type,'message':'Broker supervisor stopped after an exception' if code=='broker_exception' else ''}
    if status is not None: row['http_status'] = status
    try:
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_APPEND|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'a') as out: out.write(json.dumps(row,separators=(',',':'))+'\n')
    except OSError: pass

def validate_origin(origin, extension_id):
    ids=extension_id if isinstance(extension_id,list) else [extension_id]
    return bool(ids and len(ids)<=2 and all(isinstance(i,str) and re.fullmatch(r'[a-p]{32}',i) for i in ids) and len(set(ids))==len(ids) and origin in ['chrome-extension://'+i+'/' for i in ids])

def native_manifest(root, extension_id):
    root=Path(root)
    ids=extension_id if isinstance(extension_id,list) else [extension_id]
    if not root.is_absolute() or not ids or not validate_origin('chrome-extension://'+str(ids[0])+'/',ids):
        raise ValueError('Invalid extension identity')
    return {'name':'local.odoo.collector_binding', 'description':'Task-scoped collector binding',
            'path':str(root/'deploy/mercado/optimization_worker/native_collector_host.sh'),
            'type':'stdio','allowed_origins':['chrome-extension://'+i+'/' for i in ids]}

def read_message(stream):
    header=stream.read(4)
    if header == b'': return None
    if len(header)!=4: raise ValueError('Truncated frame')
    size=struct.unpack('=I',header)[0]
    if size<2 or size>MAX_FRAME: raise ValueError('Invalid frame size')
    payload=stream.read(size)
    if len(payload)!=size: raise ValueError('Truncated frame')
    value=json.loads(payload)
    if isinstance(value, dict) and value.get('operation') == 'gallery_capture' and size >= 900000:
        raise ValueError('Gallery capture frame too large')
    if not isinstance(value,dict): raise ValueError('Invalid message')
    return value

def write_message(stream, value):
    payload=json.dumps(value,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
    if len(payload)>MAX_FRAME: raise ValueError('Frame too large')
    stream.write(struct.pack('=I',len(payload))+payload);stream.flush()

def private_config(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        s=os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.getuid() or stat.S_IMODE(s.st_mode)!=0o600 or s.st_nlink!=1 or s.st_size>4096: raise ValueError('Unsafe configuration')
        with os.fdopen(fd) as f:
            fd=None
            return json.load(f)
    finally:
        if fd is not None: os.close(fd)

def forward(sock_path, value, *, origin=None):
    if value.get('operation') not in ('shein_sort_context','shein_sort_event','binding_status','poll','submit','watch','observe_tab','select_window','recover_receipt','stage_evidence','seal_expansion','gallery_binding_challenge','gallery_binding_confirm','gallery_download_next','gallery_download_saved','visual_photo_start','visual_photo_saved','gallery_capture','query_cards_complete','visual_v2_batch','visual_v2_finish','card_v3_page_challenge','card_v3_page_confirm','card_v3_batch','card_v3_page_finish','card_v3_progress','home_tab_missing','collector_progress','checkpoint_detail','candidate_navigation_failure','next_candidate','activation_challenge','activation_confirm','anchor_challenge','anchor_confirm','task_tab_challenge','task_tab_confirm','peer_challenge','peer_confirm'): raise ValueError('Unknown operation')
    if value.get('operation') in ('shein_sort_context','shein_sort_event','gallery_binding_challenge','gallery_binding_confirm','gallery_download_next','gallery_download_saved','visual_photo_start','visual_photo_saved','gallery_capture','visual_v2_batch','visual_v2_finish','card_v3_page_challenge','card_v3_page_confirm','card_v3_batch','card_v3_page_finish','card_v3_progress','home_tab_missing','collector_progress','checkpoint_detail','candidate_navigation_failure','next_candidate','seal_expansion','anchor_challenge','anchor_confirm','task_tab_challenge','task_tab_confirm','peer_challenge','peer_confirm') or (value.get('operation')=='query_cards_complete' and value.get('exhausted') is True):
        if not isinstance(origin,str) or 'native_origin' in value: raise ValueError('Native origin required')
        value=dict(value,native_origin=origin)
    s=os.lstat(sock_path)
    if not stat.S_ISSOCK(s.st_mode) or s.st_uid!=os.getuid() or stat.S_IMODE(s.st_mode)&0o077: raise ValueError('Unsafe broker socket')
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
        operation = value.get('operation')
        visual_source_fallback = operation == 'visual_photo_saved' and value.get('download_error') == 'gallery_download_filename_mismatch'
        timeout = 90 if operation in ('gallery_download_saved','gallery_download_next') else 18 if visual_source_fallback else 10
        client.settimeout(timeout)
        client.connect(str(sock_path))
        with client.makefile('rwb') as stream:
            write_message(stream,value)
            result=read_message(stream)
    if result is None: raise ValueError('Broker disconnected')
    return result

def forward_guard(sock_path, first, source, destination, *, trace_path=None):
    """Proxy one long-lived native port; EOF tears down the broker guard."""
    started=time.monotonic();attempt_id=secrets.token_hex(8)
    def trace(stage,*,code='ok',transport_error=None):
        if trace_path is not None:
            trace_native(trace_path,first.get('operation'),stage,first.get('request_id'),code=code,transport_error=transport_error,attempt_id=attempt_id,elapsed_ms=round((time.monotonic()-started)*1000))
    guard_path=Path(str(sock_path)+'.g')
    if os.path.lexists(guard_path):sock_path=guard_path
    s=os.lstat(sock_path)
    if not stat.S_ISSOCK(s.st_mode) or s.st_uid!=os.getuid() or stat.S_IMODE(s.st_mode)&0o077: raise ValueError('Unsafe broker socket')
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
        client.connect(str(sock_path))
        trace('guard_connect')
        with client.makefile('rwb') as stream:
            write_message(stream,first)
            trace('guard_sent')
            response=read_message(stream)
            if response is None: raise ValueError('Broker disconnected')
            trace('guard_response',code='ok' if response.get('ok') is True else 'rejected')
            try:write_message(destination,response)
            except OSError as exc:
                trace('guard_delivery_failed',code='broker_unavailable',transport_error=exc)
                raise
            trace('guard_delivered')
            if response.get('ok') is not True: return
            while (message:=read_message(source)) is not None:
                visual_proof = (first['operation']=='guard_open' and isinstance(message,dict)
                                and set(message)=={'operation','nonce','matched'} and message['operation']=='visual_page_checked'
                                and isinstance(message['nonce'],str) and re.fullmatch(r'[a-f0-9]{32}',message['nonce'])
                                and type(message['matched']) is bool)
                if not visual_proof and message != {'operation':'guard_ping'}: raise ValueError('Invalid guard message')
                write_message(stream,message)
                response=read_message(stream)
                if response is None: raise ValueError('Broker disconnected')
                write_message(destination,response)
                if response.get('ok') is not True: return
            trace('guard_input_closed')

def collector_completion(private, message, *, include_observer=False):
    """Read the persisted Odoo completion receipt after the live broker exits."""
    task = message.get('task_id')
    request = message.get('request_id')
    if (set(message) != {'operation', 'task_id', 'request_id'}
            or message['operation'] != 'collector_completion'
            or type(task) is not int or not 0 < task <= 2**53 - 1
            or not isinstance(request, str) or not re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', request)):
        return {'ok': False}
    result = dict(ok=True, complete=False, request_id=request, task_id=task)
    for name in ('research-scoped-worker.sqlite', 'research-worker.sqlite', f'research-task{task}-worker.sqlite'):
        path = private / name
        try:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600):
                continue
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=0.5)) as db:
                rows = db.execute("""SELECT json_extract(record,'$.outcome'),json_extract(record,'$.claim.lease_epoch'),
                           json_extract(record,'$.claim.snapshot_id'),json_extract(record,'$.claim.company_id')
                        FROM runs WHERE id GLOB ?
                    AND json_extract(record,'$.request_id') = ?
                    AND json_extract(record,'$.claim.id') = ?
                    AND json_extract(record,'$.claim.task_type') = 'research.bestseller'
                    AND json_extract(record,'$.done') = 1
                    AND json_extract(record,'$.outcome') IN ('succeeded','waiting') ORDER BY rowid DESC LIMIT 1""", (f'{task}:*', request, task))
                row = rows.fetchone()
                if row and row[0] == 'succeeded':
                    return dict(result, complete=True)
                if row and include_observer and name == 'research-scoped-worker.sqlite':
                    ledger = private / 'collector-bindings.sqlite'
                    meta = ledger.lstat()
                    if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or stat.S_IMODE(meta.st_mode) != 0o600:
                        continue
                    with closing(sqlite3.connect(ledger.as_uri()+'?mode=ro', uri=True, timeout=.5)) as watches:
                        watch = watches.execute("""SELECT event_id FROM home_verification_watch
                            WHERE request_id=? AND task_id=? AND lease_epoch=? AND snapshot_id=? AND company_id=?
                            AND status='armed' AND json_extract(expected,'$.platform')='shein-us'
                            AND created BETWEEN strftime('%s','now')-86400 AND strftime('%s','now')+1""",
                            (request, task, *row[1:])).fetchone()
                        if watch:
                            return dict(result, observer_event=watch[0])
        except (OSError, sqlite3.Error):
            continue
    return result


def verification_watch(private,message,*,origin,allowed_origin,allowed_platform=None):
    """Accept a trusted extension's readable-page signal for an existing wait."""
    from .home_verification_watch import armed_info,observe,initialize,arm,record_watch_diagnostic
    from .home_resume_policy import shein_gallery_checkpoint
    from .research_return_bridge import next_gallery_step
    base={'operation','request_id','tab_id','window_id','session_id'}
    op=message.get('operation') if isinstance(message,dict) else None
    fields=base if op in ('home_verification_info','home_verification_rearm_gallery') else base|{'page','event_id'} if op=='home_verification_observed' else base|{'event_id','code'} if op=='home_verification_diagnostic' else set()
    if (not fields or set(message)!=fields or not isinstance(origin,str) or origin!=allowed_origin
            or (op in ('home_verification_observed','home_verification_diagnostic') and (type(message.get('event_id')) is not int or message['event_id']<1))
            or not isinstance(message.get('request_id'),str) or not re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}',message['request_id'])):
        return {'ok':False}
    try:
        paths=[private/'collector-bindings.sqlite',private/'research-scoped-host.sqlite',private/'research-scoped-worker.sqlite']
        for path in paths:
            info=path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o600:return {'ok':False}
        binding={k:message[k] for k in ('tab_id','window_id','session_id')};request=message['request_id']
        with closing(sqlite3.connect(paths[0],timeout=.5)) as db,db:
            db.execute('BEGIN IMMEDIATE');initialize(db)
            if op=='home_verification_rearm_gallery':
                def waiting_scope():
                    with closing(sqlite3.connect(paths[1].as_uri()+'?mode=ro',uri=True,timeout=.5)) as host,closing(sqlite3.connect(paths[2].as_uri()+'?mode=ro',uri=True,timeout=.5)) as journal:
                        row=host.execute('SELECT record FROM requests WHERE id=?',(request,)).fetchone()
                        runs=[json.loads(r[0]) for r in journal.execute("SELECT record FROM runs WHERE json_extract(record,'$.request_id')=?",(request,))]
                    if not row or len(runs)!=1:return None
                    record=json.loads(row[0]);run=runs[0];claim=run.get('claim') or {}
                    if (record.get('request_id')!=request or record.get('task_type')!='research.bestseller' or record.get('state')!='waiting' or record.get('reason')!='captcha_required' or record.get('resume_state')!='candidate_images_pending' or run.get('done') is not True or run.get('outcome')!='waiting' or claim.get('task_type')!='research.bestseller'):return None
                    scope=tuple(claim.get(k) for k in ('company_id','id','snapshot_id','lease_epoch'))
                    step=next_gallery_step(dict(record,state='candidate_images_pending')) or {};identity=step.get('identity','')
                    if not isinstance(identity,str) or ':' not in identity:return None
                    platform,product=identity.split(':',1)
                    if platform not in ('shein-us','mercado-libre-mx') or not product or (allowed_platform and platform!=allowed_platform):return None
                    expected={'platform':platform,'product_id':product}
                    if platform=='shein-us':
                        expected['checkpoint']=shein_gallery_checkpoint(record,step)
                    return scope,expected
                snapshot=waiting_scope()
                if not snapshot:return {'ok':False}
                task,expected=snapshot
                arm(db,request,task,'gallery',expected,binding,fence=lambda:waiting_scope()==snapshot,supersede=True)
                watch=armed_info(db,request,binding)
                return {'ok':True,'stage':'gallery','expected':expected,'event_id':watch['event_id']}
            watch=armed_info(db,request,binding);task=watch['task']
            if allowed_platform and watch['expected'].get('platform','mercado-libre-mx')!=allowed_platform:return {'ok':False}
            def authorized():
                with closing(sqlite3.connect(paths[1].as_uri()+'?mode=ro',uri=True,timeout=.5)) as host,closing(sqlite3.connect(paths[2].as_uri()+'?mode=ro',uri=True,timeout=.5)) as journal:
                    row=host.execute('SELECT record FROM requests WHERE id=?',(request,)).fetchone()
                    runs=[json.loads(r[0]) for r in journal.execute("SELECT record FROM runs WHERE json_extract(record,'$.request_id')=?",(request,))]
                if not row or len(runs)!=1:return False
                record=json.loads(row[0]);run=runs[0];claim=run.get('claim') or {}
                matching=(record.get('request_id')==request and record.get('task_type')=='research.bestseller'
                          and tuple(claim.get(k) for k in ('company_id','id','snapshot_id','lease_epoch'))==task
                          and claim.get('task_type')=='research.bestseller')
                if op in ('home_verification_info','home_verification_diagnostic'):
                    return matching and (record.get('state') in ('prepared','candidate_images_pending') or (record.get('state')=='waiting' and record.get('reason')=='captcha_required'))
                if not (matching and record.get('state')=='waiting' and record.get('reason')=='captcha_required'
                        and run.get('done') is True and run.get('outcome')=='waiting'):
                    return False
                if watch['expected'].get('platform')=='shein-us' and record.get('resume_state')=='candidate_images_pending':
                    step=next_gallery_step(dict(record,state='candidate_images_pending')) or {}
                    return (watch['stage']=='gallery' and step.get('identity')=='shein-us:'+watch['expected']['product_id']
                            and watch['expected'].get('checkpoint')==shein_gallery_checkpoint(record,step))
                return True
            if not authorized():return {'ok':False}
            if op=='home_verification_info':return {'ok':True,'stage':watch['stage'],'expected':watch['expected'],'event_id':watch['event_id']}
            if op=='home_verification_diagnostic':
                record_watch_diagnostic(db,request,task,binding,message['event_id'],message['code'],authorize=authorized)
                return {'ok':True}
            observe(db,request,task,binding,message['page'],authorize=authorized,event_id=message['event_id'])
            return {'ok':True}
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error):return {'ok':False}

def main():
    private=Path(__file__).resolve().parents[3]/'.local/optimization-codex-worker'
    config=private_config(private/'collector-native.json')
    if len(sys.argv)<2 or not validate_origin(sys.argv[1],config.get('extension_ids',config.get('extension_id'))): raise ValueError('Unauthorized extension origin')
    while (value:=read_message(sys.stdin.buffer)) is not None:
        op=value.get('operation'); req=value.get('request_id'); trace=private/'collector-window-trace.jsonl'
        if op in ('shein_sort_context','shein_sort_event'):
            response = {'ok': False, 'reason': 'sort_context_unavailable'}
            if sys.argv[1] == 'chrome-extension://' + str(config.get('peer_extension_id')) + '/':
                try:
                    response = forward(private/'shein-sort.sock', value, origin=sys.argv[1])
                except (ValueError, OSError):
                    pass
            write_message(sys.stdout.buffer,response)
            continue
        if op in ('detail_tab_poll','detail_tab_ack'):
            from .detail_link_tabs import exchange
            authorized = sys.argv[1] == 'chrome-extension://' + str(config.get('anchor_extension_id')) + '/'
            write_message(sys.stdout.buffer,exchange(private,value) if authorized else {'ok':False})
            continue
        if op in ('detail_link_target','detail_link_receipt','detail_link_diagnostic'):
            from .detail_link_receipt import receive
            extension = sys.argv[1].split('/')[2]
            platform = {config.get('anchor_extension_id'):'mercado-libre-mx',
                        config.get('peer_extension_id'):'shein-us'}.get(extension)
            write_message(sys.stdout.buffer,receive(private,value,platform))
            continue
        if op in ('home_verification_info','home_verification_observed','home_verification_rearm_gallery','home_verification_diagnostic'):
            peer=sys.argv[1]=='chrome-extension://'+str(config.get('peer_extension_id'))+'/'
            anchor=config.get('peer_extension_id') if peer else config.get('anchor_extension_id')
            allowed='chrome-extension://'+anchor+'/' if isinstance(anchor,str) else None
            write_message(sys.stdout.buffer,verification_watch(private,value,origin=sys.argv[1],allowed_origin=allowed,allowed_platform='shein-us' if peer else 'mercado-libre-mx'))
            continue
        if op == 'collector_completion':
            completion = collector_completion(private, value, include_observer=(
                sys.argv[1] == "chrome-extension://" + str(config.get("peer_extension_id")) + "/"))
            write_message(sys.stdout.buffer, completion)
            if completion.get('complete') is True:
                trace_native(trace, op, 'forwarded', req)
            continue
        trace_native(trace,op,'received',req)
        if value.get('operation') in ('guard_open','anchor_guard_open'):
            if value['operation']=='anchor_guard_open':
                if 'native_origin' in value: raise ValueError('Invalid origin')
                value=dict(value,native_origin=sys.argv[1])
            try:
                forward_guard(private/'collector-native.sock',value,sys.stdin.buffer,sys.stdout.buffer,trace_path=trace)
                trace_native(trace,op,'forwarded',req)
            except (OSError,ValueError) as exc:
                trace_native(trace,op,'failed',req,code='broker_unavailable',transport_error=exc)
                raise
            return
        try:
            result=forward(private/'collector-native.sock',value,origin=sys.argv[1])
            delivered = result.get('ok') is True or isinstance(result.get('request_id'),str) or (op=='activation_challenge' and isinstance(result.get('challenge'),dict))
            trace_native(trace,op,'forwarded',req,code='ok' if delivered else result.get('error','rejected'), message=result.get('message',''))
        except (OSError,ValueError) as exc:
            trace_native(trace,op,'failed',req,code='broker_unavailable',transport_error=exc)
            result={'ok':False,'error':'broker_unavailable'}
        write_message(sys.stdout.buffer,result)
if __name__=='__main__':
    try: main()
    except (OSError,ValueError,TypeError,json.JSONDecodeError): sys.exit(1)
