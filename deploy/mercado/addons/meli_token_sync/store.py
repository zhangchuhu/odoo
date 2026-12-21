"""Shared store identity, role and private transactions for both deployments."""
from contextlib import contextmanager
from datetime import timedelta

from odoo import api, fields, models, SUPERUSER_ID
from odoo.exceptions import AccessError, UserError
from psycopg2.errors import LockNotAvailable, SerializationFailure

from . import protocol

SYSTEM = 'base.group_system'
BUSY = (LockNotAvailable, SerializationFailure)


class TokenStore(models.Model):
    _inherit = 'meli.independent.store'

    token_role = fields.Selection([('source', '线上刷新'), ('replica', '同步访问令牌')], copy=False, groups=SYSTEM)
    token_enabled = fields.Boolean(copy=False, groups=SYSTEM)
    token_remote_id = fields.Integer(copy=False, groups=SYSTEM)
    token_version = fields.Integer(copy=False, groups=SYSTEM)
    token_status = fields.Char(copy=False, groups=SYSTEM)
    token_error = fields.Char(copy=False, groups=SYSTEM)
    token_checked_at = fields.Datetime(copy=False, groups=SYSTEM)
    token_verified_at = fields.Datetime(copy=False, groups=SYSTEM)
    token_rotated_at = fields.Datetime(copy=False, groups=SYSTEM)
    token_synced_at = fields.Datetime(copy=False, groups=SYSTEM)
    token_retry_at = fields.Datetime(copy=False, groups=SYSTEM)
    token_attempt = fields.Char(copy=False, groups=SYSTEM)
    token_failures = fields.Integer(copy=False, groups=SYSTEM)
    token_binding = fields.Json(copy=False, groups=SYSTEM)
    token_history = fields.Json(copy=False, groups=SYSTEM)

    def _identity(self):
        self.ensure_one()
        return dict(company_id=self.company_id.id, seller_id=self.seller_id,
                    marketplace_seller_id=self.marketplace_seller_id, site=self.site,
                    logistic_type=self.logistic_type)

    def _bound(self):
        return self.state == 'connected' and protocol.matches(self._identity(), self.token_binding or {})

    @contextmanager
    def _token_transaction(self, lock=True):
        self.ensure_one()
        with self.env.registry.cursor() as cr:
            if lock:
                cr.execute("SET LOCAL lock_timeout = '2s'")
                cr.execute('SELECT id FROM meli_independent_store WHERE id=%s FOR UPDATE', (self.id,))
            env = api.Environment(cr, self.env.uid, dict(self.env.context), su=self.env.su)
            store = env[self._name].browse(self.id).exists()
            if not store or (not env.user.active and not (env.su and env.uid == SUPERUSER_ID)):
                raise AccessError('店铺或操作账号不可用')
            store.check_access('read')
            if not env.su and store.company_id not in env.companies:
                raise AccessError('店铺不在当前公司范围')
            yield store.sudo()
            cr.commit()

    def _record_token_state(self, status, error=None, delay=0, **values):
        now = fields.Datetime.now()
        failures = self.token_failures + 1 if error else 0
        if error and not delay:
            delay = (30, 120, 300, 900)[min(failures - 1, 3)]
        entry = dict(at=str(now), status=status, error=error, version=values.get('token_version', self.token_version))
        if error or status != self.token_status or 'token_synced_at' in values:
            values['token_history'] = [entry] + (self.token_history or [])[:19]
        values.update(token_status=status, token_error=error or False, token_checked_at=now,
                      token_failures=failures, token_retry_at=now + timedelta(seconds=delay) if delay else False)
        self.write(values)

    def write(self, vals):
        # Include reauthorization via the normal OAuth callback in the same
        # version sequence. Machine-managed fields are not editable over RPC.
        if any(k.startswith('token_') for k in vals) and not self.env.su:
            raise AccessError('授权同步配置仅允许通过管理操作变更')
        if {'access_token', 'refresh_token'} & vals.keys():
            if len(self) != 1:
                if any(self.sudo().mapped('token_role')):
                    raise UserError('请逐家更新店铺授权')
                return super().write(vals)
            self.env.cr.execute('SELECT id FROM meli_independent_store WHERE id=%s FOR UPDATE', (self.id,))
            self.invalidate_recordset()
            current = self.sudo()
            if current.token_role == 'replica' and (vals.get('refresh_token') or 'token_version' not in vals):
                raise UserError('请在授权服务器完成店铺授权')
            if current.token_role == 'source':
                vals = dict(vals, token_version=current.token_version + 1, token_status='unverified',
                            token_attempt=False, token_error=False, token_retry_at=False, token_failures=0,
                            token_rotated_at=fields.Datetime.now(), token_verified_at=False)
        return super().write(vals)

    def _usable(self):
        return (self._bound() and self.token_verified_at and self.access_token
                and self.token_status not in ('identity', 'unauthorized', 'invalid_grant', 'version_regression', 'version_conflict')
                and self.expires_at and self.expires_at > fields.Datetime.now() + timedelta(minutes=2))

    def _token(self):
        self.ensure_one()
        self.check_access('read')
        if not self.sudo().token_role:
            return super()._token()
        with self._token_transaction(lock=False) as store:
            if store._usable():
                return store.access_token
            if not store._bound() or not store.token_enabled:
                raise UserError('店铺身份不符或同步已关闭，请检查店铺授权')
            role = store.token_role
        try:
            if role == 'source':
                self._refresh_source()
            else:
                self._pull_stores()
        except BUSY:
            raise UserError('授权正在更新，请稍后重试') from None
        with self._token_transaction(lock=False) as store:
            if store._usable():
                return store.access_token
            raise UserError('店铺 #%s 凭据不可用，请检查店铺授权管理。' % store.id)
