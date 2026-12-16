"""Immutable Mango references ordered by the first sync request for each delivery."""
from datetime import datetime, timezone
import math
import os
import re
from urllib.parse import urlsplit

from psycopg2.errors import UniqueViolation
import requests

from odoo import api, fields, models
from odoo.exceptions import AccessError, ConcurrencyError, ValidationError

from .garment_library import _positive
from .optimization import ExactJson, PREFIX


def _identifier(value):
    return isinstance(value, str) and re.fullmatch(r'[\w.-]{1,64}', value)


def _validated_metadata(metadata):
    keys = {'project_id', 'task_id', 'skill_id', 'duration', 'width', 'height', 'sha256',
            'generated_at', 'source', 'sync_order'}
    if (not isinstance(metadata, dict) or metadata.keys() != keys
            or not all(_identifier(metadata[k]) for k in ('project_id', 'task_id', 'skill_id'))
            or not all(_positive(metadata[k]) for k in ('width', 'height'))
            or not _positive(metadata['sync_order']) or metadata['sync_order'] >= 2**63
            or type(metadata['duration']) not in (int, float)
            or not 0 < metadata['duration'] < math.inf
            or not isinstance(metadata['sha256'], str)
            or not re.fullmatch('[0-9a-f]{64}', metadata['sha256'])
            or metadata['source'] not in ('automatic', 'manual')
            or not isinstance(metadata['generated_at'], str)):
        raise ValueError('Invalid delivery metadata')
    # Mango exports use UTC timestamps, including naive database timestamps.
    stamp = metadata['generated_at']
    generated = datetime.fromisoformat(stamp[:-1] + '+00:00' if stamp.endswith('Z') else stamp)
    if generated.tzinfo is None:
        generated = generated.replace(tzinfo=timezone.utc)
    return dict(metadata, generated_at=generated.isoformat())


def _resolve(company_id, delivery_id, download):
    service = os.getenv('MANGO_SERVICE_URL', '').rstrip('/')
    token = os.getenv('MANGO_GALLERY_TOKEN')
    unavailable = '商品视频暂不可用，请稍后重试'
    if not service or not token:
        raise ValidationError(unavailable)
    data = dict(company_id=company_id, delivery_id=delivery_id)
    if download:
        data['download'] = True
    try:
        endpoint = urlsplit(service)
        if not endpoint.hostname or (endpoint.scheme != 'https' and not (
                endpoint.scheme == 'http' and endpoint.hostname in ('127.0.0.1', 'localhost', '::1'))):
            raise ValueError()
        response = requests.post(service + '/api/product-video/resolve', json=data,
                                 headers={'Authorization': 'Bearer ' + token},
                                 timeout=(3, 10), allow_redirects=False)
        if response.status_code != 200:
            raise ValueError()
        result = response.json()
        urls = dict(url=result['url'], cover_url=result.get('cover_url') or '')
        for key, url in urls.items():
            if key == 'cover_url' and not url:
                continue
            parsed = urlsplit(url) if isinstance(url, str) else None
            if not parsed or parsed.scheme != 'https' or not parsed.hostname:
                raise ValueError()
        return urls
    except (requests.RequestException, ValueError, TypeError, KeyError):
        raise ValidationError(unavailable) from None


class GarmentVideo(models.Model):
    _name = PREFIX + 'garment.video'
    _inherit = PREFIX + 'protected'
    _description = 'Mango garment video delivery'
    _internal_only = True
    _order = 'sync_order desc, id desc'
    _rec_name = 'delivery_id'

    connection = fields.Char(required=True)
    delivery_id = fields.Char(required=True)
    garment_id = fields.Many2one(PREFIX + 'garment', required=True, ondelete='restrict')
    version_id = fields.Many2one(PREFIX + 'garment.version', required=True, ondelete='restrict')
    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    metadata = ExactJson(required=True)
    # Odoo Integer is int4. Fixed-width digits preserve microseconds and sort
    # numerically. Rows predating sync_order retain their relative ID order.
    sync_order = fields.Char(required=True, default='0' * 19)

    _delivery = models.Constraint('UNIQUE(connection, company_id, delivery_id)', '重复的 Mango 交付')
    _history = models.Index('(company_id, garment_id, sync_order DESC, id DESC)')


class GarmentVideoWorkbench(models.Model):
    _inherit = PREFIX + 'case'

    @api.model
    def _mango_version(self, garment_id, version_id):
        if not _positive(version_id):
            raise ValidationError('图库版本编号无效')
        garment = self._garment_for_edit(garment_id)
        version = self.env[PREFIX + 'garment.version'].search([
            ('company_id', '=', self.env.company.id), ('garment_id', '=', garment.id),
            ('id', '=', version_id)], limit=1)
        if not version:
            raise ValidationError('公司图库版本不匹配')
        return version

    @api.model
    def _mango_deliver(self, version, delivery_id, metadata):
        self._garment_access(write=True)
        if not _identifier(delivery_id):
            raise ValueError('Invalid delivery id')
        metadata = _validated_metadata(metadata)
        garment = version.garment_id
        # Serialize inserts per garment. IDs break ties for simultaneous requests.
        garment._lock()
        videos = self.env[PREFIX + 'garment.video']
        key = dict(company_id=self.env.company.id, connection='mango', delivery_id=delivery_id)
        previous = videos.search([(k, '=', v) for k, v in key.items()], limit=1)
        if previous:
            if previous.garment_id != garment or previous.version_id != version or previous.metadata != metadata:
                raise ValidationError('交付编号已绑定其他成片')
        else:
            try:
                with self.env.cr.savepoint():
                    videos.sudo()._append(dict(key, garment_id=garment.id, version_id=version.id,
                                               actor_id=self.env.uid, metadata=metadata,
                                               sync_order=f"{metadata['sync_order']:019d}"))
            except UniqueViolation as exc:
                if exc.diag.constraint_name != videos._delivery.full_name(videos):
                    raise
                raise ConcurrencyError('交付已同时提交，请重试') from exc
        return dict(ok=True)

    @api.model
    def _garment_videos(self, garment):
        videos = self.env[PREFIX + 'garment.video'].search([
            ('company_id', '=', self.env.company.id), ('garment_id', '=', garment.id)])
        return [dict(id=v.id, version_id=v.version_id.id, is_default=i == 0,
                     **{k: v.metadata[k] for k in ('generated_at', 'duration', 'width', 'height', 'source')})
                for i, v in enumerate(videos)]

    @api.model
    def workbench_garment_video(self, garment_id, video_id, download=False):
        if not self.workbench_garment_capabilities()['enabled']:
            raise AccessError('公司图库尚未启用')
        garment = self._garment_for_edit(garment_id)
        if not _positive(video_id) or type(download) is not bool:
            raise ValidationError('无效的视频请求')
        video = self.env[PREFIX + 'garment.video'].search([
            ('company_id', '=', self.env.company.id), ('garment_id', '=', garment.id),
            ('id', '=', video_id), ('connection', '=', 'mango')], limit=1)
        if not video:
            raise ValidationError('商品视频不存在')
        return _resolve(self.env.company.id, video.delivery_id, download)
