from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests import TransactionCase, tagged
from odoo.exceptions import UserError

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
        self.assertEqual(result[0]['remote'], 3)
        self.assertNotIn('test-refresh', str(result))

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
