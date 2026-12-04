"""Import contiguous extension manifests under the active search lease."""
import base64
import hashlib
import json
from datetime import datetime, timezone
from urllib.parse import quote

from .domain import canonical_hash
from .card_only import known_ids
from .tiered_search import WHERE, next_stage


def run_term(db, scope, initial, config, data, fence, store_photo, *, tiers):
    from .direct_search import _initialize
    with db:
        db.execute('BEGIN IMMEDIATE')
        if not fence() or not tiers:
            raise ValueError('Active tiered search lease required')
        _initialize(db, scope, initial, tiers, fence)
        db.execute('''CREATE TABLE IF NOT EXISTS shein_term_runs (
            request_id TEXT, plan_digest TEXT, lease_epoch INTEGER, term_id TEXT,
            query_index INTEGER, start_batch INTEGER, confirmed INTEGER, reason TEXT,
            PRIMARY KEY(request_id,plan_digest,lease_epoch,term_id))''')
        db.execute('''CREATE TABLE IF NOT EXISTS shein_term_packets (
            request_id TEXT, plan_digest TEXT, lease_epoch INTEGER, term_id TEXT,
            digest TEXT, response TEXT, PRIMARY KEY(request_id,plan_digest,lease_epoch,term_id,digest))''')
        replay = None
        if data is not None:
            if not isinstance(data,dict) or set(data)!={'term_id','reason','first_batch','final_count','batches'}:
                raise ValueError('Invalid manifest fields')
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
        pending = db.execute("SELECT term_id,confirmed FROM shein_term_runs"+WHERE+
                             " AND reason='pending_recovery'",scope).fetchone()
        step = next_stage(db,scope,tiers,config,known,fence,require_manifest=True,pending=pending,
                          reconcile=(data is not None and not replay))
        if pending:
            step.update(pending_term_id=pending[0],confirmed=pending[1])
        if step['stage'] == 'search':
            index = step['query_index']
            run = db.execute('SELECT term_id,start_batch,confirmed FROM shein_term_runs'+WHERE+
                             ' AND query_index=? AND reason IS NULL', (*scope,index)).fetchone()
            last = db.execute('SELECT batch_index,observed_url FROM shein_direct_search_reads_v1'+WHERE+
                              ' AND query_index=? ORDER BY batch_index DESC LIMIT 1', (*scope,index)).fetchone()
            if not run:
                start = last[0]+1 if last else 0
                token = canonical_hash(['term',*scope,index,start])
                db.execute('INSERT INTO shein_term_runs VALUES (?,?,?,?,?,?,?,NULL)',(*scope,token,index,start,start))
                run = token,start,start
            token,start,position = run
            query = tiers[index]
            step.update(protocol='continuous-v1',query=query,term_id=token,operation_id=token,start_batch=start,batch_index=position,
                        known_products=known,resume_url=last[1].split('#')[0] if last else None,
                        fragment='#codex-term='+token+'~'+quote(query,safe='').replace('~','%7E')+'~'+str(start))
            if index or start:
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
            step['receipt'] = dict(term_id=term,confirmed=confirmed,terminal=data['reason'] not in ('more','pending_recovery'))
            db.execute('INSERT INTO shein_term_packets VALUES (?,?,?,?,?,?)',(*key,packet_hash,json.dumps(step)))
        if not fence():
            raise ValueError('Search lease changed')
        return step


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
    if reason=='pending_recovery' and (batches or final!=confirmed):
        raise ValueError('Pending position must match confirmed prefix')
    if (type(first) is not int or type(final) is not int or not isinstance(batches,list)
            or not start<=first<=confirmed or final!=first+len(batches) or final<confirmed
            or reason not in ('more','target','end','no_results','no_progress','read_failure','timeout','pending_recovery')
            or (reason in ('more','target') and final==start)):
        raise ValueError('Invalid term manifest or missing batch')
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
    if seal and reason not in ('end','no_results'):
        db.execute('INSERT INTO card_v3_pages VALUES (?,?,?,?,?,?)',(*scope,index,1,'shein_partial'))
        last=db.execute('SELECT observed_url,operation_id FROM shein_direct_search_reads_v1'+WHERE+
                        ' AND query_index=? ORDER BY batch_index DESC LIMIT 1',(*scope,index)).fetchone()
        if last:
            db.execute('INSERT INTO card_v3_page_evidence VALUES (?,?,?,?,?,?,?,?,?)',
                       (*scope,index,1,last[0],last[1][:32],json.dumps(dict(source='term_manifest',reason=reason)),1))
    db.execute('UPDATE shein_term_runs SET confirmed=?,reason=?'+WHERE+' AND term_id=?',
               (final,run[3] if reason=='more' else reason,*key))
    return final
