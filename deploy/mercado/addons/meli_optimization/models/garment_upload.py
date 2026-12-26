"""Per-file staging for company garments. Only the COS verifier publishes uploads."""
import base64
import hashlib
import uuid

from psycopg2.errors import UniqueViolation

from odoo import api, fields, models
from odoo.exceptions import ConcurrencyError, ValidationError

from .garment_library import _positive
from .optimization import MAX_BINARY, PREFIX


class GarmentUpload(models.Model):
    _name = PREFIX + 'garment.upload'
    _inherit = PREFIX + 'protected'
    _description = 'Company garment upload'
    _internal_only = True
    _order = 'id'

    garment_id = fields.Many2one(PREFIX + 'garment', required=True, ondelete='restrict', index=True)
    submitted_version_id = fields.Many2one(PREFIX + 'garment.version', required=True, ondelete='restrict')
    request_key = fields.Char(required=True)
    uploader_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    artifact_id = fields.Many2one(PREFIX + 'artifact', required=True, ondelete='restrict')
    digest = fields.Char(required=True)
    thumb_id = fields.Many2one(PREFIX + 'artifact', required=True, ondelete='restrict')
    thumb_digest = fields.Char(required=True)
    state = fields.Selection([(s, s) for s in ('waiting_cos', 'done', 'failed', 'cancelled')],
                             required=True, default='waiting_cos')
    error_code = fields.Char()
    next_check_at = fields.Datetime(default=fields.Datetime.now)
    cos_started_at = fields.Datetime(default=fields.Datetime.now)
    cos_checks = fields.Integer()
    completed_version_id = fields.Many2one(PREFIX + 'garment.version', ondelete='restrict')

    _unique_request = models.Constraint('UNIQUE(company_id, request_key)', '重复提交')
    _due_idx = models.Index('(state, next_check_at, id)')


def _upload_bytes(data):
    if not isinstance(data, str) or not data:
        raise ValidationError('图片编码无效，请重新选择文件')
    if len(data) > 4 * ((MAX_BINARY + 2) // 3):
        raise ValidationError('单张图片不能超过 8 MiB')
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError as exc:
        raise ValidationError('图片编码无效，请重新选择文件') from exc
    if len(raw) > MAX_BINARY:
        raise ValidationError('单张图片不能超过 8 MiB')
    return raw


class GarmentUploadWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    @api.model
    def _garment_for_edit(self, garment_id):
        if not _positive(garment_id):
            raise ValidationError('公司图库记录编号无效')
        garment = self.env[PREFIX + 'garment'].search([
            ('company_id', '=', self.env.company.id), ('id', '=', garment_id),
            ('upload_case_id.collection_archived', '=', False)], limit=1)
        if not garment:
            raise ValidationError('公司图库记录不存在')
        return garment

    @api.model
    def workbench_garment_upload(self, garment_id, expected_version, request_key, data, mime):
        self._garment_access(write=True)
        company_id = self.env.company.id
        ui = self.with_context({}, allowed_company_ids=[company_id])
        garment = ui._garment_for_edit(garment_id)
        if not _positive(expected_version):
            raise ValidationError('请指定公司图库当前版本')
        try:
            request_key = str(uuid.UUID(request_key))
        except (ValueError, AttributeError, TypeError) as exc:
            raise ValidationError('上传请求标识无效') from exc
        raw = _upload_bytes(data)
        uploads = ui.env[PREFIX + 'garment.upload'].sudo()
        existing = uploads.search([('company_id', '=', company_id), ('request_key', '=', request_key)], limit=1)
        if existing:
            if (existing.garment_id.id != garment_id or existing.artifact_id.mime_type != mime
                    or existing.digest != hashlib.sha256(raw).hexdigest()):
                raise ValidationError('请求标识已被其他图片或图库使用')
            return dict(id=existing.id, state=existing.state)

        garment = ui._garment_lock(garment._identity_values())
        if garment.current_version_id.id != expected_version:
            raise ValidationError('公司图库版本已变化，请刷新后重试')
        try:
            with self.env.cr.savepoint():
                # The shared uploader validates MIME and decodes the image before writing either artifact.
                pair = garment.upload_case_id._garment_stage(raw, mime)
                upload = uploads._append(dict(pair, company_id=company_id, garment_id=garment.id,
                                              submitted_version_id=expected_version, uploader_id=self.env.uid,
                                              request_key=request_key))
        except UniqueViolation as exc:
            if exc.diag.constraint_name != uploads._unique_request.full_name(uploads):
                raise
            raise ConcurrencyError('该请求已同时提交，请重试') from exc
        except OSError as exc:
            raise ValidationError('图片暂存失败，请重新选择文件后重试') from exc
        return dict(id=upload.id, state=upload.state)

    @api.model
    def workbench_garment_remove(self, garment_id, expected_version, line_ids):
        self._garment_access(write=True)
        garment = self._garment_for_edit(garment_id)
        if not isinstance(line_ids, list) or not line_ids:
            raise ValidationError('请选择当前版本的图片')
        # _garment_apply checks the version and line IDs against the locked current version.
        return self._garment_apply(garment._identity_values(), 'remove',
                                   [dict(line_id=line_id) for line_id in line_ids], self.env.uid,
                                   expected_version=expected_version)

    @api.model
    def workbench_garment_upload_action(self, upload_id, action):
        self._authorize('editor')
        if not _positive(upload_id):
            raise ValidationError('上传编号无效')
        upload = self.env[PREFIX + 'garment.upload'].search([
            ('company_id', '=', self.env.company.id), ('id', '=', upload_id)], limit=1)
        if not upload:
            raise ValidationError('上传记录不存在')
        upload = upload.sudo()
        upload._lock()
        if action == 'cancel' and upload.state in ('waiting_cos', 'failed'):
            upload._set(dict(state='cancelled', next_check_at=False))
        elif action == 'retry' and upload.state == 'failed':
            self._garment_retry_cos(upload, 'upload')
        else:
            raise ValidationError('上传状态已变化，请刷新')
        return True
