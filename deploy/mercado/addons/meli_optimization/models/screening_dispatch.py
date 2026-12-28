"""Each lease advances a single checkpoint, independent of browser state."""
from datetime import timedelta
import uuid

from psycopg2 import DataError, IntegrityError
from odoo.addons.meli_accounts.credentials import StoreCredentialStorage

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.addons.meli_platform_adapter.transport import BffError
from .optimization import PREFIX
from .screening_run import LINE

DELAYS = (30, 120, 300)


class ScreeningDispatch(models.Model):
    _inherit = PREFIX + 'case'

    def _screen_run_token(self, shop):
        # Keep the identity check and credential read on the same fresh row.
        # Token refresh stays with the existing sync service.
        if shop.account_type != 'global':
            raise AccessError('本土店禁止直接读取访问令牌')
        with StoreCredentialStorage.refresh_context(shop) as current:
            if (current.account_type != 'global' or current.id != shop.id or current.state != 'connected' or current.company_id != self.env.company
                    or any(current[k] != shop[k] for k in ('seller_id','marketplace_seller_id','site','logistic_type'))):
                raise AccessError('店铺已改绑，请重新预览')
            if getattr(current, 'token_role', False):
                if not current._usable():
                    raise AccessError('当前没有可用令牌')
            elif (not current.access_token or not current.expires_at
                    or current.expires_at <= fields.Datetime.now() + timedelta(minutes=2)):
                raise AccessError('当前没有可用令牌')
            return current.access_token

    def _claim_screen_line(self, now):
        if not self.env.su:
            raise AccessError('后台调度专用')
        cr = self.env.cr
        cr.execute("SELECT pg_try_advisory_xact_lock(hashtext('meli:screen:dispatch'))")
        if not cr.fetchone()[0]:
            return None
        self.env[LINE].flush_model()
        self.env[PREFIX + 'screening.run'].flush_model()
        cr.execute("""
            SELECT l.id FROM meli_optimization_screening_run_line l
            JOIN meli_optimization_screening_run r ON r.id=l.run_id
            WHERE r.confirmed_at IS NOT NULL AND l.state IN ('queued','running','retry')
              AND (l.next_retry_at IS NULL OR l.next_retry_at<=%s)
              AND NOT EXISTS (SELECT 1 FROM meli_optimization_screening_run_line x
                              WHERE x.lease_until>%s)
            ORDER BY r.confirmed_at, r.id, l.id LIMIT 1 FOR UPDATE OF l SKIP LOCKED
        """, [now, now])
        row = cr.fetchone()
        if not row:
            return None
        line = self.env[LINE].browse(row[0])
        lease = uuid.uuid4().hex
        line._set(dict(lease_id=lease, lease_until=now+timedelta(seconds=120), state='running',
                       started_at=line.started_at or now, last_progress_at=now, next_retry_at=False))
        line.run_id._summarize()
        return line.id, lease

    def _advance_screen_line(self, line_id, lease_id):
        if not self.env.su or not lease_id:
            raise AccessError('后台调度专用')
        line = self.env[LINE].browse(line_id)
        line._lock()
        if line.lease_id != lease_id or line.lease_until <= fields.Datetime.now():
            return False
        run = line.run_id
        if line.screening_id.batch_id:
            result = {'batch_id': line.screening_id.batch_id.id}
        elif run.cancel_requested_at:
            result = {'job_state': 'cancelled'}
        else:
            try:
                with self.env.cr.savepoint():
                    operator = run.requested_by
                    if not operator.active or run.company_id not in operator.company_ids:
                        raise AccessError('权限已撤回')
                    env = api.Environment(self.env.cr, operator.id, {'allowed_company_ids': [run.company_id.id]}, su=False)
                    ui, owned = env[self._name], env[LINE].browse(line.id)
                    ui._check_screen_line(owned)
                    screen = owned.screening_id
                    result = ui._screening_execute_step(screen.id, screen.digest, run_line=owned)
            except (AccessError, BffError, UserError):
                result = dict(job_state='failed', code='authorization_or_identity')
            except (DataError, IntegrityError, KeyError, ValueError, TypeError, AttributeError):
                # The savepoint rolled back the bad read. Explicit retry must recollect.
                line.screening_id._set({'private_checkpoint': None, 'outcome': {'job_state': 'failed'}})
                result = dict(job_state='failed', code='invalid_evidence')
        now = fields.Datetime.now()
        state = 'succeeded' if result.get('batch_id') else result['job_state']
        diag = result.get('diagnostic') or {}
        details = diag.get('details') or {}
        code, status = diag.get('code') or result.get('code'), details.get('http_status')
        values = dict(lease_id=False, lease_until=False, last_progress_at=now, state=state, error_code=False,
                      completed_reads=result.get('completed_reads', line.completed_reads),
                      stage=diag.get('stage') or result.get('stage') or state)
        if state == 'failed':
            values['error_code'] = f'HTTP {status}' if status else code
            transient = status == 429 or (type(status) is int and 500 <= status < 600) or code == 'platform_request_failed'
            if transient and line.attempts < len(DELAYS):
                delay = max(DELAYS[line.attempts], details.get('retry_after', 0))
                values.update(state='retry', attempts=line.attempts+1, next_retry_at=now+timedelta(seconds=delay))
        if code == 'step_in_progress':
            values['next_retry_at'] = now + timedelta(seconds=5)
        if run.cancel_requested_at and values['state'] in ('running','retry'):
            values.update(state='cancelled', next_retry_at=False)
        line._set(values)
        run._summarize()
        return dict(line_id=line.id, state=line.state, reads=line.completed_reads, code=line.error_code)
