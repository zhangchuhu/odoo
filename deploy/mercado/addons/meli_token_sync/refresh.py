"""Only the store's OAuth host may rotate refresh credentials."""
from datetime import timedelta
import logging
from uuid import uuid4

from odoo import api, fields, models

from . import protocol
from .store import BUSY

_logger = logging.getLogger(__name__)


class Source(models.Model):
    _inherit = 'meli.independent.store'

    def _refresh_source(self):
        # Persist an intent before sending. After a crash another process sees
        # pending and can only reconcile, never replay the same exchange.
        with self._token_transaction() as row:
            if row.token_role != 'source' or not row.token_enabled:
                return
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
            if row.token_status == 'unverified' and row.access_token and row.expires_at and row.expires_at > now:
                due = False
            if not due and row.token_status == 'healthy':
                row.write({'token_checked_at': now})
                return
            if due:
                if not row.refresh_token:
                    row._record_token_state('invalid_grant', 'missing_refresh')
                    return
                if not row.company_id.mercadolibre_client_id or not row.company_id.mercadolibre_secret_key:
                    row._record_token_state('invalid_client', 'invalid_client')
                    return
                attempt = uuid4().hex
                row._record_token_state('pending', token_attempt=attempt)
        if due:
            with self._token_transaction() as row:
                if row.token_attempt != attempt or not row._bound() or not row.token_enabled:
                    return
                try:
                    data = protocol.exchange(row.company_id, row.seller_id, row.refresh_token)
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
