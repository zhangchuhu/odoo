"""Stateless Mango gallery API. Bind the caller before accessing any gallery data."""
import base64
import hmac
import os

from odoo import SUPERUSER_ID, http
from odoo.exceptions import AccessError, ValidationError
from odoo.http import request
from werkzeug.exceptions import BadRequest

from .api import body
from ..domain import media_store
from ..models.garment_library import _positive
from ..models.optimization import PREFIX


def _bind(data):
    actor = data.pop('actor_id')
    company = data.pop('company_id')
    actors = {x.strip() for x in os.getenv('MANGO_GALLERY_ACTORS', '').split(',')}
    if (not _positive(actor) or actor == SUPERUSER_ID or str(actor) not in actors
            or not _positive(company) or company != 1):
        raise AccessError('未绑定的公司或账号')
    request.update_env(user=actor, context={'allowed_company_ids': [company]}, su=False)
    user = request.env.user
    if not user.exists() or not user.active or user._is_public() or company not in user.company_ids.ids:
        raise AccessError('无效的公司或账号')
    ui = request.env[PREFIX + 'case']
    capabilities = ui.workbench_garment_capabilities()
    if not capabilities['enabled']:
        raise AccessError('公司图库尚未启用')
    return ui, capabilities['can_edit']


def _image(version, artifact_id, thumbnail):
    if not _positive(artifact_id) or type(thumbnail) is not bool:
        raise ValueError()
    for line in version.line_ids:
        artifact = line.thumb_id if thumbnail else line.artifact_id
        if artifact.id != artifact_id:
            continue
        if thumbnail and artifact == line.artifact_id:
            break
        digest = line.thumb_digest if thumbnail else line.digest
        artifact.check_access('read')
        if (artifact.company_id != version.company_id or artifact.digest != digest
                or artifact.mime_type not in media_store.TYPES):
            break
        raw = media_store.checked(base64.b64decode(artifact.data or b'', validate=True), digest)
        return request.make_response(raw, headers=[
            ('Content-Type', artifact.mime_type), ('Cache-Control', 'private, no-store'),
            ('X-Content-Type-Options', 'nosniff')])
    raise ValidationError('图片与指定图库版本不匹配')


def _handle(action, data):
    ui, can_edit = _bind(data)
    if action == 'list' and data.keys() <= {'filters', 'page'}:
        page = ui.workbench_garments(data.get('filters', {}), data.get('page', 0))
        return request.make_json_response(dict(page, can_edit=can_edit))

    version = ui._mango_version(data.pop('garment_id'), data.pop('version_id'))
    if action == 'check-delivery' and not data:
        if not can_edit:
            raise AccessError('无编辑权限')
        return request.make_json_response({'ok': True})
    if action == 'detail' and data.keys() <= {'write'}:
        if type(data.get('write', False)) is not bool:
            raise ValueError()
        if data.get('write') and not can_edit:
            raise AccessError('无编辑权限')
        garment = version.garment_id
        if version != garment.current_version_id:
            raise ValidationError('公司图库版本已变化，请刷新后重试')
        detail = ui.workbench_garment_detail(garment.id)
        return request.make_json_response(dict(detail, title=garment.title or '', platform=garment.platform,
                                               item_key=garment.item_key, can_edit=can_edit))
    if action == 'image' and data.keys() == {'artifact_id', 'thumbnail'}:
        return _image(version, **data)
    if action == 'deliver' and data.keys() == {'delivery_id', 'metadata'}:
        return request.make_json_response(ui._mango_deliver(version, **data))
    raise ValueError()


class MangoGallery(http.Controller):
    @http.route('/mango/gallery/<any(list,detail,image,"check-delivery",deliver):action>', type='http',
                auth='public', methods=['POST'], csrf=False, save_session=False)
    def gallery(self, action):
        token = os.getenv('MANGO_GALLERY_TOKEN')
        auth = request.httprequest.headers.get('Authorization', '')
        if not token or not hmac.compare_digest(auth.encode(), ('Bearer ' + token).encode()):
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        try:
            with request.env.cr.savepoint():
                return _handle(action, body())
        except AccessError:
            return request.make_json_response({'error': 'access_denied'}, status=403)
        except ValidationError as exc:
            return request.make_json_response({'error': 'conflict', 'message': str(exc)}, status=409)
        except (BadRequest, KeyError, ValueError):
            return request.make_json_response({'error': 'invalid_request'}, status=400)
