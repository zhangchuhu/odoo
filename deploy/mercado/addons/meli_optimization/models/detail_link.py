"""Company-scoped direct gallery jobs. Only the local worker can write checkpoints."""
import uuid
from odoo import api, fields, models
from odoo.exceptions import ValidationError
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
    state = fields.Selection([(s, s) for s in ('queued','running','waiting','failed','done','cancelled')], default='queued', index=True)
    message = fields.Char(default='排队中')
    case_id = fields.Many2one(PREFIX + 'case', required=True)
    snapshot_id = fields.Many2one(PREFIX + 'snapshot', required=True)
    library_id = fields.Many2one(PREFIX + 'library')
    observed_metadata = fields.Json()
    manifest = fields.Char()
    images = fields.Json()
    _unique_request = models.Constraint('UNIQUE(company_id, request_key)', '重复提交')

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
        gallery = dict(schema_version='1', evidence=evidence, observed_at=observed_at,
                       reference_item_id=item, selected_variant=variant, images=photos,
                       gallery_manifest_hash=canonical_hash(photos), completeness_status='complete')
        validate_gallery(gallery)
        for photo in photos:
            self.case_id._library_image(self.case_id, photo)
        key = canonical_hash(['detail_link', self.company_id.id, self.target['platform'], item,
                              variant, [photo['sha256'] for photo in photos]])
        library = self.env[PREFIX+'library']
        entry = library.search([('company_id','=',self.company_id.id),('external_key','=',key)], limit=1)
        if not entry:
            candidate = dict(metadata, platform=self.target['platform'], item_id=item, url=self.url, observed_at=observed_at)
            entry = library._append(dict(company_id=self.company_id.id, case_id=self.case_id.id,
                snapshot_id=self.snapshot_id.id, name=item, external_key=key, result_hash=key,
                site_id=source['site_id'], gallery_state='complete',
                payload=dict(gallery, source_snapshot=source, research_candidate=candidate)))
        self.write(dict(state='done', library_id=entry.id, observed_metadata=dict(metadata, observed_at=observed_at), message=f'已入库 · {len(photos)} 张'))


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
        try:
            target = parse_detail_link(url)
            url = collection_url(url, target)
            request_key = str(uuid.UUID(request_key))
        except (ValueError, AttributeError, TypeError) as err:
            raise ValidationError(str(err)) from err
        company = self.env.company
        jobs = self.env[PREFIX+'detail.link'].with_context({}).sudo()
        existing = jobs.search([('company_id','=',company.id),('request_key','=',request_key)], limit=1)
        if existing:
            if existing.url != url:
                raise ValidationError('请求标识已被其他链接使用')
            return existing.id
        batch = self.env[PREFIX+'batch'].create({'name':'商品链接采集 · '+target['item']})
        case = self.create({'name':target['item'], 'batch_id':batch.id, 'collection':True})
        case._set({'collection_list_hidden':True})
        snapshot = self.env[PREFIX+'snapshot'].create({'case_id':case.id,'payload':dict(
            source='detail_link', source_sku=target['item'], url=url, site_id={'shein-us':'US','temu':'TEMU','mercado-libre-mx':'MLM'}[target['platform']],
            target=target, submitted_by=self.env.uid)})
        return jobs.create(dict(company_id=company.id, case_id=case.id, snapshot_id=snapshot.id,
                                request_key=request_key, url=url, target=target)).id

    @api.model
    def workbench_detail_link_jobs(self):
        self._authorize('worker')
        jobs = self.env[PREFIX+'detail.link'].with_context({}).sudo().search([('company_id','=',self.env.company.id)],order='id desc',limit=50)
        return [dict(id=j.id, target=j.target, state=j.state, message=j.message,
                     library_id=j.library_id.id, url=j.url) for j in jobs]

    @api.model
    def workbench_detail_link_action(self, job_id, action):
        self._authorize()
        job = self.env[PREFIX+'detail.link'].sudo().search([('company_id','=',self.env.company.id),('id','=',job_id)])
        if not job:
            raise ValidationError('采集任务不存在')
        self.env.cr.execute('SELECT id FROM meli_optimization_detail_link WHERE id=%s FOR UPDATE', [job.id])
        job.invalidate_recordset()
        if action == 'retry' and job.state in ('failed','waiting'):
            job.write({'state':'queued','message':'等待重试'})
        elif action=='focus' and job.state=='waiting':
            job.write({'message':'请求打开验证页'})
        elif action=='retry' and job.state in ('queued','running'):
            return True
        elif action == 'cancel' and job.state in ('queued','running','waiting','failed'):
            job.write({'state':'cancelled','message':'已取消'})
        else:
            raise ValidationError('任务状态已变化，请刷新')
        return True
