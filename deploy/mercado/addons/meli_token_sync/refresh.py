"""Only the store's OAuth host may rotate refresh credentials."""
from datetime import timedelta
import logging
from uuid import uuid4

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from . import protocol
from .store import BUSY

_logger = logging.getLogger(__name__)


class Source(models.Model):
    _inherit = 'meli.independent.store'

    mx_confirm_seller = fields.Char(string='请再次填写卖家 ID', copy=False,
                                    groups='meli_oerp.group_mercadolibre_manager')

    def action_enable_local_sync(self):
        self.ensure_one()
        if not self.env.su and not self.env.user.has_group('meli_oerp.group_mercadolibre_manager'):
            raise AccessError('需要店铺管理权限')
        self.check_access('write')
        row = self.sudo()
        row.env.cr.execute("SELECT id FROM meli_independent_store WHERE id=%s FOR UPDATE", (row.id,))
        row.invalidate_recordset()
        try:
            row._guard_local('source')
        except protocol.Failure:
            raise UserError('请检查本土授权端配置') from None
        if (row.company_id != self.env.company or row.token_role != 'source' or not row._bound()
                or row.token_status != 'healthy' or not row.token_verified_at or not row.refresh_token
                or not row.access_token or not row.expires_at or row.expires_at <= fields.Datetime.now()
                or row.mx_confirm_seller != row.seller_id):
            raise UserError('请核对卖家 ID 和本土授权状态')
        row.write(dict(token_enabled=True, mx_confirm_seller=False))
        return True

    def _reconcile_local_refresh(self, expected_seller, expected_version, expected_attempt):
        """Retire one interrupted intent from the source admin shell. Never retry its grant."""
        self.ensure_one()
        if not self.env.su:
            raise AccessError('仅授权服务器管理员可处理未决轮换')
        with self._token_transaction() as row:
            try:
                row._guard_local('source')
            except protocol.Failure:
                raise UserError('请检查本土授权端配置') from None
            if (row.company_id != self.env.company or row.token_role != 'source' or not row._bound()
                    or row.seller_id != expected_seller or type(expected_version) is not int
                    or row.token_version != expected_version or row.token_status != 'pending'
                    or not expected_attempt or row.token_attempt != expected_attempt
                    or not row.token_checked_at or row.token_checked_at > fields.Datetime.now() - timedelta(minutes=5)):
                raise UserError('未决轮换不足五分钟或授权状态已变更，请重新核对')
            # The refresh worker checks token_attempt again under this same lock.
            # Retiring it also prevents older browser callbacks for this version
            # from supplying a grant after the operator has requested recovery.
            row.env['meli.oauth.attempt'].search([
                ('store_id', '=', row.id), ('stage', 'in', ('pending', 'exchanging')),
            ]).write({'stage': 'superseded'})
            row._record_token_state('unknown', 'refresh_interrupted', delay=None,
                                    token_attempt=False, token_verified_at=False)
        return True

    def _refresh_source(self):
        # Persist an intent before sending. After a crash another process sees
        # pending and can only reconcile, never replay the same exchange.
        with self._token_transaction() as row:
            if row.token_role != 'source' or not row.token_enabled:
                return
            local = row.account_type == 'local'
            if local:
                row._guard_local('source')
            now = fields.Datetime.now()
            if not row._bound():
                row._record_token_state('identity', 'identity')
                return
            if row.token_status in ('pending', 'unknown', 'invalid_grant', 'invalid_client', 'identity'):
                return
            if row.token_retry_at and now < row.token_retry_at:
                return
            due = (not row.access_token or not row.expires_at or row.expires_at <= now + timedelta(hours=1)
                   or not row.token_rotated_at or row.token_rotated_at <= now - timedelta(hours=3))
            if row.token_status == 'unverified' and row.access_token and (local or (row.expires_at and row.expires_at > now)):
                due = False
            if not due and row.token_status == 'healthy':
                row.write({'token_checked_at': now})
                return
            if due:
                if not row.refresh_token:
                    row._record_token_state('invalid_grant', 'missing_refresh')
                    return
                if not local and (not row.company_id.mercadolibre_client_id or not row.company_id.mercadolibre_secret_key):
                    row._record_token_state('invalid_client', 'invalid_client')
                    return
                attempt = uuid4().hex
                row._record_token_state('pending', token_attempt=attempt)
        if due:
            with self._token_transaction() as row:
                if (row.token_role != 'source' or row.token_attempt != attempt or row.token_status != 'pending'
                        or not row._bound() or not row.token_enabled):
                    return
                try:
                    if local:
                        row._guard_local('source')
                    options = {'identity': row._identity()} if local else {}
                    data = protocol.exchange(row.company_id, row.seller_id, row.refresh_token, **options)
                except protocol.Failure as exc:
                    row._record_token_state(exc.code, exc.code, exc.delay, token_attempt=False)
                    return
                row.write({'access_token': data['access_token'], 'refresh_token': data['refresh_token'],
                           'expires_at': fields.Datetime.now() + timedelta(seconds=data['expires_in'])})
        # Commit rotated credentials before any further platform requests.
        with self._token_transaction() as row:
            if row.token_role != 'source' or not row.token_enabled or not row._bound():
                return
            if row.token_status not in ('unverified', 'rate_limited', 'connect_timeout'):
                return
            if due and (row.access_token != data['access_token'] or row.refresh_token != data['refresh_token']):
                return
            try:
                if row.account_type == 'local':
                    row._guard_local('source')
                protocol.verify(row.access_token, row._identity())
            except protocol.Failure as exc:
                state = 'identity' if exc.code == 'identity' else 'unverified'
                row._record_token_state(state, exc.code)
                return
            row._record_token_state('healthy', token_verified_at=fields.Datetime.now())

    @api.model
    def _cron_store_refresh(self):
        for shop in self.search([('token_role', '=', 'source'), ('token_enabled', '=', True)], order='id'):
            try:
                shop._refresh_source()
            except BUSY:
                _logger.info('Token refresh busy for store %s', shop.id)
            except Exception as exc:
                # Exceptions from HTTP or SQL can contain sensitive parameters.
                _logger.error('Token refresh failed for store %s (%s)', shop.id, type(exc).__name__)
