"""Private, single-use OAuth claims. Only state and session digests are persisted."""
from datetime import timedelta
import hashlib

from odoo import fields, models
from odoo.exceptions import UserError
from odoo.addons.meli_platform_adapter import routing
from .models import MANAGER


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class OAuthAttempt(models.Model):
    # No ir.model.access grant. Only internal methods with a checked user use sudo.
    _name = 'meli.oauth.attempt'
    _description = 'Local Mercado Libre authorization attempt'
    _rec_name = 'store_id'

    state_digest = fields.Char(required=True)
    session_digest = fields.Char(required=True, index=True)
    user_id = fields.Many2one('res.users', required=True)
    company_id = fields.Many2one('res.company', required=True)
    store_id = fields.Many2one('meli.independent.store', required=True, ondelete='cascade')
    app_id = fields.Char(required=True)
    expected_seller = fields.Char()
    token_version = fields.Integer(required=True)
    expires_at = fields.Datetime(required=True)
    stage = fields.Selection([(s, s) for s in (
        'pending', 'superseded', 'cancelled', 'exchanging', 'rejected', 'unknown', 'done',
    )], required=True, default='pending')

    _unique_state = models.UniqueIndex('(state_digest)')
    _one_pending = models.UniqueIndex("(store_id) WHERE stage = 'pending'")

    def _matches(self, store, state_hash, session_hash, stage):
        return (self and self.stage == stage and self.expires_at > fields.Datetime.now()
                and self.state_digest == state_hash and self.session_digest == session_hash
                and self.user_id.id == self.env.uid and self.company_id == store.company_id
                and self.store_id == store and self.app_id == store.oauth_app_id
                and self.expected_seller == store.seller_id and self.token_version == store.token_version)

    def _claim(self, cancelled):
        # The caller commits this transaction before submitting the code. Under
        # REPEATABLE READ a racing UPDATE can also fail with SerializationFailure.
        self.ensure_one()
        self.env.cr.execute("""
            UPDATE meli_oauth_attempt SET stage = %s
             WHERE id = %s AND stage = 'pending' AND expires_at > %s
             RETURNING id
        """, ('cancelled' if cancelled else 'exchanging', self.id, fields.Datetime.now()))
        claimed = bool(self.env.cr.fetchone())
        self.invalidate_recordset(['stage'])
        return claimed


class OAuthStore(models.Model):
    _inherit = 'meli.independent.store'

    def _accept_local_grant(self, grant, profile, attempt):
        raise UserError('Install the store token synchronization module first.')

    def _local_authority(self):
        """Called under the same source row lock as refresh, retaining the initiating uid."""
        routing.require_node('source')
        app_id, secret = routing.local_app()
        if (not self.env.user.has_group(MANAGER) or self.company_id.id != 1
                or self.env.company != self.company_id or self.account_type != 'local'
                or self.site != 'MLM' or self.egress_code != 'mx_01'
                or not app_id or not secret or self.oauth_app_id != app_id
                or self.token_role == 'replica' or self.token_attempt or self.token_status == 'pending'
                or (self.token_role == 'source' and not self._bound())
                or (not self.token_role and self.state != 'pending')):
            raise UserError('Local authorization unavailable.')
        return routing.route_for(self), secret

    def _begin_local_authorization(self, state_hash, session_hash):
        with self._token_transaction() as store:
            store._local_authority()
            attempts = store.env['meli.oauth.attempt']
            attempts.search([('store_id', '=', store.id), ('stage', '=', 'pending')]).write(
                {'stage': 'superseded'})
            # Release the partial unique index before inserting the new row.
            attempts.flush_model(['stage'])
            attempts.create(dict(
                state_digest=state_hash, session_digest=session_hash, user_id=store.env.uid,
                company_id=store.company_id.id, store_id=store.id, app_id=store.oauth_app_id,
                expected_seller=store.seller_id, token_version=store.token_version,
                expires_at=fields.Datetime.now() + timedelta(seconds=900)))
            return store.oauth_app_id

    def _claim_local_authorization(self, state_hash, session_hash, cancelled):
        with self._token_transaction() as store:
            store._local_authority()
            attempt = store.env['meli.oauth.attempt'].search([('state_digest', '=', state_hash)])
            if (attempt._matches(store, state_hash, session_hash, 'pending')
                    and attempt._claim(cancelled) and not cancelled):
                return attempt.id
        return None
