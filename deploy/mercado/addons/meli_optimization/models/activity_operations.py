"""Audit locally rejected requests while advertising writes are unavailable."""
import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError


REASON = '尚未核实本店可加入的广告组、加入接口及权威回读方式'
VERSION = 'disabled-v1'


class ActivityOperation(models.Model):
    _name = 'meli.optimization.activity.operation'
    _description = 'Internal activity operation'

    case_id = fields.Many2one('meli.optimization.case', required=True, ondelete='restrict')
    binding = fields.Char(required=True)
    target = fields.Char(required=True)
    operator_id = fields.Many2one('res.users', required=True)
    state = fields.Selection([('blocked', 'Blocked'), ('pending_reconcile', 'Pending reconciliation')],
                             required=True)
    preflight_version = fields.Char(required=True)
    _unique_operation = models.Constraint(
        'UNIQUE(case_id, binding, target, preflight_version)', 'Operation already recorded.')


class ActivityOperationWorkbench(models.Model):
    _inherit = 'meli.optimization.case'

    @api.model
    def workbench_ad_group_options(self, case_id):
        self._activity_binding(case_id, 'ads')
        return dict(options=[], enabled=False, reason=REASON)

    @api.model
    def workbench_ad_group_preflight(self, case_id, group_id):
        self._activity_binding(case_id, 'ads')
        self._wb_case(case_id, edit=True).check_access('write')
        if isinstance(group_id, bool) or not isinstance(group_id, (str, int)) or not re.fullmatch(
                '[1-9][0-9]{0,19}', str(group_id)):
            raise ValidationError('请选择有效广告组')
        return dict(enabled=False, scope='unknown', state='blocked', reason=REASON,
                    preflight_version=VERSION)

    @api.model
    def workbench_ad_group_submit(self, case_id, group_id, preflight_version):
        result = self.workbench_ad_group_preflight(case_id, group_id)
        if preflight_version != result['preflight_version']:
            raise ValidationError('预检已过期')
        _, _, binding = self._activity_binding(case_id, 'ads')
        target = str(group_id)
        audit = self.env['meli.optimization.activity.operation'].sudo()
        # A single atomic statement also deduplicates concurrent rejected submissions.
        self.env.cr.execute("""
            INSERT INTO meli_optimization_activity_operation
                (case_id, binding, target, operator_id, state, preflight_version,
                 create_uid, create_date, write_uid, write_date)
            VALUES (%s, %s, %s, %s, 'blocked', %s, %s, NOW(), %s, NOW())
            ON CONFLICT (case_id, binding, target, preflight_version)
            DO UPDATE SET target = EXCLUDED.target RETURNING id
        """, (case_id, binding, target, self.env.uid, VERSION, self.env.uid, self.env.uid))
        operation = audit.browse(self.env.cr.fetchone()[0])
        return dict(result, operation_id=operation.id, receipt=False)

    @api.model
    def workbench_activity_operation_reconcile(self, operation_id):
        if type(operation_id) is not int or operation_id <= 0:
            raise AccessError('无法访问操作记录')
        operation = self.env['meli.optimization.activity.operation'].sudo().browse(operation_id).exists()
        if not operation:
            raise AccessError('无法访问操作记录')
        _, _, binding = self._activity_binding(operation.case_id.id, 'ads')
        if operation.binding != binding:
            raise AccessError('无法访问操作记录')
        return dict(operation_id=operation.id, state=operation.state, receipt=False,
                    enabled=False, reason=REASON)
