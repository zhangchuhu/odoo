"""Persist candidate photos separately from the browser and commit bound visual decisions."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import secrets
import sqlite3
from urllib.parse import urlsplit

from PIL import Image

from .collector_cli import collector_id
from .collector_import import _DETAIL, _identity, _number, validate_evidence_prefix, valid_detail_fields
from .collector_progress import _candidate_order, CollectorProgressError
from .domain import canonical_hash


def fail(code, message):
    raise CollectorProgressError(code, message)


def restore_visual_receipts(db,source_key,target_key,source_review,target_review,verify_photo):
    """Copy only confirmed decisions into a new request, keeping old records intact."""
    source_scopes=(source_review.scope,source_review.legacy_scope)
    for ordinal,raw in db.execute('SELECT ordinal,body FROM card_v3_visual_evidence WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY ordinal',target_key).fetchall():
        evidence=json.loads(raw); old=None;old_scope=None
        for scope in dict.fromkeys(source_scopes):
            row=db.execute('SELECT receipt FROM visual_verdicts WHERE scope=? AND ordinal=?',(scope,ordinal)).fetchone()
            if row and json.loads(row[0]).get('identity')==source_review.plan['platform']+':'+evidence['identity']:
                old=json.loads(row[0]);old_scope=scope;break
        if not old or old.get('classification')!=evidence['result']['level'] or not old.get('images'):
            raise ValueError('Historical visual decision is missing or changed')
        if db.execute('SELECT 1 FROM visual_verdicts WHERE scope=? AND ordinal=?',(target_review.scope,ordinal)).fetchone():
            continue
        images=[]
        for photo in old['images']:
            row=db.execute('SELECT photo,metadata,sha,file,observed_at,download_id,final_url FROM visual_photos WHERE id=? AND scope=? AND ordinal=?',(photo['receipt'],old_scope,ordinal)).fetchone()
            if not row or row[2]!=photo.get('sha256') or json.loads(row[1]).get('source')!=photo.get('source'):
                raise ValueError('Historical visual image is missing or changed')
            verify_photo(row[3],row[2])
            token=secrets.token_hex(16);suffix=Path(row[3]).suffix
            filename=f'Odoo-Research/{target_key[0]}/{target_key[2]}/{token}{suffix}'
            db.execute('INSERT INTO visual_photos(id,scope,ordinal,photo,metadata,download,sha,file,observed_at,download_id,final_url) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                       (token,target_review.scope,ordinal,row[0],row[1],filename,row[2],row[3],row[4],row[5],row[6]))
            images.append(dict(receipt=token,source=photo['source'],sha256=photo['sha256']))
        saved=dict(old,images=images)
        db.execute('INSERT INTO visual_verdicts(scope,ordinal,submission,digest,receipt) VALUES (?,?,?,?,?)',
                   (target_review.scope,ordinal,'restored-'+secrets.token_hex(16),canonical_hash(saved),json.dumps(saved)))


class InvalidCandidateVerdict(ValueError):
    """A caller-supplied card-v3 verdict failed candidate input validation."""

    def __init__(self, reason='Invalid card-v3 verdict'):
        super().__init__('Invalid card-v3 verdict')
        self.reason = reason


class ThumbnailUnavailable(ValueError):
    pass


class VisualCandidate:
    def __init__(self, ledger, key, plan, config, claim):
        self.ledger, self.key, self.plan, self.config, self.claim = ledger, key, plan, config, claim
        base=[claim[k] for k in ('id', 'snapshot_id', 'company_id', 'input_hash')] + [plan]
        self.legacy_scope=canonical_hash(base)
        self.scope=(canonical_hash(base+['visual-request-v1',key[0],key[2]])
                    if plan.get('strategy') in ('card-home-v4','shein-home-v1') else self.legacy_scope)

    def open(self):
        db = sqlite3.connect(self.ledger)
        db.execute("""CREATE TABLE IF NOT EXISTS visual_photos (
            id TEXT PRIMARY KEY, scope TEXT, ordinal INTEGER, photo INTEGER, metadata TEXT,
            download TEXT, sha TEXT, file TEXT, observed_at TEXT, download_id INTEGER, final_url TEXT, UNIQUE(scope, ordinal, photo))""")
        db.execute("""CREATE TABLE IF NOT EXISTS visual_verdicts (
            scope TEXT, ordinal INTEGER, submission TEXT, digest TEXT, receipt TEXT,
            PRIMARY KEY(scope, ordinal), UNIQUE(scope, submission))""")
        return db

    def current(self, db=None):
        if (self.plan['platform'] != 'mercado-libre-mx' and
                not (self.plan['platform']=='shein-us' and self.plan.get('strategy')=='shein-home-v1')):
            raise ValueError('Supported visual review required')
        if db is None:
            with closing(self.open()) as existing:
                return self.current(existing)
        if self.plan.get('strategy') in ('card-visual-v3','card-home-v4','shein-home-v1'):
            rows=[json.loads(row[0]) for row in db.execute('SELECT body FROM card_v3_details WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY ordinal',self.key)]
            eligible=[row for row in rows if row.get('status') in ('threshold_met','supplemental')]
            ordinal=db.execute('SELECT count(*) FROM card_v3_visual_evidence WHERE request_id=? AND plan_digest=? AND lease_epoch=?',self.key).fetchone()[0]
            from .card_sales_v3_pipeline import visual_budget
            if ordinal>=len(eligible) or ordinal>=visual_budget(db, self.key, self.plan, self.config):raise ValueError('No pending candidate')
            return ordinal,self.plan['platform']+':'+eligible[ordinal]['identity']
        if self.plan.get('strategy') == 'visual-v2':
            from .visual_v2_checkpoints import read_queries
            from .tab_receipt_store import TabReceiptStore
            table=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='inherited_query_cards'").fetchone()
            inherited=db.execute('SELECT 1 FROM inherited_query_cards WHERE request_id=? AND plan_digest=? AND lease_epoch=? LIMIT 1',self.key).fetchone() if table else None
            if inherited:
                queries=read_queries(db,self.key)
                if TabReceiptStore(str(self.ledger)).resume_index(*self.key[:2],queries,self.key[2],visual_v2=True)<len(queries):
                    raise ValueError('Recovered searches require current browser verification')
        _, recurrent, ordinal, finished = _candidate_order(db, self.key, self.plan, self.config)
        if finished or ordinal >= len(recurrent):
            raise ValueError('No pending candidate')
        if self.plan.get('strategy')=='staged-v1':
            from .collector_staged_policy import elapsed_seconds
            from .collector_progress import staged_in_flight
            elapsed=elapsed_seconds(db,self.key)
            if elapsed>=3600 and not staged_in_flight(db,self.key,self.plan['platform']+':'+recurrent[ordinal],elapsed):
                raise ValueError('Collection time budget exhausted')
        return ordinal, self.plan['platform'] + ':' + recurrent[ordinal]

    def native(self, broker, event, store, download_root):
        from .gallery_download import fetch_verified_source, read_slot, supported_url

        start = event['operation'] == 'visual_photo_start'
        fallback = not start and event.get('download_error') == 'gallery_download_filename_mismatch'
        base = {'operation','request_id','window_id','tab_id','session_id','native_origin'}
        fields = base | ({'detail','source','variant','photo'} if start else
                         {'receipt','download_error'} if fallback else
                         {'receipt','download_id','final_url','size'})
        def live():
            return (broker.watch_only and not broker.gallery_binding and not broker.conflict and
                    not broker.rebind_requested and broker.fence() and broker.anchor_guard_alive() and
                    broker.guard_alive(broker.session))
        origin=broker.peer_origin if self.plan.get('strategy')=='shein-home-v1' else broker.anchor_origin
        if (set(event) != fields or not origin or event['native_origin'] != origin or
                (event['request_id'],event['tab_id'],event['window_id'],event['session_id']) !=
                (self.key[0],broker.tab,broker.window,broker.session) or not live()):
            fail('visual_photo_binding_invalid','需要当前候选的有效浏览器绑定')
        with closing(self.open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            ordinal, identity = self.current(db)
            if start:
                detail, source, variant, photo = (event[k] for k in ('detail','source','variant','photo'))
                if (not valid_detail_fields(detail,shein_home=self.plan.get('strategy')=='shein-home-v1') or not self.valid_detail(detail,identity)
                        or not supported_url(source,self.plan['platform'])):
                    fail('visual_photo_candidate_invalid','商品身份、销量或图片来源未通过核验')
                if type(photo) is not int or not 1 <= photo <= (2 if self.primary_policy() else 100) or not isinstance(variant,str) or not 1 <= len(variant) <= 3500:
                    fail('visual_photo_candidate_invalid','规格或图片位置无效')
                prefix = db.execute('SELECT metadata FROM visual_photos WHERE scope=? AND ordinal=? AND photo=1',
                                    (self.scope,ordinal)).fetchone()
                if (photo != 1 and not prefix) or (prefix and json.loads(prefix[0])['variant'] != variant):
                    fail('visual_photo_variant_invalid','先确认同一规格的首图')
                metadata = json.dumps(dict(detail=detail,source=source,variant=variant,photo=photo),sort_keys=True,ensure_ascii=False)
                old = db.execute('SELECT id,metadata,download,sha FROM visual_photos WHERE scope=? AND ordinal=? AND photo=?',
                                 (self.scope,ordinal,photo)).fetchone()
                if old:
                    receipt, prior, filename, sha = old
                    if prior != metadata:
                        fail('visual_photo_conflict','该位置已有不同的图片凭证')
                else:
                    receipt = secrets.token_hex(16)
                    suffix = Path(urlsplit(source).path).suffix.lower()
                    suffix = suffix if suffix in ('.png','.jpg','.jpeg','.webp') else '.jpg'
                    filename = f'Odoo-Research/{self.key[0]}/{self.key[2]}/{receipt}{suffix}'
                    db.execute('''INSERT INTO visual_photos (id,scope,ordinal,photo,metadata,download,observed_at)
                               VALUES (?,?,?,?,?,?,?)''',
                               (receipt,self.scope,ordinal,photo,metadata,filename,datetime.now(timezone.utc).isoformat()))
                    sha = None
                return dict(ok=True,receipt=receipt,confirmed=bool(sha),source=source,filename=filename,token=receipt)
            receipt = event['receipt']
            row = db.execute('SELECT metadata,download,sha FROM visual_photos WHERE id=? AND scope=? AND ordinal=?',
                             (receipt,self.scope,ordinal)).fetchone()
            if not row or (not fallback and (type(event['download_id']) is not int or event['download_id'] < 0 or
                    type(event['size']) is not int or not supported_url(event['final_url'],self.plan['platform']))):
                fail('visual_photo_download_invalid','原下载回执不可核验')
            if row[2]:
                return dict(ok=True,receipt=receipt,sha256=row[2])
            final_url = json.loads(row[0])['source'] if fallback else event['final_url']
            raw = (fetch_verified_source(final_url,self.plan['platform']) if fallback
                   else read_slot(download_root,row[1].split('/'),event['size']))
            try:
                with Image.open(io.BytesIO(raw)) as image:
                    if image.format not in ('JPEG','PNG','WEBP') or min(image.size) < 100 or image.width*image.height > 30_000_000:
                        fail('visual_photo_download_invalid','原图格式或尺寸无效')
                    image.load()
            except (OSError, Image.DecompressionBombError) as error:
                raise CollectorProgressError('visual_photo_download_invalid','原图文件无法解码') from error
            file = store._file(raw)
            sha = hashlib.sha256(raw).hexdigest()
            if not live():
                fail('visual_photo_binding_invalid','浏览器绑定已失效')
            db.execute('UPDATE visual_photos SET sha=?,file=?,download_id=?,final_url=? WHERE id=?',
                       (sha,Path(file).name,event.get('download_id'),final_url,receipt))
            return dict(ok=True,receipt=receipt,sha256=sha,**({'source_method':'host_verified_source'} if fallback else {}))

    def primary_policy(self):
        return self.plan.get('strategy')=='shein-home-v1' and self.claim.get('shein_collection_policy')=='primary-v1'

    def valid_detail(self, detail, identity):
        try:
            product, _ = _identity(detail['detail_url'],self.plan['platform'])
            if self.plan.get('strategy')=='shein-home-v1' or self.config.get('card_only'):
                from .visual_v3_finalize import validate_shein_result_evidence
                with closing(sqlite3.connect(self.ledger)) as db:
                    queue=db.execute('SELECT body FROM card_v3_queue WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND product_id=?',(*self.key,product)).fetchone()
                    decision=db.execute('SELECT body FROM card_v3_details WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND product_id=?',(*self.key,product)).fetchone()
                if not queue or not decision:return False
                saved=json.loads(decision[0])
                if saved.get('card_only'):
                    from .card_only import evidence
                    proof=evidence(json.loads(queue[0]),self.config)
                    if not proof or proof[0]!=detail or proof[1]!=saved:return False
                else:
                    validate_shein_result_evidence(json.loads(queue[0]),saved,detail,self.config)
                threshold_ok=True
            elif self.plan.get('strategy') in ('card-visual-v3','card-home-v4'):
                from .card_sales_v3 import parse_sales, classify_detail
                sold=parse_sales(detail['sold_display']);threshold_ok=classify_detail(sold,self.config['min_sold'],sales_text=detail['sold_display'],include_plus_hundred=self.plan.get('strategy')=='card-home-v4')!='exclude'
            else:
                sold=_number(detail['sold_display']);threshold_ok=sold and sold[0]>=self.config['min_sold']
            return (detail.get('identity') == identity == self.plan['platform'] + ':' + product and
                    detail.get('product_id') == product and isinstance(detail.get('title'),str) and detail['title'].strip() and
                    bool(threshold_ok))
        except (TypeError,KeyError,ValueError):
            return False

    def photo(self, directory, filename, sha):
        from .gallery_download import read_slot
        if not re.fullmatch(r'[0-9a-f]{64}\.(?:jpg|png|webp)',filename) or not filename.startswith(sha+'.'):
            raise ValueError('Invalid photo receipt')
        raw = read_slot(directory,(filename,))
        if hashlib.sha256(raw).hexdigest() != sha:
            raise ValueError('Photo digest changed')
        return raw

    def card_thumbnail_crop(self, db, store, card):
        # A scroll step can expose the sales badge after the photo has left
        # the viewport. Reuse a complete view of this exact product image.
        photos=db.execute("""SELECT b.body,e.screenshot_file,e.screenshot_sha,e.width,e.height
            FROM card_v3_batches b JOIN card_v3_batch_evidence e
            USING(request_id,plan_digest,lease_epoch,query_index,page,batch_index)
            WHERE b.request_id=? AND b.plan_digest=? AND b.lease_epoch=?
            ORDER BY b.query_index,b.page,b.batch_index""",self.key)
        best=None
        for body,name,sha,width,height in photos:
            for observed in json.loads(body):
                if (observed['product_id']!=card['product_id']
                        or observed.get('thumbnail_url')!=card.get('thumbnail_url')):
                    continue
                box=observed.get('thumbnail_bbox')
                if not isinstance(box,list) or len(box)!=4 or any(type(v) is not int for v in box):
                    continue
                x,y,w,h=box
                cx,cy,cw,ch=observed['bbox']
                if (min(w,h)<32 or x<cx or y<cy or x+w>cx+cw+1 or y+h>cy+ch+1
                        or min(x,y)<=0 or x+w>=width or y+h>=height):
                    continue
                if best is None or w*h>best[0]:
                    best=(w*h,name,sha,width,height,(x,y,x+w,y+h))
        if best is None:
            return None
        _,name,sha,width,height,box=best
        raw=self.photo(store.files,name,sha)
        with Image.open(io.BytesIO(raw)) as img:
            if img.size!=(width,height) or img.format!='JPEG':
                raise ValueError('Search screenshot changed')
            buffer=io.BytesIO()
            img.crop(box).save(buffer,format='PNG')
            return buffer.getvalue()

    def stage_card_photo(self,store,fence,*,ranked=None):
        from .gallery_download import fetch_verified_source
        from .card_only import evidence, WHERE
        with closing(self.open()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            try:
                ordinal,identity=self.current(db) if ranked is None else (ranked[0],'shein-us:'+ranked[1])
            except ValueError as exc:
                if str(exc)=='No pending candidate':
                    return
                raise
            pid=identity.split(':',1)[1]
            row=db.execute('SELECT body FROM card_v3_queue'+WHERE+' AND product_id=?',(*self.key,pid)).fetchone()
            card=json.loads(row[0])
            proof=evidence(card,self.config)
            if not proof:
                raise ValueError('Search card qualification changed')
            source=card['thumbnail_url']
            meta=dict(detail=proof[0], source=source, photo=1, thumbnail=source,
                      image_kind='card_thumbnail',variant=card.get('selected_variant'))
            prior=db.execute('SELECT metadata FROM visual_photos WHERE scope=? AND ordinal=? AND photo=1',
                             (self.scope,ordinal)).fetchone()
            if prior:
                if json.loads(prior[0])!=meta:
                    raise ValueError('Search card thumbnail changed')
                return
            fence()
            raw=self.card_thumbnail_crop(db,store,card)
            try:
                if raw is None:
                    raw=fetch_verified_source(source, self.plan['platform'], card_thumbnail=True)
                with Image.open(io.BytesIO(raw)) as img:
                    if img.format not in ('PNG','JPEG','WEBP') or min(img.size)<32 or img.width*img.height>30_000_000:
                        raise ValueError('Invalid card thumbnail')
                    img.verify()
            except (ValueError,OSError,SyntaxError,Image.DecompressionBombError) as exc:
                if ranked is None:
                    raise
                raise ThumbnailUnavailable('Invalid card thumbnail') from exc
            name=Path(store._file(raw)).name
            fence()
            db.execute("""INSERT INTO visual_photos(id,scope,ordinal,photo,metadata,sha,file,observed_at,final_url)
                VALUES (?,?,?,?,?,?,?,?,?)""",(secrets.token_hex(16),self.scope,ordinal,1,json.dumps(meta),
                    hashlib.sha256(raw).hexdigest(),name,datetime.now(timezone.utc).isoformat(),source))

    def status(self, store, directory):
        with closing(self.open()) as db:
            try:
                ordinal, identity = self.current(db)
            except ValueError as exc:
                if str(exc) == 'No pending candidate' and self.plan.get('strategy') in ('card-home-v4','shein-home-v1'):
                    return {'state': 'no_pending_visual'}
                raise
            rows = db.execute('SELECT id,metadata,sha,file FROM visual_photos WHERE scope=? AND ordinal=? AND sha IS NOT NULL ORDER BY photo',
                              (self.scope,ordinal)).fetchall()
        images = []
        for receipt, raw, sha, file in rows:
            meta = json.loads(raw)
            if not self.valid_detail(meta['detail'],identity):
                raise ValueError('Stored evidence belongs to another candidate')
            data = self.photo(store.files,file,sha)
            target = Path(directory) / ('candidate-'+file)
            try:
                with target.open('xb') as stream:
                    stream.write(data)
            except FileExistsError:
                if target.is_symlink() or target.read_bytes() != data:
                    raise ValueError('Staged photo changed')
            images.append(dict(receipt=receipt,sha256=sha,path=str(target),source=meta['source'],photo=meta['photo'],
                               **({'image_kind':meta['image_kind']} if 'image_kind' in meta else {})))
        result=dict(identity=identity,ordinal=ordinal,images=images)
        if rows and meta.get('image_kind')=='card_thumbnail':
            result.update(title=meta['detail']['title'],card_url=meta['detail']['detail_url'],selected_variant=meta['variant'])
        return result

    def durable_photo_count(self):
        with closing(self.open()) as db:
            return db.execute('SELECT COUNT(*) FROM visual_photos WHERE scope=? AND sha IS NOT NULL',
                              (self.scope,)).fetchone()[0]

    def reuse_first_photo(self, store, identity, source, variant):
        with closing(self.open()) as db:
            rows = db.execute('''SELECT p.metadata,p.sha,p.file,v.receipt
                FROM visual_photos p JOIN visual_verdicts v ON p.scope=v.scope AND p.ordinal=v.ordinal
                WHERE p.scope=? AND p.photo=1 AND p.sha IS NOT NULL''', (self.scope,)).fetchall()
        for raw, sha, file, receipt in rows:
            meta = json.loads(raw)
            if (json.loads(receipt)['status']=='qualified' and meta['detail']['identity']==identity
                    and meta.get('image_kind')!='card_thumbnail' and meta['source']==source and meta['variant']==variant):
                try:
                    return self.photo(store.files,file,sha)
                except (OSError,ValueError):
                    return None
        return None

    def submit(self, data, store, fence, *, verify_page=None):
        if self.plan.get('strategy') in ('card-visual-v3','card-home-v4','shein-home-v1'):
            return self.submit_card_v3(data,store,fence,verify_page=verify_page)
        if self.plan.get('strategy') == 'visual-v2':
            return self.submit_visual_v2(data,store,fence)
        keys = {'submission_id','receipts','status','reason','category','match_level','features'}
        if (set(data) != keys or not isinstance(data['submission_id'],str) or
                not re.fullmatch(r'[A-Za-z0-9_-]{12,80}',data['submission_id']) or
                not isinstance(data['receipts'],list) or not 1 <= len(data['receipts']) <= 8 or
                any(not isinstance(r,str) or not re.fullmatch(r'[0-9a-f]{32}',r) for r in data['receipts']) or
                len(set(data['receipts'])) != len(data['receipts']) or
                len(json.dumps(data,ensure_ascii=False,allow_nan=False).encode()) > 12000):
            raise ValueError('Invalid visual verdict')
        digest = canonical_hash(data)
        with closing(self.open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            prior = db.execute('SELECT digest,receipt FROM visual_verdicts WHERE scope=? AND submission=?',
                               (self.scope,data['submission_id'])).fetchone()
            if prior:
                if prior[0] != digest:
                    raise ValueError('Visual decision submission conflict')
                replay = json.loads(prior[1])
                row = db.execute('''SELECT body FROM collector_details
                    WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND detail_index=?''',
                    (*self.key,replay['ordinal'])).fetchone()
                if not row or canonical_hash(json.loads(row[0])) != replay['detail_digest']:
                    raise ValueError('Original decision has not been restored to the current lease')
                return replay
            ordinal, identity = self.current(db)
            if db.execute('SELECT 1 FROM visual_verdicts WHERE scope=? AND ordinal=?',(self.scope,ordinal)).fetchone():
                raise ValueError('Candidate already has a submitted verdict')
            metadata = []
            photo_receipts = []
            for receipt in data['receipts']:
                row = db.execute('SELECT metadata,sha,file FROM visual_photos WHERE id=? AND scope=? AND ordinal=? AND sha IS NOT NULL',
                                 (receipt,self.scope,ordinal)).fetchone()
                if not row:
                    raise ValueError('Unverified or unrelated photo')
                self.photo(store.files,row[2],row[1])
                meta = json.loads(row[0])
                metadata.append(meta)
                photo_receipts.append(dict(receipt=receipt,source=meta['source'],sha256=row[1]))
            detail = metadata[0]['detail'].copy()
            if metadata[0]['photo'] != 1 or not self.valid_detail(detail,identity) or any(
                    m['detail'] != metadata[0]['detail'] or m['variant'] != metadata[0]['variant'] for m in metadata):
                raise ValueError('Visual review requires the verified first photo of the candidate')
            if data['status'] == 'qualified':
                if data['reason'] is not None:
                    raise ValueError('Qualified candidate cannot have a rejection reason')
            elif data['status'] != 'rejected' or data['reason'] not in ('visual_category_mismatch','imagery_ambiguous_or_inaccessible'):
                raise ValueError('Invalid visual outcome')
            detail.update(status=data['status'],reason=data['reason'],visual_category_code=data['category'],
                          match_level=data['match_level'],visual_features=data['features'])
            where = ' WHERE request_id=? AND plan_digest=? AND lease_epoch=?'
            cards = [json.loads(b) for b, in db.execute('SELECT body FROM query_cards'+where+' ORDER BY query_index',self.key)]
            details = [json.loads(b) for b, in db.execute('SELECT body FROM collector_details'+where+' ORDER BY detail_index',self.key)]
            task = collector_id(self.key[0])
            staged=self.plan.get('strategy')=='staged-v1'
            if staged:
                from .collector_progress import _expanded_queries
                from .collector_import import validate_staged_evidence_prefix
                extra=_expanded_queries(db,self.key,cards)
            else: extra=[]
            evidence = dict(task_record_id=task,platform=self.plan['platform'],details=details+[detail],
                            queries=[dict(query=q,observations=c) for q,c in zip(self.plan['queries']+extra,cards)])
            args=(evidence,task,self.plan['platform'],self.plan['queries'])
            if staged:args+=(extra,)
            args+=(self.plan['category'],datetime.now(timezone.utc).isoformat())
            (validate_staged_evidence_prefix if staged else validate_evidence_prefix)(*args,**{k:self.config[k] for k in
                                     ('result_limit','min_sold','min_reviews','min_rating')})
            if len(json.dumps(evidence,ensure_ascii=False).encode()) > 900000:
                raise ValueError('Evidence exceeds stage limit')
            fence()
            receipt = dict(submission_id=data['submission_id'],identity=identity,ordinal=ordinal,status=data['status'],
                           detail_digest=canonical_hash(detail),images=photo_receipts,
                           saved_at=datetime.now(timezone.utc).isoformat())
            db.execute('INSERT INTO collector_details VALUES (?,?,?,?,?)',(*self.key,ordinal,json.dumps(detail,ensure_ascii=False)))
            if staged and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='staged_detail_reservations'").fetchone():
                db.execute('DELETE FROM staged_detail_reservations'+where,self.key)
            db.execute('INSERT INTO visual_verdicts VALUES (?,?,?,?,?)',
                       (self.scope,ordinal,data['submission_id'],digest,json.dumps(receipt)))
            return receipt

    def verified_submission_page(self, db, submission, receipts, verify_page):
        """Probe outside the write transaction, then compare again under the lock."""
        if db.execute('SELECT 1 FROM visual_verdicts WHERE scope=? AND submission=?',(self.scope,submission)).fetchone():
            return None
        failed = db.execute("""SELECT 1 FROM card_v3_details d, json_each(d.body,'$.visual_failures') f
            WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND json_extract(f.value,'$.attempt_id')=?""",
            (*self.key,submission)).fetchone()
        if failed:
            return None
        ordinal, identity = self.current(db)
        sources = []
        variant = None
        for position, receipt in enumerate(receipts):
            photo = db.execute('SELECT photo,metadata FROM visual_photos WHERE scope=? AND ordinal=? AND id=? AND sha IS NOT NULL',
                               (self.scope,ordinal,receipt)).fetchone()
            if not photo:
                raise ValueError('Unverified candidate photo')
            meta = json.loads(photo[1])
            if (meta['detail']['identity'] != identity or (position == 0 and photo[0] != 1)
                    or (position and meta['variant'] != variant)):
                raise ValueError('Visual review requires verified candidate photo')
            variant = meta['variant']
            sources.append(meta['source'])
        if not verify_page(identity,variant,sources):
            raise ValueError('Visual page verification required')
        return identity

    def recover_invalid_shein_verdict(self, data, store, fence, *, verify_page, reason='Invalid card-v3 verdict'):
        """Charge only a malformed verdict bound to a verified current first photo."""
        if self.plan.get('strategy') != 'shein-home-v1':
            raise ValueError('Invalid card-v3 verdict')
        submission = data.get('submission_id')
        receipts = data.get('receipts')
        if (set(data) != {'submission_id','receipts','candidate_primary','secondary','styles','occasions','features'}
                or not isinstance(submission,str) or not re.fullmatch(r'[A-Za-z0-9_-]{12,80}',submission)
                or not isinstance(receipts,list) or not 1 <= len(receipts) <= 8
                or any(not isinstance(token,str) or not re.fullmatch(r'[0-9a-f]{32}',token) for token in receipts)):
            raise ValueError('Invalid card-v3 verdict')
        digest = canonical_hash(data)
        where = ' WHERE request_id=? AND plan_digest=? AND lease_epoch=?'
        with closing(self.open()) as db, db:
            verified_identity = self.verified_submission_page(db,submission,receipts,verify_page)
            db.execute('BEGIN IMMEDIATE')
            rows = [(i,json.loads(raw)) for i,raw in db.execute(
                'SELECT ordinal,body FROM card_v3_details'+where+' ORDER BY ordinal',self.key)]
            for _, row in rows:
                for prior in row.get('visual_failures',[]):
                    if prior.get('code')=='visual_invalid_input' and prior['attempt_id'] == submission:
                        if prior['digest'] != digest:
                            raise ValueError('Visual decision submission conflict')
                        return dict(identity='shein-us:'+row['identity'],decision=prior['decision'],code=prior['code'],reason=prior.get('reason','Invalid card-v3 verdict'))
            ordinal,identity = self.current(db)
            if identity != verified_identity:
                raise ValueError('Visual page verification required')
            index,row = next(pair for pair in rows if 'shein-us:'+pair[1]['identity'] == identity)
            original = db.execute('SELECT body FROM card_v3_detail_observations'+where+' AND ordinal=?',
                                  (*self.key,index)).fetchone()
            variant = None
            for position,token in enumerate(receipts):
                photo = db.execute('SELECT metadata,sha,file FROM visual_photos WHERE id=? AND scope=? AND ordinal=? AND sha IS NOT NULL',
                                   (token,self.scope,ordinal)).fetchone()
                if not photo:
                    raise ValueError('Unverified candidate photo')
                meta = json.loads(photo[0])
                if (not original or meta['detail'] != json.loads(original[0]) or not self.valid_detail(meta['detail'],identity)
                        or (position == 0 and meta['photo'] != 1) or (position and variant != meta['variant'])):
                    raise ValueError('Visual review requires verified candidate photo')
                self.photo(store.files,photo[2],photo[1])
                variant = meta['variant']
            failures = row.setdefault('visual_failures',[])
            previous = next((prior for i,prior in reversed(rows) if i < index and prior['review_decision'] in
                             ('threshold_met','supplemental')), {})
            if not failures and any(event.get('code')=='visual_invalid_input' for event in previous.get('visual_failures',[])):
                return dict(identity=identity,decision='wait',code='visual_invalid_input')
            decision = 'skipped' if failures else 'retry'
            failures.append(dict(attempt_id=submission,digest=digest,stage='visual',code='visual_invalid_input',
                                 timestamp=datetime.now(timezone.utc).isoformat(),decision=decision,reason=reason))
            if decision == 'skipped':
                row['status'] = 'exclude'
                from .shein_navigation_failure import release_skipped_photos
                release_skipped_photos(db, self.scope, ordinal, failures[-1])
            db.execute('UPDATE card_v3_details SET body=?'+where+' AND ordinal=?',(json.dumps(row),*self.key,index))
            if fence() is False:
                raise ValueError('Active lease required')
            return dict(identity=identity,decision=decision,code='visual_invalid_input',reason=reason)

    def submit_card_v3(self,data,store,fence,*,verify_page=None):
        from .collector_cli import validate_source
        from .collector_import import disallowed_term
        from .card_sales_v3_pipeline import record_visual_observation
        from .visual_v2_rules import REQUIRED,FLEXIBLE,compare_primary,validate_design_profile
        design=self.plan.get('design_profile')
        validate_design_profile(design,self.plan['category'])
        fields={'submission_id','receipts','candidate_primary','secondary','styles','occasions','features'}
        if (self.plan.get('strategy') == 'shein-home-v1' and isinstance(data,dict)
                and set(data) == fields | {'critical_conflict'}):
            # A different protocol's envelope can be corrected before page recovery.
            raise ValueError('Unexpected critical_conflict in SHEIN card-v3 verdict')
        if (not isinstance(data,dict) or set(data)!=fields or not isinstance(data['submission_id'],str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{12,80}',data['submission_id'])
                or not isinstance(data['receipts'],list) or not 1<=len(data['receipts'])<=(2 if self.primary_policy() else 8)
                or any(not isinstance(token,str) or not re.fullmatch(r'[0-9a-f]{32}',token) for token in data['receipts'])
                or len(set(data['receipts']))!=len(data['receipts']) or not isinstance(data['candidate_primary'],dict)
                or set(data['candidate_primary'])!=set(REQUIRED+FLEXIBLE)
                or any(not isinstance(data[k],list) or len(data[k])>30 or any(not isinstance(v,str) or not v.strip() or len(v)>100 or disallowed_term(v) for v in data[k]) for k in ('secondary','styles','occasions','features'))
                or len(json.dumps(data,ensure_ascii=False,allow_nan=False).encode())>12000):raise InvalidCandidateVerdict()
        if self.plan.get('strategy')=='shein-home-v1':
            # The source has passed the same field and attribute bounds above.
            try:
                compare_primary(design['primary'],data['candidate_primary'])
            except ValueError as exc:
                raise InvalidCandidateVerdict(str(exc)) from exc
        validate_source(store.inspect(self.key[0]),self.claim,self.plan)
        digest=canonical_hash(data)
        def live():return fence() is not False
        with closing(self.open()) as db,db:
            verified_identity = self.verified_submission_page(db,data['submission_id'],data['receipts'],verify_page) if verify_page else None
            db.execute('BEGIN IMMEDIATE')
            prior=db.execute('SELECT digest,receipt FROM visual_verdicts WHERE scope=? AND submission=?',(self.scope,data['submission_id'])).fetchone()
            if prior:
                if prior[0]!=digest or not live():raise ValueError('Visual decision conflict')
                saved=json.loads(prior[1])
                evidence=db.execute('SELECT body FROM card_v3_visual_evidence WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND ordinal=?',(*self.key,saved['ordinal'])).fetchone()
                if not evidence or json.loads(evidence[0]).get('identity')!=saved['identity'].split(':',1)[1]:
                    raise ValueError('Visual decision has not been restored')
                for image in saved['images']:
                    row=db.execute('SELECT sha,file FROM visual_photos WHERE id=? AND scope=? AND ordinal=?',(image['receipt'],self.scope,saved['ordinal'])).fetchone()
                    if not row or row[0]!=image['sha256']:raise ValueError('Visual photo receipt missing')
                    self.photo(store.files,row[1],row[0])
                return saved
            ordinal,identity=self.current(db)
            if verify_page is not None and identity!=verified_identity:
                raise ValueError('Visual page verification required')
            metadata=[];photo_receipts=[]
            for token in data['receipts']:
                row=db.execute('SELECT metadata,sha,file FROM visual_photos WHERE id=? AND scope=? AND ordinal=? AND sha IS NOT NULL',(token,self.scope,ordinal)).fetchone()
                if not row:raise ValueError('Unverified candidate photo')
                self.photo(store.files,row[2],row[1]);meta=json.loads(row[0]);metadata.append(meta)
                photo_receipts.append(dict(receipt=token,source=meta['source'],sha256=row[1]))
            detail=metadata[0]['detail']
            if metadata[0]['photo']!=1 or not self.valid_detail(detail,identity) or any(m['detail']!=detail or m['variant']!=metadata[0]['variant'] for m in metadata):
                raise ValueError('Visual review requires verified candidate photo')
            saved=[json.loads(r[0]) for r in db.execute('SELECT body FROM card_v3_details WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY ordinal',self.key)]
            eligible=[row for row in saved if row['status']!='exclude']
            if (ordinal>=len(eligible) or eligible[ordinal]['identity']!=identity.split(':',1)[1]
                    or (self.plan.get('strategy')!='shein-home-v1' and eligible[ordinal]['sales_text']!=detail['sold_display'])):
                raise ValueError('Candidate detail differs from confirmed observation')
            index=next(i for i,row in enumerate(saved) if row['identity']==eligible[ordinal]['identity'])
            original=db.execute('SELECT body FROM card_v3_detail_observations WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND ordinal=?',(*self.key,index)).fetchone()
            if not original or json.loads(original[0])!=detail:raise ValueError('Candidate page evidence differs')
            source_style=list(dict.fromkeys((design['styles'] or [])+(design['occasions'] or [])))
            candidate_style=list(dict.fromkeys(data['styles']+data['occasions']))
            outcome=record_visual_observation(db,self.key,ordinal,eligible[ordinal]['identity'],design['primary'],data['candidate_primary'],
                design['secondary'],data['secondary'],source_style,candidate_style,fence=live,strict=self.primary_policy(),
                rules_version=self.plan.get('visual_rules_version'),homepage_rounds=self.config.get('homepage_rounds',False))
            if not live():raise ValueError('Current lease required')
            existing=db.execute('SELECT receipt FROM visual_verdicts WHERE scope=? AND ordinal=?',(self.scope,ordinal)).fetchone()
            if existing:
                previous=json.loads(existing[0])
                if (previous.get('identity')!=identity or previous.get('classification')!=outcome['level']
                        or previous.get('images')!=photo_receipts):
                    raise ValueError('Existing visual decision conflicts with current candidate')
                return previous
            receipt=dict(submission_id=data['submission_id'],identity=identity,ordinal=ordinal,classification=outcome['level'],
                         status='qualified' if outcome['level'] in ('highly_similar','competitor','broad_competitor') else 'rejected',images=photo_receipts,
                         saved_at=datetime.now(timezone.utc).isoformat())
            db.execute('INSERT INTO visual_verdicts VALUES (?,?,?,?,?)',(self.scope,ordinal,data['submission_id'],digest,json.dumps(receipt)))
            if not live():raise ValueError('Current lease required')
            return receipt

    def submit_visual_v2(self, data, store, fence):
        from .collector_import import disallowed_term
        from .visual_v2_checkpoints import read_queries
        from .visual_v2_outcomes import save_decision
        from .visual_v2_rules import REQUIRED, FLEXIBLE
        keys={'submission_id','receipts','candidate_primary','secondary','styles','occasions','critical_conflict','features'}
        if (not isinstance(data,dict) or set(data)!=keys or not isinstance(data['submission_id'],str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{12,80}',data['submission_id'])
                or not isinstance(data['receipts'],list) or not 1<=len(data['receipts'])<=8
                or any(not isinstance(r,str) or not re.fullmatch(r'[0-9a-f]{32}',r) for r in data['receipts'])
                or len(set(data['receipts']))!=len(data['receipts']) or not isinstance(data['candidate_primary'],dict)
                or set(data['candidate_primary'])!=set(REQUIRED+FLEXIBLE)
                or type(data['critical_conflict']) is not bool or not isinstance(data['features'],list)
                or any(not isinstance(x,str) or not x.strip() or disallowed_term(x) for x in data['features'])
                or len(json.dumps(data,ensure_ascii=False,allow_nan=False).encode())>12000):
            raise ValueError('Invalid visual-v2 verdict')
        digest=canonical_hash(data)
        def live(): return fence() is not False
        with closing(self.open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            prior=db.execute('SELECT digest,receipt FROM visual_verdicts WHERE scope=? AND submission=?',
                             (self.scope,data['submission_id'])).fetchone()
            if prior:
                if prior[0]!=digest: raise ValueError('Visual decision submission conflict')
                receipt=json.loads(prior[1])
                row=db.execute('SELECT body FROM collector_details WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND detail_index=?',
                               (*self.key,receipt['ordinal'])).fetchone()
                if not row or canonical_hash(json.loads(row[0]))!=receipt['detail_digest']:
                    raise ValueError('Original decision has not been restored')
                if not live():raise ValueError('Current decision fence required')
                return receipt
            ordinal,identity=self.current(db)
            metadata=[];photo_receipts=[]
            for token in data['receipts']:
                row=db.execute('SELECT metadata,sha,file FROM visual_photos WHERE id=? AND scope=? AND ordinal=? AND sha IS NOT NULL',
                               (token,self.scope,ordinal)).fetchone()
                if not row:raise ValueError('Unverified or unrelated photo')
                self.photo(store.files,row[2],row[1]);meta=json.loads(row[0]);metadata.append(meta)
                photo_receipts.append(dict(receipt=token,source=meta['source'],sha256=row[1]))
            detail=metadata[0]['detail'].copy()
            if metadata[0]['photo']!=1 or not self.valid_detail(detail,identity) or any(
                    m['detail']!=metadata[0]['detail'] or m['variant']!=metadata[0]['variant'] for m in metadata):
                raise ValueError('Visual review requires the verified first photo of the candidate')
            design=self.plan['design_profile'];queries=read_queries(db,self.key)
            outcome=save_decision(db,self.key,[str(i) for i in range(len(queries))],identity.split(':',1)[1],
                design['primary'],data['candidate_primary'],design['secondary'],data['secondary'],design['styles'],data['styles'],
                design['occasions'],data['occasions'],fence=live,critical_conflict=data['critical_conflict'])
            qualified=outcome in ('highly_similar','competitor')
            if qualified and not data['features']: raise ValueError('Qualifying evidence requires visual features')
            detail.update(status='qualified' if qualified else 'rejected',reason=None if qualified else
                          'visual_review_required' if outcome=='review' else 'visual_mismatch',
                          visual_category_code=self.plan['category'] if qualified else None,
                          match_level=('高度相似' if outcome=='highly_similar' else '类似竞品') if qualified else None,
                          visual_features=data['features'] if qualified else None)
            if not live():raise ValueError('Current decision fence required')
            receipt=dict(submission_id=data['submission_id'],identity=identity,ordinal=ordinal,status=detail['status'],
                         classification=outcome,detail_digest=canonical_hash(detail),images=photo_receipts,
                         saved_at=datetime.now(timezone.utc).isoformat())
            db.execute('INSERT INTO collector_details VALUES (?,?,?,?,?)',(*self.key,ordinal,json.dumps(detail,ensure_ascii=False)))
            db.execute('INSERT INTO visual_verdicts VALUES (?,?,?,?,?)',(self.scope,ordinal,data['submission_id'],digest,json.dumps(receipt)))
            return receipt
