"""Local item-scoped snapshots for explicit platform reads."""
import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.meli_bff import service


class ActivitySnapshot(models.Model):
    _name = 'meli.optimization.activity.snapshot'
    _description = 'Internal item activity snapshot'

    cache_key = fields.Char(required=True, index=True)
    payload = fields.Json(required=True)
    _unique_scope = models.Constraint('UNIQUE(cache_key)', 'Activity snapshot already exists.')


class ActivityWorkbench(models.Model):
    _inherit = 'meli.optimization.case'

    def _activity_binding(self, case_id, section):
        if section not in ('ads', 'promotions'):
            raise ValidationError('未知分区')
        case = self._wb_case(case_id)
        case.check_access('read')
        payload = self._wb_snapshot(case).payload or {}
        shop = self._gallery_shop(case, payload)
        if shop.company_id != case.company_id or case.company_id not in self.env.companies:
            raise AccessError('店铺公司不匹配')
        item = payload.get('item_id') or payload.get('id')
        if (not isinstance(item, str) or not re.fullmatch(r'[A-Z]{3}[0-9]+', item)
                or item[:3] != shop.site or payload.get('site_id') != shop.site
                or any(payload.get(key) not in (None, False, item) for key in ('id', 'item_id'))
                or payload.get('shop_id', shop.id) != shop.id
                or payload.get('company_id', case.company_id.id) != case.company_id.id
                or (case.variant_item_id and case.variant_item_id != item)
                or (payload.get('seller_id') and str(payload['seller_id']) != shop.marketplace_seller_id)
                or (payload.get('shop') and payload['shop'] != shop.name)):
            raise ValidationError('商品、站点或店铺身份不匹配')
        key = '/'.join(map(str, (case.company_id.id, shop.id, shop.seller_id,
                                 shop.marketplace_seller_id, shop.site, item, section)))
        return shop, item, key

    def _activity_previous(self, key):
        # Only the authorized binding above constructs keys for this internal model.
        return self.env['meli.optimization.activity.snapshot'].sudo().search([('cache_key', '=', key)], limit=1)

    @api.model
    def workbench_activity_ads_get(self, case_id, section):
        _, _, key = self._activity_binding(case_id, section)
        return self._activity_previous(key).payload or dict(
            status='never_loaded', scope='scope_unknown', observed_at=False, updated_at=False,
            complete=False, data={}, reason=False)

    def _activity_verify_item(self, shop, item_id):
        response = service.marketplace_item_read(self.env, shop, item_id)
        try:
            if not 200 <= response.status < 300:
                raise service.BffError(response.status, 'Platform item read failed')
        finally:
            response.close()

    def _activity_ads_fetch(self, shop, item_id, section):
        return dict(status='error', scope='scope_unknown', data={}, reason='source_unavailable')

    @api.model
    def workbench_activity_ads_refresh(self, case_id, section):
        shop, item, key = self._activity_binding(case_id, section)
        self.env.cr.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))', (key,))
        entry = self._activity_previous(key)
        previous = entry.payload or {}
        try:
            self._activity_verify_item(shop, item)
            result = self._activity_ads_fetch(shop, item, section)
        except service.BffError as exc:
            reason = {401: 'authorization_unavailable', 403: 'scope_unknown',
                      404: 'resource_unconfirmed', 429: 'rate_limited'}.get(exc.status, 'platform_read_failed')
            result = dict(status='error', reason=reason)
        except (AccessError, ValidationError, OSError, ValueError):
            result = dict(status='error', reason='platform_read_failed')
        now = fields.Datetime.to_string(fields.Datetime.now())
        if result['status'] == 'error':
            result = dict(status='error', reason=result['reason'], scope='scope_unknown',
                          data=previous.get('data', {}), observed_at=previous.get('observed_at', False))
        else:
            result = dict(result, observed_at=now)
        result.update(updated_at=now, complete=result['status'] in ('ok', 'empty'))
        if entry:
            entry.write({'payload': result})
        else:
            entry.create({'cache_key': key, 'payload': result})
        return result
