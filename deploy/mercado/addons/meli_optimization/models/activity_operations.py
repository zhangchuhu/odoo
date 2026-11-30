"""Case-authorized advertising operations with a durable single-dispatch fence."""
import hashlib
import json
import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError


REASON = '尚未核实本店可加入的广告组、加入接口及权威回读方式'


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
    receipt = fields.Char()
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
        # No production adapter until both submission and authoritative recovery are verified.
        return None

    def _ad_group_scope(self, case_id):
        shop, item, binding = self._activity_binding(case_id, 'ads')
        self._wb_case(case_id, edit=True).check_access('write')
        return shop, item, binding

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
        options = [dict(id=str(row['id']), name=str(row.get('name') or row['id']))
                   for row in rows if row.get('scope') == 'item' and row.get('status') == 'eligible'
                   and isinstance(row.get('revision'), str) and row['revision']]
        return dict(options=options, enabled=bool(options), reason='' if options else REASON)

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
        _, fence = self._ad_group_fence(shop, item, str(group_id))
        version = digest([case_id, binding, str(group_id), scope, status, revision, fence])
        reason = '' if enabled else ('商品已在广告组中' if status == 'joined' else REASON)
        return dict(enabled=enabled, scope='item' if scope == 'item' else 'unknown',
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
        if state in ('blocked', 'rejected', 'not_applied'):
            values.update(released=True, target_identity=operation.target_identity or operation.fence)
        operation.write(values)

    def _ad_group_result(self, operation):
        _, _, binding = self._ad_group_scope(operation.case_id.id)
        if operation.binding != binding:
            raise AccessError('无法访问操作记录')
        return dict(operation_id=operation.id, state=operation.state, receipt=operation.receipt,
                    enabled=False, reason=REASON if operation.state == 'blocked' else '')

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
            outcome = adapter.readback(shop, item, operation.target, operation.id)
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
        shop, item, binding = self._ad_group_scope(operation.case_id.id)
        preflight = self.workbench_ad_group_preflight(operation.case_id.id, operation.target)
        if binding != operation.binding or not preflight['enabled'] or preflight['preflight_version'] != operation.preflight_version:
            self._ad_group_close(operation, 'blocked')
            return
        adapter = self._ad_group_adapter()
        try:
            outcome, receipt = adapter.submit(shop, item, operation.target, operation.id)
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
        audit = self.env['meli.optimization.activity.operation'].sudo()
        identity, active_fence = self._ad_group_fence(shop, item, target)
        existing = audit.search([('fence', '=', active_fence)], limit=1)
        if existing:
            if existing.binding != binding:
                raise AccessError('广告组操作归属不匹配')
            return self._ad_group_result(existing)
        if preflight_version != result['preflight_version']:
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
        if operation.binding != binding:
            raise AccessError('广告组操作归属不匹配')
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
        shop, item, binding = self._ad_group_scope(operation.case_id.id)
        if binding != operation.binding:
            raise AccessError('无法访问操作记录')
        self._ad_group_lock(operation)
        if operation.state == 'pending_reconcile':
            self._ad_group_readback(operation, self._ad_group_adapter(), shop, item)
        return self._ad_group_result(operation)
