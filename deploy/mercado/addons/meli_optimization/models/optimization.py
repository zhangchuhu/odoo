import base64
import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta, timezone

from odoo import api, fields, models
from odoo.http import request
from ..domain import media_store, homepage_diagnostics
from odoo.exceptions import AccessError, ValidationError
from ..domain.title_suggestions import STRATEGY, validate_keywords, validate_candidate
from ..domain import (canonical_hash, is_size_chart, validate_input, validate_result,
                      validate_lease, validate_transition, verify_size_chart_draft, DomainError)

PREFIX = 'meli.optimization.'
MAX_JSON = 256 * 1024
MAX_BINARY = 8 * 1024 * 1024
_RESEARCH_ARTIFACT_GUARD = object()


def bounded(value):
    try:
        digest = canonical_hash(value)
        if len(json.dumps(value, ensure_ascii=False).encode()) > MAX_JSON:
            raise ValidationError('JSON exceeds 256 KiB')
        return digest
    except (DomainError, TypeError, ValueError) as exc:
        raise ValidationError(str(exc)) from exc


class ExactJson(fields.Json):
    # Odoo Json collapses empty objects to SQL NULL; immutable digests must preserve them.
    def convert_to_cache(self, value, record, validate=True):
        return json.loads(json.dumps(value, ensure_ascii=False)) if value is not None else None


class Protected(models.AbstractModel):
    _name = PREFIX + 'protected'
    _description = 'Company scoped immutable optimization record'
    company_id = fields.Many2one('res.company', required=True, index=True, default=lambda self: self.env.company)
    _parent_field = None
    _internal_only = False
    _create_role = 'editor'

    def _authorize(self, role='editor'):
        if not self.env.su and not self.env.user.active:
            raise AccessError('Inactive user')
        if not self.env.su and not self.env.user.has_group('meli_optimization.group_' + role):
            raise AccessError('Optimization role required')
        if self:
            self.check_access('read')
            if any(r.company_id not in self.env.companies for r in self):
                raise AccessError('Company access denied')

    def _creation_values(self, values):
        # Validate the same effective inputs the ORM will store, including
        # context/user defaults. Company normally derives from the parent;
        # caller-supplied company defaults must still pass that boundary.
        missing = [name for name in self._fields if name not in values
                   and (name != 'company_id' or 'default_company_id' in self.env.context)]
        return dict(self.default_get(missing), **values)

    @api.model_create_multi
    def create(self, vals_list):
        self._authorize(self._create_role)
        if self._internal_only:
            raise AccessError('Use the fenced business operation')
        prepared = []
        for original in vals_list:
            vals = self._creation_values(original)
            if self._parent_field:
                field, model = self._parent_field
                parent = self.env[PREFIX + model].browse(vals.get(field)).exists()
                parent.ensure_one()
                parent._authorize(self._create_role)
                company = parent.company_id.id
            else:
                company = self.env.company.id
            if vals.get('company_id', company) != company:
                raise ValidationError('Company mismatch')
            vals['company_id'] = company
            prepared.append(vals)
        return super().create(prepared)

    def write(self, vals):
        raise AccessError('Optimization records are immutable; use business operations')

    def unlink(self):
        raise AccessError('Optimization audit records cannot be deleted')

    def _set(self, vals):
        return super(Protected, self).write(vals)

    def _append(self, vals):
        return super(Protected, self).create(vals)

    def _lock(self):
        self.ensure_one()
        self.env.cr.execute('SELECT id FROM "' + self._table + '" WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset()


class Batch(models.Model):
    _name = PREFIX + 'batch'
    _inherit = PREFIX + 'protected'
    _description = 'Optimization batch'
    name = fields.Char(required=True)


class Case(models.Model):
    _name = PREFIX + 'case'
    _inherit = PREFIX + 'protected'
    _description = 'Optimization case'
    _parent_field = ('batch_id', 'batch')
    name = fields.Char(required=True)
    batch_id = fields.Many2one(PREFIX + 'batch', required=True, ondelete='restrict')
    revision = fields.Integer(default=0, readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        if 'default_revision' in self.env.context or any('revision' in v for v in vals_list):
            raise AccessError('Revision is server managed')
        return super().create([dict(self._creation_values(v), revision=0) for v in vals_list])


class Snapshot(models.Model):
    _name = PREFIX + 'snapshot'
    _inherit = PREFIX + 'protected'
    _description = 'Immutable product snapshot'
    _parent_field = ('case_id', 'case')
    case_id = fields.Many2one(PREFIX + 'case', required=True, ondelete='restrict')
    payload = ExactJson(required=True)
    digest = fields.Char(required=True, readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        vals_list = [self._creation_values(v) for v in vals_list]
        vals_list = [dict(v, digest=bounded(v.get('payload'))) for v in vals_list]
        for v in vals_list:
            case = self.env[PREFIX + 'case'].browse(v['case_id'])
            case._authorize()
            case._lock()
            refs = (v.get('payload') or {}).get('source_image_artifact_ids', [])
            if not isinstance(refs, list) or any(type(ref) not in (str, int) or not str(ref).isdigit() for ref in refs) or len({str(ref) for ref in refs}) != len(refs):
                raise ValidationError('源图片引用无效')
            for ref in refs:
                artifact = self.env[PREFIX + 'artifact'].browse(int(ref)).exists()
                if not artifact or artifact.garment_role or artifact.case_id != case or artifact.company_id != case.company_id or not artifact.data or artifact.mime_type not in ('image/png', 'image/jpeg', 'image/webp'):
                    raise ValidationError('源图片归属或内容无效')
                artifact._authorize('worker')
                try:
                    raw = base64.b64decode(artifact.data, validate=True)
                except (ValueError, TypeError) as exc:
                    raise ValidationError('源图片编码无效') from exc
                from .library import verified_image
                verified_image(raw, artifact.mime_type)
                if hashlib.sha256(raw).hexdigest() != artifact.digest:
                    raise ValidationError('源图片摘要不匹配')
        records = super().create(vals_list)
        for record in records:
            case = record.case_id
            case._set({'revision': case.revision + 1})
        return records


class Task(models.Model):
    _name = PREFIX + 'task'
    _inherit = PREFIX + 'protected'
    _description = 'Fenced optimization task'
    _scoped_fresh_claim_guard = True
    _parent_field = ('case_id', 'case')
    case_id = fields.Many2one(PREFIX + 'case', required=True, ondelete='restrict')
    snapshot_id = fields.Many2one(PREFIX + 'snapshot', required=True, ondelete='restrict')
    task_type = fields.Char(required=True, index=True)
    payload = ExactJson(required=True)
    state = fields.Selection([(s, s) for s in ('queued', 'running', 'waiting', 'succeeded', 'failed', 'cancelled', 'skipped')], default='queued', required=True, index=True)
    dependency_ids = fields.Many2many(PREFIX + 'task', 'meli_opt_task_dependency', 'task_id', 'dependency_id')
    lease_token = fields.Char(readonly=True)
    lease_epoch = fields.Integer(default=0, readonly=True)
    lease_expires_at = fields.Datetime(readonly=True)
    worker_uid = fields.Many2one('res.users', readonly=True)
    result = ExactJson(readonly=True)
    status_detail = ExactJson(readonly=True)
    shein_collection_policy = fields.Selection([('primary-v1', 'SHEIN primary image first')], readonly=True, copy=False)
    research_operator_progress = ExactJson(readonly=True)
    research_heartbeat_at = fields.Datetime(readonly=True)
    research_gallery_progress = ExactJson(readonly=True)
    request_ids = fields.One2many(PREFIX + 'external.request', 'task_id', readonly=True)
    research_archived = fields.Boolean(default=False, readonly=True, index=True)
    scoped_research = fields.Boolean(default=False, readonly=True, index=True)
    scoped_coverage = fields.Selection([('unknown', 'Unknown')], default='unknown', required=True, readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        forbidden = {'shein_collection_policy', 'state', 'lease_token', 'lease_epoch', 'lease_expires_at', 'worker_uid', 'result', 'status_detail', 'research_operator_progress', 'research_heartbeat_at', 'research_gallery_progress', 'request_ids', 'scoped_research', 'scoped_coverage', 'research_archived'}
        if any('default_' + name in self.env.context for name in forbidden):
            raise AccessError('Task state is server managed')
        for v in vals_list:
            if forbidden.intersection(v):
                raise AccessError('Task state is server managed')
        vals_list = [dict(self._creation_values(v), state='queued', lease_token=False, lease_epoch=0,
                          lease_expires_at=False, worker_uid=False, result=None, status_detail=None,
                          request_ids=[]) for v in vals_list]
        cases = self.env[PREFIX + 'case'].browse(sorted({v.get('case_id') for v in vals_list if v.get('case_id')})).exists()
        for case in cases:
            case._lock()
            case._collection_case_fence()
            if getattr(case, 'collection_archived', False):
                raise ValidationError('已归档的独立采集不能创建任务')
        for v in vals_list:
            bounded(v.get('payload'))
            try:
                validate_input(v['task_type'], v['payload'])
            except DomainError as exc:
                raise ValidationError(str(exc)) from exc
        for v in vals_list:
            case = self.env[PREFIX + 'case'].browse(v.get('case_id')).exists()
            if not case:
                raise ValidationError('商品流程不存在')
            case._authorize()
            if (case.collection and v['task_type'] in ('product.facts', 'research.keywords', 'research.bestseller')
                    and (case.collection_started_snapshot_id.id != v.get('snapshot_id')
                         or case._wb_snapshot(case).id != v.get('snapshot_id'))):
                raise ValidationError('请先点击一键开始采集')
            if v['task_type'] == 'image.generate':
                case._check_image_task(v.get('snapshot_id'), v['payload'])
            required = {'research.keywords': {'facts_artifact_id': 'product.facts'},
                        'research.bestseller': {'facts_artifact_id': 'product.facts', 'keywords_artifact_id': 'research.keywords'},
                        'title.generate': {'facts_artifact_id': 'product.facts', 'keywords_artifact_id': 'research.keywords'}}.get(v['task_type'], {})
            for field, expected in required.items():
                ref = v['payload'].get(field)
                artifact = self.env[PREFIX + 'artifact'].browse(int(ref)).exists() if isinstance(ref, str) and ref.isdigit() else self.env[PREFIX + 'artifact']
                if not artifact:
                    raise ValidationError('缺少有效的依赖产物')
                artifact._authorize('worker')
                source = artifact.result_task_id
                if (artifact.company_id != case.company_id or artifact.case_id != case or
                    artifact.result_snapshot_id.id != v.get('snapshot_id') or not source or source.task_type != expected or
                    source.state != 'succeeded' or artifact.result_hash != canonical_hash(source.result) or
                    artifact.digest != canonical_hash(artifact.payload) or artifact.payload != source.result):
                    raise ValidationError('依赖产物类型、快照或来源不匹配')
                if expected == 'research.keywords' and artifact.payload.get('status') == 'empty':
                    raise ValidationError('关键词结果为空，不能用于下游任务')
        enable_primary = self.env['ir.config_parameter'].sudo().get_param('meli_optimization.shein_primary_import') == '1'
        if enable_primary:
            for values in vals_list:
                if values['task_type'] == 'research.bestseller':
                    snapshot = self.env[PREFIX + 'snapshot'].browse(values.get('snapshot_id'))
                    config = (snapshot.payload or {}).get('collection_config') or {}
                    if (snapshot.payload.get('collection_mode') != 'card-only-v1' and
                            config.get('platform') == 'shein-us' and config.get('strategy') == 'shein-home-v1'):
                        values['shein_collection_policy'] = 'primary-v1'
        records = super().create(vals_list)
        for record in records:
            if record.snapshot_id.case_id != record.case_id or any(d.case_id != record.case_id for d in record.dependency_ids):
                raise ValidationError('Snapshot/dependencies must belong to task case')
            if record.id in record.dependency_ids.ids:
                raise ValidationError('Self dependency')
        return records

    @api.model
    def research_queue_precheck(self):
        """Only reveal whether a currently authorized, ready research task exists."""
        self._authorize('worker')
        domain=[('company_id','in',self.env.companies.ids),('task_type','=','research.bestseller'),('research_archived','=',False),
                '|',('case_id.collection','=',False),('case_id.collection_started_snapshot_id','!=',False),
                '|',('state','=','queued'),'&',('state','=','running'),('lease_expires_at','<=',fields.Datetime.now()),
                ('case_id.collection_archived','=',False),
                ('dependency_ids','not any',[('state','!=','succeeded')]),
                ('request_ids','not any',[('state','in',['unknown','dispatched']),('retry_superseded','=',False)])]
        scoped = self.env.user.has_group('meli_optimization.group_research_worker') and not self.env.su and not self.env.user.has_group('base.group_system')
        domain.append(('scoped_research', '=', bool(scoped)))
        if scoped: domain.append(('state', '=', 'queued'))
        candidates = self.search(domain, order='id')
        return {'claimable': any(task._collection_start_authorized() for task in candidates)}

    def _is_retired_homepage_task(self):
        from ..domain import global_pool
        if (self.task_type == 'research.bestseller' and
                (self.status_detail or {}).get('code') in ('homepage_profile_closed','homepage_pool_expired')):
            return True
        return (self.task_type in ('product.facts', 'research.keywords', 'research.bestseller')
                and self.snapshot_id and global_pool.retired(self.snapshot_id.payload))

    def _collection_start_authorized(self):
        self.ensure_one()
        case = self.case_id
        if self._is_retired_homepage_task():
            return False
        if not case.collection or self.task_type not in ('product.facts', 'research.keywords', 'research.bestseller'):
            return True
        return (case.collection_started_snapshot_id == self.snapshot_id
                and case._wb_snapshot(case) == self.snapshot_id)

    def prepare_scoped_research(self):
        self.ensure_one()
        self._authorize('editor')
        self.case_id._lock()
        self._lock()
        if (self.task_type != 'research.bestseller' or self.state != 'queued' or self.lease_epoch or self.scoped_research
                or self.request_ids or self.env[PREFIX + 'attempt'].search_count([('task_id', '=', self.id)])
                or self.env[PREFIX + 'event'].search_count([('task_id', '=', self.id)])):
            raise ValidationError('Only a fresh queued research task can be scoped')
        self._set({'scoped_research': True, 'scoped_coverage': 'unknown'})
        return True

    def prior_research_lease_inactive(self, token, epoch, old_request):
        """Return only whether a company-local prior research lease is inactive."""
        self.ensure_one()
        if (self.env.su or self.env.user.has_group('base.group_system') or
                not self.env.user.has_group('meli_optimization.group_research_worker')):
            raise AccessError('Scoped non-administrator worker required')
        self._fence(token,epoch)
        if self.task_type!='research.bestseller' or not self.scoped_research or not isinstance(old_request,str):
            raise ValidationError('Scoped research lease required')
        records=self.env[PREFIX+'external.request'].sudo().search([
            ('request_id','=',old_request),('company_id','=',self.company_id.id)],limit=2)
        if len(records)!=1: return False
        old=records.task_id
        if old.id == self.id:
            return bool(records.retry_superseded)
        if old.task_type!='research.bestseller' or not old.scoped_research: return False
        old._lock()
        return bool(old.state!='running' or (old.lease_expires_at and old.lease_expires_at<=fields.Datetime.now()))

    def authorize_search_checkpoint(self, token, epoch, request_id, source_request, source_epoch, carry_digest=None):
        """Authorize reuse of observations only. Both requests remain immutable."""
        self.ensure_one()
        self._fence(token, epoch)
        if (self.env.su or self.env.user.has_group('base.group_system')
                or not self.env.user.has_group('meli_optimization.group_research_worker')
                or self.task_type != 'research.bestseller' or not self.scoped_research):
            raise AccessError('Scoped research worker and task required')
        if (type(source_epoch) is not int or not 0 < source_epoch < epoch or request_id == source_request
                or any(not isinstance(r, str) or not 0 < len(r) <= 200 for r in (source_request, request_id))):
            raise ValidationError('Invalid checkpoint lineage')
        requests = self.request_ids
        source = requests.filtered(lambda r: r.request_id == source_request)
        target = requests.filtered(lambda r: r.request_id == request_id)
        if (len(source) != 1 or not (source.retry_superseded or source.state == 'failed')
                or len(target) != 1 or target.retry_superseded or target.state not in ('dispatched', 'unknown')):
            return {'allowed': False}
        events = self.env[PREFIX + 'event']
        for rid, initial_epoch in ((request_id, epoch), (source_request, source_epoch)):
            key = 'scoped-request:' + hashlib.sha256(rid.encode()).hexdigest()
            event = events.search([('task_id', '=', self.id), ('company_id', '=', self.company_id.id),
                                   ('kind', '=', 'scoped_request_registration'), ('submission_key', '=', key),
                                   ('worker_uid', '=', self.env.uid)], limit=1)
            if not event or event.payload != {'request_id': rid, 'initial_epoch': initial_epoch}:
                return {'allowed': False}
        answer = {'allowed': True, 'task_id': self.id, 'snapshot_id': self.snapshot_id.id,
                  'input_hash': canonical_hash(self.payload), 'request_id': request_id, 'lease_epoch': epoch,
                  'source_request_id': source_request, 'source_epoch': source_epoch}
        if carry_digest is not None:
            self._lock()
            self._fence(token,epoch)
            self._carry_homepage_receipts(source_request,request_id,carry_digest)
            answer['carry_digest'] = carry_digest
        return answer

    def _carry_homepage_receipts(self, source, target, digest):
        from ..domain import homepage_selection as hp
        if not hp.enabled(self.snapshot_id.payload.get('homepage_selection')):
            raise ValidationError('本任务不支持跨轮图库恢复')
        events = self.env[PREFIX+'event'].sudo()
        domain = [('task_id','=',self.id),('company_id','=',self.company_id.id)]
        previous = events.search(domain+[('kind','=','research_artifact')]).filtered(
            lambda e:e.payload.get('request_id')==source and not self._primary_artifact_intent(e.payload.get('intent_id')))
        imports = events.search(domain+[('kind','=','candidate_import')])
        intents = {e.payload['intent_id']:[str(e.receipt['artifact_id']),e.receipt['digest']] for e in previous}
        confirmed = {e.receipt['identity']:e.receipt for e in imports}
        if (not self._round_evidence_keys().intersection(intents) or len(intents)!=len(previous)
                or len(confirmed)!=len(imports) or any(e.worker_uid!=self.env.user for e in previous|imports)
                or canonical_hash([intents,confirmed])!=digest):
            raise ValidationError('上一轮图库回执不完整或未对账')
        for event in previous:
            key = self._research_intent_key(target,event.payload['intent_id'])
            prior = events.search(domain+[('submission_key','=',key)],limit=1)
            if prior:
                if prior.receipt != event.receipt or prior.digest != event.digest or prior.worker_uid!=self.env.user:
                    raise ValidationError('目标轮回执冲突')
                continue
            events._append(dict(task_id=self.id,company_id=self.company_id.id,submission_key=key,
                                kind='research_artifact',payload=dict(event.payload,request_id=target),
                                receipt=event.receipt,digest=event.digest,worker_uid=self.env.uid))

    @staticmethod
    def _primary_artifact_intent(intent):
        return isinstance(intent,str) and bool(re.fullmatch(r'primary-(?:image|evidence):[0-9a-f]{64}',intent))

    def _round_evidence_keys(self):
        config = (self.snapshot_id.payload or {}).get('collection_config') or {}
        if config.get('homepage_rounds') is not True:
            return set()
        term_count = config['initial_query_count'] + config['max_expansion_queries']
        return {'evidence:' + hashlib.sha256(f'homepage-round-{i}'.encode()).hexdigest()
                for i in range(term_count)}

    def _verify_gallery_receipts(self, request_id, evidence_id, evidence_digest, images):
        round_keys = self._round_evidence_keys()
        if (not isinstance(evidence_id, str) or not re.fullmatch(r'[1-9][0-9]*', evidence_id)
                or not isinstance(evidence_digest, str) or not re.fullmatch(r'[a-f0-9]{64}', evidence_digest)
                or not isinstance(images, dict) or len(images) > 1500 + len(round_keys)
                or any(not isinstance(key, str) or (key not in round_keys and not re.fullmatch(r'image:[a-f0-9]{64}', key)) for key in images)):
            raise ValidationError('Invalid original gallery receipts')
        evidence_key = 'evidence:' + hashlib.sha256(b'').hexdigest()
        expected = dict(images)
        current = {'artifact_id': evidence_id, 'digest': evidence_digest}
        if not any(expected[k] == current for k in round_keys.intersection(expected)):
            expected[evidence_key] = current
        events = self.env[PREFIX + 'event'].search([('task_id', '=', self.id), ('kind', '=', 'research_artifact')])
        actual = events.filtered(lambda e: e.payload.get('request_id') == request_id)
        if self.shein_collection_policy=='primary-v1':
            actual=actual.filtered(lambda e: not self._primary_artifact_intent(e.payload.get('intent_id')))
        if len(actual) != len(expected):
            raise ValidationError('Original gallery receipt set differs')
        for event in actual:
            key = event.payload.get('intent_id')
            receipt = event.receipt
            if (event.worker_uid != self.env.user or event.company_id != self.company_id
                    or expected.get(key) != {'artifact_id': str(receipt['artifact_id']), 'digest': receipt['digest']}):
                raise ValidationError('Original gallery receipt differs')
            artifact = self.env[PREFIX + 'artifact'].browse(receipt['artifact_id']).exists()
            if (not artifact or artifact.case_id != self.case_id or artifact.digest != receipt['digest']
                    or (artifact.mime_type != 'application/json' if key == evidence_key or key in round_keys
                        else artifact.mime_type not in ('image/jpeg', 'image/png', 'image/webp'))):
                raise ValidationError('Original gallery artifact differs')

    def _has_registered_evidence(self, requests):
        evidence_key = 'evidence:' + hashlib.sha256(b'').hexdigest()
        evidence_keys = self._round_evidence_keys() | {evidence_key}
        keys = [self._research_intent_key(r.request_id, key) for r in requests for key in evidence_keys]
        return bool(keys and self.env[PREFIX + 'event'].sudo().search_count([
            ('task_id', '=', self.id), ('company_id', '=', self.company_id.id),
            ('kind', '=', 'research_artifact'), ('submission_key', 'in', keys)], limit=1))

    def continue_registered_research(self, token, epoch, request_id, intent_id, snapshot_id, input_hash,
                                     *, evidence_artifact_id=None, evidence_digest=None, confirmed_images=None, captcha_verified=False, browser_verified=False):
        """Reattach the original worker to its in-progress registered request."""
        self.ensure_one()
        self._authorize('worker')
        if (self.env.su or self.env.user.has_group('base.group_system')
                or not self.env.user.has_group('meli_optimization.group_research_worker')):
            raise AccessError('Scoped non-administrator research worker required')
        if (not isinstance(token, str) or not 0 < len(token) <= 200 or type(epoch) is not int or epoch < 1
                or not isinstance(request_id, str) or not 0 < len(request_id) <= 200
                or not isinstance(intent_id, str) or len(intent_id) != 32
                or any(ch not in '0123456789abcdef' for ch in intent_id)
                or type(snapshot_id) is not int or not isinstance(input_hash, str)):
            raise ValidationError('Original request and lease identity required')
        self.case_id._lock()
        self._lock()
        gallery = any(value is not None for value in (evidence_artifact_id, evidence_digest, confirmed_images))
        if type(captcha_verified) is not bool or (captcha_verified and not gallery):
            raise ValidationError('Verified gallery clearance required')
        if type(browser_verified) is not bool or (browser_verified and (not gallery or captcha_verified)):
            raise ValidationError('Verified browser and gallery receipts required')
        transfer = not gallery and bool(self._ranked_transfer_resume_key())
        waiting = self.state == 'waiting' and (gallery or transfer)
        if ((not waiting and (self.state != 'running' or self.worker_uid != self.env.user or not self.lease_expires_at))
                or self.task_type != 'research.bestseller' or not self.scoped_research
                or self.research_archived or self.case_id.collection_archived or not self._collection_start_authorized()
                or self.lease_epoch != epoch or self.snapshot_id.id != snapshot_id or canonical_hash(self.payload) != input_hash):
            raise ValidationError('Original running research lease required')
        unresolved = self.request_ids.filtered(lambda r: not r.retry_superseded and r.state in ('dispatched', 'unknown'))
        if len(unresolved) != 1 or unresolved.request_id != request_id:
            raise ValidationError('Sole original outstanding request required')
        events = self.env[PREFIX + 'event']
        domain = [('task_id', '=', self.id), ('company_id', '=', self.company_id.id), ('worker_uid', '=', self.env.uid)]
        registration = events.search(domain + [('kind', '=', 'scoped_request_registration'),
            ('submission_key', '=', 'scoped-request:' + hashlib.sha256(request_id.encode()).hexdigest())], limit=1)
        if not registration or registration.payload != {'request_id': request_id, 'initial_epoch': epoch}:
            raise AccessError('Original scoped registration required')
        # Retain the request's epoch so existing query checkpoints stay usable.
        # A rotated token fences the previous process. Only the journaled recovery
        # intent may replay an acknowledgement lost after the transaction committed.
        identity = {'token': token, 'epoch': epoch, 'request_id': request_id, 'intent_id': intent_id}
        if gallery:
            self._verify_gallery_receipts(request_id, evidence_artifact_id, evidence_digest, confirmed_images)
            identity['gallery'] = canonical_hash([evidence_artifact_id, evidence_digest, confirmed_images])
            if captcha_verified:identity['captcha_verified'] = True
            if browser_verified:identity['browser_verified'] = True
        digest = bounded(identity)
        key = 'scoped-continue:' + digest
        if waiting:
            wait = events.search(domain + [('kind', '=', 'wait')], order='id desc', limit=1)
            code = (self.status_detail or {}).get('code')
            approved=bool(wait and (transfer or code in ('ranked_import_conflict','ranked_receipt_unknown','ranked_budget_exhausted') or (code=='ranked_browser_wait' and browser_verified))
                and events.sudo().search_count([('task_id','=',self.id),('kind','=','ranked_resume'),
                                                 ('submission_key','=',f'ranked-resume:{wait.id}')]))
            if (self.lease_token or self.worker_uid or self.lease_expires_at or unresolved.state != 'unknown'
                    or (not approved and (self.status_detail or {}).get('code') not in ('external_result_unknown', 'page_unreadable')
                        and not (captcha_verified and (self.status_detail or {}).get('code') == 'captcha_required')
                        and not (browser_verified and code in ('browser_unavailable','ranked_browser_retry')))
                    or not wait or wait.payload != self.status_detail or
                    wait.digest != bounded({'body': wait.payload, 'token': token, 'epoch': epoch, 'kind': 'wait'})):
                raise ValidationError('Original waiting research lease required')
        elif self.lease_token != token or gallery:
            prior = events.search(domain + [('kind', '=', 'scoped_lease_continue'), ('submission_key', '=', key)], limit=1)
            current_token_digest = canonical_hash(self.lease_token)
            latest = events.search(domain + [('kind', '=', 'scoped_gallery_refresh'), ('digest', '=', digest)],
                                   order='id desc', limit=1) if gallery and prior else None
            if not prior or (latest or prior).receipt.get('token_digest') != current_token_digest:
                raise ValidationError('Original lease token required')
            if gallery and self.lease_expires_at <= fields.Datetime.now():
                self._set({'lease_token':str(uuid.uuid4()), 'lease_expires_at':fields.Datetime.now() + timedelta(seconds=120)})
                events._append({'task_id':self.id, 'company_id':self.company_id.id, 'worker_uid':self.env.uid,
                    'kind':'scoped_gallery_refresh', 'submission_key':'gallery-refresh:' + canonical_hash([digest, current_token_digest]),
                    'digest':digest, 'payload':{'request_id':request_id, 'epoch':epoch},
                    'receipt':{'token_digest':canonical_hash(self.lease_token)}})
            return {'request_id': request_id, 'claim': self._envelope()}
        now = fields.Datetime.now()
        if waiting or self.lease_expires_at <= now:
            self._set({'lease_token': str(uuid.uuid4()), 'state': 'running', 'worker_uid': self.env.uid, 'status_detail': None})
            events._append({'task_id': self.id, 'company_id': self.company_id.id, 'worker_uid': self.env.uid,
                'kind': 'scoped_lease_continue', 'submission_key': key, 'digest': digest,
                'payload': {'request_id': request_id, 'epoch': epoch}, 'receipt': {'token_digest': canonical_hash(self.lease_token)}})
        self._set({'lease_expires_at': now + timedelta(seconds=120)})
        return {'request_id': request_id, 'claim': self._envelope()}

    def scoped_resume_preflight(self, token, epoch, request_id):
        """Permit inspection of a known terminal request only, never unknown replay."""
        self.ensure_one()
        if (self.env.su or self.env.user.has_group('base.group_system')
                or not self.env.user.has_group('meli_optimization.group_research_worker')):
            raise AccessError('Scoped non-administrator worker required')
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 200:
            raise ValidationError('Request identity required')
        self._fence(token, epoch)
        if self.task_type != 'research.bestseller' or not self.scoped_research:
            raise ValidationError('Scoped research task required')
        record = self.env[PREFIX + 'external.request'].search([('task_id', '=', self.id), ('company_id', '=', self.company_id.id), ('request_id', '=', request_id)], limit=1)
        if not record or record.state != 'succeeded':
            raise ValidationError('Request requires reconciliation')
        events = self.env[PREFIX + 'event'].search([('task_id', '=', self.id), ('company_id', '=', self.company_id.id), ('kind', '=', 'checkpoint')], order='id')
        history = [event for event in events if isinstance(event.payload, dict) and event.payload.get('request_id') == request_id]
        if not history or history[0].worker_uid.id != self.env.uid:
            raise AccessError('Original request owner required')
        if any(event.payload.get('state') in ('unknown', 'dispatched') for event in history):
            raise ValidationError('Prior uncertainty requires independently verified reconciliation')
        return {'task_id': self.id, 'request_id': request_id, 'resume_allowed': True, 'coverage': 'unknown'}

    def _scoped_retry_authorized(self):
        self.ensure_one()
        events = self.env[PREFIX + 'event'].sudo()
        domain = [('task_id', '=', self.id)]
        retry = events.search(domain + [('kind', '=', 'unknown_research_retry')], order='id desc', limit=1)
        if retry and retry.payload.get('epoch') == self.lease_epoch:
            return True
        resume = events.search(domain + [('kind', '=', 'resume')], order='id desc', limit=1)
        return bool(resume and resume.payload == {'code': 'window_registration_failed', 'epoch': self.lease_epoch})

    def claim(self, capabilities, styling_version=None):
        self._authorize('worker')
        scoped = self.env.user.has_group('meli_optimization.group_research_worker') and not self.env.su and not self.env.user.has_group('base.group_system')
        if self.env.user.has_group('meli_optimization.group_research_worker') and not scoped:
            raise AccessError('Scoped worker cannot be an administrator')
        if not isinstance(capabilities, list) or not capabilities or len(capabilities) > 32 or any(not isinstance(c, str) for c in capabilities):
            raise ValidationError('Capabilities must be a nonempty string list')
        # Apply coarse readiness in SQL, then recheck the current snapshot after
        # locking. Do not cap the candidates before that check: old snapshots can
        # otherwise occupy the entire window and starve a later ready task.
        candidates = self or self.search([
            ('company_id', 'in', self.env.companies.ids), ('task_type', 'in', capabilities), ('research_archived', '=', False),
            '|', '|', ('case_id.collection', '=', False), ('task_type', 'not in', ['product.facts','research.keywords','research.bestseller']), ('case_id.collection_started_snapshot_id','!=',False),
            '|', ('state', '=', 'queued'), '&', ('state', '=', 'running'),
            ('lease_expires_at', '<=', fields.Datetime.now()),
            ('dependency_ids', 'not any', [('state', '!=', 'succeeded')]),
            ('request_ids', 'not any', [('state', 'in', ['unknown', 'dispatched']), ('retry_superseded', '=', False)]),
            ('scoped_research', '=', bool(scoped)),
        ], order='id')
        if not self and capabilities == ['image.generate']:
            candidates = candidates.sorted(
                key=lambda task: ((task.status_detail or {}).get('code') == 'image_result_unknown', task.id))
        for task in candidates:
            task._authorize('worker')
            case = task.case_id
            self.env.cr.execute('SELECT id FROM meli_optimization_case WHERE id=%s FOR UPDATE SKIP LOCKED', [case.id])
            if not self.env.cr.fetchone():
                continue
            case.invalidate_recordset()
            if getattr(case, 'collection_archived', False):
                continue
            if not task._collection_start_authorized():
                continue
            self.env.cr.execute('SELECT id FROM meli_optimization_task WHERE id=%s FOR UPDATE SKIP LOCKED', [task.id])
            if not self.env.cr.fetchone():
                continue
            task.invalidate_recordset()
            now = fields.Datetime.now()
            if task.research_archived:
                continue
            if (scoped and (task.task_type != 'research.bestseller' or not task.scoped_research)) or (not scoped and task.scoped_research):
                continue
            if scoped and task.state != 'queued':
                continue
            if scoped and not task.lease_epoch and (task.request_ids
                    or self.env[PREFIX + 'attempt'].search_count([('task_id', '=', task.id)])
                    or self.env[PREFIX + 'event'].search_count([('task_id', '=', task.id)])):
                continue
            if scoped and task.lease_epoch and not task._scoped_retry_authorized():
                continue
            if task.task_type not in capabilities or task.state not in ('queued', 'running') or (task.state == 'running' and task.lease_expires_at > now):
                continue
            if any(d.state != 'succeeded' for d in task.dependency_ids):
                continue
            if task._unresolved_requests():
                continue
            # A result checkpoint may have committed just before the final receipt.
            # Only the original image journal can finish it without another edit.
            if task.task_type == 'image.generate' and task.state == 'running' and task._saved_image_result():
                continue
            if task.task_type in ('image.generate', 'image.qc') and not task._styling_ready(styling_version):
                continue
            if task.state == 'queued':
                task._transition('running')
            task._set({'state': 'running', 'lease_token': str(uuid.uuid4()), 'lease_epoch': task.lease_epoch + 1, 'lease_expires_at': now + timedelta(seconds=120), 'worker_uid': self.env.uid, 'status_detail': None})
            self.env[PREFIX + 'attempt']._append({'task_id': task.id, 'company_id': task.company_id.id, 'epoch': task.lease_epoch, 'worker_uid': self.env.uid})
            return task._envelope()
        return False

    def _envelope(self):
        claim = {'input_hash': canonical_hash(self.payload), 'schema_version': '1', 'id': self.id, 'task_type': self.task_type, 'payload': self.payload, 'snapshot_id': self.snapshot_id.id, 'company_id': self.company_id.id, 'lease_token': self.lease_token, 'lease_epoch': self.lease_epoch, 'lease_expires_at': fields.Datetime.to_string(self.lease_expires_at), 'heartbeat_seconds': 30}

        if self.shein_collection_policy:
            claim['shein_collection_policy'] = self.shein_collection_policy
        return claim

    def _fence(self, token, epoch):
        self._authorize('worker')
        self.case_id._lock()
        self._lock()
        if not self._collection_start_authorized():
            raise ValidationError('请先点击一键开始采集')
        try:
            validate_lease({'state': self.state, 'lease_token': self.lease_token, 'lease_epoch': self.lease_epoch}, token, epoch, self.lease_expires_at.replace(tzinfo=timezone.utc) if self.lease_expires_at else None, datetime.now(timezone.utc))
        except DomainError as exc:
            raise ValidationError(str(exc)) from exc
        if self.worker_uid.id != self.env.uid:
            raise AccessError('Lease belongs to another worker')

    def _saved_image_result(self):
        return self.request_ids.filtered(lambda r: r.state == 'succeeded' and not r.retry_superseded)

    @api.model
    def image_recovery_queue(self):
        """Only disclose IDs to the original worker. The journal must prove ownership."""
        self._authorize('worker')
        tasks = self.search_fetch([
            ('company_id', 'in', self.env.companies.ids), ('worker_uid', '=', self.env.uid),
            ('state', '=', 'running'), ('task_type', '=', 'image.generate'),
            ('lease_expires_at', '<=', fields.Datetime.now()), ('case_id.collection_archived', '=', False),
            ('request_ids', 'any', [('retry_superseded', '=', False),
                                    ('state', 'in', ('unknown', 'dispatched', 'succeeded'))]),
        ], ['status_detail'], order='id')
        priority, regular = [], []
        for task in tasks:
            code = (task.status_detail or {}).get('code')
            if code == 'image_recovery_requested':
                priority.append(task.id)
            elif not code:
                regular.append(task.id)
        return priority + regular

    def recover_lease(self, request_id, token, epoch, recovery_intent_id):
        """Rotate an expired eligible lease while retaining its original request."""
        self.ensure_one()
        self._authorize('worker')
        if (not isinstance(request_id, str) or not request_id or len(request_id) > 200
                or not isinstance(token, str) or not token or len(token) > 200
                or type(epoch) is not int or epoch < 1
                or not isinstance(recovery_intent_id, str)
                or len(recovery_intent_id) != 32
                or any(ch not in '0123456789abcdef' for ch in recovery_intent_id)):
            raise ValidationError('Invalid recovery credentials')
        self.case_id._lock()
        self._lock()
        self.invalidate_recordset()
        if not self._collection_start_authorized():
            raise ValidationError('请先点击一键开始采集')
        if self.scoped_research:
            raise ValidationError('Scoped research lease recovery requires independently verified reconciliation')
        image = self.task_type == 'image.generate'
        if image and (self.state != 'running' or self.result
                      or (self.status_detail or {}).get('code') not in (None, 'image_recovery_requested')
                      or self.snapshot_id != self.case_id._wb_snapshot(self.case_id)
                      or self.id in self._historical_retry_sources(self.company_id.ids)):
            raise ValidationError('图片任务或商品快照已变化，请刷新')
        if not (image or self.task_type in ('research.bestseller', 'research.keywords', 'product.facts')) or self.case_id.collection_archived:
            raise ValidationError('Only active supported tasks can be recovered')
        digest = bounded({'request_id': request_id, 'token': token, 'epoch': epoch,
                          'recovery_intent_id': recovery_intent_id})
        key = 'lease-recover:' + digest
        events = self.env[PREFIX + 'event']
        previous = events.search([('task_id', '=', self.id), ('kind', '=', 'lease_recover')])
        if any(e.payload.get('previous_epoch') == epoch and e.digest != digest for e in previous):
            raise ValidationError('Recovery intent conflicts with existing attempt')
        prior = events.search([('task_id', '=', self.id), ('submission_key', '=', key)], limit=1)
        now = fields.Datetime.now()
        requests = self.env[PREFIX + 'external.request'].search([
            ('task_id', '=', self.id), ('state', 'in', ['unknown', 'dispatched']), ('retry_superseded', '=', False)])
        if image:
            requests |= self._saved_image_result()
        if prior:
            lineage = events.search([('task_id', '=', self.id), ('digest', '=', digest),
                                     ('kind', 'in', ['lease_recover', 'lease_recover_refresh'])])
            if (prior.kind != 'lease_recover' or prior.worker_uid.id != self.env.uid
                    or self.state != 'running' or self.worker_uid.id != self.env.uid
                    or len(requests) != 1 or requests.request_id != request_id
                    or not self.lease_expires_at
                    or not any(e.worker_uid.id == self.env.uid and
                               e.receipt.get('lease_epoch') == self.lease_epoch for e in lineage)):
                raise ValidationError('Recovery receipt is no longer active')
            if self.lease_expires_at > now:
                return self._envelope()
            next_epoch = self.lease_epoch + 1
            self._set({'lease_token': str(uuid.uuid4()), 'lease_epoch': next_epoch,
                       'lease_expires_at': now + timedelta(seconds=120)})
            self.env[PREFIX + 'attempt']._append({'task_id': self.id, 'epoch': next_epoch, 'worker_uid': self.env.uid})
            events._append({'task_id': self.id, 'company_id': self.company_id.id,
                'submission_key': key + ':' + str(next_epoch), 'digest': digest,
                'kind': 'lease_recover_refresh', 'payload': {'request_id': request_id, 'previous_epoch': next_epoch - 1},
                'receipt': {'task_id': self.id, 'lease_epoch': next_epoch}, 'worker_uid': self.env.uid})
            return self._envelope()
        waiting_fence = False
        if (self.state == 'waiting' and self.lease_epoch == epoch
                and not self.lease_token and not self.worker_uid and not self.lease_expires_at
                and (self.status_detail or {}).get('code') == 'external_result_unknown'
                and len(requests) == 1 and requests.request_id == request_id and requests.state == 'unknown'):
            waits = events.search([('task_id', '=', self.id), ('kind', '=', 'wait'),
                                   ('worker_uid', '=', self.env.uid)])
            waiting_fence = any(e.payload == self.status_detail and e.digest == bounded({
                'body': e.payload, 'token': token, 'epoch': epoch, 'kind': 'wait'}) for e in waits)
        running_fence = (self.state == 'running' and self.worker_uid.id == self.env.uid
                and self.lease_token == token and self.lease_epoch == epoch
                and self.lease_expires_at and self.lease_expires_at <= now
                and len(requests) == 1 and requests.request_id == request_id)
        if not waiting_fence and not running_fence:
            raise ValidationError('Expired or verified waiting lease and original request required')
        self._set({'state': 'running', 'worker_uid': self.env.uid, 'status_detail': None,
                   'lease_token': str(uuid.uuid4()), 'lease_epoch': epoch + 1,
                   'lease_expires_at': now + timedelta(seconds=120)})
        self.env[PREFIX + 'attempt']._append({'task_id': self.id, 'epoch': epoch + 1, 'worker_uid': self.env.uid})
        events._append({'task_id': self.id, 'company_id': self.company_id.id,
            'submission_key': key, 'digest': digest, 'kind': 'lease_recover',
            'payload': {'request_id': request_id, 'previous_epoch': epoch},
            'receipt': {'task_id': self.id, 'lease_epoch': epoch + 1}, 'worker_uid': self.env.uid})
        return self._envelope()

    def heartbeat(self, token, epoch):
        self._fence(token, epoch)
        now = fields.Datetime.now()
        values = {'lease_expires_at': now + timedelta(seconds=120)}
        if self.task_type == 'research.bestseller':
            values['research_heartbeat_at'] = now
        self._set(values)
        return self._envelope()

    def _research_intent_key(self, request_id, intent_id):
        if any(not isinstance(v, str) or not v.strip() or len(v) > 200 for v in (request_id, intent_id)):
            raise ValidationError('Invalid research request or intent')
        return 'research-artifact:' + hashlib.sha256(json.dumps([request_id, intent_id], ensure_ascii=False).encode()).hexdigest()

    def research_artifact(self, token, epoch, request_id, intent_id, artifact):
        self.ensure_one()
        self._fence(token, epoch)
        if self.task_type != 'research.bestseller': raise ValidationError('Research task required')
        key = self._research_intent_key(request_id, intent_id)
        if not self.env[PREFIX + 'external.request'].search_count([('task_id', '=', self.id), ('request_id', '=', request_id), ('retry_superseded', '=', False), ('state', 'in', ['unknown', 'dispatched'])]):
            raise ValidationError('Active research request required')
        if not isinstance(artifact, dict) or set(artifact) - {'data', 'payload', 'digest', 'mime_type'}:
            raise ValidationError('Invalid artifact')
        digest = hashlib.sha256(json.dumps(artifact, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        events = self.env[PREFIX + 'event']
        prior = events.search([('task_id', '=', self.id), ('submission_key', '=', key)], limit=1)
        if prior:
            if prior.kind != 'research_artifact' or prior.digest != digest or prior.worker_uid.id != self.env.uid: raise ValidationError('Research intent conflict')
            return prior.receipt
        seal_key = 'scoped-manifest:' + hashlib.sha256(request_id.encode()).hexdigest()
        if self.scoped_research and events.search_count([('task_id', '=', self.id), ('submission_key', '=', seal_key)]):
            raise ValidationError('Research manifest is sealed')
        item = self.env[PREFIX + 'artifact'].with_context(_research_artifact_guard=_RESEARCH_ARTIFACT_GUARD).create(dict(artifact, case_id=self.case_id.id))
        receipt = {'artifact_id': item.id, 'digest': item.digest, 'coverage': 'unknown'}
        events._append({'task_id': self.id, 'company_id': self.company_id.id, 'submission_key': key, 'digest': digest, 'kind': 'research_artifact', 'payload': {'request_id': request_id, 'intent_id': intent_id}, 'receipt': receipt, 'worker_uid': self.env.uid})
        return receipt

    def seal_scoped_manifest(self, token, epoch, request_id, intents):
        self.ensure_one()
        self._fence(token, epoch)
        if (not self.scoped_research or self.task_type != 'research.bestseller' or self.env.su
                or self.env.user.has_group('base.group_system') or not self.env.user.has_group('meli_optimization.group_research_worker')):
            raise AccessError('Scoped research worker required')
        self._research_intent_key(request_id, 'validate')
        if (not isinstance(intents, list) or not intents or len(intents) > 500
                or any(not isinstance(i, str) or not i.strip() or len(i) > 200 for i in intents)
                or len(set(intents)) != len(intents)):
            raise ValidationError('Invalid intent manifest')
        requests = self.env[PREFIX + 'external.request'].search([('task_id', '=', self.id), ('request_id', '=', request_id), ('retry_superseded', '=', False), ('state', 'in', ['unknown', 'dispatched', 'succeeded'])], limit=1)
        if not requests: raise ValidationError('Active or succeeded request required')
        events = self.env[PREFIX + 'event']
        registration_key = 'scoped-request:' + hashlib.sha256(request_id.encode()).hexdigest()
        registration = events.search([('task_id', '=', self.id), ('submission_key', '=', registration_key), ('kind', '=', 'scoped_request_registration')], limit=1)
        if not registration or registration.worker_uid.id != self.env.uid: raise AccessError('Scoped registration required')
        evidence = events.search([('task_id', '=', self.id), ('kind', '=', 'research_artifact')])
        actual = [e for e in evidence if isinstance(e.payload, dict) and e.payload.get('request_id') == request_id]
        if any(e.worker_uid.id != self.env.uid or not e.receipt.get('artifact_id') or not e.receipt.get('digest') for e in actual):
            raise ValidationError('Invalid intent receipt')
        if self.shein_collection_policy=='primary-v1':
            actual=[e for e in actual if not self._primary_artifact_intent(e.payload.get('intent_id'))]
        if {e.payload.get('intent_id') for e in actual} != set(intents) or len(actual) != len(intents):
            raise ValidationError('Manifest and receipts differ')
        payload = {'request_id': request_id, 'intents': sorted(intents)}
        digest = bounded(payload)
        key = 'scoped-manifest:' + hashlib.sha256(request_id.encode()).hexdigest()
        prior = events.search([('task_id', '=', self.id), ('submission_key', '=', key)], limit=1)
        if prior:
            if prior.kind != 'scoped_manifest' or prior.digest != digest or prior.worker_uid.id != self.env.uid: raise ValidationError('Manifest conflict')
            return dict(prior.receipt)
        receipt = {'request_id': request_id, 'intent_count': len(intents), 'coverage': 'unknown'}
        events._append({'task_id': self.id, 'company_id': self.company_id.id, 'submission_key': key, 'digest': digest,
                        'kind': 'scoped_manifest', 'payload': payload, 'receipt': receipt, 'worker_uid': self.env.uid})
        return receipt

    def research_intent_query(self, token, epoch, request_id, intent_id):
        self.ensure_one()
        self._fence(token, epoch)
        if self.task_type != 'research.bestseller': raise ValidationError('Research task required')
        key = self._research_intent_key(request_id, intent_id)
        event = self.env[PREFIX + 'event'].search([('task_id', '=', self.id), ('submission_key', '=', key), ('kind', '=', 'research_artifact')], limit=1)
        if event and event.worker_uid.id != self.env.uid: raise AccessError('Intent belongs to another worker')
        return dict(event.receipt) if event else {'coverage': 'unknown', 'artifact_id': None, 'digest': None}

    def research_intent_reconcile(self, request_id, intent_id):
        """Company editor read-only lookup; absence does not establish coverage."""
        self.ensure_one()
        self._authorize('editor')
        self._lock()
        if self.task_type != 'research.bestseller' or self.state != 'waiting':
            raise ValidationError('Waiting research task required')
        key = self._research_intent_key(request_id, intent_id)
        request_record = self.env[PREFIX + 'external.request'].search([
            ('task_id', '=', self.id), ('company_id', '=', self.company_id.id), ('request_id', '=', request_id)], limit=1)
        if not request_record: raise ValidationError('Research request not found')
        event = self.env[PREFIX + 'event'].search([
            ('task_id', '=', self.id), ('company_id', '=', self.company_id.id),
            ('submission_key', '=', key), ('kind', '=', 'research_artifact')], limit=1)
        return dict(event.receipt, coverage='unknown') if event else {'coverage': 'unknown', 'artifact_id': None, 'digest': None}

    def _submit(self, token, epoch, key, body, kind):
        self._authorize('worker')
        self.case_id._lock()
        self._lock()
        if not isinstance(key, str) or not key or len(key) > 128:
            raise ValidationError('Submission key required (max 128)')
        digest = bounded({'body': body, 'token': token, 'epoch': epoch, 'kind': kind})
        event_key = key if epoch == 1 else f'epoch:{epoch}:{key}'
        event = self.env[PREFIX + 'event'].search([('task_id', '=', self.id), ('submission_key', '=', event_key)], limit=1)
        if event:
            if event.digest != digest or event.worker_uid.id != self.env.uid:
                raise ValidationError('Submission key conflict')
            return event.receipt
        self._fence(token, epoch)
        if kind == 'complete':
            if self._unresolved_requests():
                raise ValidationError('Unresolved external requests prevent completion')
            try:
                validate_result(self.task_type, body)
            except DomainError as exc:
                raise ValidationError(str(exc)) from exc
            if self.task_type == 'research.bestseller' and self.snapshot_id.payload.get('collection_mode') == 'card-only-v1':
                self._validate_card_only_result(body)
            if self.payload.get('title_strategy') == STRATEGY:
                def source(key, expected_kind):
                    ref = self.payload.get(key)
                    if not isinstance(ref, str) or not ref.isdigit():
                        raise ValidationError('标题输入证据无效')
                    artifact = self.env[PREFIX + 'artifact'].sudo().browse(int(ref)).exists()
                    if (not artifact or artifact.company_id != self.company_id
                            or artifact.case_id != self.case_id or artifact.result_snapshot_id != self.snapshot_id
                            or artifact.result_task_id.task_type != expected_kind):
                        raise ValidationError('标题证据不属于当前商品快照')
                    return artifact.payload
                facts = source('facts_artifact_id', 'product.facts')
                try:
                    if self.task_type == 'research.keywords':
                        identity = None
                        if body.get('observations'):
                            requests = self.request_ids.filtered(lambda r: r.state == 'succeeded' and not r.retry_superseded)
                            if len(requests) != 1:
                                raise ValidationError('联想观察缺少唯一的已完成请求')
                            identity = [requests.request_id, self.id, self.company_id.id, self.snapshot_id.id,
                                        epoch, canonical_hash(self.payload)]
                        validate_keywords(body, facts, observation_identity=identity)
                    elif self.task_type == 'title.generate':
                        keywords = source('keywords_artifact_id', 'research.keywords')
                        validate_keywords(keywords, facts)
                        limit = self.payload['max_title_length']
                        rows = [validate_candidate(row, keywords, limit) for row in body['candidates']]
                        body = dict(body, candidates=rows, title_strategy=STRATEGY, max_title_length=limit,
                                    visual_facts=keywords['visual_facts'], observations=keywords['observations'],
                                    fallback_reason=keywords.get('fallback_reason') or '')
                        validate_result(self.task_type, body)
                except (ValueError, DomainError) as exc:
                    raise ValidationError(str(exc)) from exc
            if self.task_type == 'image.qc' and self._garment_selection():
                artifact = self.env[PREFIX + 'artifact'].browse(int(self.payload['image_artifact_id'])).exists()
                binding = body.get('quality_binding')
                if not artifact or not isinstance(binding, dict):
                    raise ValidationError('缺少独立质检候选或报告')
                self._check_garment_report(body, body['image_artifact_id'], artifact.digest, binding.get('request_id'), body['status'])
            if self.task_type == 'image.generate':
                self._check_garment_result(body)
                self._validate_manual_review_decision(body)
                image = body['image']
                ref = str(image.get('artifact_id') or '')
                artifact = self.env[PREFIX + 'artifact'].sudo().browse(int(ref)).exists() if ref.isdigit() else self.env[PREFIX + 'artifact']
                if not artifact or self._is_garment_input(artifact) or artifact.case_id != self.case_id or artifact.company_id != self.company_id or not artifact.data or artifact.digest != image.get('sha256') or artifact.mime_type != image.get('mime_type'):
                    raise ValidationError('生成图片产物归属、摘要或类型不匹配')
            self._transition('succeeded')
            self._set({'result': body, 'status_detail': None})
        elif kind == 'skip':
            if (self.task_type != 'image.generate' or not isinstance(body, dict)
                    or set(body) != {'code', 'message', 'request_id', 'evidence'}
                    or body['code'] not in ('reference_insufficient', 'size_chart_review_required')
                    or not isinstance(body['message'], str) or not body['message'].strip() or len(body['message']) > 4096
                    or not isinstance(body['request_id'], str) or not body['request_id'] or len(body['request_id']) > 200):
                raise ValidationError('Invalid image skip report')
            evidence = body['evidence']
            chart_review = body['code'] == 'size_chart_review_required'
            fields_required = {'input_hash','snapshot_id','generation_plan_id','target_artifact_id','source_artifact_ids','artifact_digests'}
            fields_required |= {'chart_text', 'size_chart_draft'} if chart_review else {'regions', 'texts'}
            if (not isinstance(evidence, dict) or set(evidence) != fields_required
                    or evidence['input_hash'] != canonical_hash(self.payload) or evidence['snapshot_id'] != self.snapshot_id.id
                    or any(evidence[k] != self.payload.get(k) for k in ('generation_plan_id','target_artifact_id','source_artifact_ids'))):
                raise ValidationError('Skip evidence does not match the task inputs')
            if chart_review:
                headings = evidence['chart_text']
                if not isinstance(headings, list) or not is_size_chart(headings):
                    raise ValidationError('Size chart heading verification required')
                try:
                    verify_size_chart_draft(evidence['size_chart_draft'], evidence['source_artifact_ids'])
                except ValueError as exc:
                    raise ValidationError(str(exc)) from exc
            elif (not isinstance(evidence['regions'], list) or not isinstance(evidence['texts'], list)
                    or not any(isinstance(x, dict) and x.get('decision') == 'unsupported' for x in evidence['regions'] + evidence['texts'])):
                raise ValidationError('Skip evidence does not match the task inputs')
            refs = [evidence['target_artifact_id']] + evidence['source_artifact_ids']
            digests = evidence['artifact_digests']
            if (not isinstance(digests, dict) or set(digests) != set(refs)
                    or any(not isinstance(ref, str) or not ref.isdigit() for ref in refs)):
                raise ValidationError('Skip evidence has invalid image references')
            artifacts = self.env[PREFIX + 'artifact'].sudo().browse([int(ref) for ref in set(refs)]).exists()
            if (len(artifacts) != len(set(refs)) or any(a.case_id != self.case_id or a.company_id != self.company_id
                    or not a.data or digests[str(a.id)] != a.digest for a in artifacts)):
                raise ValidationError('Skip evidence image digest or scope mismatch')
            plan_ref = evidence['generation_plan_id']
            plan = self.env[PREFIX + 'artifact'].sudo().browse(int(plan_ref)).exists() if isinstance(plan_ref, str) and plan_ref.isdigit() else self.env[PREFIX + 'artifact']
            if (not plan or plan.case_id != self.case_id or plan.company_id != self.company_id
                    or not isinstance(plan.payload, dict) or plan.payload.get('snapshot_id') != self.snapshot_id.id
                    or evidence['target_artifact_id'] not in plan.payload.get('target_artifact_ids', [])
                    or evidence['source_artifact_ids'] != plan.payload.get('source_artifact_ids')):
                raise ValidationError('Skip evidence plan or snapshot mismatch')
            request_record = self.request_ids.filtered(lambda r: r.request_id == body['request_id'] and r.state == 'failed' and not r.retry_superseded)
            if len(request_record) != 1 or self._unresolved_requests():
                raise ValidationError('A resolved original request is required before skipping')
            # A chart reading ends the external edit request. Its verified source
            # can still produce a local result in this same fenced transaction.
            draft = evidence.get('size_chart_draft') if chart_review else None
            if draft and draft['issue'] is None:
                self.case_id._render_size_chart(self, draft['values'], evidence, automatic=True)
            else:
                detail = body
                if draft and draft['issue'] == 'reference_missing':
                    detail = dict(body, code='size_chart_omitted', message='原商品参考图中没有尺码表，已跳过目标尺码图。')
                self._transition('skipped')
                self._set({'status_detail': detail})
        elif kind in ('fail', 'wait'):
            if (not isinstance(body, dict) or set(body) != {'code', 'message'}
                    or any(not isinstance(body[k], str) or not body[k].strip() for k in ('code', 'message'))
                    or len(body['code']) > 128 or len(body['message']) > 4096):
                raise ValidationError('Status requires code (1-128) and message (1-4096)')
            self._transition('failed' if kind == 'fail' else 'waiting')
            self._set({'status_detail': body})
        else:
            if not isinstance(body, dict) or not isinstance(body.get('request_id'), str) or not body['request_id'] or len(body['request_id']) > 200 or body.get('state') not in ('unknown', 'dispatched', 'succeeded', 'failed'):
                raise ValidationError('Checkpoint requires request_id and explicit request state')
            requests = self.env[PREFIX + 'external.request']
            existing = requests.search([('task_id', '=', self.id), ('request_id', '=', body['request_id'])], limit=1)
            if existing:
                if existing.retry_superseded:
                    raise ValidationError('Superseded external request cannot be reused')
                if existing.state in ('succeeded', 'failed') and existing.state != body['state']:
                    raise ValidationError('Terminal request state cannot change')
                existing._set({'state': body['state']})
            else:
                requests._append({'task_id': self.id, 'company_id': self.company_id.id, 'request_id': body['request_id'], 'state': body['state']})
            if self.scoped_research:
                registration_key = 'scoped-request:' + hashlib.sha256(body['request_id'].encode()).hexdigest()
                registrations = self.env[PREFIX + 'event']
                registration = registrations.search([('task_id', '=', self.id), ('submission_key', '=', registration_key)], limit=1)
                if registration:
                    if registration.kind != 'scoped_request_registration' or registration.worker_uid.id != self.env.uid:
                        raise AccessError('Scoped request belongs to another worker')
                else:
                    if (not self.env.user.has_group('meli_optimization.group_research_worker')
                            or self.env.su or self.env.user.has_group('base.group_system')):
                        raise AccessError('Scoped non-administrator worker required')
                    registration_payload = {'request_id': body['request_id'], 'initial_epoch': epoch}
                    registrations._append({'task_id': self.id, 'company_id': self.company_id.id,
                        'submission_key': registration_key, 'digest': bounded(registration_payload),
                        'kind': 'scoped_request_registration', 'payload': registration_payload,
                        'receipt': {'request_id': body['request_id'], 'coverage': 'unknown'}, 'worker_uid': self.env.uid})
        receipt = {'task_id': self.id, 'submission_key': key, 'state': self.state, 'accepted': True}
        self.env[PREFIX + 'event']._append({'task_id': self.id, 'company_id': self.company_id.id, 'submission_key': event_key, 'digest': digest, 'kind': kind, 'payload': body, 'receipt': receipt, 'worker_uid': self.env.uid})
        return receipt

    def checkpoint(self, token, epoch, key, body):
        return self._submit(token, epoch, key, body, 'checkpoint')

    def complete(self, token, epoch, key, body):
        return self._submit(token, epoch, key, body, 'complete')

    def fail(self, token, epoch, key, body):
        return self._submit(token, epoch, key, body, 'fail')

    def wait(self, token, epoch, key, body):
        return self._submit(token, epoch, key, body, 'wait')

    def skip(self, token, epoch, key, body):
        return self._submit(token, epoch, key, body, 'skip')

    def _unresolved_requests(self):
        return self.env[PREFIX + 'external.request'].search_count([
            ('task_id', '=', self.id), ('state', 'in', ['unknown', 'dispatched']), ('retry_superseded', '=', False)])

    @api.model
    def _historical_retry_sources(self, company_ids):
        """Identify only audited replacement chains whose successor still exists."""
        events = self.env[PREFIX + 'event'].sudo().search_fetch([
            ('company_id', 'in', company_ids), ('kind', 'in', ['unknown_task_retry', 'unknown_research_retry'])],
            ['task_id', 'receipt'])
        pairs = set()
        for event in events:
            receipt = event.receipt if isinstance(event.receipt, dict) else {}
            source_id = event.task_id.id
            successor_id = receipt.get('task_id')
            if (type(successor_id) is int and successor_id != source_id
                    and receipt.get('source_task_id') == source_id):
                pairs.add((source_id, successor_id))
        if not pairs:
            return []
        # Read all chain endpoints together, including archived tasks, without
        # fetching the large payload and result fields for every task.
        ids = {task_id for pair in pairs for task_id in pair}
        tasks = self.sudo().with_context(active_test=False).search_fetch([
            ('company_id', 'in', company_ids), ('id', 'in', list(ids))],
            ['company_id', 'case_id', 'snapshot_id', 'task_type'])
        identity = {t.id: (t.company_id.id, t.case_id.id, t.snapshot_id.id, t.task_type) for t in tasks}
        sources = {src for src, dst in pairs if src in identity and identity[src] == identity.get(dst)}
        return list(sources)

    def reconcile_interrupted_research(self, request_id, key, evidence):
        """Record a human's explicit verification of a read-only interrupted run."""
        self.ensure_one()
        self._authorize('editor')
        if (not isinstance(request_id, str) or not request_id or len(request_id) > 200
                or not isinstance(key, str) or not key or len(key) > 100
                or not isinstance(evidence, dict) or set(evidence) != {'read_only_browser_confirmed', 'no_upload_confirmed', 'explanation'}
                or evidence['read_only_browser_confirmed'] is not True or evidence['no_upload_confirmed'] is not True
                or not isinstance(evidence['explanation'], str) or not evidence['explanation'].strip()
                or len(evidence['explanation']) > 4000):
            raise ValidationError('Explicit manual verification and explanation required')
        self.case_id._lock()
        self._lock()
        payload = {'request_id': request_id, 'evidence': evidence, 'expected_state': 'unknown'}
        digest = bounded(payload)
        submission_key = 'manual-reconcile:' + key
        prior = self.env[PREFIX + 'event'].search([('task_id', '=', self.id), ('submission_key', '=', submission_key)], limit=1)
        if prior:
            if prior.kind != 'manual_reconciliation' or prior.digest != digest or prior.worker_uid.id != self.env.uid:
                raise ValidationError('Reconciliation key conflict')
            return prior.receipt
        if self.state != 'waiting' or self.task_type != 'research.bestseller' or (self.status_detail or {}).get('code') != 'external_result_unknown':
            raise ValidationError('Only interrupted waiting research requests can be reconciled')
        requests = self.env[PREFIX + 'external.request'].search([('task_id', '=', self.id), ('request_id', '=', request_id)], limit=1)
        if not requests or requests.state != 'unknown':
            raise ValidationError('Expected unknown request not found')
        requests._set({'state': 'failed'})
        receipt = {'task_id': self.id, 'request_id': request_id, 'request_state': 'failed', 'state': 'waiting'}
        self.env[PREFIX + 'event']._append({'task_id': self.id, 'company_id': self.company_id.id,
            'submission_key': submission_key, 'digest': digest, 'kind': 'manual_reconciliation',
            'payload': payload, 'receipt': receipt, 'worker_uid': self.env.uid})
        return receipt

    def _transition(self, target):
        try:
            validate_transition(self.state, target)
        except DomainError as exc:
            raise ValidationError(str(exc)) from exc
        vals = {'state': target}
        if target != 'running':
            vals.update(lease_token=False, lease_expires_at=False, worker_uid=False)
        self._set(vals)

    def retry_expired_unknown_research(self, token, epoch, request_id):
        """Retire one expired scoped lease and create an auditable new attempt."""
        self.ensure_one()
        self._authorize('worker')
        if (self.env.su or self.env.user.has_group('base.group_system') or
                not self.env.user.has_group('meli_optimization.group_research_worker')):
            raise AccessError('Scoped non-administrator research worker required')
        if not isinstance(token, str) or not token or type(epoch) is not int or not isinstance(request_id,str) or not request_id:
            raise ValidationError('Original lease and request required')
        self.case_id._lock()
        self._lock()
        events=self.env[PREFIX+'event'].sudo()
        prior=events.search([('task_id','=',self.id),('kind','=','expired_unknown_research_retry'),('submission_key','=',f'expired-unknown-research-retry:{epoch}')],limit=1)
        if prior:
            if prior.worker_uid.id!=self.env.uid or prior.payload != {'request_id':request_id,'epoch':epoch}:
                raise AccessError('Original request owner required')
            return dict(prior.receipt)
        if (self.task_type!='research.bestseller' or not self.scoped_research or self.state!='running'
                or self.worker_uid.id!=self.env.uid or self.lease_token!=token or self.lease_epoch!=epoch
                or not self.lease_expires_at or self.lease_expires_at>fields.Datetime.now()):
            raise ValidationError('Expired original scoped lease required')
        external=self.env[PREFIX+'external.request'].sudo().search([('task_id','=',self.id),('request_id','=',request_id),('retry_superseded','=',False),('state','=','unknown')],limit=1)
        if not external: raise ValidationError('Unknown original request required')
        if self._has_registered_evidence(external):
            raise ValidationError('请接回已有研究证据的原请求，继续图库核验')
        self._set({'state': 'waiting', 'lease_token': False, 'lease_expires_at': False, 'worker_uid': False,
                   'status_detail': {'code': 'lease_expired', 'message': '原任务租约已过期，待恢复采集。'}})
        receipt=self._retry_unknown_research(automatic=True)
        payload={'request_id':request_id,'epoch':epoch}
        events._append({'task_id':self.id,'company_id':self.company_id.id,'submission_key':f'expired-unknown-research-retry:{epoch}',
            'digest':bounded(payload),'kind':'expired_unknown_research_retry','payload':payload,'receipt':receipt,'worker_uid':self.env.uid})
        return receipt

    def retry_unknown_research(self):
        automatic = not self.env.su and self.env.user.has_group('meli_optimization.group_research_worker')
        return self._retry_unknown_research(automatic=automatic)

    def resume_after_verified_captcha(self, request_id, epoch):
        self.ensure_one()
        self._authorize('worker')
        if (self.env.su or self.env.user.has_group('base.group_system') or
                not self.env.user.has_group('meli_optimization.group_research_worker')):
            raise AccessError('Scoped non-administrator research worker required')
        if not isinstance(request_id, str) or not request_id or type(epoch) is not int:
            raise ValidationError('Original request and epoch required')
        self.case_id._lock()
        self._lock()
        prior = self.env[PREFIX + 'event'].sudo().search([
            ('task_id', '=', self.id), ('submission_key', '=', f'verified-captcha-resume:{epoch}')], limit=1)
        if prior:
            if prior.worker_uid.id != self.env.uid or prior.payload != {'request_id': request_id, 'epoch': epoch}:
                raise AccessError('Original request owner required')
            return dict(prior.receipt)
        if (self.task_type != 'research.bestseller' or not self.scoped_research or self.state != 'waiting'
                or self.lease_epoch != epoch or (self.status_detail or {}).get('code') != 'captcha_required'):
            raise ValidationError('Original waiting verification task required')
        external = self.env[PREFIX + 'external.request'].sudo().search([
            ('task_id', '=', self.id), ('request_id', '=', request_id), ('retry_superseded', '=', False),
            ('state', 'in', ('unknown', 'dispatched'))], limit=1)
        if not external:
            raise ValidationError('Original unresolved request required')
        receipt = self._retry_unknown_research(automatic=False, verified_page=True)
        payload = {'request_id': request_id, 'epoch': epoch}
        self.env[PREFIX + 'event'].sudo()._append({'task_id': self.id, 'company_id': self.company_id.id,
            'submission_key': f'verified-captcha-resume:{epoch}', 'digest': bounded(payload),
            'kind': 'verified_captcha_resume', 'payload': payload, 'receipt': receipt, 'worker_uid': self.env.uid})
        return receipt

    def _retry_unknown_research(self, *, automatic, verified_page=False):
        """Retain the original task and cap automatic retries independently per task."""
        self.ensure_one()
        scoped = (not self.env.su and not self.env.user.has_group('base.group_system')
                  and self.env.user.has_group('meli_optimization.group_research_worker'))
        if scoped:
            self._authorize('worker')
        else:
            self._authorize('editor')
        self.case_id._lock()
        self.case_id._collection_case_fence()
        self._lock()
        if not self._collection_start_authorized():
            raise ValidationError('请先点击一键开始采集')
        if self.id in self._historical_retry_sources(self.company_id.ids):
            raise ValidationError('This historical attempt has an audited successor')
        if self.task_type != 'research.bestseller' or self.state not in ('waiting', 'queued') or self.case_id.collection_archived or self.research_archived:
            raise ValidationError('Waiting active research task required')
        events = self.env[PREFIX + 'event'].sudo()
        key = f'unknown-research-retry:{self.lease_epoch}'
        prior = events.search([('task_id', '=', self.id), ('submission_key', '=', key)], limit=1)
        if prior:
            return dict(prior.receipt)
        if not self._unresolved_requests():
            raise ValidationError('No uncertain request to retry')
        if (self.status_detail or {}).get('code') in ('ranked_transfer_blocked','ranked_import_conflict','ranked_receipt_unknown','ranked_browser_retry','ranked_browser_wait','ranked_budget_exhausted'):
            return {'task_id': self.id, 'source_task_id': self.id, 'state': 'waiting'}
        if automatic:
            if (self.status_detail or {}).get('code') in (
                    'captcha_required', 'login_required', 'page_unreadable', 'browser_unavailable',
                    'homepage_no_eligible', 'homepage_gallery_failed', 'missing_search_evidence', 'homepage_evidence_expired', 'homepage_budget_exhausted'):
                return {'task_id': self.id, 'source_task_id': self.id, 'state': 'waiting'}
            if self.scoped_research and self._has_registered_evidence(
                self.request_ids.filtered(lambda r: not r.retry_superseded and r.state in ('unknown', 'dispatched'))
            ):
                return {'task_id': self.id, 'source_task_id': self.id, 'state': 'waiting'}
            prior_retries = events.search([
                ('task_id', '=', self.id), ('kind', '=', 'unknown_research_retry'),
            ], order='id desc', limit=2)
            consecutive = []
            for retry in prior_retries:
                if retry.payload.get('trigger') == 'operator':
                    break
                consecutive.append(retry)
            if len(consecutive) >= 2:
                detail = self.status_detail or {}
                if detail.get('code') != 'research_retry_limit':
                    self._set({'status_detail': {
                        'code': 'research_retry_limit',
                        'message': homepage_diagnostics.retry_message(detail.get('message')),
                        'previous_code': detail.get('code'), 'previous_message': detail.get('message'),
                    }})
                return {'task_id': self.id, 'source_task_id': self.id, 'state': 'waiting'}
            if consecutive and fields.Datetime.now() < consecutive[0].create_date + timedelta(minutes=2):
                return {'task_id': self.id, 'source_task_id': self.id, 'state': 'waiting'}
        unresolved = self.request_ids.filtered(lambda r: r.state in ('unknown', 'dispatched') and not r.retry_superseded)
        receipt = {'task_id': self.id, 'source_task_id': self.id, 'state': 'queued'}
        payload = {'request_ids': unresolved.mapped('request_id'), 'epoch': self.lease_epoch,
                   'accepted_duplicate_results': True, 'trigger': 'verified_page' if verified_page else ('automatic' if automatic else 'operator')}
        unresolved._set({'retry_superseded': True})
        self._transition('queued')
        self._set({'status_detail': None})
        events._append({'task_id': self.id, 'company_id': self.company_id.id,
            'submission_key': key, 'digest': bounded(payload),
            'kind': 'unknown_research_retry', 'payload': payload,
            'receipt': receipt, 'worker_uid': self.env.uid})
        return receipt

    @api.model
    def retry_unknown_research_batch(self, limit=20):
        self._authorize('worker')
        if (self.env.su or self.env.user.has_group('base.group_system')
                or not self.env.user.has_group('meli_optimization.group_research_worker')):
            raise AccessError('Scoped non-administrator research worker required')
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValidationError('Invalid batch limit')
        # Scan only authorized companies. Internal audit records may not be visible
        # under the scoped worker rule, so find already processed IDs internally.
        company_ids = self.env.companies.ids
        handled = self._historical_retry_sources(company_ids)
        events = self.env[PREFIX + 'event'].sudo()
        candidates = self.sudo().search([
            ('company_id', 'in', company_ids), ('task_type', '=', 'research.bestseller'), ('research_archived', '=', False),
            ('state', '=', 'waiting'), ('case_id.collection_archived', '=', False),
            ('id', 'not in', handled),
            ('request_ids', 'any', [('state', 'in', ['unknown', 'dispatched']), ('retry_superseded', '=', False)]),
        ], order='id')
        results, failed = [], []
        for task in candidates:
            if len(results) >= limit:
                break
            # These waits require an operator. Avoid locking and reloading every
            # blocked case on each poll. Eligible tasks still recheck under lock.
            if (task.status_detail or {}).get('code') in (
                    'captcha_required', 'login_required', 'page_unreadable',
                    'homepage_no_eligible', 'homepage_gallery_failed', 'missing_search_evidence', 'browser_unavailable', 'research_retry_limit', 'homepage_evidence_expired', 'homepage_budget_exhausted',
                    'ranked_transfer_blocked','ranked_import_conflict','ranked_receipt_unknown','ranked_browser_retry', 'ranked_browser_wait', 'ranked_budget_exhausted'):
                continue
            if not task._collection_start_authorized():
                continue
            try:
                # Roll back only the failed item; later tasks must not starve.
                with self.env.cr.savepoint():
                    receipt = task._retry_unknown_research(automatic=True)
                if receipt['state'] == 'queued':
                    results.append(receipt)
            except (ValidationError, AccessError) as exc:
                failed.append({'task_id': task.id, 'error': str(exc)[:500]})
        return {'retried': results, 'failed': failed}

    def retry_unknown_task(self):
        """Create one new attempt without changing the uncertain request."""
        self.ensure_one()
        self._authorize('worker' if self.env.su else 'editor')
        self.case_id._lock()
        self.case_id._collection_case_fence()
        self._lock()
        if not self._collection_start_authorized():
            raise ValidationError('请先点击一键开始采集')
        if self.id in self._historical_retry_sources(self.company_id.ids):
            raise ValidationError('This historical attempt has an audited successor')
        if self.task_type not in ('product.facts', 'research.keywords', 'image.generate') or self.state not in ('waiting', 'queued') or self.case_id.collection_archived:
            raise ValidationError('Waiting active task required')
        events = self.env[PREFIX + 'event'].sudo()
        key = f'unknown-task-retry:{self.lease_epoch}'
        prior = events.search([('task_id', '=', self.id), ('submission_key', '=', key)], limit=1)
        if prior:
            return dict(prior.receipt)
        if not self._unresolved_requests():
            raise ValidationError('No uncertain request to retry')
        unresolved = self.request_ids.filtered(lambda r: r.state in ('unknown', 'dispatched') and not r.retry_superseded)
        receipt = {'task_id': self.id, 'source_task_id': self.id, 'state': 'queued'}
        payload = {'request_ids': unresolved.mapped('request_id'), 'epoch': self.lease_epoch,
                   'accepted_duplicate_results': True}
        unresolved._set({'retry_superseded': True})
        self._transition('queued')
        if (self.status_detail or {}).get('code') != 'image_result_unknown':
            self._set({'status_detail': None})
        events._append({'task_id': self.id, 'company_id': self.company_id.id,
            'submission_key': key, 'digest': bounded(payload), 'kind': 'unknown_task_retry',
            'payload': payload, 'receipt': receipt, 'worker_uid': self.env.uid})
        return receipt

    @api.model
    def retry_unknown_tasks_batch(self, task_types, limit=20):
        self._authorize('worker')
        allowed = {'product.facts', 'research.keywords', 'image.generate'}
        if not isinstance(task_types, list) or not task_types or any(type(t) is not str or t not in allowed for t in task_types):
            raise ValidationError('Invalid task types')
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValidationError('Invalid batch limit')
        companies = self.env.companies.ids
        handled = self._historical_retry_sources(companies)
        candidates = self.sudo().search([('company_id', 'in', companies), ('task_type', 'in', task_types),
            ('state', '=', 'waiting'), ('case_id.collection_archived', '=', False), ('id', 'not in', handled),
            ('request_ids', 'any', [('state', 'in', ['unknown', 'dispatched']), ('retry_superseded', '=', False)])], order='id')
        results, failed = [], []
        retry_cutoff = fields.Datetime.now() - timedelta(minutes=1)
        for task in candidates:
            if len(results) >= limit: break
            if not task._collection_start_authorized():
                continue
            if task.task_type == 'image.generate':
                code = (task.status_detail or {}).get('code')
                if code == 'image_checkpoint_invalid' or (code == 'image_result_unknown' and task.write_date > retry_cutoff):
                    continue
            try:
                with self.env.cr.savepoint():
                    receipt = task.retry_unknown_task()
                results.append(receipt)
            except (ValidationError, AccessError) as exc:
                failed.append({'task_id': task.id, 'error': str(exc)[:500]})
        return {'retried': results, 'failed': failed}

    def archive_research_task(self):
        """Hide and fence a research task while retaining evidence and audit."""
        self.ensure_one()
        self._authorize('editor')
        self.case_id._lock()
        self._lock()
        if self.task_type != 'research.bestseller':
            raise ValidationError('Research task required')
        if self.research_archived:
            return {'task_id': self.id, 'archived': True}
        self._set({'research_archived': True, 'state': 'cancelled', 'lease_token': False,
                   'lease_expires_at': False, 'worker_uid': False})
        receipt = {'task_id': self.id, 'archived': True}
        self.env[PREFIX + 'event']._append({'task_id': self.id, 'company_id': self.company_id.id,
            'submission_key': 'archive-research-task', 'digest': bounded(receipt),
            'kind': 'archive_research_task', 'payload': {}, 'receipt': receipt, 'worker_uid': self.env.uid})
        return receipt

    def _control(self, operation):
        self._authorize()
        self.case_id._lock()
        if operation == 'resume':
            self.case_id._collection_case_fence()
        if operation == 'resume' and getattr(self.case_id, 'collection_archived', False):
            raise ValidationError('已归档的独立采集不能恢复任务')
        self._lock()
        if self.research_archived:
            raise ValidationError('Archived research task cannot be resumed')
        if operation == 'resume' and not self._collection_start_authorized():
            raise ValidationError('请先点击一键开始采集')
        if operation == 'resume' and self.state == 'queued':
            kinds = ['unknown_research_retry'] if self.task_type == 'research.bestseller' else ['unknown_task_retry']
            prior = self.env[PREFIX + 'event'].sudo().search([('task_id', '=', self.id), ('kind', 'in', kinds)], order='id desc', limit=1)
            if prior and prior.payload.get('epoch') == self.lease_epoch:
                return dict(prior.receipt)
        if (operation=='resume' and self.state=='waiting' and self.task_type=='research.bestseller'
                and self.scoped_research and (self.status_detail or {}).get('code') in ('ranked_transfer_blocked','ranked_import_conflict','ranked_receipt_unknown','ranked_budget_exhausted','ranked_browser_wait','ranked_browser_retry')):
            if self.status_detail['code']=='ranked_transfer_blocked' and not self._ranked_transfer_resume_key(require_approval=False):
                raise ValidationError('未找到对应的已核验交接回执，请先核对原任务')
            events=self.env[PREFIX+'event'].sudo()
            wait=events.search([('task_id','=',self.id),('kind','=','wait')],order='id desc',limit=1)
            if not wait or wait.payload!=self.status_detail:
                raise ValidationError('原采集暂停记录不可用')
            key=f'ranked-resume:{wait.id}'
            receipt=dict(task_id=self.id,state='waiting',gallery_resume=True)
            if not events.search_count([('task_id','=',self.id),('submission_key','=',key)]):
                events._append(dict(task_id=self.id,company_id=self.company_id.id,worker_uid=self.env.uid,
                    submission_key=key,kind='ranked_resume',payload=dict(wait=wait.id),digest=canonical_hash(receipt),receipt=receipt))
            return receipt
        if operation == 'resume' and self._unresolved_requests():
            if self.task_type == 'research.bestseller':
                return self.retry_unknown_research()
            if self.task_type in ('product.facts', 'research.keywords', 'image.generate'):
                return self.retry_unknown_task()
            raise ValidationError('Unresolved external requests require reconciliation')
        resume_payload = {}
        if (operation == 'resume' and self.state == 'waiting' and self.scoped_research
                and self.task_type == 'research.bestseller'
                and (self.status_detail or {}).get('code') == 'window_registration_failed'):
            waits = self.env[PREFIX + 'event'].sudo().search([('task_id', '=', self.id), ('kind', '=', 'wait')], order='id desc', limit=1)
            if not waits or waits.payload != self.status_detail:
                raise ValidationError('Window registration wait is not audited')
            registrations = self.env[PREFIX + 'event'].sudo().search([
                ('task_id', '=', self.id), ('kind', '=', 'scoped_request_registration')])
            request_ids = [event.payload.get('request_id') for event in registrations
                           if event.payload.get('initial_epoch') == self.lease_epoch]
            failed = self.env[PREFIX + 'external.request'].sudo().search([
                ('task_id', '=', self.id), ('request_id', 'in', request_ids), ('state', '=', 'failed')])
            if len(request_ids) != 1 or len(failed) != 1:
                raise ValidationError('Original failed research request required')
            resume_payload = {'code': 'window_registration_failed', 'epoch': self.lease_epoch}
        self._transition('queued' if operation == 'resume' else 'cancelled')
        if operation == 'resume':
            self._set({'status_detail': None})
        receipt = {'task_id': self.id, 'state': self.state}
        self.env[PREFIX + 'event']._append({'task_id': self.id, 'company_id': self.company_id.id,
            'submission_key': 'control-' + str(uuid.uuid4()), 'digest': bounded(receipt),
            'kind': operation, 'payload': resume_payload, 'receipt': receipt, 'worker_uid': self.env.uid})
        return receipt

    def resume(self):
        return self._control('resume')

    def cancel(self):
        return self._control('cancel')


class Attempt(models.Model):
    _name = PREFIX + 'attempt'
    _inherit = PREFIX + 'protected'
    _description = 'Task attempt audit'
    _internal_only = True
    task_id = fields.Many2one(PREFIX + 'task', required=True, ondelete='restrict')
    epoch = fields.Integer(required=True)
    worker_uid = fields.Many2one('res.users', required=True)
    _unique_epoch = models.Constraint('UNIQUE(task_id, epoch)', 'Attempt epoch must be unique')


class Event(models.Model):
    _name = PREFIX + 'event'
    _inherit = PREFIX + 'protected'
    _description = 'Idempotent task submission'
    _internal_only = True
    task_id = fields.Many2one(PREFIX + 'task', required=True, ondelete='restrict')
    submission_key = fields.Char(required=True)
    digest = fields.Char(required=True)
    kind = fields.Char(required=True)
    payload = ExactJson(required=True)
    receipt = ExactJson(required=True)
    worker_uid = fields.Many2one('res.users', required=True)
    _unique_key = models.Constraint('UNIQUE(task_id, submission_key)', 'Submission key must be unique')


class ExternalRequest(models.Model):
    _name = PREFIX + 'external.request'
    _inherit = PREFIX + 'protected'
    _description = 'External request reconciliation ledger'
    _internal_only = True
    task_id = fields.Many2one(PREFIX + 'task', required=True, ondelete='restrict')
    request_id = fields.Char(required=True)
    state = fields.Selection([(s, s) for s in ('unknown', 'dispatched', 'succeeded', 'failed')], required=True)
    retry_superseded = fields.Boolean(default=False, readonly=True)
    _unique_request = models.Constraint('UNIQUE(task_id, request_id)', 'Request must be unique')


def _image_mode(cr):
    if cr.dbname not in ('mercado', 'cos_trial'):
        return 'database'
    try:
        return (media_store.BASE / (cr.dbname + '.mode')).read_text().strip()
    except FileNotFoundError:
        return 'database'


class ImageUnavailable(ValidationError):
    """The binary store could not supply verified bytes for this read."""


class ImageBinary(fields.Binary):
    """Preserve the existing Base64 interface, including ir.binary and worker reads."""
    def __get__(self, record, owner=None):
        # Check even cached values and database-backed images, including
        # /web/image and /web/content which read this field via ir.binary.
        if record and record.id and not record.env.su and not record._media_company_allowed():
            raise AccessError('Company access denied')
        if not record or not record.id or record.company_id.id != 1 or record.mime_type not in media_store.TYPES:
            return super().__get__(record, owner)
        mode = _image_mode(record.env.cr)
        if mode == 'database':
            return super().__get__(record, owner)
        record.check_access('read')
        def legacy():
            raw = super(ImageBinary, self).__get__(record.with_context(bin_size=False, bin_size_data=False), owner)
            return base64.b64decode(raw or b'', validate=True)
        try:
            raw = media_store.read(record.env.cr, record.id, record.company_id.id, record.digest,
                                   legacy if mode != 'cos_only' else None)
        except (OSError, ValueError) as exc:
            raise ImageUnavailable('图片不可用，请检查 COS 或本地待上传文件') from exc
        if record.env.context.get('bin_size') or record.env.context.get('bin_size_data'):
            from odoo.tools import human_size
            return human_size(len(raw))
        return base64.b64encode(raw)


class Artifact(models.Model):
    _name = PREFIX + 'artifact'
    _inherit = PREFIX + 'protected'
    _description = 'Verified immutable artifact'
    _create_role = 'worker'
    _parent_field = ('case_id', 'case')
    case_id = fields.Many2one(PREFIX + 'case', required=True, ondelete='restrict')
    payload = ExactJson()
    data = ImageBinary(attachment=False)

    def _media_company_allowed(self):
        self.ensure_one()
        company = self.company_id
        if company not in self.env.companies:
            return False
        # Browser image GETs lack the RPC company context. The cids cookie
        # can narrow the allowed companies, never grant access to one.
        cids = request.cookies.get('cids') if request else None
        active = cids.split('-')[0] if cids else str(self.env.company.id)
        if active == str(company.id) and (not self.env.context.get('allowed_company_ids')
                                          or company == self.env.company):
            return True
        scope = [('company_id', '=', company.id)]
        return not (self.env[PREFIX + 'garment'].sudo().search_count(
            scope + [('upload_case_id', '=', self.case_id.id)], limit=1)
            or self.env[PREFIX + 'detail.link'].sudo().search_count(
                scope + [('destination', '=', 'garment'), ('case_id', '=', self.case_id.id)], limit=1))

    def _create(self, data_list):
        # Both user create() and internal _append() reach this hook after validation.
        mode = _image_mode(self.env.cr)
        if mode not in ('dual', 'cos_direct', 'cos_only'):
            return super()._create(data_list)
        staged = {}
        for index, item in enumerate(data_list):
            vals = item['stored']
            if vals.get('company_id') != 1 or vals.get('mime_type') not in media_store.TYPES:
                continue
            raw = base64.b64decode(vals.get('data') or b'', validate=True)
            staged[index] = media_store.checked(raw, vals['digest'])
            if mode != 'dual':
                vals['data'] = False
        if not staged:
            return super()._create(data_list)
        with self.env.cr.savepoint():
            records = super()._create(data_list)
            for index, raw in staged.items():
                art = records[index]
                media_store.stage(self.env.cr, art.id, art.company_id.id, art.digest, raw)
        return records

    mime_type = fields.Char()
    digest = fields.Char(required=True)

    @api.model_create_multi
    def create(self, vals_list):
        if (not self.env.su and self.env.user.has_group('meli_optimization.group_research_worker')
                and self.env.context.get('_research_artifact_guard') is not _RESEARCH_ARTIFACT_GUARD):
            raise AccessError('Scoped research worker must use the fenced research artifact operation')
        vals_list = [self._creation_values(v) for v in vals_list]
        for v in vals_list:
            if bool(v.get('data')) == ('payload' in v):
                raise ValidationError('Provide exactly one JSON payload or binary data')
            if v.get('data'):
                try:
                    raw = base64.b64decode(v['data'], validate=True)
                except (ValueError, TypeError) as exc:
                    raise ValidationError('Invalid base64') from exc
                if len(raw) > MAX_BINARY:
                    raise ValidationError('Binary exceeds 8 MiB')
                digest = hashlib.sha256(raw).hexdigest()
            else:
                digest = bounded(v['payload'])
            if v.get('digest') != digest:
                raise ValidationError('Artifact digest mismatch')
        return super().create(vals_list)


class Proposal(models.Model):
    _name = PREFIX + 'proposal'
    _inherit = PREFIX + 'protected'
    _description = 'Immutable optimization proposal'
    _parent_field = ('case_id', 'case')
    case_id = fields.Many2one(PREFIX + 'case', required=True, ondelete='restrict')
    payload = ExactJson(required=True)
    digest = fields.Char(required=True)
    input_revision = fields.Integer(required=True)

    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        for original in vals_list:
            v = self._creation_values(original)
            case = self.env[PREFIX + 'case'].browse(v['case_id'])
            case._authorize()
            case._lock()
            prepared.append(dict(v, digest=bounded(v['payload']), input_revision=case.revision))
        return super().create(prepared)

    def confirm(self, digest):
        self._authorize()
        self.ensure_one()
        self.case_id._lock()
        if digest != self.digest or self.input_revision != self.case_id.revision:
            raise ValidationError('Proposal has changed inputs or hash')
        return self.env[PREFIX + 'confirmation']._append({'proposal_id': self.id, 'company_id': self.company_id.id, 'digest': self.digest, 'user_id': self.env.uid})


class Confirmation(models.Model):
    _name = PREFIX + 'confirmation'
    _inherit = PREFIX + 'protected'
    _description = 'User confirmation bound to proposal and inputs'
    _internal_only = True
    proposal_id = fields.Many2one(PREFIX + 'proposal', required=True, ondelete='restrict')
    digest = fields.Char(required=True)
    user_id = fields.Many2one('res.users', required=True)

    def is_valid(self):
        self._authorize()
        self.ensure_one()
        return self.user_id.id == self.env.uid and self.digest == self.proposal_id.digest and self.proposal_id.input_revision == self.proposal_id.case_id.revision
