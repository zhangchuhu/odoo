"""Deliver qualified visual verdicts from the durable ledger before the next review."""
import hashlib
import io
import json
from contextlib import closing

from PIL import Image

from .client import APIError
from .domain import normalize_shein_variant
from .visual_v3_finalize import build_result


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
        reply = client.create_research_artifact(claim, request, intent, data=raw, mime_type=mime)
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
        scope, variant = normalize_shein_variant(meta['variant'], pid)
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
    proof = dict(task_id=review.claim['id'],snapshot_id=review.claim['snapshot_id'],identity=identity,
                 observed_at=verdict['saved_at'],source=first['source'],sha256=first['sha256'],
                 variant_key=variant,variant_scope=scope,gallery_state='primary_only')
    evidence = dict(platform='shein-us',details=[dict(meta['detail'],status='qualified',reason=None)],
                    primary_evidence=proof,primary_photo=dict(meta,sha256=first['sha256']),
                    v3_observations=dict(details=[metric],visual=[visual],photos=[verdict],card=card))
    return result, candidates[0], proof, raw, json.dumps(evidence,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()


def _deliver(review,store,client,fence,verdict):
    result,candidate,proof,raw,evidence = _material(review,store,verdict)
    identity = proof['identity']
    variant = proof['variant_key']
    claim, request = review.claim, review.key[0]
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
        reply = client.import_research_candidate(claim,request,payload)
    if isinstance(reply,dict) and reply.get('identity')==identity and reply.get('variant_key')==variant and (
            reply.get('primary_sha256') not in (None,proof['sha256']) or reply.get('primary_source') not in (None,proof['source'])):
        raise ValueError('Existing primary conflicts with observed image')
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
        if verdict.get('status')!='qualified' or (identity and identity!=item) or current.get(item,{}).get('state') in ('confirmed','skipped'):
            continue
        try:
            outcome = _deliver(review,store,client,fence,verdict)
        except (APIError,OSError,TimeoutError,UncertainReceipt) as exc:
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
