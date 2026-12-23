"""Return all candidates requiring a gallery, preserving their result tiers."""
def all_candidates(result):
    if not isinstance(result,dict) or not isinstance(result.get('candidates'),list) or not isinstance(result.get('supplemental_candidates',[]),list):
        raise ValueError('Invalid research candidate groups')
    rows=result['candidates']+result.get('supplemental_candidates',[]);seen=set()
    for row in rows:
        if not isinstance(row,dict) or not isinstance(row.get('platform'),str) or not isinstance(row.get('item_id'),str):raise ValueError('Invalid candidate identity')
        identity=(row['platform'],row['item_id'])
        if identity in seen:raise ValueError('Duplicate research candidate')
        seen.add(identity)
    return rows


def gallery_candidates(pending):
    """Exclude only operator-recorded skips while retaining original evidence."""
    rows=all_candidates(pending['result'])
    skips=pending.get('gallery_skips',[])
    if not isinstance(skips,list):raise ValueError('Invalid gallery skips')
    identities={row['platform']+':'+row['item_id'] for row in rows}
    excluded=set()
    for entry in skips:
        if not isinstance(entry,dict) or set(entry)!={'identity','reason'} or entry['reason'] not in ('operator_requested','retry_exhausted','primary_unverified') or entry['identity'] not in identities or entry['identity'] in excluded:
            raise ValueError('Invalid gallery skip')
        excluded.add(entry['identity'])
    manifest=pending['result'].get('ranking_manifest')
    if manifest:
        for identity,intent in pending.get('candidate_imports',{}).items():
            if identity in excluded and intent.get('state')!='failed':
                raise ValueError('Unresolved gallery cannot be replaced')
        return [r for r in rows if r['platform']+':'+r['item_id'] not in excluded][:manifest['k']]
    excluded.update(identity for identity, intent in pending.get('candidate_imports', {}).items()
                    if intent.get('state') == 'deferred')
    return [row for row in rows if row['platform']+':'+row['item_id'] not in excluded]


def gallery_attempt(record, step):
    """Stable across process restarts and reads, changes after a committed failure."""
    from .domain import canonical_hash
    pending = record['collector_pending']
    failures = pending.get('gallery_failures', {}).get(step['identity'], [])
    return canonical_hash([record['request_id'], record['collector_plan']['digest'], pending.get('digest'),
                           step['identity'], step['stage'], [f['attempt_id'] for f in failures]])[:32]


def reserve_failure(store, request, failure):
    from .research_return_bridge import next_gallery_step
    with store._db() as db:
        record = store._get(db, request)
        step = next_gallery_step(record)
        if (record.get('retired') or not step or step['stage'] != 'manifest'
                or failure['identity'] != step['identity'] or failure['stage'] != 'gallery'
                or failure['code'] != 'gallery_not_available'):
            raise ValueError('Current gallery failure required')
        pending = record['collector_pending']
        for index, prior in enumerate(pending.get('gallery_failures', {}).get(step['identity'], [])):
            if prior['attempt_id'] == failure['attempt_id']:
                return 'retry' if index == 0 else 'skipped'
        if (failure['attempt_id'] != gallery_attempt(record, step)
                or pending.get('gallery_failure_intent', failure) != failure
                or any(v.get('state') != 'confirmed' for v in pending.get('candidate_uploads', {}).values())):
            raise ValueError('Stale attempt or pending upload')
        pending['gallery_failure_intent'] = dict(failure)
        store._put(db, record)


def record_candidate_failure(store, request_id, identity, stage, code, attempt_id, *, reserved=False):
    """Persist a bounded, idempotent failure for the next candidate only."""
    from datetime import datetime, timezone
    from .research_return_bridge import next_gallery_step
    allowed={'gallery_navigation_failed','gallery_not_available','product_not_available','gallery_image_failed'}
    if code not in allowed or stage not in ('detail','gallery','image') or not isinstance(attempt_id,str) or not 1<=len(attempt_id)<=80:
        raise ValueError('Invalid candidate failure')
    with store._db() as db:
        record=store._get(db,request_id)
        if record.get('retired') or record.get('state')!='candidate_images_pending':
            raise ValueError('Active pending gallery required')
        pending=record['collector_pending']
        if any(not isinstance(v,dict) or v.get('state')!='confirmed' for v in pending.get('candidate_uploads',{}).values()):
            raise ValueError('Uncertain upload requires reconciliation')
        intent = pending.get('gallery_failure_intent')
        if reserved or intent:
            if intent != dict(identity=identity, stage=stage, code=code, attempt_id=attempt_id):
                raise ValueError('Failure intent changed')
            del pending['gallery_failure_intent']
        failures=pending.setdefault('gallery_failures',{}).setdefault(identity,[])
        prior=next((row for row in failures if row['attempt_id']==attempt_id),None)
        if prior:
            if prior['stage']!=stage or prior['code']!=code: raise ValueError('Failure attempt changed')
            return 'retry' if failures.index(prior)==0 else 'skipped'
        step=next_gallery_step(record)
        if not step or step.get('identity')!=identity or step.get('stage') not in ('manifest','image'):
            raise ValueError('Current candidate required')
        if len(failures)>=2: raise ValueError('Candidate attempts exhausted')
        failures.append({'attempt_id':attempt_id,'stage':stage,'code':code,'timestamp':datetime.now(timezone.utc).isoformat()})
        if len(failures)==2:
            pending.setdefault('gallery_skips',[]).append({'identity':identity,'reason':'retry_exhausted'})
        store._put(db,record)
        return 'skipped' if len(failures)==2 else 'retry'


def result_without_gallery_skips(pending,primary_imports=None):
    import copy
    keep={row['platform']+':'+row['item_id'] for row in gallery_candidates(pending)}
    result=copy.deepcopy(pending['result'])
    if primary_imports:
        for row in all_candidates(result):
            identity=row['platform']+':'+row['item_id']
            primary=primary_imports.get(identity,{})
            if primary.get('state')!='confirmed':
                continue
            receipt=primary['receipt']
            completed=pending.get('candidate_imports',{}).get(identity,{})
            state='complete' if identity in keep and completed.get('state')=='confirmed' else 'primary_only'
            row.update(gallery_state=state,library_id=receipt['library_id'])
            if identity not in keep:
                image=receipt['primary_image']
                if image['sha256']!=receipt['primary_sha256'] or image['source']!=receipt['primary_source']:
                    raise ValueError('Archived primary receipt changed')
                row.update(images=[copy.deepcopy(image)],gallery_image_urls=[image['source']])
                keep.add(identity)
    for key in ('candidates','supplemental_candidates'):
        if key in result:result[key]=[row for row in result[key] if row['platform']+':'+row['item_id'] in keep]
    skips=pending.get('gallery_skips',[])
    if skips:
        failures=pending.get('gallery_failures',{})
        result['gallery_skips']=[dict(row,failures=copy.deepcopy(failures.get(row['identity'],[]))) for row in skips]
        result['status']='partial' if result['candidates'] else 'empty'
        result['reason']='部分商品的图库未完成，已跳过' if result['candidates'] else '正式候选图库均未完成或已跳过'
    deferred = [dict(identity=identity, reason=intent['reason'], attempts=intent['attempts'])
                for identity, intent in pending.get('candidate_imports', {}).items()
                if intent.get('state') == 'deferred']
    if deferred:
        result.update(gallery_deferred=deferred, status='partial' if result['candidates'] else 'empty',
                      reason='部分商品的图库入库回执待核对')
    if primary_imports:
        rows=all_candidates(result)
        result['archive_counts']=dict(saved=len(rows),complete=sum(r.get('gallery_state')=='complete' for r in rows),
                                      primary_only=sum(r.get('gallery_state')=='primary_only' for r in rows),
                                      skipped=len(all_candidates(pending['result']))-len(rows))
        if result['archive_counts']['primary_only']:
            result['reason']='已保存商品主图，部分商品的完整图库尚未核验'
    if result.get('ranking_manifest'):
        k=result['ranking_manifest']['k']
        from .domain import homepage_selection as hp
        manifest = result['ranking_manifest']
        if hp.enabled(manifest) and manifest.get('proof_version') == 2:
            result['ranking_manifest'] = hp.reference(manifest)
        for index,row in enumerate(result['candidates'],1):
            row['import_order']=index
        if len(result['candidates'])==k:
            result.update(status='complete')
            result.pop('reason',None)
    return result


def record_gallery_skip(store, request_id, identity):
    """Record an operator's explicit skip on an isolated pending gallery."""
    with store._db() as db:
        record=store._get(db,request_id)
        if not record.get('retired') or record.get('state') not in ('waiting','unknown') or record.get('resume_state')!='candidate_images_pending':
            raise ValueError('Retired pending gallery required')
        pending=record['collector_pending']
        if identity in pending.get('gallery_manifests',{}) or any(k.startswith(identity+':') for k in pending.get('candidate_uploads',{})):
            raise ValueError('Candidate has gallery receipts requiring reconciliation')
        if not any(c['platform']+':'+c['item_id']==identity for c in gallery_candidates(pending)):
            raise ValueError('Pending candidate required')
        pending.setdefault('gallery_skips',[]).append({'identity':identity,'reason':'operator_requested'})
        gallery_candidates(pending)
        store._put(db,record)
