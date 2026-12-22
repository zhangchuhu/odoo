"""Deliver qualified visual verdicts from the durable ledger before the next review."""
import hashlib
import io
import json
from contextlib import closing

from PIL import Image

from .client import APIError
from .domain import normalize_shein_variant
from .visual_v3_finalize import build_result


class RejectedPrimary(ValueError):
    pass


class UncertainReceipt(ValueError):
    pass


def enabled(claim, plan):
    return claim.get('shein_collection_policy') == 'primary-v1' and plan.get('strategy') == 'shein-home-v1'


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _artifact(client, claim, request, kind, key, raw, mime, fence):
    intent = kind + ':' + _digest(key.encode())
    fence()
    reply = client.research_intent(claim, request, intent)
    if not isinstance(reply,dict):
        raise UncertainReceipt('Primary artifact lookup returned no receipt')
    if not reply.get('artifact_id'):
        fence()
        try:
            reply = client.create_research_artifact(claim, request, intent, data=raw, mime_type=mime)
        except APIError as exc:
            if exc.status not in (400,409,413,422):
                raise
            fence()
            reply = client.research_intent(claim,request,intent)
            if not isinstance(reply,dict):
                raise UncertainReceipt('Primary artifact outcome remains unknown') from exc
            if not reply.get('artifact_id'):
                raise RejectedPrimary('Odoo rejected this primary artifact (HTTP %d)' % exc.status) from exc
    if not isinstance(reply,dict) or reply.get('digest') != _digest(raw) or not str(reply.get('artifact_id','')).isdigit():
        raise UncertainReceipt('Primary artifact receipt mismatch')
    return str(reply['artifact_id'])


def _material(review, store, verdict):
    key = review.key
    ordinal = verdict['ordinal']
    identity = verdict['identity']
    pid = identity.split(':',1)[1]
    first = verdict['images'][0]
    with closing(review.open()) as db:
        db.execute('BEGIN')
        row = db.execute('SELECT metadata,file,sha FROM visual_photos WHERE scope=? AND ordinal=? AND id=? AND photo=1',
                         (review.scope,ordinal,first['receipt'])).fetchone()
        if not row or row[2] != first['sha256']:
            raise ValueError('Primary photo receipt mismatch')
        meta = json.loads(row[0])
        if meta['source'] != first['source'] or meta['detail']['identity'] != identity:
            raise ValueError('Primary photo identity mismatch')
        raw = review.photo(store.files,row[1],row[2])
        result = build_result(db,key,review.scope,review.plan,review.config,verdict['saved_at'],
                              lambda name,sha: review.photo(store.files,name,sha),primary_ordinal=ordinal)
        candidates = result['candidates'] + result['supplemental_candidates']
        if len(candidates) != 1 or candidates[0]['item_id'] != pid:
            raise ValueError('Primary decision changed')
        where = ' WHERE request_id=? AND plan_digest=? AND lease_epoch=?'
        metric = next(json.loads(body) for body, in db.execute('SELECT body FROM card_v3_details'+where,key)
                      if json.loads(body)['identity'] == pid)
        visual = json.loads(db.execute('SELECT body FROM card_v3_visual_evidence'+where+' AND ordinal=?',(*key,ordinal)).fetchone()[0])
        card = json.loads(db.execute('SELECT body FROM card_v3_queue'+where+' AND product_id=?',(*key,pid)).fetchone()[0])
    # Earlier leases may have recorded a verdict under less restrictive thresholds.
    from .shein_home_sales import classify_candidate
    from .visual_v2_rules import compare_primary
    tier = classify_candidate(card,meta['detail'],min_sold=review.config['min_sold'],
                              min_reviews=review.config['min_reviews'],min_rating=review.config.get('min_rating',0))
    if tier!=metric['status'] or compare_primary(review.plan['design_profile']['primary'],visual['candidate'])['outcome']!='pass':
        raise ValueError('Historical evidence does not establish current qualification')
    try:
        scope, variant = normalize_shein_variant(meta['variant'], pid)
    except ValueError as exc:
        if str(exc)!='Unconfirmed SHEIN variant':
            raise
        scope,variant=None,None
    proof = dict(task_id=review.claim['id'],snapshot_id=review.claim['snapshot_id'],identity=identity,
                 observed_at=verdict['saved_at'],source=first['source'],sha256=first['sha256'],
                 variant_key=variant,variant_scope=scope,gallery_state='primary_only')
    evidence = dict(platform='shein-us',details=[dict(meta['detail'],status='qualified',reason=None)],
                    primary_evidence=proof,primary_photo=dict(meta,sha256=first['sha256']),
                    v3_observations=dict(details=[metric],visual=[visual],photos=[verdict],card=card))
    return result, candidates[0], proof, raw, evidence


def _deliver(review,store,client,fence,verdict):
    result,candidate,proof,raw,evidence = _material(review,store,verdict)
    if evidence['primary_photo'].get('image_kind') == 'thumbnail':
        return dict(state='needs_detail',reason='thumbnail_review',result=result,evidence_packet=evidence)
    if proof['variant_scope'] is None:
        return dict(state='needs_detail',reason='variant_unconfirmed',result=result,evidence_packet=evidence)
    return _archive(review.claim,review.key[0],result,candidate,proof,raw,evidence,client,fence)


def _archive(claim,request,result,candidate,proof,raw,evidence,client,fence):
    identity = proof['identity']
    variant = proof['variant_key']
    evidence = json.dumps(evidence,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
    fence()
    reply = client.research_candidate_import_status(claim,request,identity,variant)
    if reply is None:
        with Image.open(io.BytesIO(raw)) as photo:
            mime = Image.MIME[photo.format]
            width,height = photo.size
            photo.load()
        evidence_key = '\0'.join((identity,variant,'primary_only'))
        evidence_id = _artifact(client,claim,request,'primary-evidence',evidence_key,evidence,'application/json',fence)
        image_key = identity + ':' + _digest(variant.encode()) + ':0'
        image_id = _artifact(client,claim,request,'primary-image',image_key,raw,mime,fence)
        result['evidence'][0]['source'] = 'odoo-artifact:'+evidence_id+':sha256:'+_digest(evidence)
        candidate['images'] = [dict(artifact_id=image_id,sha256=proof['sha256'],mime_type=mime,
                                    width=width,height=height,source=proof['source'],image_id=candidate['item_id']+':0',
                                    order=0,role='main',evidence_ids=['collector'])]
        candidate['gallery_image_urls'] = [proof['source']]
        payload = dict(identity=identity,result=result,evidence_artifact_id=evidence_id,evidence_digest=_digest(evidence),
                       images=[dict(key=image_key,artifact_id=image_id,digest=proof['sha256'])],primary_evidence=proof)
        fence()
        try:
            reply = client.import_research_candidate(claim,request,payload)
        except APIError as exc:
            if exc.status not in (400,409,413,422):
                raise
            # A current business status lookup also revalidates the request, lease and snapshot.
            fence()
            reply = client.research_candidate_import_status(claim,request,identity,variant)
            if reply is None:
                raise RejectedPrimary('Odoo rejected this primary import (HTTP %d)' % exc.status) from exc
    if isinstance(reply,dict) and reply.get('identity')==identity and reply.get('variant_key')==variant and (
            reply.get('primary_sha256') not in (None,proof['sha256']) or reply.get('primary_source') not in (None,proof['source'])):
        raise RejectedPrimary('Existing primary conflicts with observed image')
    if (not isinstance(reply,dict) or reply.get('identity')!=identity or reply.get('variant_key')!=variant
            or reply.get('primary_sha256')!=proof['sha256'] or reply.get('primary_source')!=proof['source']
            or reply.get('gallery_state') not in ('primary_only','complete')
            or type(reply.get('library_id')) is not int or reply['library_id']<1):
        raise UncertainReceipt('Primary import receipt remains uncertain')
    return dict(state='confirmed',evidence=proof,receipt=reply)


def drain(review,store,client,fence,*,identity=None):
    """Qualified visual_verdicts are the transactional outbox, including restored verdicts."""
    with closing(review.open()) as db:
        queue = [json.loads(row[0]) for row in db.execute('SELECT receipt FROM visual_verdicts WHERE scope=? ORDER BY ordinal',(review.scope,))]
    request = review.key[0]
    current = store.inspect(request).get('primary_imports',{})
    for verdict in queue:
        item = verdict['identity']
        if verdict.get('status')!='qualified' or (identity and identity!=item) or current.get(item,{}).get('state') in ('confirmed','skipped','needs_detail'):
            continue
        try:
            outcome = _deliver(review,store,client,fence,verdict)
        except APIError as exc:
            if not exc.transient and exc.status!=200:
                raise
            outcome = dict(state='unknown',reason=str(exc))
        except (OSError,UncertainReceipt) as exc:
            outcome = dict(state='unknown',reason=str(exc))
        except ValueError as exc:
            outcome = dict(state='skipped',reason=str(exc))
        fence()
        with store._db() as db:
            record = store._get(db,request)
            if record.get('retired') or record.get('state')!='prepared' or record['collector_plan']['digest']!=review.key[1]:
                raise ValueError('Primary import request changed')
            record.setdefault('primary_imports',{})[item] = outcome
            store._put(db,record)
    return store.inspect(request).get('primary_imports',{})


def repair_from_gallery(store,request,claim,identity,client,fence,*,partial=False):
    """A fresh, fully identity-bound gallery can establish ownership of historical visual evidence."""
    from .candidate_image_upload import _active
    from .domain import validate_gallery_evidence
    from .host_session import _raster
    import copy
    fence()
    record=store.inspect(request)
    _,candidate=_active(record,claim,identity)
    primary=record.get('primary_imports',{}).get(identity,{})
    if primary.get('state')!='needs_detail':
        return primary.get('state')=='confirmed'
    pending=record['collector_pending']
    manifest=pending['gallery_manifests'][identity]
    evidence=copy.deepcopy(primary['evidence_packet'])
    images=candidate.get('images',[])
    proof=evidence['primary_evidence']
    if (proof['task_id']!=claim['id'] or proof['snapshot_id']!=claim['snapshot_id'] or proof['identity']!=identity):
        raise ValueError('Historical primary belongs to a different task or snapshot')
    try:
        gallery=validate_gallery_evidence(manifest.get('gallery_evidence'),'shein-us',identity,manifest['images'])
        scope,variant=normalize_shein_variant(gallery['variant'],candidate['item_id'])
        reviewed=evidence['v3_observations']['photos'][0]['images']
        thumbnail_review = primary.get('reason') == 'thumbnail_review'
        if thumbnail_review:
            from .domain import gallery_image_identity
            if normalize_shein_variant(evidence['primary_photo']['variant'],candidate['item_id']) != (scope,variant):
                raise ValueError('Reviewed variant changed')
            if any(i>=len(manifest['images']) or gallery_image_identity(photo['source'],'shein-us')
                   !=gallery_image_identity(gallery['photos'][i]['thumbnail'],'shein-us') for i,photo in enumerate(reviewed)):
                raise ValueError('Reviewed photos differ from gallery order')
        elif not images or any(photo['source'] not in manifest['images'] for photo in reviewed):
            raise ValueError('Reviewed photos do not occur in this variant gallery')
        actual={}
        for i,image in enumerate(images):
            upload=pending['candidate_uploads'][identity+':'+str(i)]
            if (upload['state']!='confirmed' or upload['digest']!=image['sha256'] or image['source']!=gallery['photos'][i]['source']
                    or upload['source']!=image['source'] or upload['order']!=i or image['order']!=i):
                raise ValueError('Gallery image receipt changed')
            actual[image['source']]=image['sha256']
        if thumbnail_review and len(actual)<len(reviewed):
            return None
        if not thumbnail_review and partial and any(photo['source'] not in actual for photo in reviewed):
            return None
        if thumbnail_review:
            proof.update(source=images[0]['source'],sha256=images[0]['sha256'])
        elif (images[0]['source']!=proof['source'] or images[0]['sha256']!=proof['sha256']
                or any(actual.get(photo['source'])!=photo['sha256'] for photo in reviewed)):
            raise ValueError('Reviewed photos do not match this variant gallery')
    except ValueError as exc:
        outcome=dict(state='skipped',reason=str(exc))
    else:
        result=copy.deepcopy(primary['result'])
        selected=(result['candidates']+result['supplemental_candidates'])[0]
        raw,*_=_raster(pending['candidate_uploads'][identity+':0']['image_path'])
        if _digest(raw)!=proof['sha256']:
            raise ValueError('Archived gallery cover changed')
        evidence['variant_recheck']=dict(original_variant=evidence['primary_photo']['variant'],gallery=gallery,
                                         reviewed_images=[dict(source=p['source'],sha256=p['sha256']) for p in reviewed])
        evidence['primary_photo']['variant']=gallery['variant']
        proof.update(variant_scope=scope,variant_key=variant)
        try:
            outcome=_archive(claim,request,result,selected,proof,raw,evidence,client,fence)
        except RejectedPrimary as exc:
            outcome=dict(state='skipped',reason=str(exc))
    fence()
    with store._db() as db:
        record=store._get(db,request)
        _active(record,claim,identity)
        if record['primary_imports'][identity]!=primary:
            return record['primary_imports'][identity]['state']=='confirmed'
        record['primary_imports'][identity]=outcome
        if outcome['state']=='skipped':
            record['collector_pending'].setdefault('gallery_skips',[]).append(dict(identity=identity,reason='primary_unverified'))
        store._put(db,record)
    return outcome['state']=='confirmed'
