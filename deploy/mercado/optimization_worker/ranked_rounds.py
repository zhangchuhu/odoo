"""Independent continuous-homepage checkpoints for each sort, with a common keyword list."""
import base64
import hashlib
import json
import time

from . import ranked_pool as pool
from .card_only import WHERE
from .domain import canonical_hash, homepage_selection as hp

LABELS={'popular':'Most Popular','rated':'Top Rated','recommend':'Recommend'}


def child(scope,code):
    return scope[0],canonical_hash([scope[1],code]),scope[2]


def next_sort_round(db,scope,terms,*,fence):
    pool.guard(fence)
    data=pool.state(db,scope)
    index=data['term']
    done=dict(db.execute('SELECT sort,status FROM ranked_rounds WHERE pool=? AND term=?',(data['pool'],index)))
    for code in data['policy']['sorts']:
        if code not in done:
            return dict(query_index=index,sort_code=code,query=terms[index],sort_label=LABELS[code])
    return dict(stage='complete' if 'complete' in done.values() else 'paused',query_index=index)


def commit_sort_packet(db,scope,packet,*,fence):
    pool.guard(fence)
    data=pool.state(db,scope)
    token=packet['term_id']
    index,code,query=data['active_sort']
    key=child(scope,code)
    run=db.execute('SELECT query_index FROM shein_term_runs'+WHERE+' AND term_id=? AND (reason IS NULL OR reason=?)',
                   (*key,token,'pending_recovery')).fetchone()
    if run!=(index,):
        raise ValueError('Stale sort token')
    cleaned=[]
    refresh=None
    for pos,item in enumerate(packet['batches'],packet['first_batch']):
        proof=item.get('sort_proof')
        if not isinstance(proof,dict) or proof.get('refresh') not in ('initial','loaded','changed','replaced'):
            raise ValueError('SHEIN extension 0.5.0+ required')
        if refresh and refresh!=proof['refresh']:
            raise ValueError('Sort changed during capture')
        refresh=proof['refresh']
        sha=hashlib.sha256(base64.b64decode(item['screenshot'],validate=True)).hexdigest()
        if proof!=dict(sort_code=code,sort_label=LABELS[code],page=1,query=query,
                       round_id=token,screenshot_sha=sha,refresh=refresh):
            raise ValueError('Invalid sort or screenshot')
        coords=(data['pool'],index,code,pos)
        db.execute('INSERT OR IGNORE INTO ranked_packets VALUES (?,?,?,?,?,?)',
                   (*coords,json.dumps(proof),canonical_hash(proof)))
        if pool.checked(db.execute('SELECT proof,digest FROM ranked_packets WHERE pool=? AND term=? AND sort=? AND pos=?',
                                   coords).fetchone())!=proof:
            raise ValueError('Conflicting sort packet')
        cleaned.append({k:v for k,v in item.items() if k!='sort_proof'})
    pool.guard(fence)
    return dict(packet,batches=cleaned)


def run(db,scope,initial,config,data,fence,store_photo,*,tiers):
    from .direct_search import _initialize
    from .term_search import ack_fragment, run_term
    policy=config['ranked_policy']
    with db:
        db.execute('BEGIN IMMEDIATE')
        _initialize(db,scope,initial,tiers,fence,v5=config.get('search_term_version')==5)
        pool.initialize(db,scope,policy,fence=fence)
        db.execute('''CREATE TABLE IF NOT EXISTS ranked_packets(pool TEXT,term INTEGER,sort TEXT,pos INTEGER,
                   proof TEXT,digest TEXT,PRIMARY KEY(pool,term,sort,pos))''')
        db.execute('''CREATE TABLE IF NOT EXISTS ranked_rounds(pool TEXT,term INTEGER,sort TEXT,status TEXT,
                   elapsed REAL,PRIMARY KEY(pool,term,sort))''')
        db.execute('''CREATE TABLE IF NOT EXISTS ranked_replies(request TEXT,plan TEXT,epoch INTEGER,
                   digest TEXT,reply TEXT,PRIMARY KEY(request,plan,epoch,digest))''')
        db.execute('INSERT OR IGNORE INTO card_v3_meta VALUES (?,?,?,?)',(*scope,config['min_sold']))
        receipt=None
        ack=None
        if data:
            cache_key=(*scope,canonical_hash(data))
            cached=db.execute('SELECT reply FROM ranked_replies WHERE request=? AND plan=? AND epoch=? AND digest=?',cache_key).fetchone()
            if cached:
                return json.loads(cached[0])
        while True:
            saved=pool.tick(db,scope,time.time(),fence=fence)
            current=next_sort_round(db,scope,tiers,fence=fence)
            index=current['query_index']
            if hp.enabled(policy):
                if current.get('stage') == 'complete':
                    if data and not receipt:
                        raise ValueError('Unexpected sort packet')
                    from .homepage_pool import next_page_step
                    step = next_page_step(db, scope, saved, tiers, config, fence)
                    if step['stage'] == 'search':
                        continue
                    break
                if not saved.get('active_sort') and saved['elapsed'] >= policy['soft'] + saved.get('extension', 0):
                    step = dict(stage='paused', reason='ranked_budget_exhausted')
                    break
            if current.get('stage')=='paused':
                step=dict(stage='paused',reason='sorts_unavailable')
                break
            if ('stage' in current or saved.get('frozen') or
                    (not hp.enabled(policy) and saved['elapsed']>=policy.get('soft',1500) and (not data or receipt) and not saved.get('active_sort'))):
                if data and not receipt:
                    raise ValueError('Unexpected sort submission')
                step=pool.next_ranked(db,scope,tiers,config,index,0,fence,page='home_complete',pending=None)
                if step['stage']=='search':
                    continue
                break
            code=current['sort_code']
            key=child(scope,code)
            _initialize(db,key,initial,tiers,fence,v5=config.get('search_term_version')==5)
            db.execute('INSERT OR IGNORE INTO shein_search_rounds VALUES (?,?,?,?,0)',(*key,index))
            packet=None
            if data and not receipt:
                if saved.get('active_sort')!=[index,code,tiers[index]]:
                    raise ValueError('Wrong sort')
                if data.get('reason')=='sort_unavailable':
                    menu=data.get('menu_labels')
                    active=db.execute('SELECT term_id FROM shein_term_runs'+WHERE+
                        ' AND query_index=? AND reason IS NULL AND confirmed=0',(*key,index)).fetchone()
                    if (active!=(data['term_id'],) or data.get('batches')!=[] or data.get('first_batch')!=0
                            or data.get('final_count')!=0 or not isinstance(menu,list) or len(menu)>12
                            or not all(isinstance(s,str) and 0<len(s)<64 for s in menu)
                            or LABELS[code] in menu or not {'New Arrivals','Price Low to High','Price High to Low'}<=set(menu)):
                        raise ValueError('Confirmed sort menu required')
                    if hp.enabled(policy):
                        step = dict(stage='paused', reason='sorts_unavailable', sort_code=code)
                        break
                    db.execute("UPDATE shein_term_runs SET reason='sort_unavailable'"+WHERE+' AND term_id=?',(*key,active[0]))
                    db.execute('INSERT INTO ranked_rounds VALUES (?,?,?,?,?)',
                               (saved['pool'],index,code,'unavailable',saved['elapsed']-saved.pop('started')))
                    saved.pop('active_sort')
                    saved.setdefault('missing_sorts',[]).append([index,code,menu])
                    pool.put(db,scope,saved)
                    receipt=dict(term_id=active[0],confirmed=0,terminal=True)
                    continue
                packet=commit_sort_packet(db,scope,data,fence=fence)
            saved['active_sort']=[index,code,tiers[index]]
            saved.setdefault('started',saved['elapsed'])
            pool.put(db,scope,saved)
            step=run_term(db,key,initial,dict(config,sort_only=True),packet,fence,store_photo,tiers=tiers)
            if packet:
                receipt=step.pop('receipt')
                if (config.get('marker_sort') and receipt['terminal'] and
                        receipt['confirmed'] == receipt.get('persisted_batch_count', receipt['confirmed'])):
                    ack = ack_fragment(receipt['term_id'], receipt['confirmed'], tiers[index])
            if step['stage']=='sort_complete':
                if not hp.enabled(policy):
                    pool.collect_cards(db,scope,index,config,fence,code,key)
                db.execute('INSERT INTO ranked_rounds VALUES (?,?,?,?,?)',
                           (saved['pool'],index,code,'complete',saved['elapsed']-saved.pop('started')))
                saved.pop('active_sort')
                pool.put(db,scope,saved)
                continue
            step.update(current)
            if step['stage']=='search':
                step['fragment']+='~sort='+code
            break
        if receipt:
            step['receipt']=receipt
            if ack:
                step['ack_fragment'] = ack
            db.execute('INSERT INTO ranked_replies VALUES (?,?,?,?,?)',(*cache_key,json.dumps(step)))
        pool.guard(fence)
        if config.get('auto_round'):
            from .shein_round_submit import stamp_ready
            stamp_ready(db, scope, config, step)
        return step


def _archive_changed_page(db, saved, code, lineage, target, fence):
    """Retire only a copied, unsealed SHEIN page on a newly authorized lease."""
    index=saved['term']
    policy=saved['policy']
    if (not hp.enabled(policy) or not hp.global_pool.active(policy) or policy.get('platform')!='shein-us'
            or saved.get('phase')!='search' or saved.get('pool_digest') or saved.get('frozen')
            or (saved.get('active_sort') or [])[:2]!=[index,code]):
        return
    pool_id=saved['pool']
    archive=canonical_hash([pool_id,index,code,'changed_anchor'])
    # One replacement per sort. Never unseal a completed or exposed page.
    for table in ('ranked_rounds','ranked_exposures'):
        if db.execute('SELECT 1 FROM '+table+' WHERE pool=? AND term=? AND sort=?',
                      (pool_id,index,code)).fetchone():
            return
    if db.execute('SELECT 1 FROM ranked_packets WHERE pool=?',(archive,)).fetchone():
        return
    last=db.execute('SELECT batch_index,digest FROM shein_direct_search_reads_v1'+WHERE+
                    ' AND query_index=? ORDER BY batch_index DESC LIMIT 1',(*target,index)).fetchone()
    if not last or db.execute('SELECT 1 FROM card_v3_pages'+WHERE+' AND query_index=?',(*target,index)).fetchone():
        return
    if db.execute('SELECT 1 FROM shein_term_runs'+WHERE+
                  " AND query_index=? AND reason='pending_recovery'",(*target,index)).fetchone():
        return
    cursor=last[0]+1
    # A replay, a timeout, or an interruption with unsubmitted data cannot
    # establish that two separate reads failed on this exact checkpoint.
    failures=set()
    for scope in lineage:
        if not db.execute('SELECT 1 FROM shein_direct_search_reads_v1'+WHERE+
                          ' AND query_index=? AND batch_index=? AND digest=?',(*scope,index,*last)).fetchone():
            break
        rows=db.execute('''SELECT term_id,response FROM shein_term_runs
            JOIN shein_term_packets USING(request_id,plan_digest,lease_epoch,term_id)'''+WHERE+
            " AND query_index=? AND reason='viewport_read_failure' AND start_batch=? AND confirmed=?",
            (*scope,index,cursor,cursor))
        for token,body in rows:
            receipt=json.loads(body)['receipt']
            diagnostic=receipt.get('diagnostic') or {}
            if (receipt.get('term_id')==token and receipt.get('terminal') is True and
                    receipt.get('confirmed')==cursor and diagnostic.get('batch_index')==cursor and
                    diagnostic.get('code')=='anchor_mismatch'):
                failures.add(token)
        if len(failures)>=2:
            break
    if len(failures)<2:
        return
    pool.guard(fence)
    # Original reads, receipts and images stay under the retired requests.
    moved=db.execute('UPDATE ranked_packets SET pool=? WHERE pool=? AND term=? AND sort=?',
                     (archive,pool_id,index,code))
    if moved.rowcount!=cursor:
        raise ValueError('Incomplete SHEIN checkpoint archive')
    for table in ('card_v3_batches','card_v3_batch_evidence','shein_direct_search_reads_v1','shein_term_runs'):
        db.execute('DELETE FROM '+table+WHERE+' AND query_index=?',(*target,index))
    pool.guard(fence)


def restore_ranked_rounds(db,old_scope,new_scope,*,authorize,fence,verify_photo):
    from .card_sales_v3_recovery import restore_scope,validate_direct_reads
    if authorize() is not True:
        raise ValueError('Missing ranked restore authorization')
    saved=pool.state(db,old_scope)
    for code in saved['policy']['sorts']:
        if code=='default':
            continue
        source,target=child(old_scope,code),child(new_scope,code)
        if not db.execute('SELECT 1 FROM card_v3_queries'+WHERE,source).fetchone():
            continue
        # The caller checks expiry after restore and retires expired, unsubmitted pages.
        lineage=validate_direct_reads(db,source,verify_photo,
                                      fresh_from=saved['term']+1 if hp.enabled(saved['policy']) else 0)
        for i,pos,sha in db.execute('SELECT query_index,batch_index,screenshot_sha FROM shein_direct_search_reads_v1'+WHERE,source):
            proof=pool.checked(db.execute('SELECT proof,digest FROM ranked_packets WHERE pool=? AND term=? AND sort=? AND pos=?',
                                          (saved['pool'],i,code,pos)).fetchone())
            if proof['sort_code']!=code or proof['screenshot_sha']!=sha:
                raise ValueError('Changed ranked screenshot')
        restore_scope(db,source,target,saved['pool'],saved['pool'],authorize=authorize,fence=fence,direct=True)
        _archive_changed_page(db,saved,code,lineage,target,fence)
        db.execute("DELETE FROM shein_term_runs"+WHERE+" AND (reason IS NULL OR reason='pending_recovery')",target)
        db.execute('DELETE FROM shein_term_packets'+WHERE,target)
    pool.guard(fence)


def export_evidence(db,scope,result,observations):
    saved=pool.state(db,scope)
    observations['ranking_manifest']=result['ranking_manifest']
    if saved['policy'].get('proof_version') == 2:
        from .homepage_pool import archive_pages
        proof = archive_pages(db,scope,saved)
        if not hp.check_proof(result['ranking_manifest'],proof):
            raise ValueError('Homepage read and decision ledger mismatch')
        observations['homepage_proof'] = proof
    if saved['policy']['sorts']==['default']:
        return
    selected={i['item_id'] for i in result['candidates']}
    for row in pool.items(db,scope):
        if row['identity'] not in selected:
            continue
        exposure=row['exposure']
        index,code,pos=(exposure[k] for k in ('query_index','sort_code','batch_index'))
        proof=pool.checked(db.execute('SELECT proof,digest FROM ranked_packets WHERE pool=? AND term=? AND sort=? AND pos=?',
                                      (saved['pool'],index,code,pos)).fetchone())
        source=child(scope,code)
        coords=(*source,index,pos)
        raw,sha,width,height=db.execute("""SELECT b.body,e.screenshot_sha,e.width,e.height FROM card_v3_batches b
            JOIN card_v3_batch_evidence e USING(request_id,plan_digest,lease_epoch,query_index,page,batch_index)
            WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND query_index=? AND batch_index=?""",coords).fetchone()
        if (sha!=exposure['sha'] or sha!=proof['screenshot_sha'] or code!=proof['sort_code']
                or json.loads(raw)[exposure['position']]!=exposure['card']):
            raise ValueError('Wrong ranked source')
        base=dict(query_index=index,page=1,batch_index=pos,sort_code=code)
        observations['batches'].append(dict(base,cards=[exposure['card']]))
        observations['batch_evidence'].append(dict(base,screenshot_sha=sha,width=width,height=height,refresh=proof['refresh']))
