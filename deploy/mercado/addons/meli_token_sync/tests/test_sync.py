from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests import TransactionCase, tagged
from odoo.exceptions import AccessError, UserError

from .. import protocol


@tagged('-at_install', 'post_install')
class TestSync(TransactionCase):
    def setUp(self):
        super().setUp()
        self.registry_enter_test_mode()
        self.store = self.env['meli.independent.store'].sudo().create(dict(
            name='Test', seller_id='111', marketplace_seller_id='222', site='MLM',
            logistic_type='fulfillment', state='connected', refresh_token='test-refresh'))
        self.store.write({'token_binding': self.store._identity(), 'token_role': 'source',
                          'token_enabled': True, 'token_version': 1})
        self.store.company_id.write({'mercadolibre_client_id': '123', 'mercadolibre_secret_key': 'test'})
        self.env.flush_all()
        self.row = dict(self.store._identity(), version=2, access_token='test-access', id=3,
                        status='healthy', expires_at=str(fields.Datetime.now() + timedelta(hours=6)))

    def test_service_dashboard_only_returns_safe_fields(self):
        self.store.write({'token_role': 'replica', 'token_remote_id': 3})
        self.env.flush_all()
        result = self.store.token_dashboard('status', self.store.id)
        self.assertEqual(next(r for r in result if r['id'] == self.store.id)['remote'], 3)
        self.assertNotIn('test-refresh', str(result))

    def test_check_is_read_only_and_keeps_local_error(self):
        self.store.write({'token_role': 'replica', 'token_remote_id': 3, 'token_status': 'error',
                          'token_error': 'ssh_timeout'})
        self.env.flush_all()
        with patch.object(protocol, 'pull', return_value={'3': self.row}) as pull:
            rows = self.store.token_dashboard('check', self.store.id)
            data = next(r for r in rows if r['id'] == self.store.id)
            pull.assert_called_once_with({'3': -2})
        self.assertEqual(data['comparison'], 'waiting')
        self.assertEqual(data['remote_version'], 2)
        self.assertEqual(data['status'], 'error')
        self.assertEqual(data['version'], 1)
        self.assertNotIn('test-access', str(data))
        self.assertNotIn('test-refresh', str(data))

    def test_no_public_dashboard(self):
        with self.assertRaises(AccessError):
            self.store.with_user(self.env.ref('base.public_user')).token_dashboard('sync')

    def test_sync_excludes_disabled_and_isolates_mismatch(self):
        self.store.write({'token_role': 'replica', 'token_remote_id': 3})
        def replica(remote, enabled):
            shop = self.env['meli.independent.store'].sudo().create(dict(
                name='Test %s' % remote, seller_id=str(remote), marketplace_seller_id='2' + str(remote),
                site='MLM', logistic_type='fulfillment', state='connected', token_role='replica',
                token_remote_id=remote, token_enabled=enabled))
            shop.token_binding = shop._identity()
            return shop
        other = replica(4, True)
        disabled = replica(5, False)
        shops = self.store | other | disabled
        self.env.flush_all()
        with patch.object(protocol, 'pull', return_value={'3': self.row, '4': dict(self.row, id=4)}) as pull, \
             patch.object(protocol, 'verify') as verify:
            shops._pull_stores(force=True)
            pull.assert_called_once_with({'3': -1, '4': -1})
            verify.assert_called_once()
        shops.invalidate_recordset()
        self.assertEqual(self.store.token_status, 'healthy')
        self.assertEqual(other.token_status, 'identity')
        self.assertFalse(other.access_token)
        self.assertFalse(disabled.token_checked_at)

    def test_rate_limit_respects_retry_time(self):
        with patch.object(protocol, 'exchange', side_effect=protocol.Failure('rate_limited', 600)) as exchange:
            self.store._refresh_source()
            self.store._refresh_source()
            exchange.assert_called_once()
        self.store.invalidate_recordset()
        self.assertEqual(self.store.token_status, 'rate_limited')
        self.assertGreater(self.store.token_retry_at, fields.Datetime.now() + timedelta(minutes=9))

    def test_identity_version_and_expiry(self):
        for changes in ({'id': 4}, {'company_id': 999}, {'version': 0}, {'seller_id': '222'},
                        {'marketplace_seller_id': '111'}, {'logistic_type': 'remote'},
                        {'expires_at': '2020-01-01 00:00:00'}, {'status': 'pending'}):
            with self.assertRaises(protocol.Failure):
                protocol.check_export(dict(self.row, **changes), self.store._identity(), 3, 1, fields.Datetime.now())

    def test_replica_selects_one_shop_and_clears_refresh(self):
        self.store.write({'token_role': 'replica', 'token_remote_id': 3})
        with patch.object(protocol, 'verify') as verify:
            self.store._accept_export(self.row, False)
            self.assertFalse(self.store.refresh_token)
            self.assertEqual(self.store.token_version, 2)
            self.store._accept_export(dict(self.row, access_token=None), False)
            verify.assert_called_once()
        with self.assertRaises(UserError):
            self.store.write({'refresh_token': 'denied'})

    def test_on_demand_pull_and_no_refresh_fallback(self):
        self.store.write({'token_role': 'replica', 'token_remote_id': 3})
        self.env.flush_all()
        with patch.object(protocol, 'pull', return_value={'3': self.row}) as pull, \
             patch.object(protocol, 'verify'), patch.object(protocol, 'exchange') as exchange:
            self.assertEqual(self.store._token(), 'test-access')
            self.assertEqual(self.store._token(), 'test-access')
            pull.assert_called_once_with({'3': -1})
            exchange.assert_not_called()

    def test_connection_failure_preserves_verified_token(self):
        self.store.write({'token_role': 'replica', 'token_remote_id': 3})
        with patch.object(protocol, 'verify'):
            self.store._accept_export(self.row, False)
        self.env.flush_all()
        with patch.object(protocol, 'pull', side_effect=protocol.Failure('ssh_timeout')):
            self.store._pull_stores()
        self.store.invalidate_recordset()
        self.assertEqual(self.store.token_error, 'ssh_timeout')
        self.assertEqual(self.store._token(), 'test-access')

    def test_single_use_rotation(self):
        result = dict(access_token='new', refresh_token='rotated', expires_in=21600)
        with patch.object(protocol, 'exchange', return_value=result) as exchange, patch.object(protocol, 'verify'):
            self.store._refresh_source()
            self.store._refresh_source()
            exchange.assert_called_once()
        self.store.invalidate_recordset()
        self.assertEqual(self.store.refresh_token, 'rotated')
        self.assertEqual(self.store.token_status, 'healthy')
        self.assertEqual(self.store.token_version, 2)

    def test_timeout_blocks_replay(self):
        with patch.object(protocol, 'exchange', side_effect=protocol.Failure('unknown')) as exchange:
            self.store._refresh_source()
            self.store._refresh_source()
            exchange.assert_called_once()
        self.store.invalidate_recordset()
        self.assertEqual(self.store.token_status, 'unknown')

    def test_save_before_verification(self):
        with patch.object(protocol, 'exchange', return_value=dict(access_token='a', refresh_token='b', expires_in=21600)), \
             patch.object(protocol, 'verify', side_effect=protocol.Failure('verify_network')):
            self.store._refresh_source()
        self.store.invalidate_recordset()
        self.assertEqual(self.store.refresh_token, 'b')
        self.assertEqual(self.store.token_status, 'unverified')
        self.assertFalse(self.store._usable())
