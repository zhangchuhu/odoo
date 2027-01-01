"""Persistent verified gallery library. URLs are provenance, never fetch targets."""
import base64
from collections import Counter, defaultdict
import copy
import hashlib
import io
import json
import logging
import math
from decimal import Decimal, InvalidOperation
import re
import uuid
from PIL import Image, UnidentifiedImageError, WebPImagePlugin  # Register WebP after Odoo preinitializes Pillow.
from psycopg2.errors import DeadlockDetected, SerializationFailure
from urllib.parse import urlsplit
from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from .optimization import PREFIX, ExactJson, bounded, MAX_BINARY
from ..domain import DomainError, canonical_hash, validate_gallery, validate_result, card_v3_tier_valid
from ..domain.operator_progress import merge_progress
from ..domain.historical_rating import historical_rating
from ..domain.media_store import public_urls
from ..domain import library_categories as categories


_logger = logging.getLogger(__name__)


def _same_verified_gallery(previous, candidate):
    if not isinstance(previous,dict) or not isinstance(candidate,dict):return False
    if any(previous.get(key)!=candidate.get(key) or not isinstance(candidate.get(key),str) or not candidate[key] for key in ('platform','item_id')):return False
    old=previous.get('images');new=candidate.get('images')
    if not isinstance(old,list) or not isinstance(new,list) or not old or len(old)!=len(new):return False
    for first,second in zip(old,new):
        if not isinstance(first,dict) or not isinstance(second,dict):return False
        source=first.get('source');digest=first.get('sha256')
        if not isinstance(source,str) or not source or not isinstance(digest,str) or not re.fullmatch(r'[0-9a-f]{64}',digest):return False
        if (source,digest)!=(second.get('source'),second.get('sha256')):return False
    return True


def _visible_review_lower_bound(value):
    if not isinstance(value, str) or len(value) > 100:
        return None
    match = re.fullmatch(r'\s*(\+)?\s*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(k|mil)?\s*(\+)?\s*', value, re.I)
    if not match or ('.' in match.group(2) and not match.group(3)):
        return None
    try:
        amount = Decimal(match.group(2).replace(',', '')) * (1000 if match.group(3) else 1)
        return int(amount) if amount == amount.to_integral_value() else None
    except (InvalidOperation, ValueError, OverflowError):
        return None


def _validate_card_candidate(candidate, config):
    platform = config['platform']
    if candidate.get('platform') != platform or candidate.get('sales_tier') != 'threshold_met':
        raise ValidationError('卡片筛选仅接受目标平台的达标商品')
    sold = candidate.get('sold_lower_bound')
    if type(sold) is not int or sold < config['min_sold']:
        raise ValidationError('卡片销量缺失或不足')
    if config.get('homepage_rounds'):
        return
    if platform == 'shein-us':
        reviews = candidate.get('review_count')
        if reviews is None:
            reviews = _visible_review_lower_bound(candidate.get('reviews_display'))
        if type(reviews) is not int or reviews < config['min_reviews']:
            raise ValidationError('卡片评价数缺失或不足')
    else:
        rating = candidate.get('rating')
        if type(rating) not in (int, float) or not config['min_rating'] <= rating <= 5:
            raise ValidationError('卡片评分缺失或不足')


def verified_image(raw, mime_type, dimensions=None):
    try:
        if len(raw) > MAX_BINARY:
            raise ValueError('Image exceeds 8 MiB')
        image = Image.open(io.BytesIO(raw))
        if Image.MIME.get(image.format) != mime_type or image.width * image.height > 40_000_000:
            raise ValueError('Unsupported image MIME or dimensions')
        if dimensions and image.size != dimensions:
            raise ValueError('Image dimensions do not match evidence')
        image.verify()
        with Image.open(io.BytesIO(raw)) as decoded:
            decoded.load()
            return decoded.size
    except (ValueError, OSError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise ValidationError('图片内容、尺寸或媒体类型无法验证') from exc


def platform_key(value):
    key = str(value or '').strip().casefold()
    aliases = {'mlm': 'mercado libre méxico', 'mercado libre mexico': 'mercado libre méxico',
               'mercado-libre-mx': 'mercado libre méxico', 'shein-us': 'shein us',
               'shein-mx': 'shein mx', 'shein méxico': 'shein mx', 'shein mexico': 'shein mx'}
    return aliases.get(key, key)


class ImportBatch(models.Model):
    _inherit = PREFIX + 'batch'
    external_import_key = fields.Char(index=True, readonly=True)
    _unique_external_import = models.Constraint('UNIQUE(company_id, external_import_key)', 'External table batch already exists')


class CollectionCompanyFence(models.Model):
    _name = PREFIX + 'collection.company.fence'
    _inherit = PREFIX + 'protected'
    _description = 'Collection company concurrency fence'
    _internal_only = True
    version = fields.Integer(default=0, required=True)
    _unique_company = models.Constraint('UNIQUE(company_id)', 'Collection company fence already exists')


class CollectionImportReceipt(models.Model):
    _name = PREFIX + 'collection.import.receipt'
    _inherit = PREFIX + 'protected'
    _description = 'Immutable collection import receipt'
    _internal_only = True
    import_key = fields.Char(required=True, index=True)
    manifest_hash = fields.Char(required=True)
    case_ids_json = ExactJson(required=True)
    _unique_import_key = models.Constraint('UNIQUE(company_id, import_key)', 'Collection import batch already exists')


class Library(models.Model):
    _name = PREFIX + 'library'
    _inherit = PREFIX + 'protected'
    _description = 'Verified company image library'
    _internal_only = True
    collection_archived = fields.Boolean(default=False, readonly=True, index=True)
    name = fields.Char(required=True)
    site_id = fields.Char(required=True)
    case_id = fields.Many2one(PREFIX + 'case', required=True, ondelete='restrict')
    task_id = fields.Many2one(PREFIX + 'task', ondelete='restrict')
    external_key = fields.Char(index=True)
    gallery_state = fields.Selection([('legacy', 'Historical'), ('primary_only', 'Primary image'), ('complete', 'Complete gallery')], default='legacy', readonly=True)
    candidate_receipt = ExactJson(readonly=True)
    external_batch_key = fields.Char(index=True)
    _unique_external = models.Constraint('UNIQUE(company_id, external_key)', 'External record already imported')
    snapshot_id = fields.Many2one(PREFIX + 'snapshot', required=True, ondelete='restrict')
    result_hash = fields.Char(required=True)
    payload = ExactJson(required=True)
    _unique_import = models.Constraint('UNIQUE(task_id, result_hash)', 'Gallery already imported')


class LibraryArtifact(models.Model):
    _inherit = PREFIX + 'artifact'
    garment_role = fields.Selection([('source', 'Company garment'), ('target', 'Garment composition')],
                                    readonly=True, copy=False)
    library_origin_id = fields.Many2one(PREFIX + 'library', readonly=True, ondelete='restrict')
    library_artifact_id = fields.Many2one(PREFIX + 'artifact', readonly=True, ondelete='restrict')

    @api.model_create_multi
    def create(self, vals_list):
        protected = {'library_origin_id', 'library_artifact_id', 'garment_role'}
        if any(protected.intersection(v) for v in vals_list) or any('default_' + k in self.env.context for k in protected):
            raise AccessError('Library provenance is assigned only by checked selection')
        return super().create(vals_list)


class GalleryTaskAutomation(models.Model):
    _inherit = PREFIX + 'task'

    def _check_ranked_manifest(self,manifest,rows):
        from ..domain import visual_ranking as vr
        config=self.snapshot_id.payload['collection_config']
        from ..domain import homepage_selection as hp
        frozen = self.snapshot_id.payload.get('homepage_selection') or {}
        if frozen.get('selection_mode','visual') != (manifest or {}).get('selection_mode','visual'):
            raise ValidationError('候选筛选模式与快照不符')
        if hp.enabled(manifest):
            vr = hp
            sources = self.env[PREFIX+'artifact'].sudo().browse(self.snapshot_id.payload['source_image_artifact_ids'])
            if manifest.get('sha') not in sources.mapped('digest'):
                raise ValidationError('评分原图与快照不符')
            if (frozen.get('shortlist') != manifest.get('shortlist')
                    or frozen.get('admission') != manifest.get('admission')):
                raise ValidationError('初筛或递补规则与快照不符')
            if hp.global_pool.active(frozen) and any(frozen.get(key) != manifest.get(key)
                    for key in ('batch','threshold','k','platform','sorts')):
                raise ValidationError('全局择优参数与快照不符')
            if frozen.get('shortlist'):
                terms = ((self.research_operator_progress or {}).get('search_groups_v5') or {}).get('terms')
                if hp.global_pool.active(frozen) and canonical_hash(terms) != manifest.get('terms'):
                    raise ValidationError('封存搜索词摘要不符')
                if not terms or manifest.get('term_count') != len(terms):
                    raise ValidationError('搜索词数量与封存分组不符')
            if (not hp.enabled(frozen) or manifest.get('profile') not in frozen['profiles']
                    or manifest.get('sorts') != frozen['sorts'] or manifest.get('platform') != config['platform']
                    or manifest.get('min_sold') != config['min_sold']):
                raise ValidationError('排名策略与快照不符')
        if ((config.get('strategy')!='shein-home-v1' and vr is not hp) or not config.get('full_homepage') or not config.get('homepage_rounds')
                or not vr.valid_manifest(manifest,self.company_id.id,self.id,self.snapshot_id.id,config['result_limit'])
                or len(rows)>manifest['k']):
            raise ValidationError('评分名单与任务范围不符')
        ranks=[]
        for row in rows:
            rank=row.get('original_rank')
            if (not row.get('ranking') or not vr.valid_ranked_item(row) or type(rank) is not int
                    or not 1 <= rank <= len(manifest['order'])
                    or (vr is hp and not hp.bound_item(manifest,row))
                    or vr.entry(row)!=manifest['order'][rank-1]):
                raise ValidationError('入选商品或评分证据已更改')
            ranks.append(rank)
        if sorted(set(ranks))!=ranks:
            raise ValidationError('入选次序不符')

    def _homepage_observations(self, source):
        match = re.fullmatch(r'odoo-artifact:([0-9]+):sha256:([a-f0-9]{64})',source or '')
        if not match:
            raise ValidationError('缺少已登记的首页证据')
        artifact_id, digest = int(match[1]),match[2]
        events = self.env[PREFIX+'event'].sudo().search([
            ('task_id','=',self.id),('company_id','=',self.company_id.id),('kind','=','research_artifact')])
        allowed = self._round_evidence_keys() | {'evidence:'+hashlib.sha256(b'').hexdigest()}
        if not any(e.receipt.get('artifact_id') == artifact_id and e.receipt.get('digest') == digest
                   and e.payload.get('intent_id') in allowed for e in events):
            raise ValidationError('首页证据不属于当前任务')
        art = self.env[PREFIX+'artifact'].sudo().browse(artifact_id).exists()
        if not art or art.company_id != self.company_id or art.case_id != self.case_id or art.digest != digest:
            raise ValidationError('首页证据归属不符')
        raw = base64.b64decode(art.data, validate=True)
        if hashlib.sha256(raw).hexdigest()!=digest:
            raise ValidationError('首页证据已改变')
        return json.loads(raw)['v3_observations']

    def _verified_homepage_proof(self, manifest, original, candidates=()):
        from ..domain import homepage_selection as hp
        groups = (self.research_operator_progress or {}).get('search_groups_v5') or {}
        terms = [term['text'] for term in groups.get('terms', [])]
        return hp.check_proof(manifest, original.get('homepage_proof'), terms=terms, candidates=candidates)

    def _expanded_homepage_result(self, result):
        from ..domain import homepage_selection as hp
        policy = self.snapshot_id.payload.get('homepage_selection') or {}
        if policy.get('proof_version') != 2:
            return result
        original = self._homepage_observations(result['evidence'][0]['source'])
        manifest = original.get('ranking_manifest')
        if not hp.enabled(manifest):
            if (hp.global_pool.text_sales(policy) or 'ranking_manifest' in result or 'homepage_category' not in original or
                    hp.profiles.resolve_profile(original['homepage_category']) in (hp.global_pool.PROFILES if hp.global_pool.active(policy) else policy['profiles'])):
                raise ValidationError('缺少本轮完整首页证据')
            return result
        if (manifest.get('proof_version') != 2 or result.get('ranking_manifest') != hp.reference(manifest)
                or not self._verified_homepage_proof(manifest, original, result['candidates'])):
            raise ValidationError('评分结果与封存的首页不一致')
        return dict(result,ranking_manifest=manifest)

    def _homepage_failures(self):
        registered = {}
        for event in self.env[PREFIX+'event'].sudo().search([
                ('task_id','=',self.id),('kind','=','homepage_failure')],order='id'):
            registered.setdefault(event.payload['identity'],[]).append(event.payload['attempt_id'])
        return registered

    def register_homepage_failure(self, token, epoch, request_id, evidence, failure):
        from ..domain import homepage_selection as hp
        self.ensure_one()
        self.case_id._lock()
        self._lock()
        if (not isinstance(failure,dict) or set(failure)!={'identity','attempt_id','stage','code'}
                or failure['stage'] not in ('detail','gallery','image')
                or failure['code'] not in ('gallery_navigation_failed','gallery_not_available',
                                           'product_not_available','gallery_image_failed')
                or not isinstance(failure['attempt_id'],str) or not 1<=len(failure['attempt_id'])<=80):
            raise ValidationError('无效的图库失败回执')
        identity = failure['identity']
        if self.research_candidate_import_status(token,epoch,request_id,identity):
            raise ValidationError('已入库商品不可跳过')
        original = self._homepage_observations(evidence)
        m = original['ranking_manifest']
        self._require_ranked_source(evidence)
        self._check_ranked_manifest(m,[])
        if not self._verified_homepage_proof(m, original):
            raise ValidationError('缺少已封存的首页')
        events = self.env[PREFIX+'event'].sudo()
        key = 'homepage-failure:'+canonical_hash([identity,failure['attempt_id']])
        prior = events.search([('task_id','=',self.id),('submission_key','=',key)],limit=1)
        payload = dict(failure,source=evidence)
        if prior:
            if prior.payload != payload or prior.worker_uid!=self.env.user:
                raise ValidationError('重复回执内容不一致')
            return prior.receipt
        failures = self._homepage_failures()
        skips = [dict(identity=pid,attempts=ids,reason='retry_exhausted') for pid,ids in failures.items()
                 if len(ids)==2]
        confirmed = [e.receipt['identity'] for e in events.search([
            ('task_id','=',self.id),('kind','=','candidate_import')],order='id')]
        if not hp.valid_slot(m,confirmed,skips,identity,registered=failures):
            raise ValidationError('只能登记当前候选的失败回执')
        receipt = dict(identity=identity,attempt_id=failure['attempt_id'])
        events._append(dict(task_id=self.id,company_id=self.company_id.id,kind='homepage_failure',
                            payload=payload,digest=bounded(payload),submission_key=key,
                            receipt=receipt,worker_uid=self.env.uid))
        self._set({'research_heartbeat_at':fields.Datetime.now()})
        return receipt

    def _require_homepage_manifest(self, manifest, rows):
        from ..domain import homepage_selection as hp
        policy = self.snapshot_id.payload.get('homepage_selection')
        if hp.global_pool.text_sales(policy) and not (hp.enabled(manifest) and hp.global_pool.text_sales(manifest)):
            raise ValidationError('缺少快速采集排名证据')
        if hp.enabled(policy) and not hp.enabled(manifest) and any(
                hp.profiles.resolve_profile(row.get('visual_category')) in (hp.global_pool.PROFILES if hp.global_pool.active(policy) else policy['profiles']) for row in rows):
            raise ValidationError('缺少首页评分证据')

    def _validate_card_only_result(self, result):
        result = self._expanded_homepage_result(result)
        self._require_homepage_manifest(result.get('ranking_manifest'), result['candidates'])
        if 'ranking_manifest' in result or any('ranking' in i for i in result['candidates']):
            self._check_ranked_manifest(result.get('ranking_manifest'),result['candidates'])
            skipped={i['identity'] for i in result.get('gallery_skips',[])}
            manifest=result['ranking_manifest']
            if manifest.get('proof_version') == 2:
                self._require_ranked_source(result['evidence'][0]['source'])
                registered = self._homepage_failures()
                if (skipped != {pid for pid,ids in registered.items() if len(ids)==2}
                        or any(s.get('reason')!='retry_exhausted' or
                               [a['attempt_id'] for a in s['failures']]!=registered.get(s['identity'])
                               for s in result.get('gallery_skips',[]))):
                    raise ValidationError('缺少已确认的递补回执')
                receipts = self.env[PREFIX+'event'].sudo().search([
                    ('task_id','=',self.id),('kind','=','candidate_import')],order='id')
                from ..domain import homepage_selection as hp
                if manifest.get('shortlist') and not hp.can_finish(manifest, len(receipts)):
                    raise ValidationError('尚无确认入库的商品，或未满额且仍有未完成的搜索词')
                if [e.receipt['identity'] for e in receipts] != [
                        manifest['platform']+':'+r['item_id'] for r in result['candidates']]:
                    raise ValidationError('实际入库回执与结果不一致')
            expected=[r[5] for r in manifest['order'] if manifest.get('platform','shein-us')+':'+r[5] not in skipped][:manifest['k']]
            if expected!=[i['item_id'] for i in result['candidates']]:
                raise ValidationError('递补商品与已确认跳过的记录不符')
        if result.get('supplemental_candidates'):
            raise ValidationError('卡片筛选不接受补充候选')
        for candidate in result['candidates']:
            _validate_card_candidate(candidate, self.snapshot_id.payload['collection_config'])

    def research_candidate_import_status(self, token, epoch, request_id, identity, variant_key=None):
        self.ensure_one();self._fence(token,epoch)
        if (self.task_type!='research.bestseller' or not self.scoped_research or self.env.su
                or not self.env.user.has_group('meli_optimization.group_research_worker')
                or not isinstance(identity,str) or not 1<=len(identity)<=200
                or not self.env[PREFIX+'external.request'].sudo().search_count([('task_id','=',self.id),('request_id','=',request_id),('retry_superseded','=',False),('state','in',['unknown','dispatched'])])):
            raise ValidationError('原始采集请求不可用')
        if variant_key is not None:
            if (not isinstance(variant_key,str) or len(variant_key)>3500 or not identity.startswith('shein-us:')
                    or self.case_id.sudo()._wb_snapshot(self.case_id.sudo())!=self.snapshot_id):
                raise ValidationError('商品规格或快照无效')
            entry=self._candidate_business_entry(identity,variant_key)
            return dict(entry.candidate_receipt) if entry and entry.candidate_receipt else None
        key='candidate-import:'+hashlib.sha256((request_id+'\0'+identity).encode()).hexdigest()
        event=self.env[PREFIX+'event'].sudo().search([('task_id','=',self.id),('submission_key','=',key),('kind','=','candidate_import')],limit=1)
        if event and event.worker_uid.id!=self.env.uid:raise AccessError('采集回执归属不一致')
        return dict(event.receipt) if event else None

    def research_candidate_recovery(self, token, epoch, request_id, identity, variant_key):
        """Recover one original immutable import for the fenced research request."""
        self.ensure_one()
        self._fence(token, epoch)
        if (self.env.su or self.env.user.has_group('base.group_system')
                or not self.env.user.has_group('meli_optimization.group_research_worker')
                or self.task_type != 'research.bestseller' or not self.scoped_research):
            raise AccessError('Scoped research worker required')
        case = self.case_id.sudo()
        if (not case.collection or case.collection_archived or case._wb_snapshot(case) != self.snapshot_id
                or not isinstance(identity, str) or not 1 <= len(identity) <= 200
                or not isinstance(request_id, str) or not 1 <= len(request_id) <= 200):
            raise ValidationError('Invalid gallery recovery scope')
        scoped = self.shein_collection_policy == 'primary-v1'
        platform, _, item = identity.partition(':')
        if (not item or platform != self.snapshot_id.payload['collection_config']['platform']
                or (scoped and (not isinstance(variant_key, str) or len(variant_key) > 3500))
                or (not scoped and variant_key is not None)):
            raise ValidationError('Invalid gallery recovery identity')
        active = self.request_ids.filtered(lambda r: r.request_id == request_id and not r.retry_superseded
                                           and r.state in ('unknown', 'dispatched'))
        domain = [('task_id', '=', self.id), ('company_id', '=', self.company_id.id)]
        events = self.env[PREFIX + 'event'].sudo()
        registration = events.search(domain + [('kind', '=', 'scoped_request_registration'),
            ('submission_key', '=', 'scoped-request:' + hashlib.sha256(request_id.encode()).hexdigest())])
        if len(active) != 1 or len(registration) != 1 or registration.worker_uid != self.env.user:
            raise AccessError('Active registered research request required')

        business_key = (self._candidate_business_key(identity, variant_key) if scoped else
                        canonical_hash(['research_candidate', self.company_id.id, self.id, platform, item]))
        entry = self.env[PREFIX + 'library'].sudo().search(domain + [('case_id', '=', case.id),
            ('snapshot_id', '=', self.snapshot_id.id), ('external_key', '=', business_key),
            ('collection_archived', '=', False), ('gallery_state', '=', 'complete')])
        if not entry:
            return None
        conflict = {'state': 'conflict', 'reason': 'archive_unverified'}
        if len(entry) != 1:
            return conflict
        keys = {}
        for rid in self.request_ids.mapped('request_id'):
            suffix = (canonical_hash([rid, identity, variant_key, 'complete']) if scoped else
                      hashlib.sha256((rid + '\0' + identity).encode()).hexdigest())
            keys['candidate-import:' + suffix] = rid
        original = events.search(domain + [('kind', '=', 'candidate_import'), ('submission_key', 'in', list(keys))])
        if len(original) != 1:
            return conflict
        try:
            recovered = self._verified_candidate_recovery(entry, original, keys[original.submission_key],
                                                          identity, variant_key)
        except (AttributeError, KeyError, TypeError, ValueError, ValidationError):
            return conflict
        return recovered or conflict

    def _verified_candidate_recovery(self, entry, original, source_request_id, identity, variant_key):
        case = self.case_id.sudo()
        platform, _, item = identity.partition(':')
        payload, receipt = original.payload, original.receipt
        gallery = entry.payload
        validate_gallery(gallery)
        result = payload['result']
        validate_result('research.bestseller', result)
        candidates = result['candidates'] + result.get('supplemental_candidates', [])
        candidate = gallery['research_candidate']
        if (candidates != [candidate] or candidate['platform'] != platform or candidate['item_id'] != item
                or payload['identity'] != identity or receipt['identity'] != identity or receipt['library_id'] != entry.id
                or original.digest != canonical_hash(payload) or receipt['payload_hash'] != original.digest
                or gallery['completeness_status'] != 'complete' or gallery['reference_item_id'] != item
                or gallery['evidence'] != result['evidence'] or gallery['source_snapshot'] != self.snapshot_id.payload
                or gallery['gallery_manifest_hash'] != canonical_hash(gallery['images'])):
            return None
        if variant_key is not None:
            scope = payload['primary_evidence']
            if (receipt != entry.candidate_receipt or scope != gallery['primary_evidence']
                    or scope['variant_key'] != variant_key or scope['gallery_state'] != 'complete'
                    or scope['task_id'] != self.id or scope['snapshot_id'] != self.snapshot_id.id
                    or scope['identity'] != identity or receipt['gallery_state'] != 'complete'):
                return None
        images = candidate['images']
        if (not images or len(images) != len(gallery['images']) or len(images) != len(payload['images'])
                or [im['source'] for im in images] != candidate.get('gallery_image_urls', [candidate['image_url']])):
            return None
        if 'gallery_evidence' in payload:
            from ..domain.gallery_evidence_v2 import validate_gallery_evidence
            proof = payload['gallery_evidence']
            validate_gallery_evidence(proof, platform, identity, [im['source'] for im in images])
            if receipt.get('gallery_evidence_sha256') != canonical_hash(proof):
                return None
        else:
            screenshot = self.env[PREFIX + 'artifact'].sudo().browse(receipt['screenshot_artifact_id']).exists()
            if (not screenshot or screenshot.case_id != case or screenshot.company_id != self.company_id
                    or screenshot.digest != payload['screenshot_sha256']
                    or hashlib.sha256(base64.b64decode(screenshot.data, validate=True)).hexdigest() != screenshot.digest):
                return None
        for order, (image, archived, proof) in enumerate(zip(images, gallery['images'], payload['images'])):
            # Library imports may normalize legacy duplicate image_id labels.
            if (dict(image, image_id=archived['image_id']) != archived or image['order'] != order
                    or proof != {'key': identity + ':' + str(order), 'artifact_id': str(image['artifact_id']),
                                 'digest': image['sha256']}):
                return None
            case._library_image(case, archived)
        evidence = self.env[PREFIX + 'artifact'].sudo().browse(int(payload['evidence_artifact_id'])).exists()
        if (not evidence or evidence.case_id != case or evidence.company_id != self.company_id
                or evidence.mime_type != 'application/json' or evidence.digest != payload['evidence_digest']
                or hashlib.sha256(base64.b64decode(evidence.data, validate=True)).hexdigest() != evidence.digest):
            return None
        return {'source_request_id': source_request_id, 'candidate': candidate,
                'receipt': receipt, 'evidence': result['evidence']}

    def _candidate_business_key(self, identity, variant_key):
        return canonical_hash(['research_variant',self.company_id.id,self.id,self.snapshot_id.id,identity,variant_key])

    def _candidate_business_entry(self, identity, variant_key):
        return self.env[PREFIX+'library'].sudo().search([('company_id','=',self.company_id.id),
            ('external_key','=',self._candidate_business_key(identity,variant_key))],limit=1)

    def research_candidate_import(self, token, epoch, request_id, payload):
        """Import one evidence-bound gallery while the original research lease is active."""
        self.ensure_one(); self._fence(token,epoch)
        if (self.task_type!='research.bestseller' or not self.scoped_research or self.env.su
                or not self.env.user.has_group('meli_optimization.group_research_worker')):
            raise AccessError('Scoped research worker required')
        case=self.case_id.sudo();case._lock()
        if (not case.collection or case.collection_archived or case._wb_snapshot(case)!=self.snapshot_id
                or not self.env[PREFIX+'external.request'].sudo().search_count([('task_id','=',self.id),('request_id','=',request_id),('retry_superseded','=',False),('state','in',['unknown','dispatched'])])):
            raise ValidationError('原始采集请求或快照不可用')
        common={'identity','result','evidence_artifact_id','evidence_digest','images'}
        if not isinstance(payload,dict) or set(payload) not in (common|{'screenshot_sha256','screenshot'},common|{'gallery_evidence'},common|{'primary_evidence'},common|{'primary_evidence','gallery_evidence'}):
            raise ValidationError('无效的商品入库请求')
        screenshot_free='gallery_evidence' in payload
        if self.snapshot_id.payload.get('collection_mode') == 'card-only-v1' and not screenshot_free:
            raise ValidationError('卡片筛选任务入库需要商品详情页的完整图库证据')
        result=payload['result'];validate_result('research.bestseller',result)
        candidates=result['candidates']+result.get('supplemental_candidates',[])
        if len(candidates)!=1: raise ValidationError('必须指定一件已核验商品')
        candidate=candidates[0]; identity=candidate['platform']+':'+candidate['item_id']
        if payload['identity']!=identity: raise ValidationError('候选商品身份不一致')
        scoped='primary_evidence' in payload
        if self.shein_collection_policy=='primary-v1' and not scoped:
            raise ValidationError('本任务需要商品规格与主图证据')
        scope=payload.get('primary_evidence')
        primary=False
        if scoped:
            expected={'gallery_state','task_id','snapshot_id','identity','variant_scope','variant_key','source','sha256','observed_at'}
            if (self.shein_collection_policy!='primary-v1' or candidate['platform']!='shein-us'
                    or not isinstance(scope,dict) or set(scope)!=expected or scope['identity']!=identity
                    or type(scope['task_id']) is not int or scope['task_id']!=self.id
                    or type(scope['snapshot_id']) is not int or scope['snapshot_id']!=self.snapshot_id.id
                    or scope['gallery_state'] not in ('primary_only','complete')
                    or scope['variant_scope'] not in ('product','variant') or not isinstance(scope['variant_key'],str)
                    or bool(scope['variant_key'])!=(scope['variant_scope']=='variant')
                    or scope['variant_key']!=scope['variant_key'].strip() or len(scope['variant_key'])>3500
                    or scope['observed_at']!=candidate['observed_at']):
                raise ValidationError('主图身份或规格证据无效')
            page=urlsplit(candidate['raw_url'])
            if (page.netloc!='us.shein.com' or page.scheme!='https'
                    or not re.search(r'-p-'+re.escape(candidate['item_id'])+r'\.html$',page.path)
                    or page._replace(query='',fragment='').geturl()!=candidate['url']):
                raise ValidationError('商品原始页面与规范链接不符')
            primary=scope['gallery_state']=='primary_only'
            images=candidate.get('images') or []
            if (not images or (primary and len(images)!=1) or primary==screenshot_free
                    or scope['source']!=images[0]['source'] or scope['sha256']!=images[0]['sha256']):
                raise ValidationError('主图归档与商品证据不符')
        evidence_id=str(payload['evidence_artifact_id']); evidence_digest=payload['evidence_digest']
        if not evidence_id.isdigit() or not re.fullmatch(r'[0-9a-f]{64}',str(evidence_digest)):
            raise ValidationError('采集证据无效')
        events=self.env[PREFIX+'event'].sudo()
        def receipt(intent,artifact_id,digest):
            event=events.search([('task_id','=',self.id),('kind','=','research_artifact'),('submission_key','=',self._research_intent_key(request_id,intent))],limit=1)
            if (not event or event.worker_uid.id!=self.env.uid or str(event.receipt.get('artifact_id'))!=str(artifact_id)
                    or event.receipt.get('digest')!=digest): raise ValidationError('采集回执归属或摘要不一致')
        evidence_key='evidence:'+hashlib.sha256(b'').hexdigest()
        if primary:
            evidence_key='primary-evidence:'+hashlib.sha256(('\0'.join((identity,scope['variant_key'],'primary_only'))).encode()).hexdigest()
        elif self.snapshot_id.payload['collection_config'].get('homepage_rounds'):
            allowed = self._round_evidence_keys() | {evidence_key}
            registered = events.search([
                ('task_id', '=', self.id), ('kind', '=', 'research_artifact'),
                ('submission_key', 'in', [self._research_intent_key(request_id, k) for k in allowed])
            ]).filtered(lambda event: str(event.receipt.get('artifact_id')) == evidence_id
                        and event.receipt.get('digest') == evidence_digest)
            if len(registered) != 1:
                raise ValidationError('当前轮次的候选证据未登记')
            evidence_key = registered.payload['intent_id']
        receipt(evidence_key,evidence_id,evidence_digest)
        if not any(e.get('source')=='odoo-artifact:%s:sha256:%s' % (evidence_id,evidence_digest) for e in result['evidence']):
            raise ValidationError('候选证据与原始采集不一致')
        evidence=self.env[PREFIX+'artifact'].sudo().browse(int(evidence_id)).exists()
        try:
            raw=base64.b64decode(evidence.data,validate=True)
            if evidence.case_id!=case or evidence.company_id!=self.company_id or hashlib.sha256(raw).hexdigest()!=evidence_digest: raise ValueError()
            observed=json.loads(raw); original=observed['v3_observations']
            if scoped:
                from ..domain.gallery_evidence_v2 import normalize_shein_variant
                if primary:
                    photo=observed['primary_photo']
                    from ..domain.gallery_evidence_v2 import gallery_image_identity as _image_identity
                    _image_identity(photo['source'],'shein-us')
                    thumbnail_review = photo.get('image_kind') == 'thumbnail'
                    if thumbnail_review:
                        packet = observed['variant_recheck']
                        manifest = packet['gallery']
                        originals = [r['source'] for r in manifest['photos']]
                        from ..domain.gallery_evidence_v2 import validate_gallery_evidence
                        validate_gallery_evidence(manifest,'shein-us',identity,originals)
                        if (normalize_shein_variant(packet['original_variant'],candidate['item_id']) != (scope['variant_scope'],scope['variant_key'])
                                or manifest['variant'] != photo['variant'] or originals[0] != scope['source']
                                or _image_identity(photo['source'],'shein-us') != _image_identity(manifest['photos'][0]['thumbnail'],'shein-us')):
                            raise ValueError()
                    visual_source = photo['source'] if thumbnail_review else scope['source']
                    visual_sha = photo['sha256'] if thumbnail_review else scope['sha256']
                    if (observed.get('primary_evidence')!=scope or photo['photo']!=1
                            or photo['detail'].get('identity')!=identity or photo['detail'].get('detail_url')!=candidate['raw_url']
                            or photo['source']!=visual_source or photo['sha256']!=visual_sha):
                        raise ValueError()
                    verdicts=[v for v in original['photos'] if v.get('identity')==identity]
                    if (len(verdicts)!=1 or verdicts[0].get('status')!='qualified'
                            or verdicts[0].get('classification')!=candidate['selection_reason']
                            or not verdicts[0].get('images') or verdicts[0]['images'][0].get('source')!=visual_source
                            or verdicts[0]['images'][0].get('sha256')!=visual_sha):
                        raise ValueError()
                    raw_variant=photo['variant']
                else:
                    raw_variant=payload['gallery_evidence']['variant']
                if normalize_shein_variant(raw_variant,candidate['item_id'],archived_key=None if primary else scope['variant_key'])!=(scope['variant_scope'],scope['variant_key']):
                    raise ValueError()
            details=[x for x in observed['details'] if x.get('identity')==identity and x.get('product_id')==candidate['item_id'] and x.get('status')=='qualified']
            metrics=[x for x in original['details'] if str(x.get('identity'))==candidate['item_id']]
            visuals=[x for x in original['visual'] if str(x.get('identity'))==candidate['item_id']]
            card_only = self.snapshot_id.payload.get('collection_mode') == 'card-only-v1'
            from ..domain import homepage_selection as hp
            self._require_homepage_manifest(original.get('ranking_manifest'), [candidate])
            quick = hp.global_pool.text_sales(self.snapshot_id.payload.get('homepage_selection'))
            if quick:
                hp.verify_card_gallery(original, identity, payload['gallery_evidence']['variant'],
                                       [image['source'] for image in candidate['images']])
            if 'ranking_manifest' in original or 'ranking' in candidate:
                from ..domain.visual_ranking import metric_bounds
                self._check_ranked_manifest(original.get('ranking_manifest'),[candidate])
                if (not card_only or len(metrics)!=1 or metric_bounds(metrics[0])['rating']!=candidate.get('rating')
                        or (not quick and (len(visuals)!=1 or visuals[0]['result']!=candidate['design_comparison']
                            or not any(p['identity']==identity and p['images'][0]['sha256']==candidate['photo_sha256']
                                       for p in original['photos'])))
                        or not any(e['query_index']==candidate['query_index'] and e['screenshot_sha']==candidate['screenshot_sha']
                                   and e.get('sort_code','default')==candidate['sort_code'] for e in original['batch_evidence'])):
                    raise ValueError('Ranked evidence mismatch')
            if card_only and urlsplit(candidate['raw_url'])._replace(query='', fragment='').geturl() != candidate['url']:
                raise ValueError()
            if card_only and (len(metrics) != 1 or metrics[0].get('metric_source') != 'search_card'
                              or metrics[0].get('card_only') is not True):
                raise ValueError()
            if ((card_only and candidate['platform'] == 'mercado-libre-mx'
                 and (not self.snapshot_id.payload['collection_config'].get('homepage_rounds') or candidate.get('rating') is not None or metrics[0].get('rating_display') is not None))
                    or (scoped and (self.snapshot_id.payload['collection_config'].get('min_rating') or 0) > 0)):
                rating=metrics[0].get('rating_display') if len(metrics)==1 else None
                if (not isinstance(rating,str) or not re.fullmatch(r'[0-5](?:[.,][0-9]{1,2})?',rating.strip())
                        or candidate.get('rating')!=float(rating.strip().replace(',','.'))):
                    raise ValueError()
            if (observed['platform']!=candidate['platform'] or len(details)!=1 or len(metrics)!=1 or (not quick and len(visuals)!=1)
                    or details[0].get('detail_url')!=(candidate['raw_url'] if scoped or card_only else candidate['url']) or details[0].get('title')!=candidate.get('title')
                    or metrics[0].get('sales_lower_bound')!=candidate['sold_lower_bound'] or metrics[0].get('sales_text')!=candidate['sold_display']
                    or metrics[0].get('reviews_display')!=candidate.get('reviews_display')
                    or metrics[0].get('status')!=candidate.get('sales_tier')
                    or (candidate['platform']=='shein-us' and (metrics[0].get('review_decision')!=candidate.get('sales_tier')
                        or (candidate.get('review_count') is not None and candidate['review_count']!=_visible_review_lower_bound(metrics[0].get('reviews_display')))))
                    or (not quick and (visuals[0].get('result',{}).get('level')!=candidate['selection_reason']
                        or candidate['selection_reason'] not in ('highly_similar','competitor','broad_competitor')))):
                raise ValueError()
        except (TypeError,ValueError,KeyError,AttributeError): raise ValidationError('商品不属于已核验的采集证据') from None
        images=candidate.get('images') or [];proof=payload['images']
        if not isinstance(proof,list) or not images or len(proof)!=len(images): raise ValidationError('图片回执不完整')
        for order,(image,item) in enumerate(zip(images,proof)):
            prefix=identity+(':'+hashlib.sha256(scope['variant_key'].encode()).hexdigest() if primary else '')
            key=prefix+':'+str(order)
            if (not isinstance(item,dict) or set(item)!={'key','artifact_id','digest'} or item['key']!=key
                    or item['artifact_id']!=str(image.get('artifact_id')) or item['digest']!=image.get('sha256')):
                raise ValidationError('图片回执不一致')
            receipt(('primary-image:' if primary else 'image:')+hashlib.sha256(key.encode()).hexdigest(),item['artifact_id'],item['digest'])
        if screenshot_free:
            from ..domain.gallery_evidence_v2 import validate_gallery_evidence
            try:
                validate_gallery_evidence(payload['gallery_evidence'],candidate['platform'],identity,[image['source'] for image in images])
            except (ValueError,TypeError,KeyError): raise ValidationError('图库顺序证据无效') from None
        elif not primary:
            try:
                screenshot=base64.b64decode(payload['screenshot'],validate=True)
                if not screenshot or len(screenshot)>MAX_BINARY or hashlib.sha256(screenshot).hexdigest()!=payload['screenshot_sha256']: raise ValueError()
                photo=Image.open(io.BytesIO(screenshot));mime=Image.MIME.get(photo.format);photo.verify()
                if mime not in ('image/jpeg','image/png','image/webp'): raise ValueError()
            except (ValueError,TypeError,OSError,UnidentifiedImageError): raise ValidationError('图库截图无效') from None
        body={k:v for k,v in payload.items() if k!='screenshot'};digest=canonical_hash(body)
        key='candidate-import:'+hashlib.sha256((request_id+'\0'+identity).encode()).hexdigest()
        existing=None
        if scoped:
            existing=self._candidate_business_entry(identity,scope['variant_key'])
            key='candidate-import:'+canonical_hash([request_id,identity,scope['variant_key'],scope['gallery_state']])
            if existing:
                previous=existing.payload['primary_evidence']
                if previous['sha256']!=scope['sha256'] or previous['source']!=scope['source']:
                    _logger.warning('Conflicting SHEIN primary evidence task=%s library=%s previous=%s submitted=%s',
                                    self.id,existing.id,previous['sha256'],scope['sha256'])
                    raise ValidationError('同一商品规格主图摘要或来源冲突')
                if primary or existing.gallery_state=='complete':
                    if not primary and not _same_verified_gallery(existing.payload['research_candidate'],candidate):
                        raise ValidationError('完整图库内容冲突')
                    return dict(existing.candidate_receipt)
            elif not primary:
                raise ValidationError('完整图库升级缺少主图回执')
        prior=events.search([('task_id','=',self.id),('submission_key','=',key)],limit=1)
        if prior:
            if prior.digest!=digest or prior.worker_uid.id!=self.env.uid: raise ValidationError('商品入库证据冲突')
            return dict(prior.receipt)
        if 'ranking_manifest' in original:
            from ..domain.visual_ranking import valid_slot
            receipts = events.search([('task_id','=',self.id),('kind','=','candidate_import')],order='id')
            confirmed = [event.receipt['identity'] for event in receipts]
            from ..domain import homepage_selection as hp
            if hp.enabled(original['ranking_manifest']):
                from functools import partial
                manifest = original['ranking_manifest']
                if ((self.snapshot_id.payload.get('homepage_selection') or {}).get('proof_version') == 2
                        and (manifest.get('proof_version') != 2 or
                             not self._verified_homepage_proof(manifest, original, [candidate]))):
                    raise ValidationError('首页采集证据不完整')
                self._require_ranked_source(result['evidence'][0]['source'])
                valid_slot = partial(hp.valid_slot,registered=self._homepage_failures())
            if not valid_slot(original['ranking_manifest'],confirmed,result.get('ranked_skips',[]),identity):
                raise ValidationError('rank_order_conflict')
        output=case._library_research_import_result(case,self,result,{},allow_same_gallery=True,scope=scope)
        if output['pending'] or len(output['library_ids'])!=1: raise ValidationError('商品图库校验未通过')
        returned={'identity':identity,'library_id':output['library_ids'][0],'payload_hash':digest}
        if scoped:
            returned.update(gallery_state=scope['gallery_state'],variant_key=scope['variant_key'],primary_sha256=scope['sha256'],
                            primary_source=scope['source'], primary_image=dict(images[0]))
        if screenshot_free:
            returned['gallery_evidence_sha256']=canonical_hash(payload['gallery_evidence'])
        elif not primary:
            from .optimization import _RESEARCH_ARTIFACT_GUARD
            screenshot_art=self.env[PREFIX+'artifact'].with_context(_research_artifact_guard=_RESEARCH_ARTIFACT_GUARD).create({'case_id':case.id,'data':payload['screenshot'],'digest':payload['screenshot_sha256'],'mime_type':mime})
            returned['screenshot_artifact_id']=screenshot_art.id
        if scoped:
            self.env[PREFIX+'library'].sudo().browse(returned['library_id'])._set({'candidate_receipt':returned})
        events._append({'task_id':self.id,'company_id':self.company_id.id,'submission_key':key,'digest':digest,'kind':'candidate_import','payload':body,'receipt':returned,'worker_uid':self.env.uid})
        # Rotate the row version under the lease lock so concurrent repeatable-read
        # transactions retry from a snapshot that includes this business receipt.
        if scoped or 'ranking_manifest' in original:
            self._set({'research_heartbeat_at':fields.Datetime.now()})
        progress=copy.deepcopy(self.research_gallery_progress or {})
        if isinstance(progress.get('items'),list):
            for item in progress['items']:
                if item.get('identity')==identity:item.update(state='imported',library_id=returned['library_id'],reason='')
            progress['completed']=sum(item.get('state')=='imported' for item in progress['items'])
            if progress.get('current')==identity:
                next_item=next((item for item in progress['items'] if item.get('state')=='pending'),None)
                progress['current']=next_item['identity'] if next_item else ''
                if next_item:next_item['state']='processing'
                progress['retry']=0
            self._set({'research_gallery_progress':progress})
        return returned

    def research_progress(self, token, epoch, request_id, progress):
        self._authorize('worker'); self._lock(); self._fence(token,epoch)
        config=(self.snapshot_id.payload or {}).get('collection_config')
        rounds = isinstance(config, dict) and config.get('homepage_rounds') is True
        card_v3=isinstance(config,dict) and config.get('strategy') in ('card-visual-v3','card-home-v4','shein-home-v1')
        home=isinstance(config,dict) and config.get('strategy') in ('card-home-v4','shein-home-v1')
        visual=isinstance(config,dict) and config.get('strategy') in ('visual-v2','card-visual-v3','card-home-v4','shein-home-v1')
        base={'stage','queries','reviewed','qualified','target'}
        if isinstance(progress, dict) and 'card_filter' in progress and self.snapshot_id.payload.get('collection_mode') == 'card-only-v1':
            counts = progress['card_filter']
            keys = ('seen', 'numeric_passed', 'visual_reviewed', 'visual_passed')
            if (not isinstance(counts, dict) or set(counts) != set(keys)
                    or any(type(counts[k]) is not int or counts[k] < 0 for k in keys)
                    or any(counts[a] < counts[b] for a, b in zip(keys, keys[1:]))):
                raise ValidationError('无效的卡片筛选进度')
            base.add('card_filter')
        prior_groups=(self.research_operator_progress or {}).get('search_groups_v5')
        v5=isinstance(progress,dict) and 'search_groups_v5' in progress
        if v5:
            snapshot=self.snapshot_id.payload
            if (not rounds or (snapshot.get('site_id'),config.get('platform'),config.get('strategy')) not in (
                    ('SHEIN_US','shein-us','shein-home-v1'), ('MLM','mercado-libre-mx','card-home-v4'))
                    or config.get('full_homepage') is not True
                    or snapshot.get('search_group_schema')!=5 or snapshot.get('collection_mode')!='card-only-v1'):
                raise ValidationError('快照不支持四组搜索')
            base.add('search_groups_v5')
        elif prior_groups:
            raise ValidationError('缺少已封存的搜索分组')
        ranked = isinstance(progress,dict) and 'ranking_progress' in progress
        if ranked:
            from ..domain.visual_ranking import valid_progress
            from ..domain import homepage_selection as hp
            if hp.enabled(progress['ranking_progress']) and hp.enabled(self.snapshot_id.payload.get('homepage_selection')):
                valid_progress = hp.valid_progress
            mx = (valid_progress is hp.valid_progress and config.get('platform') == 'mercado-libre-mx'
                  and config.get('strategy') == 'card-home-v4')
            if (not rounds or (not mx and config.get('strategy')!='shein-home-v1')
                    or not (hp.valid_progress(progress['ranking_progress'],config['result_limit'],
                                              self.snapshot_id.payload['homepage_selection'])
                            if valid_progress is hp.valid_progress else
                            valid_progress(progress['ranking_progress'],config['result_limit']))
                    or progress.get('end_reason')!=progress['ranking_progress']['stop_reason']):
                raise ValidationError('无效的择优进度')
            base.add('ranking_progress')
        if home:base.update(('strategy','search_terms','end_reason'))
        gallery=progress.get('gallery') if isinstance(progress,dict) else None
        if home and gallery is not None: base.add('gallery')
        operator=progress.get('operator') if isinstance(progress,dict) else None
        if operator is not None and isinstance(config,dict) and config.get('strategy')=='shein-home-v1':
            base.add('operator')
        card=progress.get('card_v3') if isinstance(progress,dict) else None
        card_fields={'known_products','completed_pages','selected_per_query','threshold_met','supplemental','excluded','visual_required','visual_done','visual_threshold_passed','visual_supplemental_passed'}
        if isinstance(config,dict) and config.get('strategy')=='shein-home-v1':card_fields|={'reviews_met','reviews_below','reviews_unknown'}
        if (self.task_type!='research.bestseller' or not isinstance(request_id,str)
                or not isinstance(progress,dict) or set(progress)!=(base|{'card_v3'} if card_v3 else base)
                or (home and (progress.get('strategy')!=config['strategy'] or progress.get('end_reason') not in (None,'sales_target_reached','query_limit','terms_exhausted','visual_limit_reached') and not ranked and not (rounds and progress.get('end_reason') == 'result_limit_reached')))
                or progress['stage'] not in (('search','visual','finished') if visual else ('search','repeated','single','expanded','finished'))
                or any(type(progress[k]) is not int for k in ('queries','reviewed','qualified','target'))
                or not 0<=progress['queries']<=(9 if visual else 6) or progress['reviewed']<0 or (not rounds and progress['reviewed']>(900 if visual else 60))
                or not 0<=progress['qualified']<=progress['reviewed'] or progress['target']<1
                or progress['qualified']>progress['target']):
            raise ValidationError('无效的采集进度')
        if gallery is not None and (not home or not isinstance(gallery,dict) or set(gallery) not in ({'total','completed','skipped','current','stage','retry'},{'total','completed','skipped','current','stage','retry','items'})
                or any(type(gallery[k]) is not int or gallery[k]<0 for k in ('total','completed','skipped','retry'))
                or gallery['total']>(config['result_limit'] if rounds else 30) or gallery['completed']+gallery['skipped']>gallery['total'] or gallery['retry']>1
                or not isinstance(gallery['current'],str) or len(gallery['current'])>120
                or gallery['stage'] not in ('manifest','image','reconcile_image','import','reconcile_import','finish')):
            raise ValidationError('无效的图库采集进度')
        if gallery is not None and 'items' in gallery:
            items=gallery['items']
            if not isinstance(items,list) or len(items)!=gallery['total']:
                raise ValidationError('无效的商品入库进度')
            for item in items:
                if (not isinstance(item,dict) or set(item)!={'identity','state','library_id','reason'} or not isinstance(item['identity'],str) or not 1<=len(item['identity'])<=120
                        or item['state'] not in ('pending','processing','reconciling','imported','skipped','deferred')
                        or (item['state']=='imported' and (type(item['library_id']) is not int or item['library_id']<1))
                        or (item['state']!='imported' and item['library_id'] is not None)
                        or (item['state']=='deferred' and item['reason'] not in ('gallery_conflict','receipt_unknown','archive_unverified'))
                        or (item['state']!='deferred' and item['reason'] not in ('','operator_requested','retry_exhausted','primary_unverified'))):raise ValidationError('无效的商品入库进度')
            if (len({item['identity'] for item in items})!=len(items) or sum(item['state']=='imported' for item in items)!=gallery['completed']
                    or sum(item['state']=='skipped' for item in items)!=gallery['skipped']):raise ValidationError('商品入库数量不一致')
        if card_v3 and (not isinstance(card,dict) or set(card)!=card_fields
                or any(type(card[k]) is not int or card[k]<0 for k in card_fields-{'completed_pages','selected_per_query'})
                or not isinstance(card['completed_pages'],list) or not isinstance(card['selected_per_query'],list)
                or len(card['completed_pages'])!=len(card['selected_per_query']) or not (1<=len(card['completed_pages'])<=4 if v5 else 3<=len(card['completed_pages'])<=9)
                or any(type(n) is not int or not 0<=n<=(1 if home else 3) for n in card['completed_pages'])
                or any(n is not None and (type(n) is not int or n<0 or (not rounds and n>30)) for n in card['selected_per_query'])
                or card['visual_done']>card['visual_required'] or (not rounds and card['visual_required']>config.get('visual_limit',30))
                or card['visual_threshold_passed']>card['threshold_met'] or card['visual_supplemental_passed']>card['supplemental']):
            raise ValidationError('无效的分页采集进度')
        if home and (not isinstance(progress['search_terms'],list) or len(progress['search_terms'])!=len(card['completed_pages'])
                or any(not isinstance(row,dict) or set(row)!={'text','source'} or not isinstance(row['text'],str)
                       or not row['text'].strip() or len(row['text'])>200
                       or row['source'] not in ('category_anchor','platform_suggestion','image_fallback') for row in progress['search_terms'])):
            raise ValidationError('无效的搜索词来源')
        if v5:
            from ..domain.operator_progress import validate_groups
            if not validate_groups(progress['search_groups_v5'],progress['search_terms'],prior_groups,platform=config['platform']):
                raise ValidationError('无效的搜索分组、词序或采集统计')
        if isinstance(config,dict) and config.get('result_limit')!=progress['target']:
            raise ValidationError('采集目标与任务快照不一致')
        requests=self.env[PREFIX+'external.request'].search([('task_id','=',self.id),('request_id','=',request_id),('state','=','unknown')])
        if len(requests)!=1: raise ValidationError('原始采集请求不可用')
        previous=self.status_detail or {}
        if previous.get('code')=='research_collection_progress' and previous.get('request_id')==request_id and previous.get('lease_epoch')==epoch:
            if any(progress[k]<previous.get(k,0) for k in ('queries','reviewed','qualified')) or previous.get('target')!=progress['target']:
                raise ValidationError('采集进度不能倒退')
        labels={'search':'搜索候选','visual':'核验商品设计','repeated':'核验重复候选','single':'核验其他候选','expanded':'扩展搜索与核验','finished':'采集结束'}
        message='%s · 已搜索 %s 组 · 已核验 %s 个 · 符合条件 %s / %s' % (labels[progress['stage']],progress['queries'],progress['reviewed'],progress['qualified'],progress['target'])
        if rounds:
            progress = dict(progress, homepage_rounds=True)
        elif card_v3:
            progress = dict(progress, sales_known_target=config.get('sales_known_target',100))
            message+=' · 卡片销量明确 %s / %s · 补充候选 %s · 视觉已判断 %s / %s' % (card['known_products'],progress['sales_known_target'],card['supplemental'],card['visual_done'],card['visual_required'])
        if gallery is not None:
            message='图库采集 · 已完成 %s / %s 件 · 已跳过 %s 件' % (gallery['completed'],gallery['total'],gallery['skipped'])
        values={'status_detail':dict(progress,code='research_collection_progress',request_id=request_id,lease_epoch=epoch,message=message)}
        if operator is not None:
            try:
                previous_operator=self.research_operator_progress or {}
                merged=merge_progress(previous_operator,operator)
                if card_v3:
                    qualified=card['visual_threshold_passed']+card['visual_supplemental_passed']
                    merged['counts']['qualified']=max(previous_operator.get('counts',{}).get('qualified',0),qualified)
                values['research_operator_progress']=merged
            except (ValueError, OverflowError) as exc:
                raise ValidationError(str(exc)) from exc
            values['status_detail'].pop('operator')
        if self.snapshot_id.payload.get('collection_mode') == 'card-only-v1':
            counts = progress.get('card_filter') or (self.research_operator_progress or {}).get('card_filter')
            if counts:
                operator_progress = values.get('research_operator_progress', self.research_operator_progress) or {}
                values['research_operator_progress'] = dict(operator_progress, card_filter=counts)
                if rounds:
                    values['research_operator_progress'].update(homepage_rounds=True, target=config['result_limit'])
        if v5:
            groups=values['status_detail'].pop('search_groups_v5')
            operator_progress=values.get('research_operator_progress',self.research_operator_progress) or {}
            values['research_operator_progress']=dict(operator_progress,
                search_groups_v5=dict(groups,terms=progress['search_terms']))
        if ranked and progress['ranking_progress'].get('pool_limit'):
            values['research_operator_progress'] = dict(
                values.get('research_operator_progress', self.research_operator_progress) or {},
                pool_progress=progress['ranking_progress'])
        if gallery is not None:values['research_gallery_progress']=gallery
        self._set(values)
        return self._envelope()

    image_qc_key = fields.Char(readonly=True, index=True)
    _unique_image_qc_key = models.Constraint('UNIQUE(image_qc_key)', 'Image QC already exists')

    def _is_garment_input(self, artifact):
        # An original reused by a frozen plan has no role marker of its own.
        if artifact.garment_role:
            return True
        if str(artifact.id) not in self.payload.get('source_artifact_ids', []):
            return False
        ref = self.payload.get('generation_plan_id', '')
        return ref.isdigit() and self.env[PREFIX + 'garment.request'].sudo().search_count(
            [('plan_id', '=', int(ref)), ('case_id', '=', self.case_id.id)], limit=1)

    def _styling_prior_attempts(self):
        # An expired review may have been explicitly requeued. Count the last
        # candidate of each superseded request only once across visual rereads.
        previous = set(self.request_ids.filtered('retry_superseded').mapped('request_id'))
        if not previous:
            return 0
        events = self.env[PREFIX + 'event'].sudo().search([
            ('task_id', '=', self.id), ('kind', '=', 'image_review_evidence')])
        spent = {}
        for event in events:
            row = event.payload
            request = row['request_id']
            if request in previous:
                spent[request] = max(spent.get(request, 0), row['candidate_attempt_number'])
        return sum(spent.values())

    def _garment_selection(self):
        """Only case-local, immutable v2 plans have a per-composition usage contract."""
        ref = self.payload.get('generation_plan_id')
        if not isinstance(ref, str) or not re.fullmatch('[1-9][0-9]{0,9}', ref):
            return
        plan = self.env[PREFIX + 'artifact'].browse(int(ref)).exists()
        p = plan.payload if plan else None
        if not isinstance(p, dict) or 'selection_version' not in p:
            return
        if (p['selection_version'] != 2 or plan.case_id != self.case_id or plan.company_id != self.company_id
                or plan.digest != canonical_hash(p) or p.get('case_id') != self.case_id.id
                or p.get('snapshot_id') != self.snapshot_id.id or p.get('operation') != 'garment_swap'
                or (self.task_type == 'image.generate' and p.get('source_artifact_ids') != self.payload['source_artifact_ids'])
                or not self.env[PREFIX + 'garment.request'].sudo().search_count(
                    [('plan_id', '=', plan.id), ('case_id', '=', self.case_id.id)], limit=1)):
            raise ValidationError('生成计划或选图已失效')
        selection = dict(p, generation_plan_id=ref, plan_digest=plan.digest)
        if p.get('styling_mode', 'strict') != 'strict':
            selection['styling_context'] = self._envelope().get('styling_context')
        return selection

    def _check_garment_report(self, report, candidate, digest, request, status=None, *, attempt=None, number=None):
        from ..domain import validate_garment_report, DomainError
        selection = self._garment_selection()
        if not selection:
            return
        if self.task_type == 'image.qc':
            envelope = self._envelope()
            target = envelope.get('generation_target_artifact_id')
            if (not target or not envelope.get('generation_usage') or report.get('usage') != envelope['generation_usage']
                    or candidate != self.payload['image_artifact_id']):
                raise ValidationError('独立质检与生成用图不符')
        else:
            target = self.payload['target_artifact_id']
        try:
            validate_garment_report(selection, report, target, candidate, digest, request, status)
        except DomainError as exc:
            raise ValidationError(str(exc)) from exc
        if self.task_type == 'image.generate':
            round_binding = report.get('review_binding')
            attempt_id = round_binding.get('attempt_id') if isinstance(round_binding, dict) else None
            alias = report['skill_report'].get('candidate')
            if (not isinstance(attempt_id, str) or not re.fullmatch('[0-9a-f]{32}', attempt_id)
                    or alias not in ('candidate_1', 'candidate_2', 'candidate_3')
                    or (attempt and (attempt_id != attempt or alias != f'candidate_{number}'))):
                raise ValidationError('质检报告与候选尝试不符')
            if 'styling' in report['usage'] and self._styling_prior_attempts() + int(alias[-1]) > 3:
                raise ValidationError('已用完三张候选图的生成次数')
            # A resumed review can revise observations but cannot exchange its inputs or output.
            events = self.env[PREFIX + 'event'].sudo().search([
                ('task_id', '=', self.id), ('kind', '=', 'image_review_evidence')])
            for event in events:
                prior = event.payload
                if status == 'passed' and prior['candidate_sha256'] == digest and 'styling' in report['usage']:
                    from ..domain.contracts import styling_hard_failure
                    if styling_hard_failure(prior['report']):
                        raise ValidationError('该候选图已有质检差异，请由运营人员复核')
                if (prior['candidate_sha256'] == digest and prior['report'].get('length_status') == 'failed'
                        and report.get('length_status') != 'failed'):
                    raise ValidationError('这张候选图已确认长度不符，请重新生成')
                if (prior['candidate_sha256'] == digest
                        and 'wrong_color' in prior['report']['skill_report']['critical_defects']
                        and 'wrong_color' not in report['skill_report']['critical_defects']):
                    raise ValidationError('这张候选图已确认错色，请重新生成')
                if prior['candidate_attempt_id'] == attempt_id or str(prior['candidate_artifact_id']) == candidate:
                    if (prior['candidate_attempt_id'] != attempt_id or str(prior['candidate_artifact_id']) != candidate
                            or alias != f"candidate_{prior['candidate_attempt_number']}"
                            or prior['report']['quality_binding'] != report['quality_binding']
                            or prior['report']['usage'] != report['usage']):
                        raise ValidationError('复核用图、计划或候选已更改')
        return report['usage']

    def _check_garment_result(self, result, *, proposal=False):
        qc = result.get('visual_qc') or {}
        report = qc.get('report') or {}
        image = result['image']
        if proposal and report.get('renderer') == 'size-chart-v1':
            # Internal replacements never run a host. Only their own audit event can exempt them.
            event = self.env[PREFIX + 'event'].sudo().search([
                ('task_id', '=', self.id), ('kind', '=', 'size_chart_review'),
                ('submission_key', '=', result['request_id'])], limit=1)
            if (event and event.digest == canonical_hash(report)
                    and event.receipt == dict(task_id=self.id, artifact_id=int(image['artifact_id']))):
                return
        return self._check_garment_report(report, image['artifact_id'], image['sha256'], result.get('request_id'), qc.get('status'))

    def _validate_manual_review_decision(self, result, *, snapshot=None):
        self.ensure_one()
        qc = result.get('visual_qc') if isinstance(result, dict) else None
        if not isinstance(qc, dict) or qc.get('status') != 'manual_accepted':
            return
        event_id = qc.get('decision_event_id')
        event = self.env[PREFIX + 'event'].sudo().browse(event_id).exists() if type(event_id) is int and event_id > 0 else self.env[PREFIX + 'event']
        p = event.payload if event else None
        image = result.get('image') or {}
        # A review belongs to the original task. A proposal may additionally pin its input snapshot.
        if ((snapshot is not None and self.snapshot_id != snapshot)
                or not event or event.task_id != self or event.company_id != self.company_id or event.kind != 'image_review_decision'
                or not isinstance(p,dict) or event.digest != canonical_hash(p) or p.get('action') != 'manual_accept'
                or p.get('case_id') != self.case_id.id or p.get('snapshot_id') != self.snapshot_id.id
                or str(p.get('generation_plan_id')) != str(self.payload.get('generation_plan_id'))
                or str(p.get('candidate_artifact_id')) != str(image.get('artifact_id'))
                or p.get('candidate_sha256') != image.get('sha256') or p.get('candidate_sha256') != qc.get('candidate_sha256')
                or p.get('report_hash') != canonical_hash(qc.get('report')) or p.get('request_id') != result.get('request_id')):
            raise ValidationError('人工确认记录与图片或任务不匹配')

    def _verified_review_image(self, aid, digest):
        self.ensure_one()
        artifact = self.env[PREFIX + 'artifact'].browse(aid).exists()
        if (not artifact or self._is_garment_input(artifact) or artifact.case_id != self.case_id
                or artifact.company_id != self.company_id or artifact.digest != digest
                or artifact.mime_type not in ('image/png', 'image/jpeg', 'image/webp')):
            raise ValidationError('候选图片归属或摘要无效')
        raw = base64.b64decode(artifact.with_context(bin_size=False, bin_size_data=False).data or b'', validate=True)
        size = verified_image(raw, artifact.mime_type)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValidationError('候选图片摘要无效')
        return artifact, size

    def _finish_saved_review(self, saved, request, decision):
        """Resolve a persisted candidate as the editor, without reviving the old worker."""
        self.ensure_one()
        if decision.payload['action'] == 'regenerate':
            self._transition('waiting')
            self.retry_unknown_task()
            return

        evidence = saved.payload
        digest = evidence['candidate_sha256']
        artifact, (width, height) = self._verified_review_image(evidence['candidate_artifact_id'], digest)
        source = 'codex-session:' + request.request_id
        result = dict(
            schema_version='1', request_id=request.request_id,
            evidence=[dict(id='host', source=source, observed_at=saved.create_date.isoformat() + 'Z')],
            image=dict(image_id='candidate', order=0, role='generated', artifact_id=str(artifact.id),
                       source=source, evidence_ids=['host'], mime_type=artifact.mime_type,
                       width=width, height=height, sha256=digest),
            visual_qc=dict(status='manual_accepted', candidate_sha256=digest,
                           report=evidence['report'], decision_event_id=decision.id))
        bounded(result)
        try:
            validate_result(self.task_type, result)
        except DomainError as exc:
            raise ValidationError(str(exc)) from exc
        self._validate_manual_review_decision(result)
        request._set({'state': 'succeeded'})
        self._transition('succeeded')
        self._set({'result': result, 'status_detail': None})
        self._attempt_derived()

    def host_review_evidence(self, token, epoch, evidence):
        """Attach a worker-reported QC report to its exact waiting candidate."""
        self._authorize('worker')
        self._lock()
        self._fence(token, epoch)
        current = self.status_detail or {}
        if self.task_type != 'image.generate' or current.get('code') != 'host_review_required' or not isinstance(evidence, dict):
            raise ValidationError('当前任务没有待处理候选')
        required = {'request_id','review_seq','candidate_artifact_id','candidate_sha256','candidate_attempt_id','candidate_attempt_number','report'}
        if set(evidence) != required or evidence['request_id'] != current.get('request_id') or evidence['review_seq'] != current.get('review_seq'):
            raise ValidationError('复核请求或轮次不匹配')
        aid, digest, attempt, number, report = (evidence[k] for k in ('candidate_artifact_id','candidate_sha256','candidate_attempt_id','candidate_attempt_number','report'))
        if type(aid) is not int or aid <= 0 or not isinstance(attempt, str) or not re.fullmatch(r'[0-9a-f]{32}', attempt) or type(number) is not int or number not in (1,2,3):
            raise ValidationError('候选尝试标识无效')
        if current.get('review_kind') == 'best_of_budget' and any(current.get(k) != evidence[k] for k in ('candidate_artifact_id','candidate_sha256','candidate_attempt_id','candidate_attempt_number')):
            raise ValidationError('候选与所选最佳图片不匹配')
        self._verified_review_image(aid, digest)
        names = {'garment_construction','color_material','garment_details','identity_pose','accessories','scene_lighting_framing','text_layout'}
        checks = report.get('checks') if isinstance(report, dict) else None
        binding = report.get('quality_binding') if isinstance(report, dict) else None
        if (not isinstance(binding, dict) or binding.get('request_id') != evidence['request_id'] or binding.get('candidate_sha256') != digest
                or not isinstance(report.get('skill_report'), dict) or not isinstance(checks, list) or len(checks) != len(names)
                or any(not isinstance(c, dict) or c.get('status') not in ('passed','failed','unknown') or not c.get('evidence') for c in checks)
                or {c.get('name') for c in checks} != names):
            raise ValidationError('质检报告缺失或与候选不匹配')
        self._check_garment_report(report, str(aid), digest, evidence['request_id'], attempt=attempt, number=number)
        bounded(evidence)
        existing = current.get('review_evidence')
        if existing and existing != evidence:
            raise ValidationError('同一复核轮次的证据不可更改')
        if not existing:
            key = 'image-review-evidence:' + hashlib.sha256((evidence['request_id'] + ':' + str(evidence['review_seq'])).encode()).hexdigest()
            record = self.env[PREFIX + 'event']._append({'task_id': self.id, 'company_id': self.company_id.id,
                'submission_key': key, 'digest': canonical_hash(evidence), 'kind': 'image_review_evidence',
                'payload': evidence, 'receipt': {'review_seq': evidence['review_seq']}, 'worker_uid': self.env.uid})
            progress = dict(current, review_evidence=evidence, review_evidence_event_id=record.id,
                            review_report_hash=canonical_hash(evidence['report']))
            self._set({'status_detail': progress})
        return self._envelope()

    def _envelope(self):
        envelope = super()._envelope()
        if self.task_type == 'image.generate' and (self.status_detail or {}).get('code') in ('host_review_required','host_resume_requested','host_review_resumed','host_color_required','image_decision_requested'):
            envelope['host_progress'] = self.status_detail
        if self.task_type == 'image.generate' and self.request_ids.filtered('retry_superseded'):
            spent = self._styling_prior_attempts()
            if spent and self._styling_for_task():
                envelope['styling_prior_attempts'] = spent
        if self.task_type != 'image.qc':
            return envelope
        ref, plan_id = self.payload.get('image_artifact_id'), self.payload.get('generation_plan_id')
        candidates = self.env[PREFIX + 'task'].search([('company_id', '=', self.company_id.id), ('case_id', '=', self.case_id.id),
            ('snapshot_id', '=', self.snapshot_id.id), ('task_type', '=', 'image.generate'), ('state', '=', 'succeeded')])
        candidates = candidates.filtered(lambda t: t.payload.get('generation_plan_id') == plan_id and
            str((t.result or {}).get('image', {}).get('artifact_id', '')) == str(ref))
        if len(candidates) != 1 or not str(plan_id or '').isdigit() or not str(ref or '').isdigit():
            return envelope
        generated = candidates[0]
        target = generated.payload.get('target_artifact_id')
        plan = self.env[PREFIX + 'artifact'].browse(int(plan_id)).exists()
        image = self.env[PREFIX + 'artifact'].browse(int(ref)).exists()
        original = self.env[PREFIX + 'artifact'].browse(int(target)).exists() if str(target or '').isdigit() else self.env[PREFIX + 'artifact']
        if (not plan or not image or not original or any(a.case_id != self.case_id or a.company_id != self.company_id for a in (plan, image, original))
                or not isinstance(plan.payload, dict) or str(plan.payload.get('snapshot_id')) != str(self.snapshot_id.id)
                or str(target) not in [str(x) for x in plan.payload.get('target_artifact_ids', [])]
                or image.digest != (generated.result or {}).get('image', {}).get('sha256')):
            return envelope
        if plan.payload.get('selection_version') == 2:
            envelope['generation_usage'] = generated._check_garment_result(generated.result, proposal=True)
        envelope.update(generation_task_id=generated.id, generation_target_artifact_id=str(target))
        return envelope

    def host_progress(self, token, epoch, request_id, stage, intent_id=None, review_seq=None, review_kind=None, candidate_artifact_id=None, candidate_sha256=None, candidate_attempt_id=None, candidate_attempt_number=None):
        self._authorize('worker')
        self._lock()
        self._fence(token, epoch)
        if self.task_type != 'image.generate' or stage not in ('review_required', 'resumed', 'color_required') or not isinstance(request_id, str) or type(review_seq) is not int or review_seq < 1:
            raise ValidationError('无效的宿主复核状态')
        requests = self.env[PREFIX + 'external.request'].search([('task_id','=',self.id), ('request_id','=',request_id), ('state','=','unknown')])
        if len(requests) != 1:
            raise ValidationError('原始请求不可用')
        current = self.status_detail or {}
        if stage == 'color_required':
            if current.get('code') == 'host_color_required' and current.get('request_id') == request_id:
                return self._envelope()
            if current.get('code') in ('host_review_required', 'host_resume_requested', 'host_review_resumed', 'host_color_required'):
                raise ValidationError('当前任务已存在未解决的宿主状态')
            self._set({'status_detail': {'code': 'host_color_required', 'request_id': request_id,
                'message': ('无法从服装参考图确认颜色，请选择清晰的同色依据后新建任务。'
                            if self._garment_selection() else '目标 SKU 或颜色无法确认。请核对商品规格，选择单一颜色的参考图后新建生成任务。')}})
            return self._envelope()
        if current.get('code') in ('host_review_required', 'host_resume_requested', 'host_review_resumed', 'image_decision_requested') and current.get('request_id') != request_id:
            raise ValidationError('复核请求与当前任务不匹配')
        if stage == 'review_required' and review_seq == 1 and current.get('code') in ('host_review_required','host_resume_requested') and current.get('request_id') == request_id and not current.get('review_seq'):
            current = {}
        current_seq = current.get('review_seq', 0) if current.get('request_id') == request_id else 0
        if stage == 'review_required':
            if review_kind not in (None, 'best_of_budget'):
                raise ValidationError('无效复核类型')
            if review_kind == 'best_of_budget':
                if not isinstance(candidate_attempt_id, str) or not re.fullmatch(r'[0-9a-f]{32}', candidate_attempt_id) or type(candidate_attempt_number) is not int or candidate_attempt_number not in (1,2,3):
                    raise ValidationError('缺少候选尝试标识')
                if type(candidate_artifact_id) is not int or candidate_artifact_id <= 0:
                    raise ValidationError('候选图片标识无效')
                self._verified_review_image(candidate_artifact_id, candidate_sha256)
            if review_seq == current_seq and current.get('code') in ('host_review_required','host_resume_requested','host_review_resumed'):
                if review_kind == 'best_of_budget' and (current.get('candidate_artifact_id') != candidate_artifact_id or current.get('candidate_sha256') != candidate_sha256 or current.get('candidate_attempt_id') != candidate_attempt_id or current.get('candidate_attempt_number') != candidate_attempt_number):
                    raise ValidationError('同一复核轮次候选不能变更')
                return self._envelope()
            if review_seq != current_seq + 1 or (current_seq and current.get('code') != 'host_review_resumed'):
                raise ValidationError('复核轮次已过期或不连续')
        if stage == 'resumed' and current.get('code') == 'host_review_resumed' and current.get('request_id') == request_id and intent_id and current.get('intent_id') == intent_id and current_seq == review_seq:
            return self._envelope()
        requested_intent = ((current.get('decision') or {}).get('intent_id') if current.get('code') == 'image_decision_requested' else current.get('intent_id'))
        if stage == 'resumed' and (current.get('code') not in ('host_resume_requested','image_decision_requested') or current.get('request_id') != request_id or not intent_id or requested_intent != intent_id or current_seq != review_seq):
            raise ValidationError('没有匹配的复核恢复请求')
        code, message = ('host_review_required','图片候选等待人工复核；恢复不会重新生成。') if stage == 'review_required' else ('host_review_resumed','已请求继续复核原图片。')
        progress = {'code':code,'message':message,'request_id':request_id,'review_seq':review_seq}
        if stage == 'resumed' and current.get('review_kind') == 'best_of_budget':
            progress.update({k: current[k] for k in ('review_kind','candidate_artifact_id','candidate_sha256','candidate_attempt_id','candidate_attempt_number')})
        if stage == 'review_required' and review_kind == 'best_of_budget':
            progress.update(review_kind=review_kind,candidate_artifact_id=candidate_artifact_id,candidate_sha256=candidate_sha256,candidate_attempt_id=candidate_attempt_id,candidate_attempt_number=candidate_attempt_number,
                            message='三张候选中已选最佳图，但尚未通过质检，需人工复核。')
        if stage == 'resumed': progress['intent_id'] = intent_id
        self._set({'status_detail': progress})
        return self._envelope()

    @api.model_create_multi
    def create(self, vals_list):
        if any(v.get('task_type', self.env.context.get('default_task_type')) == 'image.qc' for v in vals_list):
            raise ValidationError('图片质检已包含在逐图生成任务中')
        if 'default_image_qc_key' in self.env.context or any('image_qc_key' in v for v in vals_list):
            raise AccessError('QC key is server managed')
        records = super().create(vals_list)
        for case in records.filtered(lambda task: task.task_type == 'image.qc').mapped('case_id'):
            case._bump_qc_revision()
        return records

    def _transition(self, target):
        result = super()._transition(target)
        if self.task_type == 'image.qc':
            self.case_id._bump_qc_revision()
        return result

    def complete(self, token, epoch, key, body):
        self._authorize('worker')
        self._lock()
        was_succeeded = self.state == 'succeeded'
        receipt = super().complete(token, epoch, key, body)
        if was_succeeded or self.state != 'succeeded':
            return receipt
        screening_visual = (self.task_type == 'product.facts' and not self.case_id.collection
            and (self.payload or {}).get('screening_visual_enrichment')
            and self.payload.get('screening_visual_enrichment') == (self.snapshot_id.payload or {}).get('screening_id'))
        if screening_visual or self.task_type == 'image.generate' or (self.case_id.collection and (self.task_type == 'gallery.collect' or (self.task_type in ('product.facts', 'research.keywords', 'research.bestseller') and self.snapshot_id.payload.get('collection_config')))):
            self._attempt_derived()
        return receipt

    def _attempt_derived(self):
        self.ensure_one()
        try:
            with self.env.cr.savepoint():
                self._run_derived()
        except (SerializationFailure, DeadlockDetected):
            raise
        except Exception:
            self._set({'status_detail': {'code': 'derived_action_failed',
                'message': '后续图库归档或质检任务创建失败；原任务结果已保存，请检查后重试。'}})
            return False
        if (self.status_detail or {}).get('code') == 'derived_action_failed':
            self._set({'status_detail': None})
        return True

    def _run_derived(self):
        self.ensure_one()
        case = self.case_id.sudo()
        case._lock()
        if case.collection and case.collection_archived:
            raise ValidationError('已归档采集不能创建后续产物')
        if case._wb_snapshot(case) != self.snapshot_id:
            raise ValidationError('快照已改变，无法处理旧任务')
        if (case.collection and self.task_type in ('product.facts', 'research.keywords', 'research.bestseller')
                and case.collection_started_snapshot_id != self.snapshot_id):
            return
        if (self.task_type == 'product.facts' and not case.collection
                and (self.payload or {}).get('screening_visual_enrichment')
                == (self.snapshot_id.payload or {}).get('screening_id')
                and (self.payload or {}).get('screening_visual_enrichment')):
            case.workbench_archive(case.id, self.id, canonical_hash(self.result))
            return
        if self.task_type in ('product.facts', 'research.keywords') and case.collection and self.snapshot_id.payload.get('collection_config'):
            if self.task_type == 'product.facts' and not self.result.get('facts'):
                return
            if self.task_type == 'research.keywords' and (self.result.get('status') == 'empty' or not self.result.get('keywords')):
                return
            artifact_id = case.workbench_archive(case.id, self.id, canonical_hash(self.result))
            tasks = self.env[PREFIX + 'task'].sudo()
            site = self.snapshot_id.payload['site_id']
            if self.task_type == 'product.facts':
                kind = 'research.keywords'
                values = {'facts_artifact_id': str(artifact_id), 'site_id': site}
            else:
                kind = 'research.bestseller'
                values = {'facts_artifact_id': self.payload['facts_artifact_id'], 'keywords_artifact_id': str(artifact_id), 'site_id': site}
            existing = tasks.search([('case_id', '=', case.id), ('snapshot_id', '=', self.snapshot_id.id), ('task_type', '=', kind)])
            if not any(all(task.payload.get(k) == v for k, v in values.items()) for task in existing):
                case.workbench_task(case.id, kind, values)
        elif self.task_type == 'research.bestseller' and case.collection and self.snapshot_id.payload.get('collection_config'):
            case.workbench_library_research_import(case.id, self.id, {})
        elif self.task_type == 'gallery.collect' and case.collection:
            case.workbench_library_import(case.id, self.id, canonical_hash(self.result))
        elif self.task_type == 'image.generate':
            image = self.result.get('image') or {}
            ref = str(image.get('artifact_id') or '')
            artifact = self.env[PREFIX + 'artifact'].sudo().browse(int(ref)).exists() if ref.isdigit() else self.env[PREFIX + 'artifact']
            if not artifact or artifact.case_id != case or artifact.company_id != case.company_id or not artifact.data or artifact.digest != image.get('sha256') or artifact.mime_type != image.get('mime_type'):
                raise ValidationError('生成图片产物归属或摘要无效')


class CollectionWorkbench(models.Model):
    _inherit = PREFIX + 'case'
    collection = fields.Boolean(default=False, readonly=True, index=True)
    collection_started_snapshot_id = fields.Many2one(PREFIX + 'snapshot', readonly=True, ondelete='restrict')
    collection_archived = fields.Boolean(default=False, readonly=True, index=True)
    collection_list_hidden = fields.Boolean(default=False, readonly=True, index=True)
    collection_fence_version = fields.Integer(default=0, readonly=True)
    qc_revision = fields.Integer(default=0, readonly=True)
    collection_request_key = fields.Char(readonly=True, index=True)
    collection_request_actor = fields.Many2one('res.users', readonly=True)
    collection_request_hash = fields.Char(readonly=True)
    _collection_request_unique = models.Constraint('UNIQUE(company_id, collection_request_actor, collection_request_key)', '采集请求已存在')

    @api.model
    def workbench_regenerate_expired_image(self, case_id, task_id, expected_epoch):
        case = self._wb_case(case_id, True)
        if type(task_id) is not int or type(expected_epoch) is not int or expected_epoch < 1:
            raise ValidationError('任务或租约版本无效')
        task = self.env[PREFIX + 'task'].browse(task_id).exists()
        if not task or task.case_id != case:
            raise ValidationError('任务不属于当前商品')
        task._authorize('editor')
        case._lock()
        task._lock()
        events = self.env[PREFIX + 'event'].sudo()
        key = 'expired-image-regenerate:%s' % expected_epoch
        prior = events.search([('task_id', '=', task.id), ('submission_key', '=', key)], limit=1)
        if prior:
            return dict(prior.receipt)
        if (task.task_type != 'image.generate' or task.state != 'running'
                or task.lease_epoch != expected_epoch or not task.lease_expires_at
                or task.lease_expires_at > fields.Datetime.now()
                or task.snapshot_id.case_id != case or case.collection_archived):
            raise ValidationError('任务、快照或租约状态已变化，请刷新')
        detail = task.status_detail or {}
        if detail.get('code') == 'host_review_required' and detail.get('review_evidence'):
            raise ValidationError('请核对已保存的候选图后再决定是否重新生成')
        task._set({'state':'waiting', 'lease_token':False, 'lease_expires_at':False, 'worker_uid':False})
        if task._unresolved_requests():
            receipt = task.retry_unknown_task()
        else:
            task._transition('queued')
            task._set({'status_detail':None})
            receipt = {'task_id':task.id, 'source_task_id':task.id, 'state':'queued'}
        payload = {'epoch':expected_epoch, 'actor_id':self.env.uid, 'accepted_duplicate_results':True}
        events._append({'task_id':task.id, 'company_id':task.company_id.id, 'submission_key':key,
            'digest':canonical_hash(payload), 'kind':'expired_image_regenerate', 'payload':payload,
            'receipt':receipt, 'worker_uid':self.env.uid})
        return receipt

    @api.model
    def workbench_image_review_decide(self, case_id, task_id, action, review_seq, candidate_sha256, report_hash, note, intent_id):
        case = self._wb_case(case_id, True)
        task = self.env[PREFIX + 'task'].browse(int(task_id)).exists()
        if not task or task.case_id != case:
            raise ValidationError('任务不属于当前商品')
        task._authorize('editor')
        case._lock()
        task._lock()
        if (action not in ('regenerate','manual_accept') or type(review_seq) is not int or review_seq < 1
                or not isinstance(intent_id, str) or not re.fullmatch(r'[0-9a-f]{32}', intent_id)
                or not isinstance(note, str) or len(note) > 1000):
            raise ValidationError('无效的图片处理决定')
        events = self.env[PREFIX + 'event']
        key = 'image-decision:' + intent_id
        prior = events.search([('task_id','=',task.id), ('submission_key','=',key)], limit=1)
        if prior:
            p = prior.payload
            if any(p.get(k) != v for k,v in {'action':action,'review_seq':review_seq,'candidate_sha256':candidate_sha256,'report_hash':report_hash,'note':note,'actor_id':self.env.uid}.items()):
                raise ValidationError('处理请求已用于其他决定')
            return prior.receipt
        current = task.status_detail or {}
        evidence = current.get('review_evidence')
        if (task.task_type != 'image.generate' or task.state != 'running' or not task.lease_expires_at
                or case.collection_archived or task.snapshot_id.case_id != case
                or current.get('code') != 'host_review_required' or not isinstance(evidence,dict)
                or current.get('review_seq') != review_seq or current.get('request_id') != evidence.get('request_id')
                or current.get('review_report_hash') != report_hash
                or evidence.get('review_seq') != review_seq or evidence.get('candidate_sha256') != candidate_sha256
                or canonical_hash(evidence.get('report')) != report_hash):
            raise ValidationError('候选或任务状态已变化，请刷新')
        request = self.env[PREFIX + 'external.request'].search([('task_id','=',task.id),('request_id','=',evidence['request_id']),('state','=','unknown'),('retry_superseded','=',False)],limit=1)
        expired = task.lease_expires_at <= fields.Datetime.now()
        if expired:
            saved = events.search([('id', '=', current.get('review_evidence_event_id')),
                                   ('task_id', '=', task.id), ('company_id', '=', task.company_id.id),
                                   ('kind', '=', 'image_review_evidence')], limit=1)
            if (not saved or saved.digest != canonical_hash(evidence) or saved.payload != evidence
                    or task._unresolved_requests() != 1):
                raise ValidationError('原始候选图、质检报告或请求已变化，请核对原任务')
        ref = str(task.payload.get('generation_plan_id') or '')
        plan = self.env[PREFIX + 'artifact'].browse(int(ref)).exists() if ref.isdigit() else self.env[PREFIX + 'artifact']
        p = plan.payload if plan else None
        if (not request or not plan or plan.case_id != case or plan.company_id != case.company_id or not isinstance(p,dict)
                or plan.digest != canonical_hash(p) or str(p.get('snapshot_id')) != str(task.snapshot_id.id)
                or str(p.get('case_id')) != str(case.id)
                or not isinstance(p.get('target_artifact_ids'), list) or not isinstance(p.get('source_artifact_ids'), list)
                or not isinstance(task.payload.get('source_artifact_ids'), list)
                or str(task.payload.get('target_artifact_id')) not in [str(i) for i in p.get('target_artifact_ids',[])]
                or [str(i) for i in p.get('source_artifact_ids',[])] != [str(i) for i in task.payload.get('source_artifact_ids',[])]):
            raise ValidationError('生成计划、图片或原请求无效')
        if (action == 'regenerate' and p.get('styling_mode', 'strict') != 'strict'
                and (current.get('review_kind') == 'best_of_budget'
                     or task._styling_prior_attempts() + evidence['candidate_attempt_number'] >= 3)):
            raise ValidationError('已用完三张候选图的生成次数，请复核原候选或放弃该计划')
        task._check_garment_report(evidence['report'], str(evidence['candidate_artifact_id']), candidate_sha256,
                                   evidence['request_id'], 'manual_accepted' if action == 'manual_accept' else None,
                                   attempt=evidence['candidate_attempt_id'], number=evidence['candidate_attempt_number'])
        payload = {'action':action,'intent_id':intent_id,'case_id':case.id,'snapshot_id':task.snapshot_id.id,
                   'generation_plan_id':plan.id,'request_id':evidence['request_id'],'review_seq':review_seq,
                   'candidate_artifact_id':evidence['candidate_artifact_id'],'candidate_sha256':candidate_sha256,
                   'candidate_attempt_id':evidence['candidate_attempt_id'],'candidate_attempt_number':evidence['candidate_attempt_number'],
                   'report_hash':report_hash,'note':note,
                   'actor_id':self.env.uid,'decided_at':fields.Datetime.to_string(fields.Datetime.now())}
        with self.env.cr.savepoint():
            event = events._append({'task_id': task.id, 'company_id': task.company_id.id, 'submission_key': key,
                'digest': canonical_hash(payload), 'kind': 'image_review_decision', 'payload': payload,
                'receipt': {'intent_id': intent_id}, 'worker_uid': self.env.uid})
            receipt = {'intent_id': intent_id, 'event_id': event.id}
            if expired:
                task._finish_saved_review(saved, request, event)
                receipt['state'] = task.state
            else:
                task._set({'status_detail': dict(current, code='image_decision_requested', decision=payload,
                    decision_event_id=event.id, message='已记录人工处理决定，等待宿主处理。')})
            event._set({'receipt': receipt})
        return receipt

    @api.model
    def workbench_request_best_review_resume(self, case_id, task_id, candidate_artifact_id, candidate_sha256, candidate_attempt_id, candidate_attempt_number, expected_review_seq):
        case = self._wb_case(case_id, True)
        task = self.env[PREFIX + 'task'].browse(int(task_id)).exists()
        if not task or task.case_id != case:
            raise ValidationError('任务不属于当前商品')
        task._authorize()
        task._lock()
        detail = task.status_detail or {}
        if (task.task_type != 'image.generate' or task.state != 'running' or not task.lease_expires_at or task.lease_expires_at <= fields.Datetime.now()
            or task.snapshot_id != self._wb_snapshot(case) or detail.get('review_kind') != 'best_of_budget'
            or detail.get('candidate_artifact_id') != candidate_artifact_id or detail.get('candidate_sha256') != candidate_sha256
            or detail.get('candidate_attempt_id') != candidate_attempt_id or detail.get('candidate_attempt_number') != candidate_attempt_number
            or type(expected_review_seq) is not int or detail.get('review_seq') != expected_review_seq):
            raise ValidationError('最佳候选或租约已改变，请刷新')
        if not self.env[PREFIX + 'external.request'].search_count([('task_id','=',task.id), ('request_id','=',detail.get('request_id')), ('state','=','unknown')]):
            raise ValidationError('原始请求不可用')
        if detail.get('code') == 'host_resume_requested' and detail.get('intent_id'):
            return True
        if detail.get('code') != 'host_review_required' or type(detail.get('review_seq')) is not int:
            raise ValidationError('最佳候选当前不可复核')
        progress = dict(detail, code='host_resume_requested', message='等待宿主复核所选最佳图片；不会重新生成。', intent_id=str(uuid.uuid4()))
        task._set({'status_detail': progress})
        return True

    @api.model
    def workbench_request_host_review_resume(self, case_id, task_id, expected_review_seq=None):
        case = self._wb_case(case_id, True)
        task = self.env[PREFIX + 'task'].browse(int(task_id)).exists()
        if not task or task.case_id != case:
            raise ValidationError('任务不属于当前商品')
        task._authorize()
        task._lock()
        detail = task.status_detail or {}
        if task.task_type != 'image.generate' or task.state != 'running' or not task.lease_expires_at or task.lease_expires_at <= fields.Datetime.now() or task.snapshot_id != self._wb_snapshot(case) or detail.get('code') not in ('host_review_required','host_resume_requested'):
            raise ValidationError('没有可恢复的原图片复核')
        if not self.env[PREFIX + 'external.request'].search_count([('task_id','=',task.id), ('request_id','=',detail.get('request_id')), ('state','=','unknown')]):
            raise ValidationError('原始请求不可用')
        if detail.get('review_kind') == 'best_of_budget':
            raise ValidationError('最佳候选仍需人工复核，不能以普通方式继续')
        if not detail.get('review_seq'):
            if expected_review_seq is not None:
                raise ValidationError('复核轮次已改变，请刷新')
            task._set({'status_detail': {'code':'host_review_required','message':'旧复核状态已恢复，请重新请求继续复核。', 'request_id':detail['request_id'], 'review_seq':1}})
            return False
        if type(expected_review_seq) is not int or expected_review_seq != detail.get('review_seq'):
            raise ValidationError('复核轮次已改变，请刷新')
        if detail.get('code') == 'host_resume_requested':
            if not detail.get('intent_id'):
                raise ValidationError('复核恢复意图不完整，请联系管理员')
            return True
        task._set({'status_detail': {'code':'host_resume_requested', 'message':'等待宿主继续复核原图片；不会重新生成。', 'request_id':detail['request_id'], 'intent_id':str(uuid.uuid4()), 'review_seq':detail['review_seq']}})
        return True

    @api.model
    def _collection_company_fence(self):
        self.env.cr.execute("""INSERT INTO meli_optimization_collection_company_fence (company_id,version)
            VALUES (%s,1) ON CONFLICT (company_id) DO UPDATE
            SET version = meli_optimization_collection_company_fence.version + 1""", [self.env.company.id])

    def _collection_case_fence(self):
        self.ensure_one()
        if self.collection:
            self.env.cr.execute('UPDATE meli_optimization_case SET collection_fence_version = COALESCE(collection_fence_version,0)+1 WHERE id=%s', [self.id])
            self.invalidate_recordset(['collection_fence_version','collection_archived'])

    @api.model_create_multi
    def create(self, vals_list):
        protected=('collection_request_key','collection_request_actor','collection_request_hash')
        if any('default_'+name in self.env.context for name in protected) or any(any(name in vals for name in protected) for vals in vals_list):
            raise AccessError('采集请求身份由服务端管理')
        if any('default_' + n in self.env.context for n in ('collection_archived','collection_fence_version','collection_list_hidden','collection_started_snapshot_id')) or any({'collection_archived','collection_fence_version','collection_list_hidden','collection_started_snapshot_id'} & set(v) for v in vals_list):
            raise AccessError('Archive status is server managed')
        if 'default_qc_revision' in self.env.context or any('qc_revision' in v for v in vals_list):
            raise AccessError('QC revision is server managed')
        effective = [self._creation_values(vals) for vals in vals_list]
        if any(vals.get('collection_archived') or vals.get('collection_list_hidden') or vals.get('collection_fence_version') not in (None, False, 0) for vals in effective):
            raise AccessError('Archive status is server managed')
        if any(vals.get('collection') for vals in effective):
            for vals in effective:
                if vals.get('collection'):
                    batch = self.env[PREFIX + 'batch'].browse(vals.get('batch_id')).exists()
                    if batch:
                        batch._authorize()
                        if batch.company_id != self.env.company:
                            raise AccessError('仅可为当前公司创建采集')
            self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtext(%s), %s)', ('collection-company', self.env.company.id))
            self._collection_company_fence()
        return super().create(vals_list)

    def _bump_qc_revision(self):
        self.ensure_one()
        self.env.cr.execute('UPDATE meli_optimization_case SET qc_revision = COALESCE(qc_revision, 0) + 1 WHERE id = %s', [self.id])
        self.invalidate_recordset(['qc_revision'])

    @api.model
    def workbench_retry_derived(self, case_id, task_id):
        case = self._wb_case(case_id, True)
        task = self.env[PREFIX + 'task'].browse(int(task_id)).exists()
        if not task or task.case_id != case or task.state != 'succeeded' or (task.status_detail or {}).get('code') != 'derived_action_failed':
            raise ValidationError('没有可重试的后续操作')
        task._authorize()
        task._lock()
        if not task._attempt_derived():
            return {'ok': False}
        return {'ok': True}

    @api.model
    def workbench_collection_source_search(self, item_id, page=0):
        self._authorize('editor')
        if not isinstance(item_id, str) or not item_id.strip() or len(item_id.strip()) > 200 or type(page) is not int or page < 0:
            raise ValidationError('请输入有效的商品 ID')
        wanted = item_id.strip().casefold()
        matches = []
        for case in self.search([('company_id','=',self.env.company.id),('collection','=',False)], order='id desc'):
            snapshot = self._wb_snapshot(case)
            if not snapshot:
                continue
            payload = snapshot.payload if snapshot and isinstance(snapshot.payload,dict) else {}
            identity = payload.get('item_id') or case.variant_item_id
            if not isinstance(identity,str) or identity.strip().casefold() != wanted:
                continue
            case._authorize('editor')
            scope=payload.get('variant_scope') or {}
            images=self._wb_source_images(case,snapshot)
            matches.append({'case_id':case.id,'snapshot_id':snapshot.id,'revision':case.revision,'item_id':identity,
                'title':str(payload.get('title') or case.name),'shop':str(payload.get('shop') or ''),
                'source_url':str(payload.get('source_url') or ''),
                'variant':str(scope.get('label') or '未区分变体') if isinstance(scope,dict) else '未区分变体',
                'images':images})
        return {'rows':matches[page*20:(page+1)*20], 'total':len(matches), 'page':page}

    @api.model
    def workbench_collection_create_request(self, request_key, values):
        self._authorize('editor')
        if not isinstance(request_key,str) or not re.fullmatch(r'[0-9a-f]{32}',request_key) or not isinstance(values,dict):
            raise ValidationError('采集请求无效')
        try:
            request_hash=hashlib.sha256(json.dumps(values,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()).hexdigest()
        except (TypeError,ValueError):
            raise ValidationError('采集请求无效') from None
        self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtext(%s), %s)', ('collection-company', self.env.company.id))
        existing=self.search([('company_id','=',self.env.company.id),('collection_request_actor','=',self.env.uid),('collection_request_key','=',request_key)],limit=1)
        if existing:
            if existing.collection_request_hash != request_hash: raise ValidationError('采集请求内容已改变')
            return self.workbench_detail(existing.id)
        mode=values.get('source_mode')
        if mode not in ('existing','manual'): raise ValidationError('请选择源商品方式')
        clean={k:v for k,v in values.items() if k not in ('source_mode','source_case_id','source_snapshot_id','source_revision','source_artifact_id')}
        provenance=None
        if mode == 'existing':
            for k in ('source_case_id','source_snapshot_id','source_revision','source_artifact_id'):
                if type(values.get(k)) is not int or values[k] < (0 if k=='source_revision' else 1): raise ValidationError('商品或图片身份无效')
            source=self.with_context(optimization_scope_v2=False)._wb_case(values['source_case_id'],True)
            if source.company_id != self.env.company or source.collection: raise AccessError('商品不属于当前公司')
            source._lock()
            snapshot=self._wb_snapshot(source)
            if not snapshot or snapshot.id != values['source_snapshot_id'] or source.revision != values['source_revision']:
                raise ValidationError('商品快照已改变，请重新查询')
            payload=snapshot.payload if isinstance(snapshot.payload,dict) else {}
            item_id=payload.get('item_id') or source.variant_item_id
            if not isinstance(item_id,str) or str(clean.get('source_sku') or '').strip().casefold()!=item_id.strip().casefold():
                raise ValidationError('商品 ID 不匹配，请重新查询')
            refs=payload.get('source_image_artifact_ids') or []
            if not isinstance(refs,list) or str(values['source_artifact_id']) not in [str(x) for x in refs]:
                raise ValidationError('图片不属于当前商品快照')
            image=self.env[PREFIX+'artifact'].browse(values['source_artifact_id']).exists()
            if not image or image.case_id != source or image.company_id != source.company_id or not image.data:
                raise ValidationError('源图片不存在或无权访问')
            image._authorize('worker')
            try:
                raw=base64.b64decode(image.data,validate=True)
                if hashlib.sha256(raw).hexdigest()!=image.digest: raise ValueError('digest')
                verified_image(raw,image.mime_type)
            except (TypeError,ValueError,ValidationError) as exc:
                raise ValidationError('源图片不可用') from exc
            clean.update(source_sku=item_id,image_data=image.data.decode() if isinstance(image.data,bytes) else image.data,image_mime=image.mime_type,
                         source_url=str(payload.get('source_url') or ''))
            provenance={'case_id':source.id,'snapshot_id':snapshot.id,'artifact_id':image.id,'sha256':image.digest}
        detail=self._collection_create(clean,source_provenance=provenance)
        case=self.browse(detail['id'])
        case._set({'collection_request_key':request_key,'collection_request_actor':self.env.uid,'collection_request_hash':request_hash})
        return detail

    @api.model
    def workbench_collection_create(self, values):
        return self._collection_create(values)

    def _collection_create(self, values, external_source=None, source_provenance=None):
        self._authorize()
        self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtext(%s), %s)', ('collection-company', self.env.company.id))
        if not isinstance(values, dict):
            raise ValidationError('采集信息无效')
        audience = values.get('search_audience')
        if ('search_group_schema' in values or 'search_audience' in values and (
                values.get('platform') not in ('shein-us','mercado-libre-mx') or audience not in ('women','men','girls','boys','baby'))):
            raise ValidationError('采集人群或搜索版本无效')
        config_keys = ('platform', 'min_sold', 'min_reviews', 'min_rating', 'result_limit')
        config = None
        full_collection = False
        pilot = values.get('card_only_acceptance', False)
        if type(pilot) is not bool:
            raise ValidationError('验收任务标记无效')
        homepage_rounds = pilot or self.env['ir.config_parameter'].sudo().get_param('meli_optimization.homepage_rounds', '0') == '1'
        card_only = homepage_rounds or self.env['ir.config_parameter'].sudo().get_param('meli_optimization.card_only_collection') == '1'
        mode = values.get('selection_mode', 'visual')
        if mode not in ('visual', 'text_sales') or (mode == 'text_sales' and (
                not homepage_rounds or pilot or not values.get('platform'))):
            raise ValidationError('快速采集仅用于普通 V5 首页任务，请检查筛选模式')
        if any(key in values for key in config_keys):
            config = {key: values.get(key) for key in config_keys}
            platform = config['platform']
            if isinstance(platform, str) and platform not in ('shein-us', 'mercado-libre-mx'):
                link = re.fullmatch(r'\[[^\]]+\]\((https?://[^\s)]+)\)', platform.strip())
                parsed = urlsplit(link.group(1) if link else platform.strip())
                host = (parsed.hostname or '').lower()
                if parsed.scheme in ('http', 'https') and not parsed.username and not parsed.password:
                    if host == 'shein.com' or host.endswith('.shein.com'):
                        config['platform'] = 'shein-us'
                    elif host == 'mercadolibre.com.mx' or host.endswith('.mercadolibre.com.mx'):
                        config['platform'] = 'mercado-libre-mx'
            if homepage_rounds:
                config.update(homepage_rounds=True, full_homepage=True, min_reviews=0, min_rating=0)
            elif card_only:
                if config['platform'] == 'mercado-libre-mx':
                    config['min_reviews'] = 0
                elif config['platform'] == 'shein-us':
                    config['min_rating'] = 0
            if (config['platform'] not in ('shein-us', 'mercado-libre-mx')
                    or not isinstance(values.get('source_sku'), str) or not values['source_sku'].strip()
                    or len(values['source_sku'].strip()) > 200 or not values.get('image_data')
                    or any(type(config[key]) is not int or not 0 <= config[key] <= 1000000000 for key in ('min_sold', 'min_reviews'))
                    or type(config['min_rating']) not in (int, float) or not math.isfinite(config['min_rating']) or not 0 <= config['min_rating'] <= 5
                    or type(config['result_limit']) is not int or config['result_limit'] < 1):
                raise ValidationError('请提供商品 ID、原图及有效的平台和筛选条件')
            full_collection = (config['platform'] == 'shein-us' and
                               self.env['ir.config_parameter'].sudo().get_param(
                                   'meli_optimization.shein_codex_collection', '0') == '1')
            if config['platform']=='mercado-libre-mx':
                config.update(strategy='card-home-v4',initial_query_count=3,max_expansion_queries=6,
                              max_pages_per_query=1,sales_known_target=30,top_per_query=30)
            elif values.get('strategy')=='shein-home-v1' or card_only or (full_collection and not values.get('strategy')):
                config.update(strategy='shein-home-v1',initial_query_count=3,max_expansion_queries=6,
                              max_pages_per_query=1,sales_known_target=30,top_per_query=30)
            elif values.get('strategy'):
                raise ValidationError('不支持的采集策略')
            if config.get('strategy') and not homepage_rounds:
                config['visual_limit'] = 15
        source_url = str(values.get('source_url') or '').strip()
        if source_url and urlsplit(source_url).scheme not in ('https', 'http'):
            raise ValidationError('来源链接仅支持 HTTP(S)，不会由服务器抓取')
        name = str(values.get('name') or values.get('garment') or values.get('source_sku') or '独立采集')[:200]
        batch = self.env[PREFIX + 'batch'].create({'name': '独立爆款采集'})
        case = self.create({'name': name, 'batch_id': batch.id, 'collection': True})
        source_ids = []
        if values.get('image_data'):
            source_ids.append(self.workbench_upload_garment(case.id, values['image_data'], values.get('image_mime')))
        snapshot_payload = {
            'source_image_artifact_ids': source_ids, 'source_url': source_url[:2000],
            'site_id': ('MLM' if config and config['platform'] == 'mercado-libre-mx' else 'SHEIN_US' if config else str(values.get('site_id') or 'MLM')[:30]), 'source_sku': str(values.get('source_sku') or '').strip()[:200], 'source': 'user_supplied_research'}
        if values.get('garment'):
            snapshot_payload['garment'] = str(values['garment'])[:4000]
        if source_provenance is not None:
            snapshot_payload['source_provenance'] = source_provenance
        if config is not None:
            snapshot_payload['collection_config'] = config
            if homepage_rounds and card_only and config.get('strategy') in ('shein-home-v1','card-home-v4'):
                snapshot_payload['search_group_schema'] = 5
                if audience:
                    snapshot_payload['search_audience'] = audience
            if card_only:
                if homepage_rounds:
                    from ..domain import homepage_selection
                    params = self.env['ir.config_parameter'].sudo()
                    ordinary_v5 = not pilot and snapshot_payload.get('search_group_schema') == 5
                    policy = homepage_selection.snapshot_settings(
                        config['platform'], lambda key: params.get_param('meli_optimization.homepage_visual_' + key),
                        ordinary_v5=ordinary_v5)
                    if policy and homepage_selection.global_pool.active(policy):
                        if config['result_limit'] > 50:
                            raise ValidationError('目标入库数量须为 1 至 50 件')
                        policy['k'] = config['result_limit']
                        if ordinary_v5:
                            policy['selection_mode'] = mode
                            if (mode == 'visual' and config['platform'] == 'shein-us'
                                    and audience in (None, 'women')
                                    and params.get_param('meli_optimization.shein_set_rules') == homepage_selection.global_pool.SET_RULES):
                                policy['shortlist'] = homepage_selection.global_pool.policy(
                                    config['platform'], set_rules=homepage_selection.global_pool.SET_RULES)
                            if mode == 'text_sales':
                                if not policy['profiles']:
                                    raise ValidationError('当前平台还没有开放快速采集的品类')
                                homepage_selection.global_pool.configure_text_sales(policy)
                    elif mode == 'text_sales':
                        raise ValidationError('当前任务未启用快速采集')
                    if policy:
                        snapshot_payload['homepage_selection'] = policy
                snapshot_payload.update(collection_mode='card-only-v1', search_mode='continuous-v1',
                                        detail_mode='card-only-v1', card_only_acceptance=pilot)
            elif full_collection:
                snapshot_payload.update(collection_mode='shein-codex-v1', detail_mode='codex-v1')
                if self.env['ir.config_parameter'].sudo().get_param('meli_optimization.shein_continuous_search', '0') == '1':
                    snapshot_payload['search_mode'] = 'continuous-v1'
            elif (config.get('strategy') == 'shein-home-v1' and self.env['ir.config_parameter'].sudo().get_param(
                    'meli_optimization.shein_direct_detail', '0') == '1'):
                snapshot_payload['detail_mode'] = 'codex-v1'
        if external_source is not None:
            snapshot_payload['source'] = 'feishu_task'
            snapshot_payload['external_source'] = external_source
        self.env[PREFIX + 'snapshot'].create({'case_id': case.id, 'payload': snapshot_payload})
        return self.workbench_detail(case.id)

    @api.model
    def workbench_collection_replace_from_records(self, import_id, base, table, records):
        with self.env.cr.savepoint():
            return self._collection_replace_from_records(import_id, base, table, records)

    def _collection_replace_from_records(self, import_id, base, table, records):
        self._authorize()
        if any(not isinstance(v, str) or not v.strip() or len(v) > 200 for v in (import_id,base,table)):
            raise ValidationError('导入批次与来源标识无效')
        if not isinstance(records, list) or not records or len(records) > 500:
            raise ValidationError('导入记录数量无效')
        identities = [r.get('record') for r in records if isinstance(r, dict)]
        if len(identities) != len(records) or any(not isinstance(x,str) or not x.strip() or len(x)>200 for x in identities) or len(set(identities)) != len(identities):
            raise ValidationError('记录标识缺失或重复')
        for row in records:
            if not isinstance(row.get('status'), str) or not row['status'].strip() or len(row['status']) > 200:
                raise ValidationError('缺少源任务状态')
            if row.get('image_mime') not in ('image/png','image/jpeg','image/webp'):
                raise ValidationError('原图类型无效')
            try:
                raw=base64.b64decode(row.get('image_data') or '', validate=True)
                verified_image(raw,row['image_mime'])
            except (ValueError, TypeError) as exc:
                raise ValidationError('原图无效') from exc
        manifest = canonical_hash({'base':base,'table':table,'records':records})
        company = self.env.company
        self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtext(%s), %s)', ('collection-company', company.id))
        self._collection_company_fence()
        receipts = self.env[PREFIX + 'collection.import.receipt'].sudo()
        previous = receipts.search([('company_id','=',company.id),('import_key','=',import_id)],limit=1)
        if previous:
            if previous.manifest_hash != manifest:
                raise ValidationError('导入批次内容已改变')
            return previous.case_ids_json
        cases = self.search([('company_id','=',company.id),('collection','=',True),('collection_archived','=',False)],order='id')
        for case in cases:
            self.workbench_collection_archive(case.id, True, case.revision)
        ids=[]
        for row in records:
            source={'base':base,'table':table,'record':row['record'],'status':row['status']}
            detail=self._collection_create(row, source)
            ids.append(detail['id'])
        receipts._append({'company_id':company.id,'import_key':import_id,'manifest_hash':manifest,'case_ids_json':ids})
        return ids

    @api.model
    def workbench_collection_archive(self, case_id, archived, expected_revision):
        if type(archived) is not bool or type(expected_revision) is not int:
            raise ValidationError('无效归档请求')
        case = self._wb_case(case_id, True)
        if case.company_id != self.env.company or not case.collection:
            raise AccessError('仅可管理当前公司的独立采集')
        self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtext(%s), %s)', ('collection-company', case.company_id.id))
        self._collection_company_fence()
        case._lock()
        case._collection_case_fence()
        if case.revision != expected_revision:
            raise ValidationError('商品快照已改变')
        tasks = self.env[PREFIX + 'task'].search([('case_id', '=', case.id)])
        if archived and (any(t.state in ('queued', 'running', 'waiting') for t in tasks) or
                self.env[PREFIX + 'external.request'].search_count([('task_id','in',tasks.ids),('state','in',['unknown','dispatched'])])):
            raise ValidationError('存在活动或未确定任务')
        libraries = self.env[PREFIX + 'library'].search([('case_id','=',case.id),('company_id','=',case.company_id.id)])
        case._set({'collection_archived': archived})
        for library in libraries:
            library._set({'collection_archived': archived})
        return True

    @api.model
    def workbench_collection_hide_from_list(self, case_id, expected_revision):
        if type(expected_revision) is not int:
            raise ValidationError('无效请求')
        case = self._wb_case(case_id, True)
        if case.company_id != self.env.company or not case.collection:
            raise AccessError('仅可管理当前公司的独立采集')
        self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtext(%s), %s)', ('collection-company', case.company_id.id))
        self._collection_company_fence()
        case._lock()
        case._collection_case_fence()
        if case.revision != expected_revision:
            raise ValidationError('商品快照已改变')
        tasks = self.env[PREFIX + 'task'].search([('case_id', '=', case.id), ('state', 'in', ['queued', 'running', 'waiting'])])
        if tasks:
            raise ValidationError('存在活动任务，请先处理')
        case._set({'collection_list_hidden': True})
        return True

    @api.model
    def workbench_collections(self):
        self._authorize('worker')
        cases = self.search_fetch([
            ('company_id', '=', self.env.company.id),
            ('collection', '=', True), ('collection_archived', '=', False), ('collection_list_hidden', '=', False),
        ], ['name', 'company_id'], order='id desc', limit=200)
        snapshots = self._latest_snapshots_by_case(cases)
        return [{'id': c.id, 'name': c.name, 'company_id': c.company_id.id, 'company_name': c.company_id.name,
                 'snapshot': snapshots[c.id].payload if c.id in snapshots else False} for c in cases]

    @api.model
    def workbench_upload_garment(self, case_id, data, mime_type):
        case = self._wb_case(case_id, True)
        if mime_type not in ('image/png', 'image/jpeg', 'image/webp'):
            raise ValidationError('服装参考图支持 PNG、JPEG 或 WebP')
        try:
            raw = base64.b64decode(data, validate=True)
        except (ValueError, TypeError) as exc:
            raise ValidationError('图片编码无效') from exc
        verified_image(raw, mime_type)
        return self.env[PREFIX + 'artifact'].create({'case_id': case.id, 'data': data,
            'mime_type': mime_type, 'digest': hashlib.sha256(raw).hexdigest()}).id

    @api.model
    def workbench_snapshot_source_image(self, case_id, data, mime_type, expected_revision):
        case = self._wb_case(case_id, True)
        if case.variant_identity:
            raise ValidationError('变体商品原图必须从平台验证并同步')
        case._lock()
        if type(expected_revision) is not int or expected_revision != case.revision:
            raise ValidationError('商品快照已改变，请刷新后重试')
        snapshot = self._wb_snapshot(case)
        if not snapshot or not isinstance(snapshot.payload, dict):
            raise ValidationError('需要有效的商品快照')
        payload = dict(snapshot.payload)
        prior = payload.get('source_image_artifact_ids') or []
        if not isinstance(prior, list) or any(not str(ref).isdigit() for ref in prior) or len({str(ref) for ref in prior}) != len(prior):
            raise ValidationError('源图片引用无效')
        for ref in prior:
            artifact = self.env[PREFIX + 'artifact'].browse(int(ref)).exists()
            if not artifact or artifact.case_id != case or artifact.company_id != case.company_id or not artifact.data or artifact.mime_type not in ('image/png', 'image/jpeg', 'image/webp'):
                raise ValidationError('源图片归属或内容无效')
            artifact._authorize('worker')
            try:
                raw = base64.b64decode(artifact.data, validate=True)
            except (ValueError, TypeError) as exc:
                raise ValidationError('源图片编码无效') from exc
            verified_image(raw, artifact.mime_type)
            if hashlib.sha256(raw).hexdigest() != artifact.digest:
                raise ValidationError('源图片摘要不匹配')
        image_id = self.workbench_upload_garment(case.id, data, mime_type)
        payload['source_image_artifact_ids'] = [str(ref) for ref in prior] + [str(image_id)]
        self.env[PREFIX + 'snapshot'].create({'case_id': case.id, 'payload': payload})
        return self.workbench_detail(case.id)

    def _library_image(self, case, image, *, include_data=False):
        ref = str(image.get('artifact_id', ''))
        artifact = self.env[PREFIX + 'artifact'].browse(int(ref)).exists() if ref.isdigit() else self.env[PREFIX + 'artifact']
        if not artifact:
            raise ValidationError('图片缺少归档产物')
        artifact._authorize('worker')
        if (artifact.garment_role or artifact.case_id != case or artifact.company_id != case.company_id
                or artifact.digest != image.get('sha256') or artifact.mime_type != image.get('mime_type')):
            raise ValidationError('图片归属、二进制、摘要或媒体类型未验证')
        data = artifact.data
        try:
            raw = base64.b64decode(data, validate=True)
        except (TypeError, ValueError) as exc:
            raise ValidationError('归档图片编码无效') from exc
        verified_image(raw, artifact.mime_type, (image['width'], image['height']))
        if hashlib.sha256(raw).hexdigest() != artifact.digest:
            raise ValidationError('归档图片摘要不匹配')
        return (artifact, data) if include_data else artifact

    @api.model
    def workbench_library_external_import(self, values):
        """Import one external result with its source image, without inventing a gallery."""
        self._authorize()
        if not isinstance(values, dict):
            raise ValidationError('无效的导入数据')
        keys = ('base', 'table', 'record')
        if any(not isinstance(values.get(k), str) or not values[k].strip() or len(values[k]) > 200 for k in keys):
            raise ValidationError('缺少外部记录标识')
        source_id = str(values.get('source_sku') or '').strip()
        url = str(values.get('url') or '').strip()
        parsed = urlsplit(url)
        if not source_id or len(source_id) > 200 or parsed.scheme not in ('https', 'http') or not parsed.hostname or parsed.username or parsed.password or len(url) > 2000:
            raise ValidationError('源商品或链接无效')
        external_key = canonical_hash([values[k] for k in keys])
        self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))', (str(self.env.company.id), external_key))
        library = self.env[PREFIX + 'library']
        existing = library.search([('company_id', '=', self.env.company.id), ('external_key', '=', external_key)], limit=1)
        if existing:
            return existing.id
        external_batch_key = canonical_hash([values['base'], values['table']])
        self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))', (str(self.env.company.id), external_batch_key))
        batches = self.env[PREFIX + 'batch']
        batch = batches.search([('company_id', '=', self.env.company.id), ('external_import_key', '=', external_batch_key)], limit=1)
        if not batch:
            batch = batches.create({'name': '飞书爆款结果导入', 'external_import_key': external_batch_key})
        case = self.create({'name': source_id, 'batch_id': batch.id, 'collection': True})
        image_id = self.workbench_upload_garment(case.id, values.get('image_data'), values.get('image_mime'))
        source = {'source_sku': source_id, 'source_identifier_type': '商品ID', 'source_image_artifact_ids': [image_id], 'source': 'feishu_base',
                  'base': values['base'], 'table': values['table'], 'record': values['record']}
        snapshot = self.env[PREFIX + 'snapshot'].create({'case_id': case.id, 'payload': source})
        candidate = {'url': url}
        for field in ('platform', 'title', 'sold_display', 'review_count', 'rating', 'visual_features', 'price', 'listed_at'):
            val = values.get(field)
            if val is not None and val is not False:
                candidate[field] = str(val)[:4000]
        payload = {'images': [], 'source_snapshot': source, 'research_candidate': candidate, 'case_id': case.id,
                   'reference_item_id': url, 'selected_variant': {}, 'completeness_status': 'unavailable'}
        bounded(payload)
        return library._append({'company_id': case.company_id.id, 'case_id': case.id, 'snapshot_id': snapshot.id,
            'external_key': external_key, 'external_batch_key': external_batch_key, 'result_hash': canonical_hash(payload), 'name': url[:200],
            'site_id': 'unknown', 'payload': payload}).id

    @api.model
    def workbench_library_research_import(self, case_id, task_id, candidate_images):
        case = self._wb_case(case_id, True)
        case._lock()
        if case.collection and case.collection_archived:
            raise ValidationError('已归档采集不能添加图库')
        task = self.env[PREFIX + 'task'].browse(int(task_id)).exists()
        if not task or task.case_id != case or task.task_type != 'research.bestseller' or task.state != 'succeeded' or task.snapshot_id != self._wb_snapshot(case):
            raise ValidationError('研究任务或快照无效')
        task._authorize('worker')
        if task.shein_collection_policy == 'primary-v1' or task.snapshot_id.payload.get('collection_mode') == 'card-only-v1':
            # Per-item receipts bind the gallery. The aggregate only lists saved or pending items.
            entries=self.env[PREFIX+'library'].search([('task_id','=',task.id),('snapshot_id','=',task.snapshot_id.id)])
            saved={row.payload.get('reference_item_id') for row in entries}
            pending=[c['platform']+':'+c['item_id'] for c in task.result['candidates']+task.result.get('supplemental_candidates',[]) if c['item_id'] not in saved]
            return {'library_ids':entries.ids,'pending':pending}
        return self._library_research_import_result(case, task, task.result, candidate_images)

    def _library_research_import_result(self, case, task, result, candidate_images, *, allow_same_gallery=False, scope=None):
        config = task.snapshot_id.payload.get('collection_config')
        if not case.collection or not isinstance(config, dict) or not isinstance(candidate_images, dict):
            raise ValidationError('缺少独立采集配置')
        validate_result('research.bestseller', result)
        source = task.snapshot_id.payload
        refs = source.get('source_image_artifact_ids') or []
        if not source.get('source_sku') or not refs:
            raise ValidationError('缺少源商品或原图')
        for ref in refs:
            art = self.env[PREFIX + 'artifact'].browse(int(ref)).exists() if str(ref).isdigit() else self.env[PREFIX + 'artifact']
            if not art or art.case_id != case or art.company_id != case.company_id or not art.data:
                raise ValidationError('源图归属无效')
            raw = base64.b64decode(art.data, validate=True)
            verified_image(raw, art.mime_type)
            if hashlib.sha256(raw).hexdigest() != art.digest:
                raise ValidationError('源图摘要不匹配')
        supplemental=result.get('supplemental_candidates',[])
        card_v3=config.get('strategy') in ('card-visual-v3','card-home-v4','shein-home-v1')
        if supplemental and not card_v3:
            raise ValidationError('当前采集策略不支持补充候选')
        candidates = result['candidates'] + supplemental
        expected_keys = {c['platform'] + ':' + c['item_id'] for c in candidates}
        if set(candidate_images) - expected_keys:
            raise ValidationError('未知候选图片')
        library = self.env[PREFIX + 'library']
        done, pending = [], []
        for candidate in candidates:
            key = candidate['platform'] + ':' + candidate['item_id']
            external_key = canonical_hash(['research_candidate', case.company_id.id, task.id, candidate['platform'], candidate['item_id']])
            if scope:
                external_key=task._candidate_business_key(key,scope['variant_key'])
            existing = library.search([('company_id', '=', case.company_id.id), ('external_key', '=', external_key)], limit=1)
            if existing and not scope:
                previous=(existing.payload or {}).get('research_candidate')
                matches=(previous==candidate or (allow_same_gallery and _same_verified_gallery(previous,candidate)))
                if task.state != 'succeeded' and (not matches or existing.task_id != task or existing.snapshot_id != task.snapshot_id):
                    raise ValidationError('已有图库记录与本次商品证据不一致')
                done.append(existing.id)
                continue
            image = candidate.get('images') or candidate.get('image') or candidate_images.get(key)
            images = image if isinstance(image, list) else [image] if image else []
            try:
                if candidate['platform'] != config['platform'] or not images:
                    raise ValidationError('平台或图片不可用')
                if source.get('collection_mode') == 'card-only-v1':
                    _validate_card_candidate(candidate, config)
                    metrics = []
                elif config.get('strategy')=='shein-home-v1':
                    tier='supplemental' if candidate in supplemental else 'threshold_met'
                    if not card_v3_tier_valid(candidate,config['min_sold'],tier,allow_plus_hundred=True,platform='shein-us',
                                              use_sales_lower_bound=task.shein_collection_policy=='primary-v1'):
                        raise ValidationError('候选销量分层不符合任务门槛')
                    reviews = candidate.get('review_count')
                    if reviews is None: reviews = _visible_review_lower_bound(candidate.get('reviews_display'))
                    metrics = [(reviews, config['min_reviews'])] if not scope or config['min_reviews'] else []
                    if scope and config.get('min_rating',0)>0:
                        metrics.append((candidate.get('rating'),config['min_rating']))
                elif config['platform'] == 'mercado-libre-mx':
                    if card_v3:
                        tier='supplemental' if candidate in supplemental else 'threshold_met'
                        if not card_v3_tier_valid(candidate,config['min_sold'],tier,allow_plus_hundred=config.get('strategy')=='card-home-v4'):
                            raise ValidationError('候选销量分层不符合任务门槛')
                        metrics=[]
                    else:
                        metrics = [(candidate.get('sold_lower_bound'), config['min_sold'])]
                else:
                    reviews = candidate.get('review_count')
                    if reviews is None:
                        reviews = _visible_review_lower_bound(candidate.get('reviews_display'))
                    metrics = [(reviews, config['min_reviews']), (candidate.get('rating'), config['min_rating'])]
                if any(type(val) not in (int, float) or not math.isfinite(val) or val < minimum for val, minimum in metrics):
                    raise ValidationError('候选指标缺失或不足')
                if config['platform'] == 'shein-us' and candidate.get('rating') is not None and candidate['rating'] > 5:
                    raise ValidationError('评分无效')
                sources = [item.get('source') for item in images]
                if [item.get('order') for item in images] != list(range(len(images))):
                    raise ValidationError('图片顺序不连续')
                manifest = candidate.get('gallery_image_urls')
                if manifest is None:
                    manifest = [candidate.get('image_url')]
                if not isinstance(manifest, list) or not manifest or sources != manifest or len(set(sources)) != len(sources):
                    raise ValidationError('图片来源与候选证据不一致')
                # Older collectors used the product ID for every gallery image.
                # Repair only that recognizable legacy shape in the derived
                # library record; leave the original task evidence untouched.
                if len(images) > 1 and all(item.get('image_id') == candidate['item_id'] for item in images):
                    images = [dict(item, image_id=f"{candidate['item_id']}:{index}") for index, item in enumerate(images)]
                for item in images:
                    url = urlsplit(item.get('source', ''))
                    if url.scheme != 'https' or not url.hostname or url.username or url.password:
                        raise ValidationError('图片来源无效')
                    self._library_image(case, item)
                gallery = {'schema_version':'1', 'evidence':result['evidence'], 'reference_item_id':candidate['item_id'], 'selected_variant':{'candidate':candidate['item_id']}, 'observed_at':candidate['observed_at'], 'gallery_manifest_hash':canonical_hash(images), 'completeness_status':'complete', 'images':images}
                if scope:
                    gallery['selected_variant']={'scope':scope['variant_scope'],'variant_key':scope['variant_key']}
                    if scope['gallery_state']=='primary_only':
                        gallery.update(completeness_status='partial',reason='primary_only')
                validate_gallery(gallery)
                payload = dict(gallery, source_snapshot=source, research_candidate=candidate)
                if scope:
                    payload['primary_evidence']=scope
                bounded(payload)
                with self.env.cr.savepoint():
                    vals={'company_id':case.company_id.id,'case_id':case.id,'task_id':task.id,'snapshot_id':task.snapshot_id.id,'external_key':external_key,'result_hash':canonical_hash([task.id,candidate['platform'],candidate['item_id']]),'name':candidate['item_id'],'site_id':source['site_id'],'payload':payload}
                    if scope:
                        vals.update(result_hash=external_key,gallery_state=scope['gallery_state'])
                    elif allow_same_gallery:
                        vals['gallery_state']='complete'
                    if existing:
                        updates = dict(payload=payload, gallery_state=vals['gallery_state'])
                        if existing.style_review and existing.style_review['source'] != 'manual':
                            updates['style_review'] = dict(source='queued', revision=existing.style_review['revision'] + 1)
                        existing._set(updates)
                        entry=existing
                    else:
                        entry=library._append(vals)
                    check = library.search([('id', '=', entry.id), ('company_id', '=', case.company_id.id), ('external_key', '=', external_key)], limit=1)
                    if not check or check.task_id != task or check.snapshot_id != task.snapshot_id or check.payload != payload:
                        raise ValidationError('图库写入回读失败')
                done.append(check.id)
            except (ValidationError, ValueError, TypeError, KeyError):
                pending.append(key)
        if pending and task.state == 'succeeded':
            task._set({'status_detail':{'code':'research_images_pending','message':'部分候选缺少可验证图片或不满足条件，等待处理。','pending_count':len(pending)}})
        elif task.state == 'succeeded' and (task.status_detail or {}).get('code') == 'research_images_pending':
            task._set({'status_detail':None})
        return {'library_ids':done, 'pending':pending}

    @api.model
    def workbench_library_recollect(self, library_id):
        library = self.env[PREFIX + 'library'].browse(int(library_id)).exists()
        if not library:
            raise ValidationError('图库记录不存在')
        case = self._wb_case(library.case_id.id, True)
        case._lock()
        if library.company_id != case.company_id or library.collection_archived or not case.collection or case.collection_archived:
            raise ValidationError('图库记录不可采集')
        if library.snapshot_id != self._wb_snapshot(case):
            raise ValidationError('图库快照已过期')
        candidate = (library.payload or {}).get('research_candidate') or {}
        item_id, url = candidate.get('item_id'), candidate.get('url')
        parsed = urlsplit(url or '')
        if not item_id or parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
            raise ValidationError('图库缺少可核验的候选商品链接')
        variant = {'candidate': item_id, 'product_url': url, 'library_id': str(library.id)}
        tasks = self.env[PREFIX + 'task'].search([('case_id', '=', case.id), ('snapshot_id', '=', library.snapshot_id.id), ('task_type', '=', 'gallery.collect'), ('state', 'not in', ['failed', 'cancelled'])])
        existing = tasks.filtered(lambda t: t.payload.get('reference_item_id') == item_id and t.payload.get('selected_variant') == variant)[:1]
        if existing:
            return {'task_id': existing.id, 'reused': True}
        task_id = case.workbench_task(case.id, 'gallery.collect', {'reference_item_id': item_id, 'selected_variant': variant})
        return {'task_id': task_id, 'reused': False}

    @api.model
    def workbench_library_import(self, case_id, task_id, result_hash):
        case = self._wb_case(case_id, True)
        case._lock()
        if case.collection and case.collection_archived:
            raise ValidationError('已归档采集不能添加图库')
        task = self.env[PREFIX + 'task'].browse(int(task_id)).exists()
        task._authorize('worker')
        if not task or task.case_id != case or task.snapshot_id != self._wb_snapshot(case) or task.task_type != 'gallery.collect' or task.state != 'succeeded' or canonical_hash(task.result) != result_hash:
            raise ValidationError('仅可导入当前快照的已完成且未改变的图库结果')
        validate_gallery(task.result)
        if any(task.result[k] != task.payload[k] for k in ('reference_item_id', 'selected_variant')):
            raise ValidationError('采集结果商品或 SKU 不匹配')
        for image in task.result['images']:
            origin = urlsplit(image['source'])
            if origin.scheme not in ('https', 'http') or not origin.hostname or origin.username or origin.password:
                raise ValidationError('图库图片必须保留有效的 HTTP(S) 来源链接')
            self._library_image(case, image)
        library = self.env[PREFIX + 'library']
        existing = library.search([('task_id', '=', task.id), ('result_hash', '=', result_hash)], limit=1)
        if existing:
            return existing.id
        variant = task.result['selected_variant']
        origin_id = str(variant.get('library_id') or '')
        if origin_id:
            origin = library.browse(int(origin_id)).exists() if origin_id.isdigit() else library
            candidate = (origin.payload or {}).get('research_candidate') if origin else None
            if (not origin or origin.case_id != case or origin.company_id != case.company_id
                    or origin.snapshot_id != task.snapshot_id or not isinstance(candidate, dict)
                    or candidate.get('item_id') != task.result['reference_item_id']
                    or candidate.get('url') != variant.get('product_url')):
                raise ValidationError('补采来源记录或商品不匹配')
            candidates = [candidate]
        else:
            candidates = self._library_candidates(case, task.snapshot_id, task.result['reference_item_id'])
        payload = dict(task.result, source_snapshot=self._wb_snapshot(case).payload,
                       research_candidate=candidates[0] if len(candidates) == 1 else {})
        bounded(payload)
        return library._append({'company_id': case.company_id.id, 'case_id': case.id, 'task_id': task.id,
            'snapshot_id': task.snapshot_id.id, 'result_hash': result_hash, 'name': task.result['reference_item_id'],
            'site_id': str(self._wb_snapshot(case).payload.get('site_id') or 'unknown'), 'payload': payload}).id

    @api.model
    def _library_candidates(self, case, snapshot, reference):
        tasks = self.env[PREFIX + 'task'].search([('case_id', '=', case.id), ('snapshot_id', '=', snapshot.id),
            ('task_type', '=', 'research.bestseller'), ('state', '=', 'succeeded')], order='id desc')
        matches = []
        for task in tasks:
            matches.extend(c for c in (task.result or {}).get('candidates', [])
                           if isinstance(c, dict) and str(c.get('item_id') or '') == str(reference))
        return matches

    def _visible_library_entries(self, domain):
        """Resolve replacements before pagination, without fetching every frozen gallery."""
        entries = self.env[PREFIX + 'library'].search_fetch(
            domain, ['company_id', 'case_id', 'snapshot_id', 'name', 'task_id'], order='id desc')
        # Only a later entry with the same identity can supersede an earlier one.
        identities = {}
        possible = []
        seen = set()
        for entry in reversed(entries):
            key = (entry.company_id.id, entry.case_id.id, entry.snapshot_id.id, entry.name)
            identities[entry.id] = key
            if key in seen:
                possible.append(entry.id)
            seen.add(key)
        replacements = entries.browse(possible)
        replacements.fetch(['payload'])
        replacements.mapped('task_id').fetch(['task_type'])
        superseded = set()
        for entry in replacements:
            variant = (entry.payload or {}).get('selected_variant') or {}
            ref = str(variant.get('library_id') or '') if isinstance(variant, dict) else ''
            if (ref.isdigit() and int(ref) < entry.id and identities.get(int(ref)) == identities[entry.id]
                    and entry.task_id.task_type == 'gallery.collect'):
                superseded.add(int(ref))
        return entries.browse([i for i in entries.ids if i not in superseded])

    def _restore_library_ratings(self, entries, rows, candidates):
        """Check collector evidence only for missing ratings on the returned page."""
        missing = [row for row in rows if row['rating_text'] is False]
        if not missing:
            return
        selected = entries.browse([row['id'] for row in missing])
        tasks = selected.mapped('task_id')
        tasks.fetch(['task_type', 'state'])
        research = tasks.filtered(lambda t: t.task_type == 'research.bestseller' and t.state == 'succeeded')
        research.fetch(['result'])
        results = {t.id: t.result or {} for t in research}
        pending = []
        for entry, row in zip(selected, missing):
            result = results.get(entry.task_id.id)
            if not result:
                continue
            candidate = candidates[entry.id]
            platform, item = candidate.get('platform'), candidate.get('item_id')
            if not isinstance(platform, str) or not isinstance(item, str):
                continue
            matches = [c for c in (result.get('candidates') or []) + (result.get('supplemental_candidates') or [])
                       if c.get('platform') == platform and c.get('item_id') == item]
            if len(matches) != 1 or matches[0].get('rating') is not None:
                continue
            evidence = [x for x in result.get('evidence', []) if x.get('id') == 'collector']
            source = evidence[0].get('source', '') if len(evidence) == 1 else ''
            match = re.fullmatch(r'odoo-artifact:(\d+):sha256:([0-9a-f]{64})', source)
            if match:
                pending.append((entry, row, int(match[1]), match[2], evidence[0].get('observed_at')))
        if not pending:
            return
        artifacts = self.env[PREFIX + 'artifact'].search_fetch(
            [('id', 'in', list({p[2] for p in pending}))], ['company_id', 'case_id', 'digest', 'mime_type'])
        allowed = {(a.id, a.company_id.id, a.case_id.id, a.digest): a for a in artifacts}
        verified = []
        for entry, row, ref, digest, observed in pending:
            artifact = allowed.get((ref, entry.company_id.id, entry.case_id.id, digest))
            if artifact:
                verified.append((artifact, row, digest, observed))
        artifacts.browse(list({a.id for a, *_ in verified})).fetch(['data'])
        decoded = {}
        for artifact, row, digest, observed in verified:
            if artifact.id not in decoded:
                try:
                    decoded[artifact.id] = base64.b64decode(artifact.data or b'', validate=True)
                except (ValueError, TypeError):
                    decoded[artifact.id] = None
            raw = decoded[artifact.id]
            candidate = candidates[row['id']]
            rating = historical_rating(raw, digest, candidate['platform'], candidate['item_id']) if raw else None
            if rating is not None:
                row.update(rating_text=rating, rating_observed_at=observed,
                           rating_source='verified_historical_evidence')

    def _library_summaries(self, entries):
        """Only project searchable metadata for authorized, non-superseded IDs."""
        if not entries:
            return {}
        entries.flush_recordset(['payload', 'company_id', 'collection_archived', 'style_review'])
        metadata = [
            'platform', 'item_id', 'title', 'url', 'visual_category', 'visual_features', 'feature_source',
            'price_display', 'price', 'price_observed_at', 'listed_at', 'listing_date', 'sold_display',
            'reviews_display', 'review_count', 'rating_display', 'rating', 'rating_source',
            'rating_observed_at', 'observed_at',
        ]
        self.env.cr.execute("""
            SELECT id, (SELECT jsonb_object_agg(key, value)
                          FROM jsonb_each(CASE WHEN jsonb_typeof(payload->'research_candidate') = 'object'
                                              THEN payload->'research_candidate' ELSE '{}'::jsonb END)
                         WHERE key = ANY(%s)),
                   payload->'source_snapshot'->>'source_sku',
                   payload->'source_snapshot'->>'seller_sku',
                   payload ? 'research_candidate', style_review - 'history' - 'ai'
              FROM meli_optimization_library
             WHERE company_id = %s AND collection_archived IS NOT TRUE AND id = ANY(%s)
        """, [metadata, self.env.company.id, entries.ids])
        return {key: {'style_review': review, 'source_snapshot': {'source_sku': sku or seller},
                      **({'research_candidate': candidate} if frozen else {})}
                for key, candidate, sku, seller, frozen, review in self.env.cr.fetchall()}

    def _legacy_library_matches(self, entries):
        matches = defaultdict(list)
        if entries:
            tasks = self.env[PREFIX + 'task'].search_fetch([
                ('company_id', '=', self.env.company.id), ('case_id', 'in', entries.case_id.ids),
                ('snapshot_id', 'in', entries.snapshot_id.ids), ('task_type', '=', 'research.bestseller'),
                ('state', '=', 'succeeded')], ['case_id', 'snapshot_id', 'result'])
            for task in tasks:
                for item in (task.result or {}).get('candidates', []):
                    if isinstance(item, dict):
                        matches[task.case_id.id, task.snapshot_id.id, str(item.get('item_id'))].append(item)
        return matches

    def _library_rows(self, entries, payloads, faceted):
        # Repeat link collections can add observations without rewriting frozen galleries.
        supplements = {}
        links = self.env[PREFIX+'detail.link'].sudo().search_fetch([
            ('company_id', '=', self.env.company.id), ('state', '=', 'done'),
            ('library_id', 'in', entries.ids)], ['library_id', 'observed_metadata'], order='write_date, id')
        for link in links:
            values = supplements.setdefault(link.library_id.id, {})
            for key in ('price_display', 'price_observed_at', 'sold_display', 'rating_display',
                        'rating_observed_at', 'reviews_display', 'listed_at', 'visual_features', 'feature_source'):
                field = (link.observed_metadata or {}).get(key)
                if field is not None and field != '':
                    values[key] = field
        legacy = entries.filtered(lambda e: 'research_candidate' not in payloads[e.id])
        matches = self._legacy_library_matches(legacy)
        rows = []
        candidates = {}
        for e in entries:
            payload = payloads[e.id]
            source = payload.get('source_snapshot') or {}
            candidate = payload.get('research_candidate') or {}
            origin = 'import_frozen' if candidate else 'unknown'
            if 'research_candidate' not in payload:
                items = matches[e.case_id.id, e.snapshot_id.id, e.name]
                candidate = items[0] if len(items) == 1 else {}
                origin = 'legacy_backfill' if candidate else 'unknown'
            if e.id in supplements:
                candidate = {**candidate, **supplements[e.id]}
            def value(*keys):
                for key in keys:
                    if candidate.get(key) is not None:
                        return candidate[key]
                return False
            title = value('title')
            if value('platform') == 'temu' and isinstance(title, str):
                # The shipping badge can be rendered inside the product heading.
                title = re.sub(r'^Fastest delivery:\s*\d+\s+BUSINESS DAYS?\s*', '', title)
            candidates[e.id] = candidate
            rows.append({'id': e.id, 'name': e.name, 'company_id': e.company_id.id,
                'research_metadata_origin': origin,
                'source_sku': source.get('source_sku') or source.get('seller_sku') or False,
                'price': value('price_display', 'price'), 'listed_at': value('listed_at', 'listing_date'),
                'platform': value('platform'), 'title': title, 'url': value('url'),
                'sales_text': value('sold_display'), 'reviews_text': value('reviews_display', 'review_count'),
                'rating_text': value('rating_display', 'rating'),
                'rating_observed_at': candidate.get('rating_observed_at') or candidate.get('observed_at'),
                'price_observed_at': candidate.get('price_observed_at'),
                'rating_source': candidate.get('rating_source'),
                'feature_source': value('feature_source'), 'visual_features': value('visual_features', 'visual_category')})
            if faceted:
                platform = categories.platform_key(value('platform'))
                review = payloads[e.id].get('style_review') or {}
                style, source_type = categories.display(dict(candidate, title=title), review)
                rows[-1].update(style_reason=categories.REASONS.get(review.get('reason'), ''),
                                style_code=review.get('category'),
                                style_observed=categories.CATEGORIES.get(review.get('observed'), ''),
                                style_title=categories.STYLES.get(review.get('title_style'), ''))
                rows[-1].update(style_key=style, style_label=categories.STYLES[style],
                                style_source=source_type, platform_key=platform,
                                platform_label=categories.PLATFORMS[platform],
                                item_id=value('item_id'))
        return rows, candidates

    def _library_facets(self, rows, style, platform):
        # Count each dimension without its own selection, retaining the other one.
        styles = Counter(r['style_key'] for r in rows if not platform or r['platform_key'] == platform)
        platforms = Counter(r['platform_key'] for r in rows if not style or r['style_key'] == style)
        visible = {'skirt_set', 'pants_set', 'dress', style} | {r['style_key'] for r in rows}

        def options(labels, counts, keys):
            return [{'key': '', 'label': '全部', 'count': sum(counts.values())}] + [
                {'key': key, 'label': label, 'count': counts[key]}
                for key, label in labels.items() if key in keys]

        return {'styles': options(categories.STYLES, styles, visible),
                'platforms': options(categories.PLATFORMS, platforms,
                                     {'shein-us', 'shein-mx', 'mercado-libre-mx', 'temu', platform}
                                     | {r['platform_key'] for r in rows})}

    @api.model
    def workbench_library(self, query='', site='', filters=None, offset=0, page_size=50):
        self._authorize('worker')
        domain = [('collection_archived', '=', False), ('company_id', '=', self.env.company.id)]
        if site:
            domain += [('site_id', '=', site)]
        if query:
            domain += [('name', 'ilike', str(query)[:200])]
        entries = self._visible_library_entries(domain)
        paginated = filters is not None
        filters = filters if isinstance(filters, dict) else {}
        query_text = str(filters.get('query') or '').strip().casefold()
        platform = platform_key(filters.get('platform'))
        start = str(filters.get('dateFrom') or '')
        end = str(filters.get('dateTo') or '')
        if paginated:
            if type(page_size) is not int or not 1 <= page_size <= 50:
                raise ValidationError('图库每页条数无效')
            offset = max(0, int(offset or 0))

        def page_offset(total):
            return offset if offset < total else max(0, (total - 1) // page_size) * page_size

        faceted = filters.get('withFacets') is True
        if faceted:
            style = str(filters.get('style') or '')
            if style and style not in categories.STYLES:
                raise ValidationError('无效的服装款式')
            if platform:
                platform = categories.platform_key(platform)
                if platform == 'unknown' and platform_key(filters.get('platform')) != 'unknown':
                    raise ValidationError('无效的来源平台')
            if start and end and start > end:
                raise ValidationError('上架起始日期不能晚于结束日期')

        # For an unfiltered page, fetch full payloads and supplements only for its rows.
        filtered = bool(query_text or platform or start or end)
        total = len(entries)
        if paginated and not filtered and not faceted:
            offset = page_offset(total)
            entries = entries.browse(entries.ids[offset:offset + page_size])
        if faceted:
            payloads = self._library_summaries(entries)
        else:
            entries.fetch(['payload', 'site_id', 'result_hash', 'gallery_state'])
            payloads = {e.id: e.payload or {} for e in entries}
        rows, candidates = self._library_rows(entries, payloads, faceted)
        if filtered or faceted:
            keys = ('source_sku', 'title', 'url', 'visual_features')
            if faceted:
                keys += ('name', 'item_id', 'style_label')
            rows = [r for r in rows if (not query_text or any(
                query_text in str(r.get(k) or '').casefold() for k in keys)) and
                (not start or (r['listed_at'] and str(r['listed_at'])[:10] >= start)) and
                (not end or (r['listed_at'] and str(r['listed_at'])[:10] <= end))]
            if faceted:
                facets = self._library_facets(rows, style, platform)
                rows = [r for r in rows if (not style or style == r['style_key'])
                        and (not platform or platform == r['platform_key'])]
            elif platform:
                rows = [r for r in rows if platform == platform_key(r['platform'])]
            total = len(rows)
            offset = page_offset(total)
            rows = rows[offset:offset + page_size]
        page = entries.browse([r['id'] for r in rows])
        if faceted:
            page.fetch(['payload', 'site_id', 'result_hash', 'gallery_state'])
        for entry, row in zip(page, rows):
            payload = entry.payload or {}
            source = payload.get('source_snapshot') or {}
            row.update(site_id=entry.site_id, result_hash=entry.result_hash, payload=payload,
                       gallery_state=entry.gallery_state or 'legacy',
                       source_image_artifact_ids=source.get('source_image_artifact_ids') or [])
        if faceted:
            for entry, row in zip(page, rows):
                row['style_stamp'] = entry._style_stamp()
            self._library_binding_counts(page, rows)
        self._restore_library_ratings(page, rows, candidates)
        if not paginated:
            return {'rows': rows}
        result = {'rows': rows, 'total': total, 'limit': page_size, 'offset': offset}
        image_ids = [i.get('artifact_id') for row in rows for i in row['payload'].get('images') or []
                     if isinstance(i, dict)]
        image_ids.extend(ref for row in rows for ref in row['source_image_artifact_ids'])
        result['media'] = public_urls(self.env.cr, self.env.company.id, image_ids, ('300', '800'))
        if faceted:
            result['facets'] = facets
            result['style_choices'] = list(categories.CATEGORIES.items())
        return result

    @api.model
    def workbench_library_generate(self, case_id, library_id, indices, source_artifact_ids, expected_revision=None):
        case = self._wb_case(case_id, True)
        self._patrol_guard_manual(case)
        case._lock()
        if type(expected_revision) is not int or expected_revision != case.revision:
            raise ValidationError('目标商品快照已改变或版本缺失，请刷新并重新选择图库')
        library = self.env[PREFIX + 'library'].browse(int(library_id)).exists()
        if not library:
            raise ValidationError('图库不存在')
        library._authorize('worker')
        if library.company_id != case.company_id:
            raise AccessError('图库与目标商品必须属于同一公司')
        if library.collection_archived:
            raise ValidationError('该图库已归档')
        images = library.payload['images']
        if not isinstance(indices, list) or not indices or any(type(i) is not int or i < 0 or i >= len(images) for i in indices) or len(set(indices)) != len(indices):
            raise ValidationError('请选择不重复的有效图片')
        from .generation_sources import snapshot_sources
        try:
            source_artifact_ids = snapshot_sources(self._wb_snapshot(case).payload)
        except ValueError as exc:
            raise ValidationError('当前商品快照缺少可用原图，请先补齐商品原图') from exc
        artifacts = self.env[PREFIX + 'artifact']
        for ref in source_artifact_ids:
            source = artifacts.browse(int(ref)).exists()
            source._authorize('worker')
            if not source or source.case_id != case or source.company_id != case.company_id or not source.data or source.mime_type not in ('image/png', 'image/jpeg', 'image/webp'):
                raise ValidationError('源服装必须为当前商品的已归档图片')
            try:
                raw = base64.b64decode(source.data, validate=True)
            except (ValueError, TypeError) as exc:
                raise ValidationError('源服装图片编码无效') from exc
            verified_image(raw, source.mime_type)
            if hashlib.sha256(raw).hexdigest() != source.digest:
                raise ValidationError('源服装归档图片摘要不匹配')
        clones = self._clone_library_targets(case, library, indices)
        plan_payload = self._library_plan_payload(case, library, indices, source_artifact_ids, clones)
        plan = artifacts.create({'case_id': case.id, 'payload': plan_payload, 'digest': bounded(plan_payload)})
        task_ids = [self.workbench_task(case.id, 'image.generate', {'source_artifact_ids': plan_payload['source_artifact_ids'],
            'target_artifact_id': str(a.id), 'generation_plan_id': str(plan.id)}) for a in clones]
        self.with_company(case.company_id)._patrol_record_plan(plan)
        return {'task_ids': task_ids, 'generation_plan_id': plan.id, 'target_count': len(indices)}

    def _clone_library_targets(self, case, library, indices, *, garment=False):
        clones = []
        artifacts = self.env[PREFIX + 'artifact']
        for index in indices:
            original, data = self._library_image(library.case_id, library.payload['images'][index], include_data=True)
            clones.append(artifacts._append({'case_id': case.id, 'company_id': case.company_id.id,
                'data': data, 'digest': original.digest, 'mime_type': original.mime_type,
                'library_origin_id': library.id, 'library_artifact_id': original.id,
                'garment_role': 'target' if garment else False}))
        return clones

    def _library_plan_payload(self, case, library, indices, source_artifact_ids, clones):
        return {'schema_version': '1', 'operation': 'garment_swap', 'case_id': case.id,
            'snapshot_id': self._wb_snapshot(case).id, 'input_revision': case.revision, 'library_id': library.id,
            'library_result_hash': library.result_hash, 'selected_indices': indices, 'target_count': len(indices),
            'source_artifact_ids': [str(i) for i in source_artifact_ids], 'target_artifact_ids': [str(a.id) for a in clones],
            'preserve': ['identity', 'pose', 'accessories', 'scene', 'lighting', 'framing']}
