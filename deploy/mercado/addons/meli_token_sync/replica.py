"""Pull approved access credentials, independently validate and commit each shop."""
from datetime import timedelta
import logging

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from . import protocol
from .store import BUSY

_logger = logging.getLogger(__name__)


class Replica(models.Model):
    _inherit = 'meli.independent.store'

    def _accept_export(self, data, force):
        if not self._bound():
            raise protocol.Failure('identity')
        now = fields.Datetime.now()
        expiry = protocol.check_export(data, self._identity(), self.token_remote_id, self.token_version, now)
        same = data['version'] == self.token_version
        token = data.get('access_token')
        if same and not token and self.access_token and self.token_verified_at and self.expires_at == expiry:
            if not force and self.token_verified_at > now - timedelta(hours=1) and self._usable():
                self._record_token_state('healthy')
                return
            token = self.access_token
        if not token or not isinstance(token, str):
            raise protocol.Failure('invalid_export')
        if same and self.access_token and self.access_token != token:
            raise protocol.Failure('version_conflict')
        protocol.verify(token, self._identity())
        values = dict(token_verified_at=now)
        if not same or not self.access_token or self.expires_at != expiry or self.refresh_token:
            values.update(access_token=token, refresh_token=False, token_version=data['version'],
                          expires_at=expiry, authorized_at=data.get('authorized_at') or False, token_synced_at=now)
        self._record_token_state('healthy', **values)

    def _pull_stores(self, force=False):
        targets = {}
        for shop in self:
            with shop._token_transaction(lock=False) as row:
                if row.token_role != 'replica' or not row.token_enabled:
                    continue
                if not force and row.token_retry_at and row.token_retry_at > fields.Datetime.now():
                    continue
                targets[shop.id] = (str(row.token_remote_id), row.token_version if row.access_token and not force else -1,
                                    row.token_version)
        if not targets:
            return
        failure = None
        try:
            exported = protocol.pull({key: requested for key, requested, _ in targets.values()})
        except protocol.Failure as exc:
            failure = exc.code
        for shop in self.browse(list(targets)):
            key, _, baseline = targets[shop.id]
            try:
                with shop._token_transaction() as row:
                    if row.token_role != 'replica' or not row.token_enabled or str(row.token_remote_id) != key:
                        continue
                    if row.token_version > baseline:
                        continue
                    try:
                        if failure:
                            raise protocol.Failure(failure)
                        if key not in exported:
                            raise protocol.Failure('missing_source')
                        row._accept_export(exported[key], force)
                    except protocol.Failure as exc:
                        # A transient outage must not clear an earlier identity block.
                        state = exc.code if exc.code in ('identity', 'unauthorized', 'invalid_grant',
                            'version_regression', 'version_conflict') else 'error'
                        if state == 'error' and row.token_status in ('identity', 'unauthorized', 'invalid_grant',
                                                                  'version_regression', 'version_conflict'):
                            state = row.token_status
                        row._record_token_state(state, exc.code, exc.delay)
            except BUSY:
                _logger.info('Sync busy for store %s', shop.id)
            except Exception as exc:
                _logger.error('Sync failed for store %s (%s)', shop.id, type(exc).__name__)

    @api.model
    def token_dashboard(self, action='status', shop_id=None):
        if not self.env.su and not self.env.user.has_group('meli_oerp.group_mercadolibre_manager'):
            raise AccessError('需要店铺管理权限')
        if action not in ('status', 'sync', 'enable', 'disable', 'check'):
            raise UserError('不支持的操作')
        shops = self.search([('company_id', '=', self.env.company.id)], order='id')
        shops = shops.filtered(lambda s: s.sudo().token_role == 'replica')
        targets = shops if shop_id is None else shops.filtered(lambda s: type(shop_id) is int and s.id == shop_id)
        if shop_id is not None and not targets:
            raise AccessError('无权操作此店铺')
        if action != 'status':
            targets.check_access('write')
        if action in ('enable', 'disable'):
            if shop_id is None:
                raise UserError('请选择店铺')
            with targets._token_transaction() as row:
                if row.token_role != 'replica' or row.company_id != self.env.company:
                    raise AccessError('无权操作此店铺')
                row.write({'token_enabled': action == 'enable'})
        if action in ('sync', 'enable'):
            targets._pull_stores(force=True)
        metadata = {}
        if action == 'check':
            try:
                metadata = protocol.pull({str(s.sudo().token_remote_id): -2 for s in targets})
            except protocol.Failure as exc:
                raise UserError('无法读取线上授权状态：%s' % exc.code) from None
        result = []
        for shop in shops:
            with shop._token_transaction(lock=False) as row:
                now = fields.Datetime.now()
                state = row.token_status or 'waiting'
                if not row.token_enabled:
                    state = 'disabled'
                elif not row._bound():
                    state = 'identity'
                elif state == 'healthy' and (not row.expires_at or row.expires_at <= now):
                    state = 'expired'
                elif state == 'healthy' and row.expires_at <= now + timedelta(hours=1):
                    state = 'expiring'
                elif state == 'healthy' and (not row.token_checked_at or row.token_checked_at < now - timedelta(minutes=15)):
                    state = 'stale'
                comparison = remote_version = False
                if action == 'check' and shop in targets:
                    data = metadata.get(str(row.token_remote_id))
                    try:
                        if not data:
                            raise protocol.Failure('missing_source')
                        if not row._bound():
                            raise protocol.Failure('identity')
                        protocol.check_export(data, row._identity(), row.token_remote_id, row.token_version, now)
                        remote_version = data['version']
                        comparison = 'matched' if remote_version == row.token_version else 'waiting'
                    except protocol.Failure as exc:
                        comparison = exc.code
                result.append(dict(id=row.id, name=row.name, remote=row.token_remote_id,
                                   seller=row.seller_id, child=row.marketplace_seller_id,
                                   site=row.site, version=row.token_version, enabled=row.token_enabled,
                                   status=state, error=row.token_error, failures=row.token_failures,
                                   comparison=comparison, remote_version=remote_version,
                                   checked=row.token_checked_at, synced=row.token_synced_at,
                                   verified=row.token_verified_at, expires=row.expires_at,
                                   history=row.token_history or []))
        return result
