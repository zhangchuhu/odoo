"""Consume explicit SHEIN page observations for the current candidate only."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
import secrets
from PIL import Image

from .collector_import import _identity
from .collector_progress import CollectorProgressError
from .domain import SHEIN_HOSTS, gallery_image_identity, normalize_shein_variant, validate_gallery_evidence
from .gallery_download import fetch_verified_source


def gallery_event(identity, observed, photo=None):
    if not isinstance(observed, dict) or set(observed) != {'identity','detail_url','photos','variant'}:
        raise ValueError('Invalid gallery observation')
    platform = identity.split(':', 1)[0]
    if platform not in (*SHEIN_HOSTS, 'mercado-libre-mx'):
        raise ValueError('Unknown gallery platform')
    pid, _ = _identity(observed['detail_url'], platform)
    if observed['identity'] != identity or identity != platform + ':' + pid:
        raise ValueError('Observation belongs to a different product')
    if platform in SHEIN_HOSTS:
        normalize_shein_variant(observed['variant'], pid, platform=platform)
    else:
        variant = json.loads(observed['variant'])
        if (not isinstance(variant, list) or len(variant) != 3
                or _identity(variant[0], platform)[0] != pid
                or not isinstance(variant[1], list) or not isinstance(variant[2], list)
                or any(not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(v, str) and v.strip() for v in pair) for pair in variant[1])
                or any(not isinstance(value, str) for value in variant[2])):
            raise ValueError('Invalid Mercado gallery selection')
    rows = observed['photos']
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise ValueError('Invalid gallery length')
    if photo is not None:
        if type(photo) is not int or not 1 <= photo <= min(2,len(rows)):
            raise ValueError('Invalid visual position')
        rows = [dict(row, source=row['source'] or row['thumbnail']) for row in rows[:photo]]
    images = [row['source'] for row in rows]
    proof = validate_gallery_evidence(dict(version='gallery_evidence_v2', platform=platform,
        identity=identity, variant=observed['variant'], photos=rows), platform, identity, images)
    return dict(identity=identity,detail_url=observed['detail_url'],
                manifest=dict(detail_url=observed['detail_url'],images=images),gallery_evidence=proof)


def reviewed_target(record, identity):
    from .domain import global_pool, homepage_selection as hp
    manifest = record.get('collector_pending',{}).get('result',{}).get('ranking_manifest')
    if global_pool.text_sales(manifest):
        candidate = next((row for row in record['collector_pending']['result']['candidates']
                          if row['platform']+':'+row['item_id']==identity), None)
        if not candidate or not hp.bound_item(manifest,candidate):
            raise ValueError('Missing selected card')
        return None, candidate['image_url']
    verdicts = record.get('collector_evidence',{}).get('v3_observations',{}).get('photos',[])
    selected = [row for row in verdicts if row.get('identity')==identity and row.get('status')=='qualified']
    if (len(selected)!=1 or not selected[0].get('images') or
            (not selected[0].get('selected_variant') and selected[0].get('primary_image_kind') != 'card_thumbnail')):
        raise ValueError('The original visual selection is unavailable')
    return selected[0].get('selected_variant'), selected[0]['images'][0]['source']


def verify_reviewed_gallery(record, event):
    identity = event['identity']
    payload = record.get('context', {}).get('snapshot', {}).get('payload', {})
    if payload.get('collection_mode') == 'card-only-v1':
        platform = payload['collection_config']['platform']
        if event['gallery_evidence']['platform'] != platform:
            raise ValueError('Gallery platform differs from the task')
        from .domain import homepage_selection as hp
        original = record['collector_evidence']['v3_observations']
        if hp.global_pool.text_sales(original.get('ranking_manifest')):
            reviewed_target(record, identity)
            hp.verify_card_gallery(original, identity, event['gallery_evidence']['variant'], event['manifest']['images'])
            return
        matches = [row for row in record['collector_evidence']['v3_observations']['photos']
                   if row.get('identity') == identity and row.get('status') == 'qualified']
        if len(matches) != 1 or not matches[0].get('images'):
            raise ValueError('Missing reviewed card image')
        candidate = next((row for row in record['collector_pending']['result']['candidates']
                          if row.get('item_id') == identity.split(':', 1)[1] and row.get('platform') == platform), None)
        if candidate is None:
            raise ValueError('Reviewed candidate missing from the active result')
        variant = json.loads(event['gallery_evidence']['variant'])
        explicit = matches[0].get('selected_variant')
        if explicit and explicit != event['gallery_evidence']['variant']:
            raise ValueError('Current selection differs from the reviewed variant')
        selected_params = {(k.casefold(), v) for k, v in variant[1]}
        selectors = {'sku', 'skucode', 'sku_code', 'skuid', 'sku_id', 'searchvariation', 'attributes',
                     'variation', 'variationid','variation_id','color','colorid','color_id','size','sizeid','size_id'}
        card_params = {(k.casefold(), v) for k, v in parse_qsl(urlsplit(candidate.get('raw_url') or '').query)
                       if k.casefold() in selectors}
        if not card_params.issubset(selected_params):
            raise ValueError('Current gallery selection differs from the card link')
        key = gallery_image_identity(matches[0]['images'][0]['source'], platform)
        require_original = platform == 'mercado-libre-mx' or matches[0].get('primary_image_kind') == 'original'
        if require_original and not any(gallery_image_identity(url, platform) == key for url in event['manifest']['images']):
            raise ValueError('Selected gallery does not contain the reviewed card image')
        return
    variant, source = reviewed_target(record, identity)
    normalize = lambda value: normalize_shein_variant(value, identity.split(':')[1])
    first = event['manifest']['images'][0]
    proof = next(v for v in record['collector_evidence']['v3_observations']['photos'] if v['identity']==identity)
    same_image = (gallery_image_identity(source,'shein-us') == gallery_image_identity(event['gallery_evidence']['photos'][0]['thumbnail'],'shein-us')
                  if proof.get('primary_image_kind')=='thumbnail' else source==first)
    if normalize(variant)!=normalize(event['gallery_evidence']['variant']) or not same_image:
        raise ValueError('Gallery no longer matches the reviewed variant and primary photo')


def store_visual_photo(review, store, data, fence):
    identity, photo = data['identity'], data['photo']
    event = gallery_event(identity, data['observation'], photo)
    variant = event['gallery_evidence']['variant']
    sources = event['manifest']['images']
    source = sources[-1]
    thumbnail = data['observation']['photos'][photo-1]['thumbnail']
    original = data['observation']['photos'][photo-1]['source']
    def check(db):
        ordinal, pending = review.current(db)
        if pending != identity:
            raise ValueError('Visual candidate changed')
        row = db.execute("""SELECT o.body FROM card_v3_detail_observations o JOIN card_v3_details d
            USING(request_id,plan_digest,lease_epoch,ordinal) WHERE o.request_id=? AND o.plan_digest=?
            AND o.lease_epoch=? AND d.product_id=?""", (*review.key,identity.split(':')[1])).fetchone()
        if not row or not review.valid_detail(json.loads(row[0]),identity):
            raise ValueError('Current candidate detail required')
        if photo == 2:
            first = db.execute('SELECT metadata FROM visual_photos WHERE scope=? AND ordinal=? AND photo=1 AND sha IS NOT NULL',
                               (review.scope,ordinal)).fetchone()
            prior_photo = json.loads(first[0]) if first else {}
            if (prior_photo.get('variant') != variant or
                    gallery_image_identity(prior_photo.get('thumbnail'),'shein-us') !=
                    gallery_image_identity(data['observation']['photos'][0]['thumbnail'],'shein-us')):
                raise ValueError('Current variant primary photo required')
        meta = json.dumps(dict(detail=json.loads(row[0]),source=source,variant=variant,photo=photo,
                               thumbnail=thumbnail,image_kind='original' if source==original else 'thumbnail'),
                          sort_keys=True,ensure_ascii=False)
        prior = db.execute('SELECT metadata,sha FROM visual_photos WHERE scope=? AND ordinal=? AND photo=?',(review.scope,ordinal,photo)).fetchone()
        if prior and (json.loads(prior[0]).get('thumbnail')!=thumbnail or json.loads(prior[0])['variant']!=variant or not prior[1]):
            raise ValueError('Conflicting visual photo')
        return ordinal, meta, prior
    with closing(review.open()) as db:
        if check(db)[2]:
            return
    def fetch_image(url):
        raw = fetch_verified_source(url,'shein-us')
        with Image.open(io.BytesIO(raw)) as img:
            if img.format not in ('JPEG','PNG','WEBP') or min(img.size)<100 or img.width*img.height>30_000_000:
                raise ValueError('Invalid visual image')
            img.load()
        return raw
    try:
        raw = fetch_image(source)
    except (CollectorProgressError, ValueError, OSError):
        if source == thumbnail:
            raise
        source = thumbnail
        raw = fetch_image(source)
    file = Path(store._file(raw))
    with closing(review.open()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        fence()
        ordinal, meta, prior = check(db)
        if not prior:
            db.execute('''INSERT INTO visual_photos(id,scope,ordinal,photo,metadata,sha,file,observed_at,final_url)
                VALUES (?,?,?,?,?,?,?,?,?)''',(secrets.token_hex(16),review.scope,ordinal,photo,meta,
                    hashlib.sha256(raw).hexdigest(),file.name,datetime.now(timezone.utc).isoformat(),source))
