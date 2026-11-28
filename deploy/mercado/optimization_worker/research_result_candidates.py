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
        if not isinstance(entry,dict) or set(entry)!={'identity','reason'} or entry['reason']!='operator_requested' or entry['identity'] not in identities or entry['identity'] in excluded:
            raise ValueError('Invalid gallery skip')
        excluded.add(entry['identity'])
    return [row for row in rows if row['platform']+':'+row['item_id'] not in excluded]


def result_without_gallery_skips(pending):
    import copy
    keep={row['platform']+':'+row['item_id'] for row in gallery_candidates(pending)}
    result=copy.deepcopy(pending['result'])
    for key in ('candidates','supplemental_candidates'):
        if key in result:result[key]=[row for row in result[key] if row['platform']+':'+row['item_id'] in keep]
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
