"""Private ranked ledger. Mutations share the caller's IMMEDIATE transaction."""
import json
import re
from .domain import canonical_hash, visual_ranking as vr, homepage_selection as hp
from .homepage_policy import HOMEPAGE_RESUME_SECONDS


def freeze_policy(record, claim, settings):
    snapshot = record.get('context', {}).get('snapshot', {}).get('payload', {})
    if (snapshot.get('card_only_acceptance') is False and hp.global_pool.retired(
            snapshot, category=record['collector_plan']['plan'].get('category'))):
        from .homepage_policy import HomepageUnavailable
        raise HomepageUnavailable('历史采集仅供查看，请用原图新建任务')
    if 'homepage_selection' in snapshot:
        from .homepage_policy import freeze_homepage_policy
        return freeze_homepage_policy(record, claim, record.get('ranked_source'))
    gate = settings.get('SHEIN_RANKED_SNAPSHOTS','off')
    batch = settings.get('SHEIN_RANKED_BATCH','1')
    sorts = settings.get('SHEIN_RANKED_SORTS','single')
    if (batch not in ('1','5') or sorts not in ('single','triple') or
            gate!='all' and (not re.fullmatch(r'[1-9]\d*(,[1-9]\d*)*',gate)
                             or str(claim['snapshot_id']) not in gate.split(','))):
        return
    payload = record['context']['snapshot']['payload']
    cfg = payload.get('collection_config',{})
    selection = record.get('suggestion_selection') or {}
    plan = record['collector_plan']['plan']
    source = record.get('ranked_source') or {}
    if (payload.get('collection_mode')!='card-only-v1' or not cfg.get('full_homepage')
            or not cfg.get('homepage_rounds') or plan.get('category')!='dress'
            or plan.get('strategy')!='shein-home-v1' or plan.get('platform')!='shein-us'
            or not (selection.get('search_term_version')==4 or (selection.get('search_term_version')==5
                and record['collector_plan'].get('search_group_digest')
                and record['collector_plan']['search_group_digest']==selection.get('search_digest'))) or source.get('garment_kind')!='single_dress'
            or source.get('category')!='dress'):
        return
    normalized = vr.normalize_features(source,role='source')
    primary = plan['design_profile']['primary']
    from .visual_v2_rules import _value
    components=primary.get('components')
    if isinstance(components,dict) and components.get('status')=='unknown':
        return
    if _value(components) not in (None,'one_piece','single_dress',['dress']):
        return
    for key in ('category','length','sleeve_length'):
        prior = vr.normalize_features({key:primary[key]},role='source')[key]['value']
        if prior and normalized[key]['value']!=prior:
            raise ValueError('Ranked source contradicts sealed design')
    return dict(version=vr.VERSION,company=claim['company_id'],snapshot=claim['snapshot_id'],task=claim['id'],
                k=cfg['result_limit'],source=normalized,design=plan['design_profile'],sha=plan['viewed_source_sha256'],limit=100,
                soft=1500,budget=1800,terms=canonical_hash(selection['search_tiers']),batch=int(batch),
                sorts=['popular','rated','recommend'] if sorts=='triple' else ['default'])


def guard(fence):
    if not fence():
        raise ValueError('Current ranked lease required')


def checked(row):
    if not row or canonical_hash(json.loads(row[0]))!=row[1]:
        raise ValueError('Missing or changed ranked evidence')
    return json.loads(row[0])


def state(db,scope):
    return checked(db.execute('SELECT body,digest FROM ranked_state WHERE request=? AND plan=? AND epoch=?',scope).fetchone())


def put(db,scope,data):
    if db.execute('UPDATE ranked_state SET body=?,digest=? WHERE request=? AND plan=? AND epoch=?',
                  (json.dumps(data),canonical_hash(data),*scope)).rowcount!=1:
        raise ValueError('Retired ranked lease')


def initialize(db,scope,policy,*,fence):
    guard(fence)
    db.execute('''CREATE TABLE IF NOT EXISTS ranked_state (
        pool TEXT PRIMARY KEY, request TEXT, plan TEXT, epoch INTEGER, body TEXT,digest TEXT, UNIQUE(request,plan,epoch))''')
    db.execute('''CREATE TABLE IF NOT EXISTS ranked_exposures (
        pool TEXT,term INTEGER,sort TEXT,batch INTEGER,pos INTEGER,body TEXT,digest TEXT,
        PRIMARY KEY(pool,term,sort,batch,pos))''')
    db.execute('''CREATE TABLE IF NOT EXISTS ranked_items (
        pool TEXT,pid TEXT,body TEXT,digest TEXT,PRIMARY KEY(pool,pid))''')
    key=canonical_hash(policy)
    data=dict(pool=key,policy=policy,elapsed=0,phase='search',term=0,stale=0)
    db.execute('INSERT OR IGNORE INTO ranked_state VALUES (?,?,?,?,?,?)',
               (key,*scope,json.dumps(data),canonical_hash(data)))
    if state(db,scope)['policy']!=policy:
        raise ValueError('Ranked plan mismatch')
    guard(fence)


def items(db,scope):
    key=state(db,scope)['pool']
    return [checked(row) for row in db.execute('SELECT body,digest FROM ranked_items WHERE pool=? ORDER BY rowid',(key,))]


def update_item(db,scope,row):
    # REPLACE moves an existing record to the tail of the persisted queue.
    if db.execute('UPDATE ranked_items SET body=?,digest=? WHERE pool=? AND pid=?',
                  (json.dumps(row),canonical_hash(row),state(db,scope)['pool'],row['identity'])).rowcount != 1:
        raise ValueError('Missing ranked candidate')


def recover(db,old,new,policy,*,fence,resume_budget=False):
    guard(fence)
    data=state(db,old)
    if new[2]<=old[2] or data['policy']!=policy:
        raise ValueError('Invalid ranked recovery')
    items(db,old)
    for row in db.execute('SELECT body,digest FROM ranked_exposures WHERE pool=?',(data['pool'],)):
        checked(row)
    if (resume_budget and hp.enabled(policy)
            and data['elapsed'] >= policy['soft'] + data.get('extension',0)):
        data['extension'] = data.get('extension',0) + HOMEPAGE_RESUME_SECONDS
        data['phase'] = ('gallery' if data.get('frozen') else 'search') if hp.global_pool.text_sales(policy) else ('visual_batch' if 'expected' in data else 'search')
    data.pop('tick',None)
    data.pop('reservation',None)
    data.pop('accepted',None)
    db.execute('UPDATE ranked_state SET request=?,plan=?,epoch=? WHERE pool=?',(*new,data['pool']))
    put(db,new,data)
    guard(fence)


def record_exposure(db,scope,exposure,*,fence):
    guard(fence)
    key=state(db,scope)['pool']
    coords=(key,*(exposure[k] for k in ('query_index','sort_code','batch_index','position')))
    digest=canonical_hash(exposure)
    db.execute('INSERT OR IGNORE INTO ranked_exposures VALUES (?,?,?,?,?,?,?)',(*coords,json.dumps(exposure),digest))
    ordinal,body,sha=db.execute('SELECT rowid,body,digest FROM ranked_exposures WHERE pool=? AND term=? AND sort=? AND batch=? AND pos=?',coords).fetchone()
    if sha!=digest or checked((body,sha))!=exposure:
        raise ValueError('Conflicting ranked card')
    pid=exposure['card']['product_id']
    if exposure['usable']:
        row=dict(identity=pid,first_seen=ordinal,exposure=exposure,metrics=vr.metric_bounds(exposure['card']))
        if state(db,scope)['policy'].get('platform') == 'mercado-libre-mx':
            from .card_only import sales_parser
            row['metrics']['sold_lower_bound'] = sales_parser('mercado-libre-mx')(exposure['card'].get('sales_text'))
        db.execute('INSERT OR IGNORE INTO ranked_items VALUES (?,?,?,?)',(key,pid,json.dumps(row),canonical_hash(row)))
    guard(fence)
    return pid


def save_decision(db,scope,decision,*,fence):
    guard(fence)
    data=state(db,scope)
    row=next((i for i in items(db,scope) if i['identity']==decision['identity']),None)
    if (not row or not row.get('photo_sha256') or row['photo_sha256']!=decision['photo_sha256']
            or row.get('decision',decision)!=decision or data.get('frozen')):
        raise ValueError('Invalid ranked decision')
    policy = data['policy']
    if hp.enabled(policy):
        score = hp.score_for(policy,policy['source'],decision['features'],decision['level'])
    else:
        score=vr.score_dress(policy['source'],decision['features'],row['metrics'],decision['level'])
    row.update(decision=decision,score=score)
    update_item(db,scope,row)
    guard(fence)
    return score


def key_for(row):
    if (hp.global_pool.text_sales(row['score'])
            or row['score'].get('weights_version') in (hp.global_pool.WEIGHTS, hp.global_pool.SET_RULES)):
        return hp.rank_key(row)
    if hp.enabled(row['score']):
        return (row['exposure']['query_index'], *hp.rank_key(row))
    return vr.rank_key(dict(row['score'],identity=row['identity'],first_seen=row['first_seen'],
                            sold_lower_bound=row['metrics'].get('sold_lower_bound')))


def rank_pool(items,k):
    ranked=sorted((i for i in items if i.get('score',{}).get('eligibility')=='qualified'),key=key_for)
    return ranked[:k],ranked[k:]


def tick(db,scope,now,*,fence,waiting=False):
    guard(fence)
    data=state(db,scope)
    if 'tick' in data:
        data['elapsed']+=max(0,now-data['tick'])
    if waiting:
        data.pop('tick',None)
    else:
        data['tick']=now
    put(db,scope,data)
    guard(fence)
    return data


def decide_next(state,now):
    policy=state['policy']
    elapsed=state['elapsed']
    if now is not None and 'tick' in state:
        elapsed+=max(0,now.timestamp()-state['tick'])
    if state.get('cancelled') or state.get('finished'):
        return dict(stage='finished')
    if state.get('frozen'):
        if elapsed>=state.get('deadline',policy.get('budget',1800)):
            return dict(stage='paused',reason='ranked_budget_exhausted')
        return dict(stage='gallery')
    if state.get('reservation') or state.get('pending'):
        return dict(stage='visual')
    rows=state['rows']
    k=policy['k']
    chosen,_=rank_pool(rows,k)
    if elapsed>=policy.get('soft',1500):
        return dict(stage='freeze',reason='ranked_budget')
    if sum('score' in row for row in rows)>=policy.get('limit',100):
        return dict(stage='freeze',reason='visual_limit_reached')
    if len(chosen)==k:
        if min(i['score']['visual'] for i in chosen)>=900000:
            return dict(stage='freeze',reason='ranked_high')
        if state.get('stale',0)>=2:
            return dict(stage='freeze',reason='ranked_stable')
    if state.get('exhausted'):
        return dict(stage='freeze',reason='terms_exhausted')
    return dict(stage='search')


def collect_cards(db,scope,index,config,fence,sort='default',source_scope=None):
    from .card_only import evidence,known_ids
    key=source_scope or scope
    proven=known_ids(db,key,config)
    for batch,raw,sha in db.execute("""SELECT batch_index,b.body,e.screenshot_sha
            FROM card_v3_batches b JOIN card_v3_batch_evidence e
            USING(request_id,plan_digest,lease_epoch,query_index,page,batch_index)
            WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND query_index=? ORDER BY batch_index""",(*key,index)):
        for position,card in enumerate(json.loads(raw)):
            usable=bool(card['product_id'] in proven and evidence(card,config))
            record_exposure(db,scope,dict(query_index=index,sort_code=sort,batch_index=batch,
                position=position,card=card,sha=sha,usable=usable),fence=fence)


def enqueue(db,scope,rows,config):
    from .card_only import WHERE,evidence
    ordinal=db.execute('SELECT count(*) FROM card_v3_queue'+WHERE,scope).fetchone()[0]
    for row in rows:
        card=row['exposure']['card']
        observed,decision=evidence(card,config)
        for table,body in [('card_v3_queue',card),('card_v3_details',decision)]:
            db.execute('INSERT INTO '+table+' VALUES (?,?,?,?,?,?)',(*scope,ordinal,row['identity'],json.dumps(body)))
        db.execute('INSERT INTO card_v3_detail_observations VALUES (?,?,?,?,?)',(*scope,ordinal,json.dumps(observed)))
        row['ordinal']=ordinal
        update_item(db,scope,row)
        ordinal+=1


def next_ranked(db,scope,terms,config,index,known,fence,*,page,pending):
    from .home_collection_policy import record_end_reason
    import time
    policy=config['ranked_policy']
    initialize(db,scope,policy,fence=fence)
    data=tick(db,scope,time.time(),fence=fence)
    if hp.enabled(policy):
        from .homepage_pool import next_page_step
        if index != data['term'] or policy['sorts'] != ['default'] or policy['platform'] != 'mercado-libre-mx':
            raise ValueError('Wrong single-page selection')
        if pending:
            return dict(stage='awaiting_term', term_id=pending[0], confirmed=pending[1], query_index=index)
        if page == 'home_complete':
            step = next_page_step(db,scope,data,terms,config,fence)
            # A stale earlier page can be followed by already verified Mercado pages.
            while step['stage'] == 'search' and db.execute(
                    'SELECT status FROM card_v3_pages WHERE request_id=? AND plan_digest=? AND lease_epoch=? '
                    'AND query_index=? AND page=1', (*scope,step['query_index'])).fetchone() == ('home_complete',):
                step = next_page_step(db,scope,data,terms,config,fence)
            return step
        if page:
            return dict(stage='interrupted', query_index=index, reason='incomplete_page')
        if data['elapsed'] >= policy['soft'] + data.get('extension',0):
            return dict(stage='paused',query_index=index,reason='ranked_budget_exhausted')
        return dict(stage='search', query_index=index)
    if data.get('frozen'):
        return dict(stage='round_end',query_index=index,end_reason=data['reason'],final=True)
    if pending:
        return dict(stage='awaiting_term',term_id=pending[0],confirmed=pending[1])
    if page and index not in data.get('collected',[]):
        if policy['sorts']==['default']:
            collect_cards(db,scope,index,config,fence)
        data.setdefault('collected',[]).append(index)
    rows=items(db,scope)
    count=sum('score' in row for row in rows)
    outstanding=[i for i in rows if 'ordinal' in i and 'score' not in i and not i.get('unavailable')]
    step=decide_next(dict(data,rows=rows,pending=outstanding),None)
    if step['stage']=='search' and page:
        current=[i for i in rows if i['exposure']['query_index']==index]
        done=sum('score' in i for i in current)
        remaining=[i for i in current if 'ordinal' not in i]
        size=min((15 if done<15 else 25)-done,len(remaining))
        if size<=0 and index+1==len(terms):
            remaining=[i for i in rows if 'ordinal' not in i]
            size=len(remaining)
        if size>0:
            remaining.sort(key=lambda i:(-vr.market_score(i['metrics']),i['first_seen'],i['identity']))
            outstanding=remaining[:min(size,policy['batch'],policy['limit']-count)]
            enqueue(db,scope,outstanding,config)
            step=dict(stage='visual')
        else:
            chosen,_=rank_pool(rows,policy['k'])
            keys=[list(key_for(row)) for row in chosen]
            stable=(len(keys)==policy['k'] and len(data.get('best',[]))==len(keys)
                    and keys>=data['best'] and page=='home_complete'
                    and not any(t==index for t,_,_ in data.get('missing_sorts',[])))
            data.update(best=keys,stale=data['stale']+1 if stable else 0)
            step=decide_next(dict(data,rows=rows,exhausted=index+1==len(terms)),None)
            if step['stage']=='search':
                index+=1
                db.execute('INSERT INTO shein_search_rounds VALUES (?,?,?,?,?)',(*scope,index,known))
    if step['stage']=='freeze':
        winners,reserve=rank_pool(rows,policy['k'])
        data.update(frozen=True,reason=step['reason'],order=[i['identity'] for i in winners+reserve])
        data['manifest']=canonical_hash([policy,data['reason'],winners+reserve])
        record_end_reason(db,scope,step['reason'],fence=fence)
        step=dict(stage='round_end',query_index=index,end_reason=step['reason'],final=True)
    elif step['stage']=='visual':
        step=dict(stage='visual_batch',pending=len(outstanding))
    else:
        step.update(query_index=index)
    data.update(term=index,phase='gallery' if data.get('frozen') else step['stage'])
    put(db,scope,data)
    guard(fence)
    return step


def ranking_progress(db, scope):
    data = state(db, scope)
    policy = data['policy']
    rows = items(db, scope)
    k = policy['k']
    winners, reserve = rank_pool(rows, k)
    evaluated = sum('score' in row for row in rows)
    scores = [row['score']['visual'] for row in winners if 'visual' in row['score']]
    active = data.get('active_sort') or [data['term'], policy['sorts'][-1]]
    if hp.enabled(policy):
        shared = hp.global_pool.active(policy)
        current = rows if shared else [r for r in rows if r['exposure']['query_index']==data['term']]
        missing = sum(bool(r.get('unavailable')) for r in current)
        phase = 'visual' if data['phase']=='visual_batch' else data['phase']
        extra = {}
        if shared:
            history = data.get('rounds', [])
            picks = [pick for r in history for pick in r['picks']]
            eligible = len({a[0] for r in history for a in r['audit'] if a[4] in ('candidate','quota_excluded')})
            by_sort = {code: {channel:sum(p[1]==code and p[4]==channel for p in picks)
                              for channel in ('text','page')} for code in policy['sorts']}
            if hp.global_pool.text_sales(policy):
                extra['selection_mode'] = 'text_sales'
            extra.update(pool_limit=policy['shortlist']['limit'], exposures=sum(len(r['audit']) for r in history),
                         rejected=sum(r.get('score',{}).get('eligibility')=='reject' for r in rows),
                         pool_stop=data.get('reason'), completed_terms=len(history),
                         shortlist_counts=dict(eligible=eligible,excluded=eligible-len(rows),by_sort=by_sort,
                                               zero=sum(p[5]==0 for p in picks)))
        elif 'shortlist_counts' in data:
            extra['shortlist_counts'] = data['shortlist_counts']
        return dict(**extra, version=hp.VERSION, term=data['term']+1, sort=active[1], phase=phase,
                    sort_count=len(data.get('pages',[])) or policy['sorts'].index(active[1]) * int('active_sort' in data),
                    sort_total=len(policy['sorts']), expected=len(current),
                    processed=sum('score' in r for r in current)+missing, unavailable=missing,
                    review=sum(r.get('score',{}).get('eligibility')=='review' for r in current),
                    round_passed=len(hp.ordered_ids([r for r in current if 'score' in r])),
                    unique_count=len(rows), evaluated_count=evaluated, qualified_count=len(winners)+len(reserve),
                    k=k, stop_reason=None)
    return dict(term=active[0]+1, sort=active[1], unique_count=len(rows),
                evaluated_count=evaluated, qualified_count=len(winners)+len(reserve),
                unreviewed_count=len(rows)-evaluated, k=k,
                kth_visual=scores[-1] if len(scores)==k else None,
                min_selected_visual=min(scores, default=None),
                budget_seconds_left=max(0, int(data.get('deadline',policy['budget'])-data['elapsed'])),
                phase='visual' if data['phase']=='visual_batch' else data['phase'],
                stop_reason=data.get('reason'))
