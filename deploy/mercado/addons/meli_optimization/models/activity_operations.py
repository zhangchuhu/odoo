"""Case-authorized advertising operations with a durable single-dispatch fence."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError


from ..domain.storefront_prices import _rate
from .ad_migration import AdMigration

REASON = '未取得可迁入的广告计划，请检查店铺授权、广告组范围和计划状态'


class ActivityOperation(models.Model):
    _name = 'meli.optimization.activity.operation'
    _description = 'Internal activity operation'

    case_id = fields.Many2one('meli.optimization.case', required=True, ondelete='restrict')
    binding = fields.Char(required=True)
    target = fields.Char(required=True)
    operator_id = fields.Many2one('res.users', required=True)
    state = fields.Selection([(s, s) for s in (
        'blocked', 'pending_reconcile', 'confirmed', 'rejected', 'not_applied')], required=True)
    preflight_version = fields.Char(required=True)
    offer = fields.Json()
    submitted_offer_hash = fields.Char()
    receipt = fields.Char()
    migration_context = fields.Json()
    dispatch_claimed = fields.Boolean(default=False)
    target_identity = fields.Char(index=True)
    released = fields.Boolean()
    fence = fields.Char(required=True)
    _unique_fence = models.Constraint('UNIQUE(fence)', 'Operation already recorded.')


def digest(parts):
    return hashlib.sha256(json.dumps(parts, separators=(',', ':')).encode()).hexdigest()


class ActivityOperationWorkbench(models.Model):
    _inherit = 'meli.optimization.case'

    def _ad_group_adapter(self):
        return AdMigration()

    def _ad_group_scope(self, case_id):
        shop, item, binding = self._activity_binding(case_id, 'ads')
        self._wb_case(case_id, edit=True).check_access('write')
        return shop, item, binding

    def _operation_scope(self, operation):
        if operation.offer:
            return self._promotion_scope(operation.case_id.id)
        return self._ad_group_scope(operation.case_id.id)

    def _ad_group_candidates(self, adapter, shop, item):
        if adapter is None:
            return []
        try:
            rows = adapter.options(shop, item)
        except Exception:
            return []
        if not isinstance(rows, list):
            return []
        return [row for row in rows if isinstance(row, dict)
                and row.get('seller_id') == shop.marketplace_seller_id
                and row.get('site_id') == shop.site and row.get('item_id') == item
                and re.fullmatch('[1-9][0-9]{0,19}', str(row.get('id', '')))]

    @api.model
    def workbench_ad_group_options(self, case_id):
        shop, item, _ = self._ad_group_scope(case_id)
        rows = self._ad_group_candidates(self._ad_group_adapter(), shop, item)
        options = [dict(id=str(row['id']), name=str(row.get('name') or row['id']), status=row.get('campaign_status'))
                   for row in rows if row.get('scope') == 'item' and row.get('status') == 'eligible'
                   and isinstance(row.get('revision'), str) and row['revision']]
        current = next((row for row in rows if row.get('status') == 'joined'), {})
        return dict(options=options, enabled=bool(options), reason='' if options else REASON,
                    current_campaign_id=current.get('id'), current_campaign_name=current.get('name'),
                    ad_group_id=current.get('ad_group_id'), ad_status=current.get('ad_status'))

    @api.model
    def workbench_ad_group_preflight(self, case_id, group_id):
        shop, item, binding = self._ad_group_scope(case_id)
        if not isinstance(group_id, (str, int)) or not re.fullmatch('[1-9][0-9]{0,19}', str(group_id)):
            raise ValidationError('请选择有效广告组')
        rows = [row for row in self._ad_group_candidates(self._ad_group_adapter(), shop, item)
                if str(row['id']) == str(group_id)]
        row = rows[0] if len(rows) == 1 else {}
        scope, status, revision = (row.get(key) for key in ('scope', 'status', 'revision'))
        enabled = scope == 'item' and status == 'eligible' and isinstance(revision, str) and bool(revision)
        context = {k: row[k] for k in ('ad_group_id', 'advertiser_id', 'source_campaign_id', 'ad_status') if k in row}
        _, fence = self._ad_group_fence(shop, item, 'migration' if context else str(group_id))
        version = digest([case_id, binding, str(group_id), scope, status, revision, fence])
        reason = '' if enabled else ('商品已在广告组中' if status == 'joined' else REASON)
        return dict(enabled=enabled, migration_context=context, target_campaign_id=str(group_id), **context, scope='item' if scope == 'item' else 'unknown',
                    state='ready' if enabled else 'blocked', reason=reason, preflight_version=version)

    def _ad_group_fence(self, shop, item, target):
        identity = digest([shop.marketplace_seller_id, shop.site, item, target])
        closed = self.env['meli.optimization.activity.operation'].sudo().search(
            [('target_identity', '=', identity), ('released', '=', True)], order='id desc', limit=1)
        # Keep each unique fence forever: even a transaction that saw an earlier
        # generation cannot insert a second operation into that generation.
        return identity, digest([identity, closed.id]) if closed else identity

    def _ad_group_close(self, operation, state):
        values = {'state': state}
        if state in ('blocked', 'rejected', 'not_applied') or (state == 'confirmed' and (operation.migration_context or (operation.offer and operation.target == 'PRICE_DISCOUNT'))):
            values.update(released=True, target_identity=operation.target_identity or operation.fence)
        operation.write(values)

    def _ad_group_result(self, operation):
        _, _, binding = self._operation_scope(operation)
        if operation.binding != binding:
            raise AccessError('无法访问操作记录')
        reason = '活动预检已变化，请重新核验' if operation.offer else REASON
        result = dict(operation_id=operation.id, state=operation.state, receipt=operation.receipt,
                      enabled=False, reason=reason if operation.state == 'blocked' else '')
        if operation.offer:
            result['offer'] = operation.offer
        return result

    def _ad_group_schedule(self, operation):
        registry, uid = self.env.registry, self.env.uid
        context = {'allowed_company_ids': self.env.companies.ids}
        operation_id = operation.id

        def dispatch():
            # Only the transaction that inserted the fence registers this callback.
            # A lost callback leaves a durable pending operation; reconciliation only reads.
            with registry.cursor() as cr:
                env = api.Environment(cr, uid, context)
                ui = env['meli.optimization.case']
                if not ui._ad_group_claim(operation_id):
                    return
                cr.commit()
                ui._ad_group_dispatch(operation_id)
                cr.commit()

        self.env.cr.postcommit.add(dispatch)

    def _ad_group_lock(self, operation):
        self.env.cr.execute('SELECT id FROM meli_optimization_activity_operation WHERE id=%s FOR UPDATE',
                            (operation.id,))
        operation.invalidate_recordset()

    def _ad_group_readback(self, operation, adapter, shop, item):
        if adapter is None:
            return
        try:
            # Only a terminal, operation-specific negative is authoritative.
            args = (operation.migration_context,) if operation.migration_context else ()
            outcome = adapter.readback(shop, item, operation.target, operation.id, *args)
        except Exception:
            return
        if outcome in ('confirmed', 'not_applied'):
            self._ad_group_close(operation, outcome)

    def _ad_group_claim(self, operation_id):
        operation = self.env['meli.optimization.activity.operation'].sudo().browse(operation_id)
        self._ad_group_lock(operation)
        if operation.state != 'pending_reconcile' or operation.dispatch_claimed:
            return False
        operation.write({'dispatch_claimed': True})
        return True

    def _ad_group_dispatch(self, operation_id):
        operation = self.env['meli.optimization.activity.operation'].sudo().browse(operation_id)
        self._ad_group_lock(operation)
        if operation.state != 'pending_reconcile' or not operation.dispatch_claimed:
            return
        shop, item, binding = self._operation_scope(operation)
        if operation.offer:
            preflight = self.workbench_promotion_preflight(operation.case_id.id, operation.target, operation.offer)
        else:
            preflight = self.workbench_ad_group_preflight(operation.case_id.id, operation.target)
        if binding != operation.binding or not preflight['enabled'] or preflight['preflight_version'] != operation.preflight_version:
            self._ad_group_close(operation, 'blocked')
            return
        adapter = self._promotion_adapter() if operation.offer else self._ad_group_adapter()
        try:
            args = (operation.offer,) if operation.offer else ((operation.migration_context,) if operation.migration_context else ())
            outcome, receipt = adapter.submit(shop, item, operation.target, operation.id, *args)
        except Exception:
            outcome, receipt = 'unknown', None
        if isinstance(receipt, str) and re.fullmatch('[A-Za-z0-9_.-]{1,100}', receipt):
            operation.write({'receipt': receipt})
        if outcome == 'rejected':
            self._ad_group_close(operation, 'rejected')
        else:
            self._ad_group_readback(operation, adapter, shop, item)

    @api.model
    def workbench_ad_group_submit(self, case_id, group_id, preflight_version):
        shop, item, binding = self._ad_group_scope(case_id)
        result = self.workbench_ad_group_preflight(case_id, group_id)
        target = str(group_id)
        return self._submit_activity(case_id, shop, item, binding, target, result, preflight_version)

    def _submit_activity(self, case_id, shop, item, binding, target, result, preflight_version, offer=None, submitted_offer_hash=None):
        audit = self.env['meli.optimization.activity.operation'].sudo()
        migration = result.get('migration_context')
        if not offer:
            prior = audit.search([('case_id', '=', case_id), ('binding', '=', binding), ('target', '=', target),
                                  ('preflight_version', '=', preflight_version), ('migration_context', '!=', False)], limit=1)
            if prior:
                return self._ad_group_result(prior)
        key = ('promotion:' + target) if offer else ('migration' if migration else target)
        identity, active_fence = self._ad_group_fence(shop, item, key)
        existing = audit.search([('fence', '=', active_fence)], limit=1)
        if existing:
            if offer:
                return self._promotion_retry(existing, case_id, binding, preflight_version, submitted_offer_hash)
            if existing.target != target or (existing.migration_context and existing.preflight_version != preflight_version):
                raise ValidationError('该商品已有广告迁移待核对')
            if existing.binding != binding:
                raise AccessError('广告组操作归属不匹配')
            return self._ad_group_result(existing)
        if preflight_version != result['preflight_version']:
            if offer:
                return dict(result, state='reconfirm')
            raise ValidationError('预检已过期')
        active = result['enabled']
        fence = active_fence if active else digest(['blocked', case_id, binding, target, preflight_version])
        self.env.cr.execute("""
            INSERT INTO meli_optimization_activity_operation
                (case_id, binding, target, operator_id, state, preflight_version, fence, target_identity,
                 create_uid, create_date, write_uid, write_date)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW(),%s,NOW())
            ON CONFLICT (fence) DO NOTHING RETURNING id
        """, (case_id, binding, target, self.env.uid, 'pending_reconcile' if active else 'blocked',
              preflight_version, fence, identity, self.env.uid, self.env.uid))
        row = self.env.cr.fetchone()
        operation = audit.browse(row[0]) if row else audit.search([('fence', '=', fence)], limit=1)
        if not row and offer:
            return self._promotion_retry(operation, case_id, binding, preflight_version, submitted_offer_hash)
        if operation.binding != binding:
            raise AccessError('广告组操作归属不匹配')
        if migration and not offer:
            if not row and (operation.target != target or operation.preflight_version != preflight_version):
                raise ValidationError('该商品已有广告迁移待核对')
            if row:
                operation.write({'migration_context': migration})
        if row and offer:
            operation.write({"offer": offer, "submitted_offer_hash": submitted_offer_hash})
        if row and active:
            self._ad_group_schedule(operation)
        return self._ad_group_result(operation)

    @api.model
    def workbench_activity_operation_reconcile(self, operation_id):
        if type(operation_id) is not int or operation_id <= 0:
            raise AccessError('无法访问操作记录')
        operation = self.env['meli.optimization.activity.operation'].sudo().browse(operation_id).exists()
        if not operation:
            raise AccessError('无法访问操作记录')
        shop, item, binding = self._operation_scope(operation)
        if binding != operation.binding:
            raise AccessError('无法访问操作记录')
        self._ad_group_lock(operation)
        if operation.state == 'pending_reconcile':
            self._ad_group_readback(operation, self._promotion_adapter() if operation.offer else self._ad_group_adapter(), shop, item)
        return self._ad_group_result(operation)

    def _promotion_adapter(self):
        from .live_promotions import LivePromotions
        return LivePromotions(self.env)

    def _promotion_scope(self, case_id):
        scope = self._activity_binding(case_id, 'promotions')
        self._wb_case(case_id, edit=True).check_access('write')
        return scope

    @api.model
    def workbench_promotion_preflight(self, case_id, promotion_id, offer, mxn_amount=None):
        shop, item, binding = self._promotion_scope(case_id)
        if not isinstance(promotion_id, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', promotion_id):
            raise ValidationError('无效活动标识')
        result = dict(enabled=False, state='blocked', scope='unknown', scope_label='范围待核验',
                      reason='尚未核实本店活动报名、报价规则及回读方式')
        adapter = self._promotion_adapter()
        try:
            row = adapter.candidate(shop, item, promotion_id) if adapter else None
        except Exception:
            row = None
        _, fence = self._ad_group_fence(shop, item, 'promotion:' + promotion_id)
        result['preflight_version'] = digest([case_id, binding, promotion_id, fence])
        if not isinstance(row, dict) or any(row.get(k) != v for k, v in (
                ('seller_id', shop.marketplace_seller_id), ('item_id', item),
                ('site_id', shop.site), ('id', promotion_id))):
            return result
        keys = ('type', 'name', 'status', 'scope', 'revision', 'field', 'minimum', 'maximum',
                'suggestion', 'precision', 'currency', 'current_price', 'stock', 'deadline',
                'pricing_model', 'platform_share', 'seller_share', 'starts_at')
        keys += ('reference_price', 'requires_dates')
        result.update({key: row.get(key) for key in keys})
        if row.get('scope') == 'item':
            result['scope_label'] = '影响该商品全部变体'
        field = row.get('field')
        if (row.get('status') != 'eligible' or row.get('scope') != 'item'
                or row.get('type') not in ('DEAL', 'LIGHTNING', 'SELLER_CAMPAIGN', 'PRICE_DISCOUNT')
                or field not in ('price', 'discount') or not row.get('revision')
                or row.get('pricing_model') not in ('listing_price', 'net_proceeds')
                or not re.fullmatch('[A-Z]{3}', str(row.get('currency')))
                or type(row.get('stock')) is not int or row['stock'] <= 0):
            result['reason'] = '已参加活动' if row.get('status') == 'joined' else '资格、库存、范围或报价方式未经核实'
            return result
        try:
            if not row.get('requires_dates') and fields.Datetime.to_datetime(row['deadline']) <= fields.Datetime.now():
                return dict(result, reason='活动报名已截止')
            precision = row['precision']
            if type(precision) is not int or not 0 <= precision <= 8:
                return result
            def amount(raw):
                if not re.fullmatch(r'[0-9]{1,16}(\.[0-9]{1,8})?', str(raw)):
                    raise ValueError()
                return Decimal(str(raw))
            low, high = (amount(row[k]) for k in ('minimum', 'maximum'))
            default = amount(row['suggestion']) if row.get('suggestion') is not None else None
            if not (0 < low <= high and (default is None or low <= default <= high)) or amount(row['current_price']) <= 0:
                return result
            if field == 'discount' and high > 100:
                return result
            if not isinstance(offer, dict) or set(offer) - ({field,'start_date','finish_date'} if row.get('requires_dates') else {field}):
                return dict(result, reason='不支持的报价字段')
            if mxn_amount is not None:
                if (field != 'price' or row.get('pricing_model') != 'listing_price' or
                        row.get('currency') != 'USD' or shop.site != 'MLM' or field in offer):
                    return dict(result, reason='当前活动不支持比索折算报价')
                rate, at = _rate(lambda path, params: self._price_get(shop, path, params), {})
                if rate is None:
                    return dict(result, reason='未取得平台 USD→MXN 汇率，请重新核验或使用美元报价')
                def pesos(value):
                    return format((value * rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP), 'f')
                result['fx'] = dict(rate=str(rate), at=at, minimum=pesos(low), maximum=pesos(high),
                                    suggestion=pesos(default) if default is not None else None)
                if mxn_amount == '':
                    return dict(result, reason='请核对比索活动售价后点击核验')
                if not isinstance(mxn_amount, str) or not re.fullmatch(r'[0-9]{1,14}(\.[0-9]{1,2})?', mxn_amount) or Decimal(mxn_amount) <= 0:
                    return dict(result, reason='请输入大于零、最多两位小数的比索金额')
                converted = (Decimal(mxn_amount) / rate).quantize(Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP)
                offer = dict(offer, price=format(converted, 'f'))
            if default is None and field not in offer:
                return dict(result, reason='请填写活动售价及活动时间')
            value = amount(offer.get(field, default))
            if not low <= value <= high or value.as_tuple().exponent < -precision:
                return dict(result, reason='报价超出允许区间或精度')
        except (InvalidOperation, ValueError, TypeError, KeyError):
            return result
        normalized = {field: format(value, 'f')}
        if row.get('requires_dates'):
            from datetime import date, datetime
            from zoneinfo import ZoneInfo
            from ..domain.screening import SITE_ZONES
            try:
                start, finish = (date.fromisoformat(offer[k]) for k in ('start_date', 'finish_date'))
                today = datetime.now(ZoneInfo(SITE_ZONES[shop.site])).date()
                if start < today or not 0 <= (finish - start).days < 14:
                    raise ValueError()
                normalized.update(start_date=start.isoformat(), finish_date=finish.isoformat())
            except (KeyError, TypeError, ValueError):
                return dict(result, reason='请填写站点当地日期，活动须在今天或以后开始，含首尾最多14天')
        version = digest([result['preflight_version'], [result[key] for key in keys], normalized])
        return dict(result, enabled=True, state='ready', reason='', offer=normalized, preflight_version=version)

    def _promotion_retry(self, operation, case_id, binding, version, offer_hash):
        if (operation and operation.case_id.id == case_id and operation.binding == binding
                and operation.preflight_version == version
                and offer_hash in (operation.submitted_offer_hash, digest(operation.offer))):
            return self._ad_group_result(operation)
        return dict(enabled=False, state='blocked', reason='该商品已有活动报名操作')

    @api.model
    def workbench_promotion_submit(self, case_id, promotion_id, offer, preflight_version):
        shop, item, binding = self._promotion_scope(case_id)
        if not isinstance(promotion_id, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', promotion_id):
            raise ValidationError('无效活动标识')
        offer_hash = digest(offer)
        identity, active_fence = self._ad_group_fence(shop, item, 'promotion:' + promotion_id)
        audit = self.env['meli.optimization.activity.operation'].sudo()
        if isinstance(preflight_version, str):
            previous = audit.search([('case_id', '=', case_id), ('binding', '=', binding),
                                     ('target_identity', '=', identity),
                                     ('preflight_version', '=', preflight_version)], limit=1)
            if previous:
                return self._promotion_retry(previous, case_id, binding, preflight_version, offer_hash)
        active = audit.search([('fence', '=', active_fence)], limit=1)
        if active:
            return self._promotion_retry(active, case_id, binding, preflight_version, offer_hash)
        result = self.workbench_promotion_preflight(case_id, promotion_id, offer)
        if not result['enabled']:
            return dict(result, state='reconfirm') if result['preflight_version'] != preflight_version else result
        return self._submit_activity(case_id, shop, item, binding, promotion_id, result,
                                     preflight_version, result['offer'], offer_hash)
