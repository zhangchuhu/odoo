"""Company garment gallery. Only verified batches reach the version writer."""
from psycopg2.errors import UniqueViolation

from odoo import api, fields, models
from odoo.exceptions import AccessError, ConcurrencyError, ValidationError

from . import optimization
from .optimization import PREFIX, ExactJson
from ..domain import canonical_hash


class Garment(models.Model):
    _name = PREFIX + 'garment'
    _inherit = PREFIX + 'protected'
    _description = 'Company garment colour'
    _internal_only = True
    _order = 'changed_at desc, id desc'
    _rec_name = 'item_key'

    platform = fields.Char(required=True)
    item_key = fields.Char(required=True)
    color_key = fields.Char(required=True)
    color_name = fields.Char(required=True)
    sku = fields.Char()
    url = fields.Char(required=True)
    title = fields.Char()
    listed_on = fields.Date()
    metadata = ExactJson()
    search_text = fields.Text()
    upload_case_id = fields.Many2one(PREFIX + 'case', required=True, ondelete='restrict')
    current_version_id = fields.Many2one(PREFIX + 'garment.version', ondelete='restrict')
    last_collect_id = fields.Many2one(PREFIX + 'detail.link', ondelete='restrict')
    changed_at = fields.Datetime(required=True, default=fields.Datetime.now)

    _identity = models.Constraint('UNIQUE(company_id, platform, item_key, color_key)', '该采集记录已入库')
    _changed_idx = models.Index('(company_id, changed_at DESC, id DESC)')
    _listed_idx = models.Index('(company_id, platform, listed_on)')

    def _identity_values(self):
        self.ensure_one()
        return dict(platform=self.platform, item_key=self.item_key, color_key=self.color_key)


class GarmentVersion(models.Model):
    _name = PREFIX + 'garment.version'
    _inherit = PREFIX + 'protected'
    _description = 'Immutable garment version'
    _internal_only = True

    garment_id = fields.Many2one(PREFIX + 'garment', required=True, ondelete='restrict', index=True)
    previous_id = fields.Many2one(PREFIX + 'garment.version', ondelete='restrict')
    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    operation = fields.Selection([(s, s) for s in ('collect', 'upload', 'remove')], required=True)
    job_id = fields.Many2one(PREFIX + 'detail.link', ondelete='restrict')
    metadata = ExactJson()
    line_ids = fields.One2many(PREFIX + 'garment.line', 'version_id')
    _job = models.Constraint('UNIQUE(job_id)', '采集任务已入库')


class GarmentLine(models.Model):
    _name = PREFIX + 'garment.line'
    _inherit = PREFIX + 'protected'
    _description = 'Immutable garment image reference'
    _internal_only = True
    _order = 'position, id'

    version_id = fields.Many2one(PREFIX + 'garment.version', required=True, ondelete='restrict')
    position = fields.Integer(required=True)
    origin = fields.Selection([('collect', 'collect'), ('upload', 'upload')], required=True)
    artifact_id = fields.Many2one(PREFIX + 'artifact', required=True, ondelete='restrict')
    digest = fields.Char(required=True)
    thumb_id = fields.Many2one(PREFIX + 'artifact', required=True, ondelete='restrict')
    thumb_digest = fields.Char(required=True)
    job_id = fields.Many2one(PREFIX + 'detail.link', ondelete='restrict')
    uploader_id = fields.Many2one('res.users', ondelete='restrict')
    upload_seq = fields.Integer()
    _position = models.Constraint('UNIQUE(version_id, position)', '版本内图片顺序重复')
    _digest = models.Constraint('UNIQUE(version_id, digest)', '版本内图片内容重复')

    def _image_values(self):
        return dict(origin=self.origin, artifact_id=self.artifact_id.id, digest=self.digest,
                    thumb_id=self.thumb_id.id, thumb_digest=self.thumb_digest, job_id=self.job_id.id,
                    uploader_id=self.uploader_id.id, upload_seq=self.upload_seq)


def _positive(value):
    return type(value) is int and value > 0


def _keys(identity):
    keys = {key: identity.get(key) for key in ('platform', 'item_key', 'color_key')}
    if not all(isinstance(value, str) and value.strip() for value in keys.values()):
        raise ValidationError('缺少商品或记录标识')
    return keys


def _collected_fields(identity, job, metadata):
    selected = metadata.get('garment') or identity
    color = selected.get('color_name') or metadata.get('color_name')
    if not isinstance(color, str) or not color.strip():
        color = '未知'
    sku = selected.get('sku') or metadata.get('sku')
    title = metadata.get('title')
    listed = metadata.get('listed_on') or metadata.get('listed_at') or metadata.get('listing_date')
    try:
        date = fields.Date.to_date(str(listed)[:10]) if listed else False
    except ValueError:
        date = False
    search = (identity['item_key'], sku, title, job.url, color, metadata.get('visual_features'))
    return dict(color_name=color, sku=sku or False, url=job.url, title=title or False,
                listed_on=date, metadata=metadata, last_collect_id=job.id,
                search_text='\n'.join(str(value) for value in search if value))


def _checked_images(case, images, operation, actor_id, job_id):
    """Copy only line fields, never defaults or extra receipt fields."""
    pairs = []
    for image in images:
        if (image.get('origin', operation) != operation or not _positive(image.get('artifact_id'))
                or not _positive(image.get('thumb_id'))):
            raise ValidationError('图片来源或编号无效')
        pair = dict(origin=operation, artifact_id=image['artifact_id'], digest=image.get('digest'),
                    thumb_id=image['thumb_id'], thumb_digest=image.get('thumb_digest'))
        if operation == 'collect':
            if image.get('job_id', job_id) != job_id:
                raise ValidationError('图片采集任务不匹配')
            pair['job_id'] = job_id
        else:
            if image.get('uploader_id') != actor_id or not _positive(image.get('upload_seq')):
                raise ValidationError('图片上传者或顺序无效')
            pair.update(uploader_id=actor_id, upload_seq=image['upload_seq'])
        pairs.append(pair)

    ids = [pair[key] for pair in pairs for key in ('artifact_id', 'thumb_id')]
    artifacts = case.env[PREFIX + 'artifact'].search_fetch(
        [('case_id', '=', case.id), ('company_id', '=', case.env.company.id), ('id', 'in', ids)], ['digest'])
    digests = {record.id: record.digest for record in artifacts}
    if any(not pair[key] or digests.get(pair[ref]) != pair[key] for pair in pairs
           for ref, key in (('artifact_id', 'digest'), ('thumb_id', 'thumb_digest'))):
        raise ValidationError('图片归属或摘要不匹配')
    return pairs


def _merge(previous, operation, images):
    if operation == 'remove':
        ids = [image.get('line_id') for image in images]
        if (not all(map(_positive, ids)) or len(set(ids)) != len(ids)
                or not set(ids).issubset(previous.ids)):
            raise ValidationError('请选择当前版本的图片')
        return [line._image_values() for line in previous if line.id not in ids]

    manual = {line.digest: line._image_values() for line in previous if line.origin == 'upload'}
    if operation == 'upload':
        before = len(manual)
        for image in images:
            manual.setdefault(image['digest'], image)
        if len(manual) == before:
            return None
        images = [line._image_values() for line in previous if line.origin == 'collect']
    collected = {}
    for image in images:
        if image['digest'] not in manual:
            collected.setdefault(image['digest'], image)
    return list(collected.values()) + sorted(manual.values(), key=lambda image: image['upload_seq'])


class GarmentWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    @api.model
    def _garment_access(self, write=False):
        self._authorize('editor' if write else 'worker')
        company = self.env.company
        if not write:
            return
        if (company.id != 1 or self.env['ir.config_parameter'].sudo().get_param('garment.enabled', '0') != '1'
                or optimization._image_mode(self.env.cr) != 'cos_direct'):
            raise AccessError('当前公司尚未开放公司图库写入')
        self.env.cr.execute("""SELECT to_regclass('mercado_cos_link'), to_regclass('mercado_cos_object'),
                                      to_regclass('mercado_cos_queue')""")
        if not all(self.env.cr.fetchone()):
            raise AccessError('公司图库图片存储尚未就绪')

    @api.model
    def _garment_lock(self, identity):
        """Lock the business key before the row, including the first insertion."""
        company_id = self.env.company.id
        keys = _keys(identity)
        lock = canonical_hash(['garment', company_id, keys])
        self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', [lock])
        domain = [('company_id', '=', company_id)] + [(key, '=', value) for key, value in keys.items()]
        record = self.env[PREFIX + 'garment'].search(domain, limit=1)
        if record:
            record._lock()
        return record

    @api.model
    def _garment_create(self, identity, values):
        company_id = self.env.company.id
        garments = self.env[PREFIX + 'garment']
        name = '公司图库 · ' + identity['item_key']
        try:
            with self.env.cr.savepoint():
                batch = self.env[PREFIX + 'batch']._append(dict(name=name, company_id=company_id))
                case = self._append(dict(name=name, batch_id=batch.id, company_id=company_id,
                                         collection=True, collection_list_hidden=True))
                return garments._append(dict(_keys(identity), **values, company_id=company_id,
                                             upload_case_id=case.id))
        except UniqueViolation as exc:
            # The winner committed after our REPEATABLE READ snapshot began.
            # Only a fresh transaction can see its record and merge correctly.
            if exc.diag.constraint_name != garments._identity.full_name(garments):
                raise
            raise ConcurrencyError('公司图库已被同时创建，请重试') from exc

    @api.model
    def _garment_apply(self, identity, operation, images, actor_id, *, expected_version=None,
                       job_id=None, metadata=None):
        """Commit verified images. Pending jobs may finish after the submission gate closes."""
        self._authorize('editor')
        company_id = self.env.company.id
        if company_id != 1:
            raise AccessError('当前公司不支持公司图库写入')
        if (operation not in ('collect', 'upload', 'remove') or not _positive(actor_id) or not images
                or (operation == 'collect' and not _positive(job_id))
                or (operation != 'collect' and job_id is not None)):
            raise ValidationError('公司图库操作或图片清单无效')
        ui = self.with_context({}, allowed_company_ids=[company_id]).sudo()
        garment = ui._garment_lock(identity)
        current = garment.current_version_id
        if ((expected_version is not None or operation == 'remove')
                and (not _positive(expected_version) or expected_version != current.id)):
            raise ValidationError('公司图库版本已变化，请刷新后重试')
        values = {}
        if operation == 'collect':
            job = ui.env[PREFIX + 'detail.link'].browse(job_id).exists()
            if not job or job.company_id.id != company_id or job.case_id.company_id != job.company_id:
                raise ValidationError('采集任务归属无效')
            if garment.last_collect_id.id >= job_id:
                return current.id
            values = _collected_fields(identity, job, metadata or {})
            images = _checked_images(job.case_id, images, operation, actor_id, job_id)
            if not garment:
                garment = ui._garment_create(identity, values)
        elif not garment:
            raise ValidationError('请先完成链接采集')
        elif operation == 'upload':
            images = _checked_images(garment.upload_case_id, images, operation, actor_id, job_id)

        lines = _merge(current.line_ids, operation, images)
        if lines is None:
            return current.id
        version = ui.env[PREFIX + 'garment.version']._append(dict(
            company_id=company_id, garment_id=garment.id, previous_id=current.id,
            actor_id=actor_id, operation=operation, job_id=job_id or False, metadata=metadata or {}))
        if lines:
            ui.env[PREFIX + 'garment.line']._append([
                dict(line, version_id=version.id, company_id=company_id, position=index)
                for index, line in enumerate(lines, 1)])
        garment._set(dict(values, current_version_id=version.id, changed_at=fields.Datetime.now()))
        return version.id
