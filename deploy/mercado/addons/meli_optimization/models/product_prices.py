"""Read-only platform prices, maintained independently of optimization snapshots."""
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime

from odoo import api, fields, models, tools
from odoo.fields import Domain
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.addons.meli_bff import service
from odoo.addons.meli_platform_adapter import transport

from ..domain.storefront_prices import _rate, read_prices


def _retry_delay(headers):
    value = next((v for k, v in headers if k.lower() == 'retry-after'), '1')
    try:
        return max(0, int(value))
    except (ValueError, TypeError):
        try:
            return max(0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


class ProductPrice(models.Model):
    _name = 'meli.optimization.product.price'
    _description = 'Observed marketplace product price'

    company_id = fields.Many2one('res.company', required=True, index=True)
    shop_id = fields.Many2one('meli.independent.store', required=True, ondelete='cascade')
    seller_id = fields.Char(required=True)
    site = fields.Char(required=True)
    item_id = fields.Char(required=True)
    kind = fields.Selection([('listing', 'Listing'), ('buyer', 'Buyer')], required=True)
    scope = fields.Char(required=True)
    evidence = fields.Json()
    success_at = fields.Datetime()
    attempt_at = fields.Datetime()
    reason = fields.Char()

    _unique_observation = models.Constraint(
        'UNIQUE(company_id,shop_id,seller_id,site,item_id,kind,scope)', 'Price observation already exists.')

    def _summary(self):
        self.ensure_one()
        return dict(self.evidence or {}, scope=self.scope, success_at=fields.Datetime.to_string(self.success_at),
                    attempt_at=fields.Datetime.to_string(self.attempt_at), reason=self.reason or None)

    def _observe(self, shop, item, kind, observed, evidence):
        # The unique index serializes the first insert as well as subsequent updates.
        # A serialization failure is retried by Odoo's transaction wrapper.
        self.env.cr.execute("""
            INSERT INTO meli_optimization_product_price (company_id, shop_id, seller_id, site, item_id, kind, scope)
            VALUES (%s,%s,%s,%s,%s,%s,'item')
            ON CONFLICT (company_id, shop_id, seller_id, site, item_id, kind, scope)
            DO UPDATE SET kind = EXCLUDED.kind RETURNING id
        """, (shop.company_id.id, shop.id, shop.marketplace_seller_id, shop.site, item, kind))
        row = self.sudo().browse(self.env.cr.fetchone()[0])
        row.invalidate_recordset()
        values = {}
        if evidence.get('amount') is not None and (not row.success_at or observed > row.success_at):
            values.update(success_at=observed, evidence={k: evidence.get(k) for k in (
                'amount', 'currency', 'mxn', 'source', 'fx_rate', 'fx_at')})
        if not row.attempt_at or observed > row.attempt_at:
            values.update(attempt_at=observed, reason=evidence.get('reason'))
        if values:
            row.write(values)
            row.flush_recordset()
        return row._summary()


class PriceWorkbench(models.Model):
    _inherit = 'meli.optimization.case'

    def _price_binding(self, case, payload, *, sync=False, page_shops=None):
        if case.collection or not isinstance(payload, dict) or payload.get('site_id') != 'MLM':
            raise ValidationError('仅支持墨西哥站商品')
        item = case.variant_item_id or payload.get('item_id') or payload.get('id')
        if not isinstance(item, str) or not re.fullmatch(r'MLM[0-9]+', item) or any(
                payload.get(k) not in (None, False, item) for k in ('item_id', 'id')):
            raise ValidationError('商品身份不匹配')
        shop = case.shop_id
        if page_shops is not None:
            # Explicit bindings never fall back to a visible namesake.
            if not shop and not isinstance(payload.get('shop'), str):
                raise ValidationError('无法唯一确定店铺')
            key = shop.id if shop else (case.company_id.id, payload['shop'])
            shop = page_shops.get(key, self.env['meli.independent.store'])
        elif not shop:
            shop = self.env['meli.independent.store'].search([
                ('company_id', '=', case.company_id.id), ('name', '=', payload.get('shop')), ('site', '=', 'MLM')], limit=2)
        if len(shop) != 1:
            raise ValidationError('无法唯一确定店铺')
        if page_shops is None:
            shop.check_access('read')
        if (shop.company_id != case.company_id or shop.site != 'MLM'
                or (payload.get('shop') and payload['shop'] != shop.name)
                or payload.get('shop_id', shop.id) != shop.id
                or payload.get('company_id', case.company_id.id) != case.company_id.id
                or (payload.get('seller_id') and str(payload['seller_id']) != shop.marketplace_seller_id)):
            raise ValidationError('店铺或卖家身份不匹配')
        if sync:
            self._screen_shop(shop.id)
        return shop, item

    def _page_bindings(self, cases, payloads):
        """Resolve explicit and legacy shop references under the caller's record rules."""
        stores = self.env['meli.independent.store']
        if not cases or not stores.has_access('read'):
            return {}
        cases.fetch(['company_id', 'shop_id', 'variant_item_id', 'collection'])
        names = {(c.company_id.id, payloads[c.id].get('shop')) for c in cases
                 if not c.shop_id and isinstance(payloads[c.id].get('shop'), str)}
        domain = Domain.OR([[('id', 'in', cases.mapped('shop_id').ids)]] + [
            [('company_id', '=', company), ('name', '=', name)] for company, name in names])
        shops = stores.search_fetch(domain & Domain('site', '=', 'MLM'),
                                    ['company_id', 'name', 'site', 'marketplace_seller_id'])
        lookup = {shop.id: shop for shop in shops}
        lookup.update(shops.grouped(lambda shop: (shop.company_id.id, shop.name)))
        result = {}
        for case in cases:
            try:
                result[case.id] = self._price_binding(case, payloads[case.id], page_shops=lookup)
            except (ValidationError, AccessError):
                continue
        return result

    def _page_prices(self, bindings):
        if not bindings:
            return {}

        def identity(shop, item):
            return (shop.company_id.id, shop.id, shop.site, shop.marketplace_seller_id, item)

        keys = {cid: identity(shop, item) for cid, (shop, item) in bindings.items()}
        columns = ['company_id', 'shop_id', 'site', 'seller_id', 'item_id']
        domain = Domain.OR([[(field, '=', value) for field, value in zip(columns, key)]
                            for key in set(keys.values())])
        rows = self.env['meli.optimization.product.price'].sudo().search_fetch(
            domain & Domain('scope', '=', 'item'),
            columns + ['kind', 'scope', 'evidence', 'success_at', 'attempt_at', 'reason'])
        prices = {}
        for row in rows:
            key = (row.company_id.id, row.shop_id.id, row.site, row.seller_id, row.item_id)
            prices.setdefault(key, {})[row.kind] = row._summary()
        return {cid: {'listing': {}, 'buyer': {}, **prices.get(key, {})} for cid, key in keys.items()}

    def _local_product_prices(self, case, payload):
        summary = dict(listing={}, buyer={})
        try:
            shop, item = self._price_binding(case, payload)
        except (AccessError, ValidationError):
            return summary
        for row in self.env['meli.optimization.product.price'].sudo().search([
                ('company_id', '=', case.company_id.id), ('shop_id', '=', shop.id),
                ('site', '=', shop.site), ('seller_id', '=', shop.marketplace_seller_id),
                ('item_id', '=', item), ('scope', '=', 'item')]):
            summary[row.kind] = row._summary()
        return summary

    def _price_get(self, shop, path, params=None):
        try:
            token = shop._token()
        except UserError:
            raise service.BffError(401, 'Authorization required') from None
        for attempt in range(2):
            response = transport.send('GET', path, query=params or (), token=token, timeout=10)
            if 200 <= response.status < 300:
                return response.json()
            response.close()
            if not attempt and response.status == 429:
                delay = _retry_delay(response.headers)
                if delay is not None and delay <= 2:
                    time.sleep(delay)
                    continue
            raise service.BffError(response.status, 'Platform price read failed')

    def _fetch_product_prices(self, shop, item, fx_cache):
        def get(path, params=None):
            return self._price_get(shop, path, params)
        return read_prices(get, item, shop.marketplace_seller_id, fx_cache)

    def _price_groups(self, case_ids):
        self._authorize('editor')
        if not isinstance(case_ids, list) or len(case_ids) > 40 or any(type(i) is not int or i <= 0 for i in case_ids):
            raise ValidationError('请选择当前页商品')
        ids = list(dict.fromkeys(case_ids))
        if len(ids) > 20:
            raise ValidationError('每次最多同步 20 条记录')
        groups = {}
        results = []
        for case_id in ids:
            case = self._wb_case(case_id, edit=True)
            case.check_access('write')
            try:
                shop, item = self._price_binding(case, self._wb_snapshot(case).payload, sync=True)
            except (AccessError, service.BffError):
                reason = '当前用户无权读取该店铺'
            except ValidationError as exc:
                reason = str(exc)
            else:
                groups.setdefault((shop, item), []).append(case_id)
                continue
            results.append(dict(case_ids=[case_id], status='failed', reason=reason,
                                prices=dict(listing={}, buyer={})))
        return groups, results

    @api.model
    def workbench_prepare_price_sync(self, case_ids):
        groups, results = self._price_groups(case_ids)
        token = False
        if groups:
            shop, _ = next(iter(groups))
            rate, observed_at = _rate(lambda path, params: self._price_get(shop, path, params), {})
            # Clients relay this same observation across short, independent transactions.
            # Include even failed FX reads so one page cannot mix different observations.
            payload = dict(user=self.env.uid, groups=list(groups.values()),
                           rate=str(rate) if rate is not None else None, at=observed_at)
            token = tools.hash_sign(self.sudo().env, 'meli.optimization.price.fx', payload,
                                    expiration=timedelta(minutes=30))
        return dict(groups=list(groups.values()), results=results, fx_token=token)

    @api.model
    def workbench_sync_product_prices(self, case_ids, fx_token=None):
        groups, results = self._price_groups(case_ids)
        if len(groups) > 1:
            raise ValidationError('请先按商品准备本页同步')
        fx_cache = {}
        if fx_token is not None:
            payload = None
            if isinstance(fx_token, str) and len(fx_token) <= 4096:
                try:
                    payload = tools.verify_hash_signed(self.sudo().env, 'meli.optimization.price.fx', fx_token)
                except ValueError:
                    pass
            if not payload or payload['user'] != self.env.uid or case_ids not in payload['groups']:
                raise ValidationError('本页价格同步已失效，请重新同步')
            fx_cache['USD/MXN'] = (Decimal(payload['rate']) if payload['rate'] else None, payload['at'])
        model = self.env['meli.optimization.product.price']
        for (shop, item), case_group in sorted(groups.items(), key=lambda entry: (entry[0][0].id, entry[0][1])):
            observed = datetime.now(timezone.utc).replace(tzinfo=None)
            evidence = self._fetch_product_prices(shop, item, fx_cache)
            prices = {kind: model._observe(shop, item, kind, observed, value) for kind, value in evidence.items()}
            complete = all(value.get('mxn') is not None and not value.get('reason') for value in evidence.values())
            partial = any(value.get('amount') is not None for value in evidence.values())
            results.append(dict(case_ids=case_group, status='success' if complete else 'partial' if partial else 'failed',
                                prices=prices))
        return dict(results=results)
