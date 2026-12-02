"""Sales and inventory observations for the optimization list."""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..domain import canonical_hash
from ..domain.effects import aggregate_orders
from ..domain.screening import SITE_ZONES
from .effect_sources import SourceIssue, _dated_orders, _item


def stock_quantity(item, variant):
    variations = item.get('variations')
    if not isinstance(variations, list):
        raise ValueError('平台未返回规格库存')
    members = {str(key) for key in (variant or {}).get('site_variant_ids', [])}
    rows = {str(row['id']): row for row in variations if row.get('id') is not None}
    if len(rows) != len(variations) or not members.issubset(rows) or (variant and rows and not members):
        raise ValueError('当前变体与平台规格无法对应')
    selected = [rows[key] for key in members] if members else variations or [item]
    quantities = [row.get('available_quantity') for row in selected]
    if any(type(q) is not int or q < 0 for q in quantities):
        raise ValueError('平台未返回完整的可售库存')
    return sum(quantities)


def stock_scope(variant):
    members = sorted(str(key) for key in variant.get('site_variant_ids', [])) if variant else 'listing'
    return 'list-stock:' + canonical_hash(members)


class ListMetrics(models.Model):
    _inherit = 'meli.optimization.case'

    def _list_window(self, shop):
        zone = ZoneInfo(SITE_ZONES[shop.site])
        today = datetime.now(zone).date()
        return zone, [today - timedelta(days=i) for i in range(7, 0, -1)]

    def _list_metrics(self, case, payload):
        try:
            shop, item = self._price_binding(case, payload)
        except (ValidationError, AccessError):
            return {}
        _, days = self._list_window(shop)
        scope = stock_scope(payload.get('variant_scope'))
        base = [('company_id', '=', case.company_id.id), ('shop_id', '=', shop.id), ('item_id', '=', item),
                ('policy_version', '=', 2), ('state', '=', 'ok')]
        daily = self.env['meli.optimization.effect.daily'].sudo()
        sales = daily.search(base + [('day', 'in', days), ('source', '=', 'orders'), ('scope', '=', 'listing')])
        stock = daily.search(base + [('scope', '=', scope), ('source', '=', 'stock')], order='day desc', limit=1)
        snapshot_stock = payload.get('available_quantity')
        has_snapshot_stock = type(snapshot_stock) is int and snapshot_stock >= 0
        return dict(units=sum(r.values['units'] for r in sales) if len(sales) == 7 else None,
                    days_read=len(sales), stock=stock.values['stock'] if stock else snapshot_stock if has_snapshot_stock else None,
                    stock_snapshot=not stock and has_snapshot_stock,
                    stock_at=fields.Datetime.to_string(stock.pulled_at) if stock else payload.get('observed_at'),
                    start=str(days[0]), end=str(days[-1]))

    def _save_list_metric(self, shop, item, scope, source, day, values, observed):
        from psycopg2.extras import Json
        self.env.cr.execute("""
            INSERT INTO meli_optimization_effect_daily
                (company_id,shop_id,item_id,day,scope,source,policy_version,state,values,pulled_at)
            VALUES (%s,%s,%s,%s,%s,%s,2,'ok',%s,%s)
            ON CONFLICT (company_id,shop_id,item_id,day,scope,source,policy_version)
            DO UPDATE SET values=EXCLUDED.values,pulled_at=EXCLUDED.pulled_at
            WHERE meli_optimization_effect_daily.pulled_at <= EXCLUDED.pulled_at
        """, (shop.company_id.id, shop.id, item, day, scope, source, Json(values), observed))
        self.env['meli.optimization.effect.daily'].invalidate_model(['values', 'pulled_at'])

    @api.model
    def workbench_prepare_metric_sync(self, case_ids):
        groups, errors = self._price_groups(case_ids)
        shops = {}
        for (shop, item), ids in groups.items():
            shops.setdefault(shop, []).extend(ids)
        jobs = []
        for shop, ids in shops.items():
            _, days = self._list_window(shop)
            jobs.extend(dict(ids=group, source='stock') for (owner, item), group in groups.items() if owner == shop)
            jobs.extend(dict(ids=ids, source='orders', day=str(day)) for day in days)
        return dict(jobs=jobs, failed=sum(len(row['case_ids']) for row in errors))

    @api.model
    def workbench_sync_list_metric(self, case_ids, source, day=None):
        groups, errors = self._price_groups(case_ids)
        shops = {shop for shop, item in groups}
        if errors or len(shops) != 1:
            raise ValidationError('请按同一授权店铺同步')
        shop = shops.pop()
        zone, days = self._list_window(shop)
        try:
            return self._sync_metric_groups(shop, groups, source, day, zone, days)
        except SourceIssue as exc:
            raise ValidationError('平台数据读取失败（%s）' % exc.code) from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise ValidationError('平台订单或库存数据不完整，无法核验') from exc

    def _sync_metric_groups(self, shop, groups, source, day, zone, days):
        observed = datetime.now(timezone.utc).replace(tzinfo=None)
        if source == 'orders' and day in [str(value) for value in days]:
            start = datetime.combine(fields.Date.to_date(day), time.min, zone)
            orders = _dated_orders(shop, start, start + timedelta(days=1))
            for _, item in groups:
                units = aggregate_orders(orders, item, set(), set())['listing'][1]['units']
                self._save_list_metric(shop, item, 'listing', source, day, {'units': units}, observed)
        elif source == 'stock' and len(groups) == 1 and day is None:
            (_, item), ids = next(iter(groups.items()))
            product = _item(shop, item)
            for case in self.browse(ids):
                variant = self._wb_snapshot(case).payload.get('variant_scope')
                stock = stock_quantity(product, variant)
                self._save_list_metric(shop, item, stock_scope(variant), source,
                                       observed.replace(tzinfo=timezone.utc).astimezone(zone).date(),
                                       {'stock': stock}, observed)
        else:
            raise ValidationError('同步指标或日期无效')
        return True
