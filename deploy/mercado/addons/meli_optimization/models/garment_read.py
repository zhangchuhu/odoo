"""Current-company pages and on-demand garment details."""
from datetime import date
import logging
import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import escape_psql

from ..domain.media_store import public_urls
from .optimization import PREFIX


_logger = logging.getLogger(__name__)
_LIMIT = 20


def _domain(company_id, filters):
    if (not isinstance(filters, dict) or filters.keys() - {'query', 'platform', 'dateFrom', 'dateTo'}
            or any(not isinstance(v, str) or '\x00' in v for v in filters.values())):
        raise ValidationError('公司图库筛选条件无效')
    # Each garment owns a dedicated upload case. Archiving that case retires
    # the whole style from the gallery and picker without erasing its versions.
    domain = [('company_id', '=', company_id), ('upload_case_id.collection_archived', '=', False)]
    if query := filters.get('query', '').strip():
        domain.append(('search_text', 'ilike', escape_psql(query)))
    if platform := filters.get('platform'):
        if platform not in ('shein-us', 'shein-mx', 'temu', 'mercado-libre-mx'):
            raise ValidationError('平台无效')
        domain.append(('platform', '=', platform))
    for field, op in (('dateFrom', '>='), ('dateTo', '<=')):
        if value := filters.get(field):
            try:
                parsed = date.fromisoformat(value)
                if parsed.isoformat() != value:
                    raise ValueError
            except ValueError as exc:
                raise ValidationError('请按 YYYY-MM-DD 输入有效日期') from exc
            domain.append(('listed_on', op, parsed))
    if filters.get('dateTo') and filters.get('dateFrom', '') > filters['dateTo']:
        raise ValidationError('起始日期不能晚于截止日期')
    return domain


def _metrics(metadata):
    def value(*keys):
        for key in keys:
            item = metadata.get(key)
            if item is not None and item != '' and type(item) is not bool:
                return item
        return None

    return dict(price=value('price_display', 'price'), currency=value('currency'),
                sales=value('sold_display', 'sales', 'sold_lower_bound'),
                reviews=value('reviews_display', 'review_count', 'reviews'),
                rating=value('rating_display', 'rating'), visual_features=value('visual_features'))


def _thumb(line):
    if not line.thumb_id or line.thumb_id == line.artifact_id:
        _logger.warning('Missing separate thumbnail for %s %s', line._name, line.id)
        return None
    return line.thumb_id.id


def _page_rows(garments):
    if not garments:
        return []
    # Only ORM-authorized page IDs. Exclude the collection manifest and never
    # fetch binary fields. Digests and positions are unique within a version.
    garments.flush_recordset()
    garments.env[PREFIX + 'garment.line'].flush_model()
    garments.env[PREFIX + 'garment.video'].flush_model(['company_id', 'garment_id'])
    garments.env[PREFIX + 'detail.link'].flush_model(['garment_id', 'company_id', 'destination', 'state'])
    cr = garments.env.cr
    cr.execute("""
        SELECT g.id, g.current_version_id AS version_id, g.platform, g.item_key,
               g.color_name, g.sku, g.url, g.title, g.listed_on, g.changed_at,
               g.metadata - 'garment' AS metrics, latest.state,
               (SELECT count(*) FROM meli_optimization_garment_video v
                 WHERE v.company_id = g.company_id AND v.garment_id = g.id) AS video_count,
               images.count, images.manual_count, images.cover_id, images.collect_cover_id
          FROM meli_optimization_garment g
          CROSS JOIN LATERAL (
              SELECT count(*) AS count, count(*) FILTER (WHERE origin = 'upload') AS manual_count,
                     (array_agg(NULLIF(thumb_id, artifact_id) ORDER BY position))[1] AS cover_id,
                     (array_agg(NULLIF(thumb_id, artifact_id) ORDER BY position)
                       FILTER (WHERE origin = 'collect'))[1] AS collect_cover_id
                FROM meli_optimization_garment_line
               WHERE company_id = g.company_id AND version_id = g.current_version_id
          ) images
          LEFT JOIN LATERAL (
              SELECT state FROM meli_optimization_detail_link
               WHERE company_id = g.company_id AND garment_id = g.id AND destination = 'garment'
               ORDER BY id DESC LIMIT 1
          ) latest ON true
         WHERE g.company_id = %s AND g.id IN %s
         ORDER BY g.changed_at DESC, g.id DESC
    """, [garments.env.company.id, tuple(garments.ids)])
    rows = cr.dictfetchall()
    for row in rows:
        if row['count'] and not row['cover_id']:
            _logger.warning('Missing separate cover thumbnail for garment %s', row['id'])
        row.update(_metrics(row.pop('metrics') or {}))
        row['listed_on'] = row['listed_on'].isoformat() if row['listed_on'] else None
        row['changed_at'] = fields.Datetime.to_string(row['changed_at'])
    return rows


class GarmentRead(models.Model):
    _inherit = PREFIX + 'case'

    @api.model
    def workbench_garment_capabilities(self):
        self._garment_access()
        enabled = (self.env.company.id == 1
                   and self.env['ir.config_parameter'].sudo().get_param('garment.enabled', '0') == '1')
        try:
            self._garment_access(write=True)
        except AccessError:
            return dict(enabled=enabled, can_edit=False)
        return dict(enabled=enabled, can_edit=True)

    @api.model
    def workbench_garments(self, filters, page=0):
        self._garment_access()
        if type(page) is not int or page < 0:
            raise ValidationError('页码无效')
        if not isinstance(filters, dict):
            raise ValidationError('公司图库筛选条件无效')
        filters = filters.copy()
        shop = filters.pop('bindingShopId', None)
        item = filters.pop('bindingItemId', '')
        if ((shop is not None and (type(shop) is not int or not 0 < shop <= 2147483647))
                or not isinstance(item, str) or (item and not re.fullmatch('MLM[0-9]{1,20}', item))):
            raise ValidationError('绑定店铺或商品编号无效')
        domain = _domain(self.env.company.id, filters)
        bindings = self._bindings()
        visible = self._visible_bindings()
        if shop or item:
            targets = visible & fields.Domain('shop_id', '=', shop) if shop else visible
            if item:
                targets &= fields.Domain('item_id', '=', item)
            domain.append(('id', 'in', bindings._search(targets).subselect('garment_id')))
        garments = self.env[PREFIX + 'garment']
        total = garments.search_count(domain)
        page = min(page, max(0, (total - 1) // _LIMIT))
        records = garments.search(domain, offset=page * _LIMIT, limit=_LIMIT)
        rows = _page_rows(records)
        counts = bindings._read_group(visible & fields.Domain('garment_id', 'in', records.ids),
                                      ['garment_id'], ['__count'])
        by_garment = {record.id: count for record, count in counts}
        for row in rows:
            row['binding_count'] = by_garment.get(row['id'], 0)
        ids = [row[key] for row in rows for key in ('cover_id', 'collect_cover_id')]
        return dict(rows=rows, total=total, page=page, limit=_LIMIT,
                    media=public_urls(self.env.cr, self.env.company.id, ids, ('300',)))

    @api.model
    def workbench_garment_detail(self, garment_id):
        self._garment_access()
        garment = self._garment_for_edit(garment_id)
        version = garment.current_version_id
        uploads = self.env[PREFIX + 'garment.upload'].search([
            ('company_id', '=', self.env.company.id), ('garment_id', '=', garment.id),
            ('state', 'in', ['waiting_cos', 'failed'])])
        ids = [aid for line in version.line_ids for aid in (line.thumb_id.id, line.artifact_id.id)]
        return dict(id=garment.id, version_id=version.id, color_name=garment.color_name,
                    media=public_urls(self.env.cr, self.env.company.id, ids, ('300', '800')),
                    videos=self._garment_videos(garment),
                    lines=[dict(id=line.id, origin=line.origin, position=line.position, digest=line.digest,
                                artifact_id=line.artifact_id.id, thumb_id=_thumb(line))
                           for line in version.line_ids],
                    uploads=[dict(id=u.id, state=u.state, error_code=u.error_code or None, thumb_id=_thumb(u))
                             for u in uploads])
