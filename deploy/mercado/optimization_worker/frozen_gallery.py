"""Final homepage evidence belongs to the task, not the last lease."""
from .domain import canonical_hash, homepage_selection as hp, ranked_history

history_source = ranked_history.history_source
fingerprint = ranked_history.fingerprint
replay = ranked_history.replay


def eligible(record):
    snap = record.get('context',{}).get('snapshot',{}).get('payload',{})
    policy = snap.get('homepage_selection')
    return (snap.get('collection_mode')=='card-only-v1' and hp.enabled(policy)
            and policy.get('proof_version')==2)


def ready(record):
    pending = record.get('collector_pending') or {}
    m = pending.get('result',{}).get('ranking_manifest')
    return (eligible(record) and pending.get('ledger_v1') is True
            and pending.get('candidate_import_v1') is True and hp.enabled(m)
            and m.get('proof_version')==2 and bool(m.get('order'))
            and pending.get('homepage_round',{}).get('final') is True)


def describe(record):
    pending = record['collector_pending']
    binding = dict(record['collector_plan'])
    if (binding.pop('digest')!=canonical_hash(binding) or binding.pop('request_id')!=record['request_id']
            or canonical_hash(pending['data'])!=pending['digest']
            or pending['data']!=record['collector_evidence']):
        raise ValueError('Final plan or evidence changed')
    binding.pop('collector_id')
    manifest = pending['result']['ranking_manifest']
    source = 'odoo-artifact:'+str(pending['artifact_id'])+':sha256:'+pending['digest']
    if (manifest!=pending['data']['v3_observations']['ranking_manifest']
            or source!=pending['result']['evidence'][0]['source']):
        raise ValueError('Final ranking differs from registered observations')
    return dict(source=source,ranking=canonical_hash(manifest),plan=fingerprint(manifest,binding))


def ensure(record,client,claim):
    if not ready(record):
        return
    proposal = describe(record)
    value = client.ranked_checkpoint(claim,record['request_id'],proposal)
    if (value.get('state')!='frozen' or any(value.get(k)!=v for k,v in proposal.items())):
        raise ValueError('rank_order_conflict')
    record['ranked_seal'] = proposal


def check_scope(claim, cp):
    if (any(cp[k]!=claim[field] for k,field in [('company','company_id'),('task','id'),
            ('snapshot','snapshot_id'),('input_hash','input_hash')])
            or not 0<cp['source_epoch']<claim['lease_epoch']):
        raise ValueError('Invalid ranked lease lineage')


def next_phase(intent, key):
    if intent.get('key')!=key or intent.get('phase') not in ('prepared','authorized'):
        raise ValueError('Handoff identity changed')
    return 'authorized'


def inherited_budget(states, limit, grant=0):
    # Counters are cumulative across resumed scopes. Never restore the lower
    # counter from the original ranking over a newer accounting checkpoint.
    elapsed = max(s['elapsed'] for s in states)
    extension = max(s.get('extension',0) for s in states)
    if grant:
        if grant!=300 or elapsed<limit+extension:
            raise ValueError('Unexpected gallery grant')
        extension = elapsed-limit+grant
    return dict(elapsed=elapsed,extension=extension)


def check_photos(identity, manifest, images):
    from .domain import validate_gallery_evidence
    proof = manifest['gallery_evidence']
    if (proof.get('variant')!=manifest.get('variant') or manifest.get('evidence_sha256')!=canonical_hash(proof)
            or len(images)>len(manifest['images'])
            or any(image['order']!=i or image['source']!=manifest['images'][i] for i,image in enumerate(images))):
        raise ValueError('Gallery selection or image order changed')
    validate_gallery_evidence(proof,identity.split(':')[0],identity,manifest['images'])


def compose(original, records, cp):
    """Copy business data only. All scored fields come from the sealed source."""
    from copy import deepcopy
    from .direct_gallery import verify_reviewed_gallery
    from .archived_recovery import _confirmed_images
    from .research_upload import intent_id
    if not ready(original) or describe(original)['source']!=cp['source']:
        raise ValueError('Missing final evidence')
    for record in records:
        # An image POST may have left a durable intent without a candidate
        # row. Validate the full ledger before selecting any subset.
        _confirmed_images(record['collector_pending'])
    pending = deepcopy(original['collector_pending'])
    # A new fenced lease can trust only the server's committed attempt IDs.
    pending.pop('gallery_failure_intent', None)
    for field in ('candidate_imports','candidate_uploads','gallery_lookup_misses','gallery_recoveries',
                  'gallery_manifests','gallery_failures'):
        pending[field] = {}
    pending['gallery_skips'] = [dict(identity=s['identity'],reason=s['reason']) for s in cp['skips']]
    by_id = {r['platform']+':'+r['item_id']:r for r in pending['result']['candidates']}
    for row in by_id.values():
        row.pop('images',None)
        row.pop('gallery_image_urls',None)
    owners = {intent_id('evidence',''):original['request_id']}
    owners.update({intent_id('evidence',key):original['request_id'] for key in pending.get('previous_round_receipts',{})})
    for identity, attempts in cp['failures'].items():
        rows = {}
        for record in records:
            from .research_result_candidates import gallery_attempt
            intent = record['collector_pending'].get('gallery_failure_intent') or {}
            if intent.get('identity') == identity and intent.get('attempt_id') in attempts:
                if (intent['attempt_id'] != gallery_attempt(record, dict(stage='manifest',identity=identity))
                        or intent.get('code') != 'gallery_not_available' or intent.get('stage') != 'gallery'):
                    raise ValueError('Unverified failure handoff')
                rows[intent['attempt_id']] = {k:intent[k] for k in ('stage','code','attempt_id')}
            for attempt in record['collector_pending'].get('gallery_failures',{}).get(identity,[]):
                rows[attempt['attempt_id']] = attempt
        pending['gallery_failures'][identity] = [deepcopy(rows[a]) for a in attempts]
    for identity in cp['confirmed'] + ([cp['next']] if cp['next'] else []):
        # Prefer the original confirmed receipt, never the latest similar card.
        choices = []
        for record in records:
            p = record['collector_pending']
            intent = p.get('candidate_imports',{}).get(identity,{})
            if identity in cp['confirmed'] and intent.get('state')!='confirmed':
                continue
            if identity not in p.get('gallery_manifests',{}):
                continue
            if identity not in cp['confirmed'] and intent and (
                    intent.get('reason')!='gallery_conflict' or record['request_id']!=cp.get('reconciled_request')
                    or intent.get('digest')!=cp.get('reconciled_digest')):
                raise ValueError('Unresolved delivery requires reconciliation')
            choices.append(record)
        if not choices:
            if identity in cp['confirmed']:
                raise ValueError('Missing confirmed gallery')
            continue
        record = choices[0] if identity in cp['confirmed'] else choices[-1]
        p = record['collector_pending']
        row = by_id[identity]
        src = next(r for r in p['result']['candidates'] if r['platform']+':'+r['item_id']==identity)
        manifest = deepcopy(p['gallery_manifests'][identity])
        images = deepcopy(src.get('images',[]))
        check_photos(identity,manifest,images)
        if src['url']!=row['url'] or manifest['detail_url']!=row['url']:
            raise ValueError('Different gallery detail')
        verify_reviewed_gallery(original,dict(identity=identity,manifest=manifest,gallery_evidence=manifest['gallery_evidence']))
        row.update(images=images,gallery_image_urls=list(manifest['images']))
        pending['gallery_manifests'][identity]=manifest
        for i in range(len(images)):
            key = f'{identity}:{i}'
            pending['candidate_uploads'][key]=deepcopy(p['candidate_uploads'][key])
            owners[intent_id('image',key)] = record['request_id']
        if identity in cp['confirmed']:
            pending['candidate_imports'][identity]=deepcopy(p['candidate_imports'][identity])
    proofs = _confirmed_images(pending)
    proofs[intent_id('evidence','')] = dict(artifact_id=str(pending['artifact_id']),digest=pending['digest'])
    if set(proofs)!=set(owners):
        raise ValueError('Incomplete transfer')
    return pending,{k:dict(v,owner=owners[k]) for k,v in proofs.items()}


def _install_pool(path, old, new, plan, states, seconds):
    import sqlite3
    import json
    from contextlib import closing
    from . import ranked_pool as pool
    with closing(sqlite3.connect(path,timeout=10)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        original = pool.state(db, old)
        policy = plan['ranked_policy']
        if original['policy']!=policy or original.get('phase')!='gallery':
            raise ValueError('Original frozen selection unavailable')
        data = dict(original,**inherited_budget([pool.state(db,key) for key in states],policy['budget'],seconds))
        data.pop('tick',None)
        data.pop('resume_marker',None)
        key = canonical_hash(['gallery',*new])
        data['pool'] = key
        db.execute('INSERT OR IGNORE INTO ranked_state VALUES (?,?,?,?,?,?)',
                   (key,*new,json.dumps(data),canonical_hash(data)))
        if pool.state(db,new)!=data:
            raise ValueError('Target budget changed')
        for table, columns in [('ranked_items','pid'),('ranked_exposures','term,sort,batch,pos')]:
            db.execute(f'INSERT OR IGNORE INTO {table} SELECT ?,{columns},body,digest FROM {table} WHERE pool=? ORDER BY rowid',
                       (key,original['pool']))
        if pool.items(db,new)!=pool.items(db,old):
            raise ValueError('Ranked items changed')


def resolve_frozen_gallery(store, journal, client, claim, request_id):
    from copy import deepcopy
    from .collector_cli import collector_id, validate_source, validate_bound_profile
    from .gallery_recovery import validate_recovery
    from .host_session import worker_records
    from .research_return_bridge import next_gallery_step
    from .client import APIError
    target = store.inspect(request_id)
    if not eligible(target) or claim['lease_epoch']<2 or claim.get('shein_collection_policy')=='primary-v1':
        return 'absent'
    if target.get('ranked_transfer',{}).get('phase')=='applied':
        return 'restored'
    if target.get('retired') or target['state']!='prepared':
        return 'blocked'
    cp = client.ranked_checkpoint(claim,request_id)
    if cp.get('state')=='absent' and not target.get('ranked_transfer'):
        return 'absent'
    if cp.get('state')!='frozen' or target.get('collector_pending') or target.get('collector_plan'):
        return 'blocked'
    check_scope(claim,cp)
    runs = worker_records(journal,task_id=claim['id']) if not isinstance(journal,list) else journal
    records,scopes = [],{}
    for run in sorted(runs,key=lambda r:r['claim']['lease_epoch']):
        c = run['claim']
        rid = run.get('request_id')
        if (not rid or not cp['source_epoch']<=c['lease_epoch']<claim['lease_epoch']
                or any(c.get(k)!=claim.get(k) for k in ('id','company_id','snapshot_id','input_hash'))
                or rid not in store.request_ids()):
            continue
        old = store.inspect(rid)
        if not ready(old):
            continue
        if not run.get('done') or run.get('pending') or run.get('recovery_pending'):
            return 'blocked'
        describe(old)
        records.append(old)
        scopes[rid]=(rid,old['collector_plan']['digest'],c['lease_epoch'])
    original = records[0]
    if original['request_id']!=cp['source_request'] or scopes[cp['source_request']][2]!=cp['source_epoch']:
        return 'blocked'
    proposal = describe(original)
    if proposal['ranking']!=cp['ranking'] or cp.get('plan') not in (None,proposal['plan']):
        return 'blocked'
    plan = deepcopy(original['collector_plan'])
    validate_source(target,claim,plan['plan'])
    validate_bound_profile(target['context']['snapshot'],plan['plan'])
    plan.update(request_id=request_id,collector_id=collector_id(request_id))
    plan.pop('digest')
    plan['digest']=canonical_hash(plan)
    pending, proofs = compose(original,records,cp)
    for identity in cp['confirmed']:
        saved = client.recover_research_candidate(claim,request_id,identity,None)
        if not saved or not saved.get('receipt'):
            return 'blocked'
        validate_recovery(saved,identity)
        if saved['receipt']!=pending['candidate_imports'][identity]['receipt']:
            return 'blocked'
        pending['gallery_recoveries'][identity]=dict(original=saved,keep_current_card=True)
    step = next_gallery_step(dict(target,collector_pending=pending,state='candidate_images_pending'))
    if step.get('identity')!=cp['next']:
        return 'blocked'
    sources = {r:scopes[r][2] for r in {p['owner'] for p in proofs.values()}}
    data = dict(proposal=proposal,proofs=proofs,sources=sources,confirmed=cp['confirmed'],failures=cp['failures'],
                target_plan=plan['digest'],input_hash=claim['input_hash'],next=cp['next'],
                gallery=pending['gallery_manifests'].get(cp['next'],{}))
    key = canonical_hash([request_id,claim['lease_epoch'],data])
    with store._db() as db:
        row = store._get(db,request_id)
        if row!=target:
            return 'pending'
        transfer = row.setdefault('ranked_transfer',dict(key=key,phase='prepared'))
        next_phase(transfer,key)
        store._put(db,row)
    try:
        receipt = client.ranked_handoff(claim,request_id,data)
    except (APIError,OSError) as exc:
        return 'blocked' if isinstance(exc,APIError) and not exc.transient else 'pending'
    if receipt.get('key')!=key or receipt.get('request_id')!=request_id:
        return 'blocked'
    with store._db() as db:
        row = store._get(db,request_id)
        transfer = row['ranked_transfer']
        transfer['phase']=next_phase(transfer,key)
        store._put(db,row)
    _install_pool(store.path.parent/'collector-bindings.sqlite',scopes[cp['source_request']],
                  (request_id,plan['digest'],claim['lease_epoch']),plan,scopes.values(),receipt.get('grant',0))
    with store._db() as db:
        current = store._get(db,request_id)
        if current!=row or current.get('retired') or current['state']!='prepared':
            return 'pending'
        for field in ('suggestion_selection','auto_round_version','capabilities'):
            if field in original:
                current[field]=deepcopy(original[field])
        current.update(collector_pending=pending,collector_artifact_id=pending['artifact_id'],
                       collector_evidence=pending['data'],collector_plan=plan,ranked_seal=proposal,
                       state='candidate_images_pending')
        current['ranked_transfer'].update(phase='applied',source_scope=list(scopes[cp['source_request']]))
        store._put(db,current)
    return 'restored'


def guard_existing(store,client,claim,request):
    """Called under service ownership after lease rotation, before dispatch."""
    record = store.inspect(request)
    if record.get('state')!='candidate_images_pending' or not ready(record):
        return
    from .ranked_import import CONFLICT, park
    from .research_return_bridge import next_gallery_step
    identity = (next_gallery_step(record) or {}).get('identity','')
    cp = client.ranked_checkpoint(claim,request)
    if cp.get('state')=='absent' or (cp.get('state')=='frozen' and cp['source']==describe(record)['source']):
        ensure(record,client,claim)
        with store._db() as db:
            current=store._get(db,request)
            if current['state']=='candidate_images_pending' and describe(current)==record['ranked_seal']:
                current['ranked_seal']=record['ranked_seal']
                store._put(db,current)
        return
    with store._db() as db:
        current=store._get(db,request)
        if current!=record:
            raise ValueError('Gallery changed during recovery')
        current['ranked_confirmed_count']=len(cp.get('confirmed',[]))
        park(current,CONFLICT,identity)
        store._put(db,current)


def local_only(record):
    from .gallery_executor import local_gallery_work
    from .direct_collection_mode import gallery_mode
    if gallery_mode(record) == 'worker_auto' and local_gallery_work(record):
        return True
    from .research_return_bridge import next_gallery_step
    if record.get('ranked_transfer',{}).get('phase') in ('prepared','authorized'):
        return True
    return (record.get('state')=='candidate_images_pending'
            and bool(record.get('collector_pending',{}).get('result',{}).get('ranking_manifest'))
            and (next_gallery_step(record) or {}).get('stage') in ('import','reconcile_import','finish'))


def resume_transfer(journal,store,client,dispatcher,task_id):
    """Replay only committed, operator-approved handoffs under the idle worker lock."""
    import json
    from .runtime import request_registered_claim
    from .client import APIError
    if client.research_ledger_enabled is not True or journal.active():
        return False
    with store._db() as db:
        candidates={r[0] for r in db.execute("""SELECT id FROM requests
            WHERE json_extract(record,'$.ranked_transfer.phase')='authorized'
              AND json_extract(record,'$.state') IN ('waiting','prepared')""")}
    if not candidates:
        return False
    for (raw,) in journal.db.execute("""SELECT record FROM runs
            WHERE json_extract(record,'$.outcome')='waiting' ORDER BY rowid DESC"""):
        row=json.loads(raw)
        rid=row.get('request_id')
        claim=row['claim']
        if (rid not in candidates or not row.get('done') or row.get('phase')!='calling'
                or row.get('pending') or row.get('recovery_pending')
                or claim.get('task_type')!='research.bestseller'
                or task_id is not None and task_id!=claim['id']):
            continue
        host=store.inspect(rid)
        transfer=host.get('ranked_transfer') or {}
        if (host.get('request_id')!=rid or host.get('task_type')!=claim['task_type']
                or transfer.get('phase')!='authorized' or not transfer.get('key')
                or host.get('payload')!=claim['payload'] or host.get('context')!=store.host_context(row['context'])
                or host.get('binding')!=canonical_hash(dict(kind=claim['task_type'],payload=claim['payload'],context=row['context']))
                or any(host.get(k) for k in ('collector_pending','collector_plan','collector_artifact_id','collector_evidence','result'))):
            continue
        if host.get('state')=='waiting':
            if (host.get('resume_state')!='prepared' or host.get('reason')!='ranked_transfer_blocked'
                    or host.get('retirement_reason')!='original_worker_lease_inactive' or not host.get('retired')):
                continue
        elif host.get('state')!='prepared' or not row.get('scoped_continue_intent'):
            continue
        try:
            if not row.get('scoped_continue_intent'):
                status=client.request('POST','/internal/meli-optimization/scoped-preflight',{'task_id':claim['id']})
                if status.get('ranked_transfer_key')!=transfer['key']:
                    continue
            recovered=request_registered_claim(client,row,journal)
            client.heartbeat(recovered)
        except (APIError,OSError):
            continue
        with store._db() as db:
            if store._get(db,rid)!=host:
                raise ValueError('Gallery handoff changed during recovery')
            for key in ('reason','resume_state','retired','retirement_reason'):
                host.pop(key,None)
            host.update(state='prepared')
            store._put(db,host)
        dispatcher.acknowledge_reconciliation(rid)
        row.update(claim=recovered,phase='host_pending')
        for key in ('done','outcome','scoped_continue_intent'):
            row.pop(key,None)
        journal.save(row)
        return True
    return False
