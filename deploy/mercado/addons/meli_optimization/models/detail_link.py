"""Company-scoped direct gallery jobs. Only the local worker can write checkpoints."""
import uuid

from psycopg2.errors import UniqueViolation

from odoo import api, fields, models
from odoo.exceptions import ConcurrencyError, ValidationError

from .garment_media import stage_pair
from .optimization import PREFIX
from ..domain import canonical_hash, validate_gallery
from ..domain.detail_link import collection_url, parse_detail_link, title_features


class DetailLink(models.Model):
    _name = PREFIX + 'detail.link'
    _description = 'Product detail link collection'
    company_id = fields.Many2one('res.company', required=True, index=True)
    request_key = fields.Char(required=True)
    url = fields.Char(required=True)
    target = fields.Json(required=True)
    destination = fields.Selection([('bestseller', '爆款图库'), ('garment', '公司图库'),
                                    ('keyword', '搜索词首页'), ('keyword_item', '搜索词商品')],
                                   required=True, default='bestseller')
    requested_garment_id = fields.Many2one(PREFIX + 'garment', ondelete='restrict')
    garment_id = fields.Many2one(PREFIX + 'garment', ondelete='restrict', index=True)
    submitted_by = fields.Many2one('res.users', ondelete='restrict')
    color_evidence = fields.Json()
    expected_count = fields.Integer()
    next_check_at = fields.Datetime()
    cos_started_at = fields.Datetime()
    cos_checks = fields.Integer()
    cos_manifest_hash = fields.Char()
    state = fields.Selection([(s, s) for s in ('queued', 'running', 'waiting', 'waiting_cos', 'waiting_color', 'failed',
                                               'done', 'cancelled', 'superseded')], default='queued', index=True)
    message = fields.Char(default='排队中')
    case_id = fields.Many2one(PREFIX + 'case', required=True)
    snapshot_id = fields.Many2one(PREFIX + 'snapshot', required=True)
    library_id = fields.Many2one(PREFIX + 'library')
    observed_metadata = fields.Json()
    manifest = fields.Char()
    images = fields.Json()
    _pending_idx = models.Index('(destination, state, next_check_at, id)')
    _unique_request = models.Constraint('UNIQUE(company_id, request_key)', '重复提交')

    def _queue_detail_retry(self):
        self.write({'state': 'queued', 'message': '等待重试'})

    def _previous_detail_gallery(self, listing, digests):
        # Before product-level capture, external_key included colour and size.
        # Match only complete direct imports, never another collection source.
        candidates = self.env[PREFIX+'library'].search([
            ('company_id', '=', self.company_id.id), ('name', '=', self.target['item']),
            ('gallery_state', '=', 'complete'), ('collection_archived', '=', False),
            ('task_id', '=', False),
        ])
        for entry in candidates:
            payload = entry.payload
            source = payload.get('source_snapshot') or {}
            target = source.get('target') or {}
            selected = payload.get('selected_variant') or {}
            if (source.get('source') == 'detail_link'
                    and target.get('platform') == self.target['platform']
                    and target.get('item') == self.target['item']
                    and selected.get('listing', '') == listing
                    and [photo['sha256'] for photo in payload['images']] == digests):
                return entry
        return candidates.browse()

    def _finish(self, variant, metadata, observed_at):
        self.ensure_one()
        metadata = dict(metadata)
        if metadata.get('price_display'):
            metadata['price_observed_at'] = observed_at
        features = title_features(metadata.get('title', ''))
        if features and not metadata.get('visual_features'):
            metadata['visual_features'] = features
            metadata['feature_source'] = 'title'
        photos = self.images
        source = self.snapshot_id.payload
        item = self.target['item']
        evidence = [dict(id='detail', source=self.url, observed_at=observed_at)]
        if self.destination == 'keyword_item':
            card = source['keyword_card']
            if card['sales_text'] and not metadata.get('sold_display'):
                metadata['sold_display'] = card['sales_text']
        if self.destination in ('bestseller', 'keyword_item'):
            listing = variant.get('listing', '')
            if self.target['listing'] and listing != self.target['listing']:
                raise ValidationError('指定刊登未匹配')
            variant = dict(listing=listing, options=[], scope='product')
        gallery = dict(schema_version='1', evidence=evidence, observed_at=observed_at,
                       reference_item_id=item, selected_variant=variant, images=photos,
                       gallery_manifest_hash=canonical_hash(photos), completeness_status='complete')
        validate_gallery(gallery)
        if self.destination == 'garment':
            self._wait_for_garment(variant, metadata, observed_at)
            return
        for photo in photos:
            self.case_id._library_image(self.case_id, photo)
        digests = [photo['sha256'] for photo in photos]
        key = canonical_hash(['detail_link', self.company_id.id, self.target['platform'], item,
                              variant, digests])
        library = self.env[PREFIX+'library']
        entry = library.search([('company_id','=',self.company_id.id),('external_key','=',key)], limit=1)
        if not entry:
            entry = self._previous_detail_gallery(variant['listing'], digests)
        reused = bool(entry)
        if not entry:
            candidate = dict(metadata, platform=self.target['platform'], item_id=item, url=self.url, observed_at=observed_at)
            entry = library._append(dict(company_id=self.company_id.id, case_id=self.case_id.id,
                snapshot_id=self.snapshot_id.id, name=item, external_key=key, result_hash=key,
                site_id=source['site_id'], gallery_state='complete',
                payload=dict(gallery, source_snapshot=source, research_candidate=candidate)))
        result = '已存在 · 复用图库记录' if reused else '已入库'
        color = metadata.get('color_name') or '颜色未知'
        if metadata.get('color_status') == 'mismatch':
            color += '（与链接不同，已按页面采集）'
        self.write(dict(state='done', library_id=entry.id, observed_metadata=dict(metadata, observed_at=observed_at),
                        message=f'{result} · {len(photos)} 张 · {color}'))

    def _wait_for_garment(self, variant, metadata, observed_at):
        if self.state not in ('queued', 'running'):
            raise ValidationError('采集任务已停止')
        sources = [photo['source'] for photo in self.images]
        if any(photo['order'] != index or photo.get('digest') != photo['sha256']
               or not photo.get('thumb_id') or not photo.get('thumb_digest')
               for index, photo in enumerate(self.images)):
            raise ValidationError('采集图片不完整')
        metadata.pop('garment', None)
        metadata['review_variant'] = variant
        signature = canonical_hash([variant, sources])
        digest = canonical_hash([signature, self.images, self.target, self.requested_garment_id.id])
        if self.manifest and self.manifest != signature:
            raise ValidationError('采集清单已变化')
        now = fields.Datetime.now()
        self.write(dict(state='waiting_cos', color_evidence=False, expected_count=len(sources),
                        observed_metadata=dict(metadata, observed_at=observed_at),
                        cos_manifest_hash=digest, manifest=signature,
                        cos_started_at=now, cos_checks=0, next_check_at=now, message=f'等待 COS 核验 · {len(sources)} 张'))


class DetailLinkWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    @api.model
    def workbench_detail_link_preview(self, url):
        self._authorize()
        try:
            return parse_detail_link(url)
        except ValueError as err:
            raise ValidationError(str(err)) from err

    @api.model
    def workbench_detail_link_submit(self, url, request_key):
        self._authorize()
        return self._detail_submit('bestseller', url, request_key)

    @api.model
    def workbench_garment_collect(self, url, request_key, garment_id=None, expected_version=None):
        self._garment_access(write=True)
        if garment_id is not None or expected_version is not None:
            if any(type(value) is not int or value <= 0 for value in (garment_id, expected_version)):
                raise ValidationError('请指定公司图库记录和当前版本')
        return self._detail_submit('garment', url, request_key, garment_id, expected_version)

    def _garment_stage(self, raw, mime):
        return stage_pair(self, raw, mime)

    def _detail_submit(self, destination, url, request_key, garment_id=None, expected_version=None,
                       *, keyword=None, card=None):
        try:
            target = keyword if destination == 'keyword' else parse_detail_link(url)
            url = collection_url(url, target)
            request_key = str(uuid.UUID(request_key))
        except (ValueError, AttributeError, TypeError) as err:
            raise ValidationError(str(err)) from err
        company = self.env.company
        ui = self.with_context({}, allowed_company_ids=[company.id])
        jobs = ui.env[PREFIX + 'detail.link'].sudo()
        existing = jobs.search([('company_id', '=', company.id), ('request_key', '=', request_key)], limit=1)
        if existing:
            if (existing.url != url or existing.destination != destination or existing.target != target
                    or existing.requested_garment_id.id != (garment_id or False)):
                raise ValidationError('请求标识已被其他链接、图库或重采目标使用')
            return existing.id
        if garment_id:
            garment = ui.env[PREFIX + 'garment'].search([
                ('company_id', '=', company.id), ('id', '=', garment_id)], limit=1)
            if not garment:
                raise ValidationError('公司图库记录不存在')
            garment = ui.sudo()._garment_lock(garment._identity_values())
            if garment.current_version_id.id != expected_version:
                raise ValidationError('公司图库版本已变化，请刷新后重试')
        try:
            with self.env.cr.savepoint():
                name = target['query'] if keyword else target['item']
                prefix = '搜索词采集 · ' if keyword or card else '商品链接采集 · '
                batch = ui.env[PREFIX + 'batch'].create({'name': prefix + name})
                case = ui.create({'name': name, 'batch_id': batch.id, 'collection': True})
                case._set({'collection_list_hidden': True})
                sites = {'shein-us': 'US', 'temu': 'TEMU', 'mercado-libre-mx': 'MLM'}
                snapshot = ui.env[PREFIX + 'snapshot'].create({'case_id': case.id, 'payload': dict(
                    source='keyword_search' if keyword else 'detail_link', source_sku=name, url=url, site_id=sites[target['platform']],
                    target=target, submitted_by=self.env.uid, **({'keyword_card':card} if card else {}))})
                return jobs.create(dict(company_id=company.id, case_id=case.id, snapshot_id=snapshot.id,
                                        request_key=request_key, url=url, target=target, destination=destination,
                                        requested_garment_id=garment_id, garment_id=garment_id,
                                        submitted_by=self.env.uid)).id
        except UniqueViolation as exc:
            if exc.diag.constraint_name != jobs._unique_request.full_name(jobs):
                raise
            raise ConcurrencyError('该请求已同时提交，请重试') from exc

    @api.model
    def workbench_detail_link_jobs(self):
        self._authorize('worker')
        jobs = self._detail_jobs('bestseller')
        return [dict(id=j.id, target=j.target, state=j.state, message=j.message,
                     library_id=j.library_id.id, url=j.url) for j in jobs]

    @api.model
    def workbench_garment_jobs(self):
        self._garment_access()
        jobs = self._detail_jobs('garment')
        return [dict(id=j.id, target=j.target, state=j.state, message=j.message, url=j.url,
                     garment_id=j.garment_id.id,
                     color_name=(j.observed_metadata or {}).get('color_name') or (j.color_evidence or {}).get('selected_name'),
                     thumb_id=int(j.images[0]['thumb_id']) if j.expected_count and j.images else False)
                for j in jobs]

    def _detail_jobs(self, destination, job_id=None):
        domain = [('company_id', '=', self.env.company.id), ('destination', '=', destination)]
        if job_id is not None:
            domain.append(('id', '=', job_id))
        jobs = self.env[PREFIX + 'detail.link'].with_context({}).sudo()
        if destination == 'garment' and job_id is None:
            # Keep every job that can still progress or be retried. Limit only history.
            terminal = ('done', 'cancelled', 'superseded')
            pending = jobs.search(domain + [('state', 'not in', terminal)], order='id desc')
            history = jobs.search(domain + [('state', 'in', terminal)], order='id desc', limit=50)
            return pending | history
        return jobs.search(domain, order='id desc', limit=50)

    @api.model
    def workbench_detail_link_action(self, job_id, action):
        self._authorize()
        return self._detail_action('bestseller', job_id, action)

    @api.model
    def workbench_garment_action(self, job_id, action):
        self._authorize('editor')
        return self._detail_action('garment', job_id, action)

    def _locked_detail_job(self, destination, job_id):
        if type(job_id) is not int or job_id <= 0:
            raise ValidationError('采集任务编号无效')
        job = self._detail_jobs(destination, job_id)
        if not job:
            raise ValidationError('采集任务不存在')
        self.env.cr.execute('SELECT id FROM meli_optimization_detail_link WHERE id=%s FOR UPDATE', [job.id])
        job.invalidate_recordset()
        return job

    def _detail_action(self, destination, job_id, action):
        job = self._locked_detail_job(destination, job_id)
        if action == 'retry' and destination == 'garment' and job.state in ('failed', 'waiting_color') and job.cos_started_at:
            self._garment_retry_cos(job, 'collect')
        elif action == 'retry' and job.state in ('failed','waiting'):
            job._queue_detail_retry()
        elif action=='focus' and job.state=='waiting':
            job.write({'message':'请求打开验证页'})
        elif action=='retry' and job.state in ('queued','running'):
            return True
        elif action == 'cancel' and job.state in ('queued', 'running', 'waiting', 'waiting_cos', 'waiting_color', 'failed'):
            job.write(dict(state='cancelled', message='已取消', next_check_at=False))
        else:
            raise ValidationError('任务状态已变化，请刷新')
        return True
