"""Import contiguous extension manifests under the active search lease."""
import base64
import hashlib
import json
import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, quote, urlsplit

from .domain import canonical_hash
from .card_only import known_ids
from .tiered_search import WHERE, next_stage


def _shein_home(config):
    return config.get('full_homepage') and config.get('platform', 'shein-us') == 'shein-us'


def _checkpoint(observation, platform="shein-us"):
    y = observation.get('next_y')
    if type(y) is not int or not 0 < y <= 2**31-1:
        return None
    ids = tuple(str(row.get('product_id', '')) for row in observation.get('observations', []))
    pattern = r'MLMU?[0-9]{1,24}' if platform == 'mercado-libre-mx' else r'[0-9]{1,24}'
    if not ids or any(not re.fullmatch(pattern, product) for product in ids):
        return None
    return y, ids


def _checkpoints(db, scope, index, before=2**63-1, platform="shein-us"):
    rows = db.execute('SELECT obs_json FROM shein_direct_search_reads_v1'+WHERE+
                      ' AND query_index=? AND batch_index<? ORDER BY batch_index', (*scope,index,before))
    points = {}
    for (body,) in rows:
        observation = json.loads(body)
        if point := _checkpoint(observation, platform):
            points.setdefault(point, observation)
    return points


def _last_row(observation):
    rows = observation['observations']
    last_y = max(row['bbox'][1] for row in rows)
    return [str(row['product_id']) for row in rows if last_y - row['bbox'][1] <= 8][-8:]


_DIAGNOSTIC_CODES = {'sort_timeout','sort_wrong_page','sort_changed','sort_extension_upgrade_required',
                     'message_unavailable', 'unreadable', 'empty_viewport', 'viewport_changed',
                     'capture_failed', 'document_changed', 'scroll_failed', 'scroll_clamped',
                     'anchor_mismatch', 'duplicate_viewport', 'idle_timeout', 'query_mismatch',
                     'results_region_missing', 'card_link_or_image_missing', 'incomplete_card'}
_DIAGNOSTIC_NUMBERS = {'batch_index': 2**31-1, 'scroll_y': 2**31-1, 'next_y': 2**31-1, 'card_count': 100}
_DIAGNOSTIC_FLAGS = {'pagination_visible', 'last_card_visible'}


def _valid_diagnostic(diagnostic):
    return (isinstance(diagnostic, dict) and isinstance(diagnostic.get('code'), str)
            and diagnostic['code'] in _DIAGNOSTIC_CODES
            and set(diagnostic) <= {'code'} | _DIAGNOSTIC_NUMBERS.keys() | _DIAGNOSTIC_FLAGS
            and all(type(diagnostic[key]) is int and 0 <= diagnostic[key] <= limit
                    for key, limit in _DIAGNOSTIC_NUMBERS.items() if key in diagnostic)
            and all(type(diagnostic[key]) is bool for key in _DIAGNOSTIC_FLAGS if key in diagnostic))



def run_term(db, scope, initial, config, data, fence, store_photo, *, tiers):
    from .direct_search import _initialize
    from contextlib import nullcontext
    nested=config.get('sort_only')
    with nullcontext() if nested else db:
        if not nested:
            db.execute('BEGIN IMMEDIATE')
        if not fence() or not tiers:
            raise ValueError('Active tiered search lease required')
        _initialize(db, scope, initial, tiers, fence,v5=config.get('search_term_version')==5)
        db.execute('''CREATE TABLE IF NOT EXISTS shein_term_runs (
            request_id TEXT, plan_digest TEXT, lease_epoch INTEGER, term_id TEXT,
            query_index INTEGER, start_batch INTEGER, confirmed INTEGER, reason TEXT,
            PRIMARY KEY(request_id,plan_digest,lease_epoch,term_id))''')
        db.execute('''CREATE TABLE IF NOT EXISTS shein_term_packets (
            request_id TEXT, plan_digest TEXT, lease_epoch INTEGER, term_id TEXT,
            digest TEXT, response TEXT, PRIMARY KEY(request_id,plan_digest,lease_epoch,term_id,digest))''')
        replay = None
        if data is not None:
            if not isinstance(data,dict) or set(data)-{'diagnostic'}!={'term_id','reason','first_batch','final_count','batches'}:
                raise ValueError('Invalid manifest fields')
            if 'diagnostic' in data and (not config.get('full_homepage') or data['reason'] not in ('read_failure', 'timeout')
                                         or not _valid_diagnostic(data['diagnostic'])):
                raise ValueError('Invalid viewport diagnostic')
            if (not isinstance(data['batches'],list) or len(data['batches'])>256
                    or len(json.dumps(data,ensure_ascii=False).encode())>23*1024*1024):
                raise ValueError('Term packet too large')
            packet_hash = canonical_hash(data)
            term = data['term_id']
            key = (*scope, term)
            replay = db.execute('SELECT response FROM shein_term_packets'+WHERE+
                                ' AND term_id=? AND digest=?', (*key,packet_hash)).fetchone()
            if not replay:
                confirmed = _receive(db,scope,data,tiers,config,fence,store_photo)
        known = len(known_ids(db,scope,config))
        pending = db.execute("SELECT term_id,confirmed,query_index FROM shein_term_runs"+WHERE+
                             " AND reason='pending_recovery'",scope).fetchone()
        # A new poll must reconcile the original capture even after the soft cutoff.
        active = None
        if config.get('ranked_policy') and not pending and not config.get('sort_only'):
            active = db.execute('SELECT query_index FROM shein_term_runs'+WHERE+' AND reason IS NULL',scope).fetchone()
        step = (dict(stage='search',query_index=active[0]) if active else
                next_stage(db,scope,tiers,config,known,fence,require_manifest=True,pending=pending,
                           reconcile=(data is not None and not replay)))
        if pending:
            step.update(pending_term_id=pending[0],confirmed=pending[1])
        if step['stage'] == 'awaiting_term' and pending:
            step['pending_diagnostic'] = pending_batch_diagnostic(db, scope, pending[2])
        if step['stage'] == 'search':
            index = step['query_index']
            run = db.execute('SELECT term_id,start_batch,confirmed FROM shein_term_runs'+WHERE+
                             ' AND query_index=? AND reason IS NULL', (*scope,index)).fetchone()
            last = db.execute('SELECT batch_index,observed_url,obs_json FROM shein_direct_search_reads_v1'+WHERE+
                              ' AND query_index=? ORDER BY batch_index DESC LIMIT 1', (*scope,index)).fetchone()
            start = last[0]+1 if last else 0
            failed = db.execute("SELECT term_id,reason FROM shein_term_runs"+WHERE+
                                " AND query_index=? AND start_batch=? AND reason IN ('viewport_read_failure','viewport_timeout') ORDER BY rowid",
                                (*scope,index,start)).fetchall() if config.get('homepage_rounds') else []
            base_token = canonical_hash(['term',*scope,index,start])
            failures = failed
            if config.get("full_homepage"):
                failures = db.execute("SELECT term_id,reason FROM shein_term_runs"+WHERE+
                                      " AND query_index=? AND start_batch=? AND confirmed=?"
                                      " AND reason IN ('viewport_read_failure','viewport_timeout') ORDER BY rowid",
                                      (*scope,index,start,start)).fetchall()
                lease_tokens = {base_token, canonical_hash(['viewport-retry',base_token])}
                failures = [failure for failure in failures if failure[0] in lease_tokens]
                failed = failures
            if len(failures) >= 2:
                if (config.get('platform') == 'mercado-libre-mx' and config.get('homepage_rounds')
                        and not config.get('ranked_policy')):
                    db.execute('INSERT INTO card_v3_pages VALUES (?,?,?,?,?,?)',
                               (*scope,index,1,'mercado_partial'))
                    step = next_stage(db,scope,tiers,config,known,fence,require_manifest=True)
                else:
                    step = dict(stage='interrupted',term_id=failures[-1][0],confirmed=start,
                                reason=failures[-1][1].removeprefix('viewport_'))
            else:
                if not run:
                    token = canonical_hash(['viewport-retry',failed[0][0]]) if failed else base_token
                    db.execute('INSERT INTO shein_term_runs VALUES (?,?,?,?,?,?,?,NULL)',(*scope,token,index,start,start))
                    run = token,start,start
                token,start,position = run
                # Same-lease SHEIN continuations restore only the Worker-confirmed prefix.
                # The durable run start still bounds packet replay validation.
                if config.get('sort_only') and config.get('full_homepage') and config.get('platform')=='shein-us':
                    start = position
                query = tiers[index]
                step.update(protocol='continuous-v1',query=query,term_id=token,operation_id=token,start_batch=start,batch_index=position,
                            known_products=known,resume_url=last[1].split('#')[0] if last else None)
                automatic = config.get('worker_binding') and config.get('full_homepage') and config.get('sort_only')
                if not automatic:
                    step['fragment'] = '#codex-term='+token+'~'+quote(query,safe='').replace('~','%7E')+'~'+str(start)
                if config.get('full_homepage'):
                    checkpoint = dict(viewport=None, anchor=[], anchorY=None)
                    if start:
                        points = _checkpoints(db, scope, index, before=start, platform=config.get("platform","shein-us"))
                        if not points:
                            raise ValueError('Missing verified homepage checkpoint')
                        y, ids = next(reversed(points))
                        observation = points[y, ids]
                        checkpoint.update(viewport=y, anchor=_last_row(observation))
                        proof = observation.get('checkpoint')
                        scroll_y = proof.get('scroll_y') if isinstance(proof, dict) else None
                        if type(scroll_y) is int and 0 <= scroll_y < y:
                            checkpoint['anchorY'] = scroll_y
                        step['unique_viewports'] = len(points)
                    step['protocol'] = 'homepage-continuous-v1'
                    if automatic:
                        step['worker_checkpoint'] = checkpoint
                    else:
                        suffix = '~homepage'
                        if start:
                            suffix = f'~viewport={y}~homepage~anchor=' + ','.join(checkpoint['anchor'])
                            if checkpoint['anchorY'] is not None:
                                suffix += f'~at={scroll_y}'
                        step['fragment'] += suffix
                elif config.get('homepage_rounds'):
                    y = json.loads(last[2])['next_y'] if last else 0
                    step.update(protocol='homepage-batch-v1',fragment=step['fragment']+'~viewport='+str(y))
                elif index or start:
                    already_known = known_ids(db,scope,config,before=index,batch=start)
                    earlier_terms = known_ids(db,scope,config,before=index)
                    remaining = max(1,config['sales_known_target']-len(already_known-earlier_terms))
                    step['fragment'] += '~remaining='+str(remaining)+'~seen='+','.join(sorted(already_known))
        if data is not None:
            if replay:
                step['receipt'] = json.loads(replay[0])['receipt']
                if not fence():
                    raise ValueError('Search lease changed')
                return step
            step['receipt'] = dict(term_id=term,confirmed=data['final_count'],terminal=data['reason'] not in ('more','pending_recovery'))
            if confirmed != data['final_count']:
                step['receipt']['persisted_batch_count'] = confirmed
            if 'diagnostic' in data:
                step['receipt']['diagnostic'] = data['diagnostic']
            db.execute('INSERT INTO shein_term_packets VALUES (?,?,?,?,?,?)',(*key,packet_hash,json.dumps(step)))
        if not fence():
            raise ValueError('Search lease changed')
        if not nested and config.get('auto_round'):
            from .shein_round_submit import stamp_ready
            stamp_ready(db, scope, config, step)
        return step


def pending_batch_diagnostic(db, scope, query_index):
    """Count repeated ordered card sequences without loading thumbnail data."""
    rows = db.execute("""
        SELECT b.batch_index, json_extract(card.value, '$.product_id')
        FROM card_v3_batches AS b, json_each(b.body) AS card
        WHERE b.request_id=? AND b.plan_digest=? AND b.lease_epoch=? AND b.query_index=?
        ORDER BY b.batch_index, CAST(card.key AS INTEGER)
    """, (*scope, query_index))
    batches = {}
    for batch_index, product_id in rows:
        batches.setdefault(batch_index, []).append(product_id)
    unique = {tuple(products) for products in batches.values()}
    return dict(query_index=query_index, nonempty_batches=len(batches),
                repeated_batches=len(batches) - len(unique))


def _receive(db,scope,data,tiers,config,fence,store_photo):
    from .direct_search import _save
    term,first,final,reason,batches = (data[k] for k in ('term_id','first_batch','final_count','reason','batches'))
    key = (*scope,term)
    run = db.execute('SELECT query_index,start_batch,confirmed,reason FROM shein_term_runs'+WHERE+
                     ' AND term_id=?',key).fetchone()
    if not run or run[3] not in (None,'pending_recovery'):
        raise ValueError('Term expired or manifest conflict')
    index,start,confirmed,_ = run
    current, = db.execute('SELECT max(query_index) FROM shein_search_rounds'+WHERE,scope).fetchone()
    if current!=index:
        raise ValueError('Term is no longer active')
    if config.get('full_homepage'):
        if reason not in ('more','end','no_results','read_failure','timeout','pending_recovery'):
            raise ValueError('Expected complete homepage or explicit interruption')
        for batch in batches:
            url = batch.get('observation',{}).get('page_url','') if isinstance(batch,dict) else ''
            page = parse_qs(urlsplit(url).query)
            if any(v != '1' for k in ('page','page_num') for v in page.get(k,())):
                raise ValueError('Expected first search page')
    elif config.get('homepage_rounds'):
        if (reason not in ('batch_ready','end','no_results','read_failure','timeout','pending_recovery')
                or first != start or len(batches) != int(reason in ('batch_ready','end','no_results'))):
            raise ValueError('Expected a single homepage viewport or interruption')
        if batches:
            observation = batches[0].get('observation', {}) if isinstance(batches[0],dict) else {}
            y = observation.get('next_y') if isinstance(observation,dict) else None
            page = parse_qs(urlsplit(observation.get('page_url','')).query)
            if any(value != '1' for key in ('page','page_num') for value in page.get(key,())):
                raise ValueError('Expected first search page')
            if type(y) is not int or not 0 < y <= 2**31-1:
                raise ValueError('Missing viewport continuation position')
    elif reason == 'batch_ready':
        raise ValueError('Unexpected batch protocol')
    if reason=='pending_recovery' and (batches or final!=confirmed):
        raise ValueError('Pending position must match confirmed prefix')
    if (type(first) is not int or type(final) is not int or not isinstance(batches,list)
            or not start<=first<=confirmed or final!=first+len(batches) or final<confirmed
            or reason not in ('more','batch_ready','target','end','no_results','no_progress','read_failure','timeout','pending_recovery')
            or (reason in ('more','target') and final==start)):
        raise ValueError('Invalid term manifest or missing batch')
    platform = config.get('platform','shein-us')
    points = set(_checkpoints(db, scope, index, platform=platform)) if config.get('full_homepage') else set()
    seen_rows = {ids for _,ids in points}
    for pos,item in enumerate(batches,first):
        if (not isinstance(item,dict) or set(item)!={'observation','screenshot'}
                or not isinstance(item['observation'],dict) or not isinstance(item['screenshot'],str)):
            raise ValueError('Invalid term batch')
        obs=item['observation']
        if obs.get('operation_id')!=term:
            raise ValueError('Term observation mismatch')
        if len(item['screenshot'])>4*((8*1024*1024+2)//3):
            raise ValueError('Screenshot too large')
        raw=base64.b64decode(item['screenshot'],validate=True)
        if len(raw)>8*1024*1024:
            raise ValueError('Screenshot too large')
        sha=hashlib.sha256(raw).hexdigest()
        op=canonical_hash([*scope,index,pos])
        if pos<confirmed:
            stored=db.execute('SELECT operation_id,digest FROM shein_direct_search_reads_v1'+WHERE+
                              ' AND query_index=? AND batch_index=?',(*scope,index,pos)).fetchone()
            if not stored:
                raise ValueError('Missing confirmed read')
            op=stored[0]
        obs=dict(obs,operation_id=op)
        digest=canonical_hash([obs,sha])
        boundary = obs.get('end') is True or obs.get('no_results') is True
        if boundary and (pos!=final-1 or reason not in ('end','no_results')):
            raise ValueError('Unexpected term boundary')
        if pos<confirmed:
            if digest!=stored[1]:
                raise ValueError('Term batch replay conflict')
            continue
        if platform == 'mercado-libre-mx' and obs.get('end') is True:
            from .domain import homepage_selection as hp
            if hp.enabled(config.get('ranked_policy')):
                proof = obs.get('checkpoint')
                if (not isinstance(proof,dict) or proof.get('bottom_checks') != 2
                        or type(proof.get('scroll_y')) is not int or proof['scroll_y'] < 0
                        or type(proof.get('step')) is not int or proof['step'] <= 0):
                    raise ValueError('Mercado homepage bottom not confirmed')
        if _shein_home(config) and obs.get('end') is True:
            proof = obs.get('checkpoint')
            if (not isinstance(proof, dict) or proof.get('pagination_visible') is not True
                    or proof.get('last_card_visible') is not True):
                raise ValueError('Missing homepage pagination and last-card evidence')
        if config.get('full_homepage') and (point := _checkpoint(obs, platform)):
            if platform == 'mercado-libre-mx' and point[1] in seen_rows:
                if reason not in ('read_failure','timeout','end') or pos < confirmed:
                    raise ValueError('Mercado viewport did not advance')
                reason, final = 'read_failure', pos
                break
            seen_rows.add(point[1])
            if point in points:
                raise ValueError('Duplicate homepage viewport')
            points.add(point)
        _save(db,scope,dict(query=tiers[index],query_index=index,batch_index=pos,operation_id=op),
              obs,raw,sha,fence,store_photo,tiered=True,platform=config.get('platform','shein-us'))
        db.execute('INSERT INTO shein_direct_search_reads_v1 VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (*scope,op,digest,index,pos,obs['page_url'],json.dumps(obs,allow_nan=False),sha,
                    datetime.now(timezone.utc).isoformat()))
    if reason in ('end','no_results') and (not batches or batches[-1]['observation'].get(reason) is not True):
        raise ValueError('Missing search boundary evidence')
    seal = reason not in ('more','pending_recovery')
    if reason=='target':
        new_ids = known_ids(db,scope,config) - known_ids(db,scope,config,before=index)
        seal = len(new_ids)>=config['sales_known_target']
    if seal and not config.get('homepage_rounds') and reason not in ('end','no_results'):
        db.execute('INSERT INTO card_v3_pages VALUES (?,?,?,?,?,?)',(*scope,index,1,'shein_partial'))
        last=db.execute('SELECT observed_url,operation_id FROM shein_direct_search_reads_v1'+WHERE+
                        ' AND query_index=? ORDER BY batch_index DESC LIMIT 1',(*scope,index)).fetchone()
        if last:
            db.execute('INSERT INTO card_v3_page_evidence VALUES (?,?,?,?,?,?,?,?,?)',
                       (*scope,index,1,last[0],last[1][:32],json.dumps(dict(source='term_manifest',reason=reason)),1))
    stored_reason = run[3] if reason=='more' else reason
    if (config.get('homepage_rounds') or _shein_home(config)) and reason in ('read_failure','timeout'):
        # Legacy terminal failures sealed a partial page. A viewport failure never does.
        stored_reason = 'viewport_'+reason
    db.execute('UPDATE shein_term_runs SET confirmed=?,reason=?'+WHERE+' AND term_id=?',
               (final,stored_reason,*key))
    return final
