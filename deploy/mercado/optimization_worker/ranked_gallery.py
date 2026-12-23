"""Freeze ranking once. Gallery progress is always derived from durable receipts."""
from . import ranked_pool as pool
from .domain import canonical_hash, visual_ranking as vr
from .homepage_policy import HOMEPAGE_RESUME_SECONDS


def route(order,k,receipts):
    confirmed=[pid for pid in order if receipts.get(pid)=='confirmed']
    if len(confirmed)>k:
        raise ValueError('Too many gallery receipts')
    for pid in order:
        if receipts.get(pid) not in (None,'confirmed','failed'):
            return dict(stage='reconcile',identity=pid)
    if len(confirmed)<k:
        for pid in order:
            if pid not in receipts:
                return dict(stage='next',identity=pid)
    return dict(stage='finished',success_ids=confirmed)


def freeze_winners(db,scope,reason,*,fence):
    pool.guard(fence)
    state=pool.state(db,scope)
    policy=state['policy']
    winners,reserve=pool.rank_pool(pool.items(db,scope),policy['k'])
    digest=canonical_hash([policy,reason,winners+reserve])
    if not state.get('frozen') or state['reason']!=reason or state['manifest']!=digest:
        raise ValueError('Frozen selection changed')
    if state['order']!=[r['identity'] for r in winners+reserve]:
        raise ValueError('Frozen order changed')
    pool.guard(fence)
    return dict(winners=winners,reserve=reserve,digest=digest)


def next_import(db,scope,receipts,*,fence):
    state=pool.state(db,scope)
    freeze_winners(db,scope,state['reason'],fence=fence)
    if pool.decide_next(state,None)['stage']=='paused':
        return dict(stage='paused',reason='ranked_budget_exhausted')
    return route(state['order'],state['policy']['k'],receipts)


def decorate(db,key,config,result):
    state=pool.state(db,key)
    policy=config['ranked_policy']
    if state['policy']!=policy:
        raise ValueError('Ranked plan changed')
    from .domain import homepage_selection as hp
    if hp.enabled(policy):
        from .homepage_pool import decorate_result
        return decorate_result(db,key,state,result)
    frozen=freeze_winners(db,key,state['reason'],fence=lambda:True)
    passed={c['item_id']:c for c in result['candidates']}
    candidates=[]
    for rank,row in enumerate(frozen['winners']+frozen['reserve'],1):
        item=passed[row['identity']]
        exposure=row['exposure']
        item.update(ranking=row['score'],original_rank=rank,first_seen=row['first_seen'],
                    sort_code=exposure['sort_code'],query_index=exposure['query_index'],
                    photo_sha256=row['photo_sha256'],screenshot_sha=exposure['sha'],
                    review_lower_bound=row['metrics']['review_lower_bound'])
        candidates.append(item)
    result['candidates']=candidates
    manifest=dict(version=vr.VERSION,company=policy['company'],task=policy['task'],snapshot=policy['snapshot'],
                  k=policy['k'],reason=state['reason'],source_sha=policy['sha'],terms=policy['terms'],
                  order=[vr.entry(i) for i in candidates])
    result['ranking_manifest']=dict(manifest,digest=canonical_hash(manifest))
    result['status']='complete' if len(candidates)>=policy['k'] else 'partial' if candidates else 'empty'
    if result['status']!='complete':
        result['reason']=state['reason']
    else:
        result.pop('reason',None)


def heartbeat(db,scope,marker,now,*,fence,waiting=False,preview=False):
    if preview:
        pool.guard(fence)
        data = pool.state(db,scope)
        if 'tick' in data:
            data['elapsed'] += max(0, now-data['tick'])
    else:
        data=pool.tick(db,scope,now,fence=fence,waiting=waiting)
    from .domain import homepage_selection as hp
    if hp.enabled(data['policy']):
        if marker and marker != data.get('resume_marker'):
            if data['elapsed'] >= data['policy']['soft'] + data.get('extension',0):
                if data.get('phase')=='gallery':
                    data['extension'] = max(data.get('extension',0),data['elapsed']-data['policy']['budget'])+300
                else:
                    data['extension'] = data.get('extension',0) + HOMEPAGE_RESUME_SECONDS
            data['resume_marker'] = marker
            if not preview:
                pool.put(db,scope,data)
        return data['elapsed'] >= data['policy']['budget'] + data.get('extension',0)
    if marker and marker!=data.get('resume_marker') and data.get('frozen'):
        data.update(resume_marker=marker,deadline=data['elapsed']+300)
        if not preview:
            pool.put(db,scope,data)
    return pool.decide_next(dict(data,rows=[]),None)['stage']=='paused'
