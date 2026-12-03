"""Consume explicit SHEIN page observations for the current candidate only."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import secrets
from PIL import Image

from .collector_import import _identity
from .collector_progress import CollectorProgressError
from .domain import gallery_image_identity, normalize_shein_variant, validate_gallery_evidence
from .gallery_download import fetch_verified_source


def gallery_event(identity, observed, photo=None):
    if not isinstance(observed, dict) or set(observed) != {'identity','detail_url','photos','variant'}:
        raise ValueError('Invalid gallery observation')
    pid, _ = _identity(observed['detail_url'], 'shein-us')
    if observed['identity'] != identity or identity != 'shein-us:' + pid:
        raise ValueError('Observation belongs to a different product')
    normalize_shein_variant(observed['variant'], pid)
    rows = observed['photos']
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise ValueError('Invalid gallery length')
    if photo is not None:
        if type(photo) is not int or not 1 <= photo <= min(2,len(rows)):
            raise ValueError('Invalid visual position')
        rows = [dict(row, source=row['source'] or row['thumbnail']) for row in rows[:photo]]
    images = [row['source'] for row in rows]
    proof = validate_gallery_evidence(dict(version='gallery_evidence_v2', platform='shein-us',
        identity=identity, variant=observed['variant'], photos=rows), 'shein-us', identity, images)
    return dict(identity=identity,detail_url=observed['detail_url'],
                manifest=dict(detail_url=observed['detail_url'],images=images),gallery_evidence=proof)


def reviewed_target(record, identity):
    verdicts = record.get('collector_evidence',{}).get('v3_observations',{}).get('photos',[])
    selected = [row for row in verdicts if row.get('identity')==identity and row.get('status')=='qualified']
    if len(selected)!=1 or not selected[0].get('selected_variant') or not selected[0].get('images'):
        raise ValueError('The original visual selection is unavailable')
    return selected[0]['selected_variant'], selected[0]['images'][0]['source']


def verify_reviewed_gallery(record, event):
    identity = event['identity']
    variant, source = reviewed_target(record, identity)
    normalize = lambda value: normalize_shein_variant(value, identity.split(':')[1])
    first = event['manifest']['images'][0]
    proof = next(v for v in record['collector_evidence']['v3_observations']['photos'] if v['identity']==identity)
    same_image = (gallery_image_identity(source,'shein-us') == gallery_image_identity(first,'shein-us')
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
            if not first or (json.loads(first[0])['variant'],gallery_image_identity(json.loads(first[0])['source'],'shein-us')) != (variant,gallery_image_identity(sources[0],'shein-us')):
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
