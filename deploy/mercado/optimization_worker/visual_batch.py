"""Bound visual reservations. Only the verified contiguous prefix enters v3 evidence."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path

from . import ranked_pool as pool
from .card_sales_v3 import assess_visual
from .domain import canonical_hash, visual_ranking as vr, homepage_selection as hp


def ordered(db,scope):
    # V3 keeps the original detail index but numbers visual receipts over non-excluded rows.
    rows=sorted((r for r in pool.items(db,scope) if 'ordinal' in r and not r.get('unavailable')),
                key=lambda r:r['ordinal'])
    for index,row in enumerate(rows):
        row['visual_index']=index
    return rows


def restore_partial(db,key,source,target,verify):
    """Keep valid decisions beyond the first missing item, with a fresh local photo receipt."""
    import secrets
    for row in ordered(db,key):
        ordinal = row['visual_index']
        if not row.get('decision') or db.execute(
                'SELECT 1 FROM visual_verdicts WHERE scope=? AND ordinal=?',(target,ordinal)).fetchone():
            continue
        photo = db.execute('SELECT metadata,sha,file,observed_at,download_id,final_url FROM visual_photos '
                           'WHERE scope=? AND ordinal=? AND photo=1 AND id=?',
                           (source,ordinal,row['receipt_id'])).fetchone()
        if (not photo or photo[1]!=row['decision']['photo_sha256']
                or json.loads(photo[0])['detail']['product_id']!=row['identity']):
            raise ValueError('Missing unprojected batch photo')
        verify(photo[2],photo[1])
        token = secrets.token_hex(16)
        db.execute('INSERT INTO visual_photos(id,scope,ordinal,photo,metadata,download,sha,file,observed_at,download_id,final_url)'
                   ' VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (token,target,ordinal,1,photo[0],token+Path(photo[2]).suffix,*photo[1:]))
        row['receipt_id'] = token
        pool.update_item(db,key,row)


def reserve_batch(db,scope,size,*,fence):
    pool.guard(fence)
    state=pool.state(db,scope)
    if state.get('frozen') or size not in (1,5) or size>state['policy']['batch']:
        raise ValueError('Invalid batch')
    if state.get('reservation'):
        return state['reservation']
    rows=[r for r in ordered(db,scope) if not r.get('decision')]
    if not rows:
        raise ValueError('No outstanding candidates')
    retries=[r for r in rows if r.get('retry')]
    chosen=retries[:1] or rows[:size]
    sequence=state.get('sequence',0)+1
    entries=[{k:r[k] for k in ('identity','photo_sha256','receipt_id')} for r in chosen]
    marker = state['pool']
    if hp.global_pool.active(state['policy']):
        marker = state['pool_digest']
        if (state.get('expired_frozen') or marker != hp.global_pool.digest(state['policy'],state['rounds'],state['reason'])
                or any(r['identity'] not in state['expected'] for r in chosen)):
            raise ValueError('Invalid frozen pool reservation')
    token=canonical_hash([list(scope),marker,sequence,entries])
    for entry in entries:
        entry['submission_id']=canonical_hash([token,entry])
    result=dict(batch_id=token,items=entries)
    state.update(reservation=result,sequence=sequence)
    pool.put(db,scope,state)
    pool.guard(fence)
    return result


def batch_rules(policy):
    ignored = hp.ignored_set_fields(policy)
    if not ignored:
        return {}
    return dict(version=hp.global_pool.SET_RULES, profile=policy['profile'],
                category_by_bottom=dict(hp.profiles.SET_BY_BOTTOM),
                top_types=hp.profiles.TOPS.split(), ignored_fields=list(ignored),
                instruction='独立观察候选。确认女装上衣与下装成套时按下装填具体编码，单品按实际填写，'
                            '不得照抄源类别。件数独立观察，未知填 null。忽略字段填 null，不比较。')


def _without_lengths(primary, policy):
    for field in hp.ignored_set_fields(policy):
        primary['length' if field == 'skirt_length' else field] = None
    return primary


def design(policy):
    if 'design' in policy:
        source=policy['design']
        primary=dict(source['primary'])
        if (policy.get('platform') == 'shein-us' and policy.get('profile') == 'skirt_set.v1'
                and policy.get('rules_version')):
            # Ranked cards have no independent structure field. Their synthetic
            # two_piece label is checked via piece_count in the shared scorer.
            primary['structure'] = None
            if primary['components'] is None:
                primary['components'] = primary_for(policy['source'], policy)['components']
        if primary['components'] is None:
            primary['components']={'status':'not_applicable'}
        return dict(source, primary=_without_lengths(primary, policy))
    primary = _without_lengths(primary_for(policy['source'], policy), policy)
    return dict(primary=primary,secondary=[],styles=[],occasions=[])


def primary_for(features, policy):
    profile = policy.get('profile', 'dress.v1')
    if hp.enabled(policy) and profile != 'dress.v1':
        data = {k:v['value'] for k,v in hp.profiles.normalize_observation(profile, features).items()}
        category = data['category']
        pieces = category
        if 'bottom_type' in data:
            top = data['top_type']
            if top and data['top_length']:
                top = data['top_length'] + ' ' + top
            pieces = [top, data['bottom_type']] if top and data['bottom_type'] else None
        return dict(category=category, components=pieces,
                    length=data.get('bottom_length') or data.get('pants_length') or data.get('skirt_length') or data.get('top_length'),
                    sleeve_length=data.get('sleeve_length'), shoulders=None, fit=data.get('fit'),
                    structure='two_piece' if data.get('piece_count') == 'two' else data.get('closure'),
                    silhouette=data.get('silhouette') or data.get('top_shape') or data.get('bottom_shape'))
    normal=vr.normalize_features(features,role='candidate')
    primary={k:normal[k]['value'] for k in ('category','length','sleeve_length','silhouette','fit')}
    return dict(primary,structure=normal['closure']['value'],shoulders=None,
                components='one_piece' if normal['garment_kind']['value']=='single_dress' else None)


def observations(policy,features):
    source=design(policy)
    if hp.uses_set_rules(policy):
        features = hp.profiles.canonical_set_features(features)
    candidate = _without_lengths(primary_for(features, policy), policy)
    from .visual_v2_rules import _value
    components=_value(source['primary']['components'])
    if candidate['components'] and components in (['dress'],'single_dress'):
        candidate['components']=components
    profile = policy.get('profile', 'dress.v1')
    if hp.enabled(policy) and profile != 'dress.v1':
        style = hp.profiles.normalize_observation(profile,features)['style']['value']
        if profile == 'pants_set.v1':
            from .skirt_set_visual import component_evidence
            parts = component_evidence(candidate['components'])[0]
            if parts and parts == component_evidence(components)[0]:
                candidate['components'] = components
        elif profile in ('top.v1','bottom.v1') and components == [candidate['category']]:
            candidate['components'] = components
    else:
        style=vr.normalize_features(features,role='candidate')['style']['value']
    return (source['primary'],candidate,source['secondary'],[],
            list(dict.fromkeys((source['styles'] or [])+(source['occasions'] or []))),[style] if style else [])


def accept_batch(db,scope,packet,*,fence):
    pool.guard(fence)
    state=pool.state(db,scope)
    if hp.global_pool.active(state['policy']):
        if state.get('expired_frozen') or state['pool_digest'] != hp.global_pool.digest(
                state['policy'],state['rounds'],state['reason']):
            raise ValueError('Invalid pool at submission')
    digest=canonical_hash(packet)
    cache=state.setdefault('accepted',{})
    if digest in cache:
        return cache[digest]
    reservation=state.get('reservation')
    if (not reservation or packet.get('batch_id')!=reservation['batch_id'] or not isinstance(packet.get('items'),list)
            or len(packet['items'])>10 or len(json.dumps(packet))>64000):
        raise ValueError('Unknown ranked batch')
    rows={i['identity']:i for i in ordered(db,scope)}
    response=dict(accepted_ids=[],retry_ids=[],review_ids=[],next_stage='search_next')
    for expected in reservation['items']:
        pid=expected['identity']
        row=rows[pid]
        found=[i for i in packet['items'] if isinstance(i,dict) and i.get('identity')==pid]
        item=found[0] if len(found)==1 else {}
        features=item.get('features')
        if isinstance(features, dict) and hp.uses_set_rules(state['policy']):
            # Never mutate the packet used as the idempotency key.
            features = {**dict.fromkeys(hp.ignored_set_fields(state['policy'])), **features}
        diff=item.get('differences')
        valid=(item.keys()==expected.keys()|{'features','differences'} and all(item[k]==v for k,v in expected.items())
               and isinstance(diff,list) and len(diff)<=14 and all(isinstance(s,str) and len(s)<=120 for s in diff)
               and isinstance(features,dict) and set(features)==hp.profiles.fields(state['policy'].get('profile','dress.v1'))
               and all(v is None or isinstance(v,str) and len(v)<=60 for v in features.values()))
        if not valid and not row.get('retry'):
            row.update(retry=True)
            pool.update_item(db,scope,row)
            response['retry_ids'].append(pid)
            continue
        if not valid:
            from .domain import homepage_selection
            if homepage_selection.enabled(state['policy']):
                raise ValueError('Invalid repeated visual receipt, resume current batch')
            features,diff={},[]
        level=assess_visual(*observations(state['policy'],features),homepage_rounds=True,
                            rules_version=state['policy'].get('rules_version'))['level']
        decision=dict(expected,features=features,differences=diff,level=level)
        db.execute('SAVEPOINT ranked_item')
        try:
            pool.save_decision(db,scope,decision,fence=fence)
        except Exception:
            db.execute('ROLLBACK TO ranked_item')
            raise
        finally:
            db.execute('RELEASE ranked_item')
        response['accepted_ids' if valid else 'review_ids'].append(pid)
    if any('decision' not in i for i in ordered(db,scope)):
        response['next_stage']='visual_batch_next'
    state.pop('reservation')
    cache[digest]=response
    pool.put(db,scope,state)
    pool.guard(fence)
    return response


def project(db,review,store,policy,fence):
    from .card_sales_v3_pipeline import record_visual_observation
    from .card_only import WHERE
    count=db.execute('SELECT count(*) FROM card_v3_visual'+WHERE,review.key).fetchone()[0]
    for row in ordered(db,review.key)[count:]:
        decision=row.get('decision')
        if not decision:
            break
        ordinal,pid=row['visual_index'],row['identity']
        photo=db.execute('SELECT id,sha,file,metadata FROM visual_photos WHERE scope=? AND ordinal=? AND photo=1',
                         (review.scope,ordinal)).fetchone()
        if not photo or photo[1]!=decision['photo_sha256']:
            raise ValueError('Missing or changed batch photo')
        review.photo(store.files,photo[2],photo[1])
        meta=json.loads(photo[3])
        if meta['detail']['product_id']!=pid or meta['source']!=row['exposure']['card']['thumbnail_url']:
            raise ValueError('Wrong batch photo')
        level=record_visual_observation(db,review.key,ordinal,pid,*observations(policy,decision['features']),
                                        fence=fence,homepage_rounds=True,rules_version=policy.get('rules_version'))['level']
        if level!=decision['level']:
            raise ValueError('Inconsistent batch decision')
        receipt=dict(submission_id=decision['submission_id'],identity=policy.get('platform','shein-us')+':'+pid,ordinal=ordinal,
                     classification=level,status='qualified' if level not in ('review','reject') else 'rejected',
                     images=[dict(receipt=photo[0],source=meta['source'],sha256=photo[1])],
                     saved_at=datetime.now(timezone.utc).isoformat())
        db.execute('INSERT INTO visual_verdicts VALUES (?,?,?,?,?)',
                   (review.scope,ordinal,decision['submission_id'],canonical_hash(decision),json.dumps(receipt)))


def dispatch(review,store,directory,packet,*,fence):
    from .collector_cli import validate_source
    record=store.inspect(review.key[0])
    validate_source(record,review.claim,review.plan)
    policy=record['collector_plan']['ranked_policy']
    if hp.global_pool.text_sales(policy):
        raise ValueError('Candidate vision disabled for text selection')
    def sealed_expired(db):
        from .homepage_pool import expired_pages
        if not hp.global_pool.active(policy):
            return False
        state = pool.state(db,review.key)
        return state.get('expired_frozen') or any(expired_pages(db,review.key,state))

    def budget_expired(db):
        import time
        if not hp.enabled(policy):
            return False
        state = pool.tick(db,review.key,time.time(),fence=fence)
        return not state.get('reservation') and state['elapsed'] >= policy['soft'] + state.get('extension',0)

    if not packet:
        with closing(review.open()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            if sealed_expired(db):
                return dict(items=[],next_stage='paused',reason='homepage_pool_expired')
            if budget_expired(db):
                return dict(items=[],next_stage='paused',reason='homepage_budget_exhausted')
            pending=[i for i in ordered(db,review.key) if not i.get('decision')]
        from .visual_candidate import ThumbnailUnavailable
        from .card_only import WHERE
        missing=[]
        for row in pending:
            index=row['visual_index']-len(missing)
            failures=[]
            for attempt in range(2):
                try:
                    review.stage_card_photo(store,lambda:pool.guard(fence),ranked=(index,row['identity']))
                    break
                except ThumbnailUnavailable:
                    failures.append(datetime.now(timezone.utc).isoformat())
                    if attempt==0:
                        continue
                    with closing(review.open()) as db,db:
                        db.execute('BEGIN IMMEDIATE')
                        pool.guard(fence)
                        if row.get('receipt_id') or pool.state(db,review.key).get('reservation'):
                            raise ValueError('Cannot replace reserved image')
                        row.update(unavailable='thumbnail_failed_twice',failed_reads=failures)
                        pool.update_item(db,review.key,row)
                        db.execute("UPDATE card_v3_details SET body=json_set(body,'$.status','exclude','$.reason',?)"
                                   +WHERE+' AND ordinal=? AND product_id=?',
                                   (row['unavailable'],*review.key,row['ordinal'],row['identity']))
                        pool.guard(fence)
                    missing.append(row['identity'])
        with closing(review.open()) as db:
            pending=[i for i in ordered(db,review.key) if not i.get('decision')]
        if not pending:
            return dict(items=[],review_ids=missing,next_stage='search_next')
    with closing(review.open()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        if pool.state(db,review.key)['policy']!=policy:
            raise ValueError('Wrong ranked policy')
        if sealed_expired(db):
            return dict(items=[],next_stage='paused',reason='homepage_pool_expired')
        if packet:
            result=accept_batch(db,review.key,packet,fence=fence)
            project(db,review,store,policy,fence)
        else:
            paths={}
            for row in pending:
                token,sha,name=db.execute('SELECT id,sha,file FROM visual_photos WHERE scope=? AND ordinal=? AND photo=1',
                                          (review.scope,row['visual_index'])).fetchone()
                if row.get('photo_sha256',sha)!=sha:
                    raise ValueError('Ranked image changed')
                raw=review.photo(store.files,name,sha)
                target=Path(directory)/('candidate-'+token+Path(name).suffix)
                try:
                    with target.open('xb') as output:
                        output.write(raw)
                except FileExistsError:
                    if target.is_symlink() or target.read_bytes()!=raw:
                        raise ValueError('Staged batch image changed')
                paths[token]=str(target)
                row.update(receipt_id=token,photo_sha256=sha)
                pool.update_item(db,review.key,row)
            if budget_expired(db):
                return dict(items=[],next_stage='paused',reason='homepage_budget_exhausted')
            reservation=reserve_batch(db,review.key,policy['batch'],fence=fence)
            result=dict(reservation,items=[dict(i,path=paths[i['receipt_id']]) for i in reservation['items']])
            rules = batch_rules(policy)
            if rules:
                result['rules'] = rules
        pool.guard(fence)
        return result
