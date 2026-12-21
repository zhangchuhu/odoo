"""Local item-scoped snapshots for explicit platform reads."""
import json
import re
from datetime import date, datetime, timezone

from ..domain.activity_ads import classify_promotions, promotion_page, seven_day_range, summarize_ads
from ..domain.screening import SITE_ZONES
from .effect_sources import SourceIssue, read_item_ad_groups, read_item_daily_ads

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.meli_bff import service


class ActivitySnapshot(models.Model):
    _name = 'meli.optimization.activity.snapshot'
    _description = 'Internal item activity snapshot'

    cache_key = fields.Char(required=True, index=True)
    payload = fields.Json(required=True)
    ownership_denied = fields.Boolean()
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

    def _activity_lock_snapshot(self, key):
        # PostgreSQL raises 40001 when another transaction created or updated this
        # key after our snapshot. Odoo retries the entire RPC with a fresh snapshot.
        self.env.cr.execute("""
            INSERT INTO meli_optimization_activity_snapshot (cache_key, payload)
            VALUES (%s, '{}'::jsonb)
            ON CONFLICT (cache_key) DO UPDATE SET cache_key = EXCLUDED.cache_key
            RETURNING id
        """, (key,))
        return self.env['meli.optimization.activity.snapshot'].sudo().browse(self.env.cr.fetchone()[0])

    def _activity_denied(self, entry):
        return dict(status='error', reason='ownership_denied', scope='scope_unknown',
                    data={}, observed_at=False, updated_at=fields.Datetime.to_string(entry.write_date),
                    complete=False)

    def _activity_safe_snapshot(self, section, snapshot):
        data = snapshot.get('data') or {}
        if section == 'promotions' and data and data.get('format_version') == 2:
            rows = [row for group in ('enrolled', 'eligible', 'unknown') for row in data.get(group, [])]
            return dict(snapshot, data=dict(data, **classify_promotions(rows)))
        if section == 'promotions' and data:
            rows = [dict(row, scope='scope_unknown')
                    for group in ('enrolled', 'eligible', 'unknown') for row in data.get(group, [])]
            return dict(snapshot, data=classify_promotions(rows))
        return snapshot

    @api.model
    def workbench_activity_ads_get(self, case_id, section):
        _, _, key = self._activity_binding(case_id, section)
        owner = self._activity_previous(key.rsplit('/', 1)[0])
        if owner.ownership_denied:
            return self._activity_denied(owner)
        entry = self._activity_previous(key)
        if entry.ownership_denied:
            return self._activity_denied(entry)
        snapshot = entry.payload or dict(
            status='never_loaded', scope='scope_unknown', observed_at=False, updated_at=False,
            complete=False, data={}, reason=False)

        operations = []
        try:
            self._wb_case(case_id, edit=True).check_access('write')
        except AccessError:
            pass
        else:
            operations = [dict(operation_id=row.id, target=row.target, state=row.state)
                          for row in self.env['meli.optimization.activity.operation'].sudo().search(
                              [('case_id', '=', case_id), ('binding', '=', key)], order='id desc')]
        return dict(self._activity_safe_snapshot(section, snapshot), operations=operations)

    def _activity_verify_item(self, shop, item_id):
        response = service.marketplace_item_read(self.env, shop, item_id)
        try:
            if not 200 <= response.status < 300:
                raise service.BffError(response.status, 'Platform item read failed')
        finally:
            response.close()

    def _activity_ads_fetch(self, shop, item_id, section):
        if section == 'promotions':
            return self._activity_promotions(shop, item_id)
        zone = SITE_ZONES.get(shop.site)
        if not zone:
            return dict(status='error', reason='site_timezone_unknown')
        try:
            groups = read_item_ad_groups(shop, item_id)
        except SourceIssue as exc:
            return dict(status='partial' if exc.code == 'pagination_incomplete' else 'error',
                        reason=exc.code, scope='scope_unknown', data={})
        dates = seven_day_range(datetime.now(timezone.utc), zone)
        data = dict(timezone=zone, date_from=dates[0], date_to=dates[-1], groups=[
            {key: group[key] for key in ('id', 'name', 'status', 'ad_group_type', 'ad_group_external_id')
             if key in group} for group in groups])
        if not groups:
            return dict(status='empty', reason='no_verified_ad_group', scope='item', data=data)
        days = []
        for day in dates:
            failure = None
            try:
                _, values = read_item_daily_ads(shop, item_id, date.fromisoformat(day), groups=groups)
            except (KeyError, TypeError, ValueError, AttributeError):
                values = {'reason': 'invalid_source_response'}
            except service.BffError as exc:
                failure = 'authorization_required' if exc.status in (401, 403) else f'http_{exc.status}'
            except OSError:
                failure = 'platform_read_failed'
            except SourceIssue as exc:
                if exc.code.startswith('http_') or exc.code == 'authorization_required':
                    failure = exc.code
                else:
                    values = {'reason': exc.code}
            if failure:
                days.append(dict(date=day, reason=failure))
                days.extend(dict(date=remaining, reason='not_fetched') for remaining in dates[len(days):])
                return dict(status='error', reason=failure, diagnostics=dict(days=days, timezone=zone))
            days.append(dict(values, date=day))
        summary = summarize_ads(days)
        verified = any('group_id' in row for row in days)
        reason = next((row['reason'] for row in days if 'reason' in row), summary['reason'])
        return dict(status='ok' if summary['complete'] else 'partial',
                    scope='item' if verified else 'scope_unknown',
                    reason=False if summary['complete'] else reason,
                    data=dict(data, days=days, summary=summary))

    def _activity_promotions(self, shop, item_id):
        rows = []
        reasons = []
        received = False
        for source in ('item', 'seller'):
            try:
                page, complete = self._activity_promotion_page(shop, item_id, source)
            except service.BffError as exc:
                reasons.append({401: 'authorization_unavailable', 403: 'authorization_unavailable',
                                404: 'resource_unconfirmed', 429: 'rate_limited'}.get(exc.status, 'platform_read_failed'))
                if exc.status in (401, 403, 429):
                    if not rows:
                        return dict(status='error', reason=reasons[-1])
                    break
                continue
            except (OSError, ValueError):
                reasons.append('platform_read_failed')
                continue
            received = True
            if not complete:
                reasons.append('pagination_incomplete')
            for row in page:
                if (not isinstance(row, dict)
                        or ('item_id' in row and row['item_id'] != item_id)
                        or ('site_id' in row and row['site_id'] != shop.site)
                        or ('seller_id' in row and str(row['seller_id']) != shop.marketplace_seller_id)):
                    reasons.append('identity_unverified')
                    continue
                keys = ('id', 'item_id', 'promotion_id', 'offer_id', 'name', 'type', 'status',
                        'start_date', 'finish_date', 'deadline_date')
                clean = {k: row[k] for k in keys if isinstance(row.get(k), (str, int))}
                if isinstance(row.get('status'), dict) and isinstance(row['status'].get('id'), str):
                    clean['status'] = {'id': row['status'].get('id')}
                bound = source == 'item' and row.get('item_id') == item_id
                price_fields = ('price', 'original_price', 'suggested_discounted_price')
                for field in price_fields if bound and row.get('type') in ('SELLER_CAMPAIGN', 'PRICE_DISCOUNT') else ():
                    value = row.get(field)
                    if type(value) in (int, float) and 0 <= value < float('inf'):
                        clean[field] = value
                for field in ('variation_id', 'variation_ids'):
                    value = row.get(field)
                    identifiers = value if isinstance(value, list) else [value]
                    if identifiers and all(type(v) in (str, int) and str(v).strip() for v in identifiers):
                        clean[field] = value
                currency = row.get('currency_id')
                if bound and isinstance(currency, str) and re.fullmatch('[A-Z]{3}', currency):
                    clean['currency_id'] = currency
                    price, original = clean.get('price'), clean.get('original_price')
                    if price is not None and original and 0 < price <= original:
                        clean['discount_percentage'] = round(100 * (1 - price / original), 2)
                if clean.get('price') == 0 and clean.get('status') in ('candidate', {'id': 'candidate'}):
                    clean.pop('price')
                from .live_promotions import applicable, target_of
                scoped = bound and applicable(row) and bool(target_of(row))
                target = target_of(row) if scoped else None
                rows.append(dict(clean, source=source if bound or source == 'seller' else 'unverified',
                                 scope='item' if scoped else 'scope_unknown',
                                 action_target=target))
        item_keys = {(r.get('type'), r.get('promotion_id')) for r in rows
                     if r['source'] == 'item' and r.get('promotion_id')}
        rows = [r for r in rows if r['source'] != 'seller'
                or (r.get('type'), r.get('promotion_id') or r.get('id')) not in item_keys]
        if not received:
            return dict(status='error', reason=reasons[0])
        return dict(status='partial' if reasons else ('ok' if rows else 'empty'),
                    scope='item', data=dict(classify_promotions(rows), format_version=2), reason=next(iter(reasons), False))

    def _activity_promotion_page(self, shop, item_id, source):
        if source == 'item':
            response = service.read_item_resource(self.env, shop, {'item_id': item_id},
                                                  '/marketplace/seller-promotions/items/' + item_id)
        else:
            response = service.read_seller_promotions(self.env, shop)
        try:
            if not 200 <= response.status < 300:
                raise service.BffError(response.status, 'Promotion read failed')
            body = response.stream.read(8 * 1024 * 1024 + 1)
            if len(body) > 8 * 1024 * 1024:
                raise ValueError('response too large')
            payload = json.loads(body)
            rows, complete = promotion_page(payload, item_v2=source == 'item')
            if source == 'item' and isinstance(payload, list):
                for row in rows:
                    row.setdefault('item_id', item_id)
            return rows, complete
        finally:
            response.close()

    @api.model
    def workbench_activity_ads_refresh(self, case_id, section):
        shop, item, key = self._activity_binding(case_id, section)
        owner = self._activity_lock_snapshot(key.rsplit('/', 1)[0])
        entry = self._activity_lock_snapshot(key)
        previous = self._activity_safe_snapshot(section, entry.payload or {})
        verified = False
        try:
            self._activity_verify_item(shop, item)
            verified = True
            if owner.ownership_denied:
                owner.write({'ownership_denied': False})
            result = self._activity_ads_fetch(shop, item, section)
        except service.BffError as exc:
            if exc.status == 403 and not verified:
                owner.write({'ownership_denied': True})
                return self._activity_denied(owner)
            reason = {401: 'authorization_unavailable', 403: 'authorization_unavailable',
                      404: 'resource_unconfirmed', 429: 'rate_limited'}.get(exc.status, 'platform_read_failed')
            result = dict(status='error', reason=reason)
        except AccessError:
            if not verified:
                owner.write({'ownership_denied': True})
                return self._activity_denied(owner)
            result = dict(status='error', reason='authorization_unavailable')
        except (ValidationError, OSError, ValueError):
            result = dict(status='error', reason='platform_read_failed')
        now = fields.Datetime.to_string(fields.Datetime.now())
        if owner.ownership_denied:
            return self._activity_denied(owner)
        if result['status'] == 'error' and entry.ownership_denied:
            return self._activity_denied(entry)
        if result['status'] == 'error':
            result = dict(result, scope=previous.get('scope', 'scope_unknown'),
                          data=previous.get('data', {}), observed_at=previous.get('observed_at', False),
                          updated_at=previous.get('updated_at', False), attempted_at=now)
        else:
            result = dict(result, observed_at=now, updated_at=now)
        result['complete'] = result['status'] in ('ok', 'empty')
        entry.write({'payload': result, 'ownership_denied': False})
        return result
