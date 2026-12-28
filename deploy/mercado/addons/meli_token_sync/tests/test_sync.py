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

    def test_bound_global_identity_protected(self):
        admin = self.env.ref('base.user_admin')
        admin.group_ids |= self.env.ref('meli_oerp.group_mercadolibre_manager')
        shop = self.store.with_user(admin)
        for field, value in [('seller_id', '911'), ('account_type', 'local'), ('egress_code', 'mx_01'),
                             ('marketplace_seller_id', '333'), ('logistic_type', 'remote')]:
            with self.subTest(field=field), self.assertRaises(UserError):
                shop.write({field: value})
        self.assertTrue(self.store._bound())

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

    def test_global_v1_binding(self):
        self.assertTrue(protocol.matches(self.store._identity(), self.row))
        for field in ('company_id', 'seller_id', 'marketplace_seller_id', 'site', 'logistic_type'):
            self.assertFalse(protocol.matches(self.store._identity(), dict(self.row, **{field: False})))

    def test_local_cannot_downgrade(self):
        local = dict(company_id=1, schema_version=2, account_type='local', seller_id='111',
                     site='MLM', oauth_app_id='555', egress_code='mx_01')
        self.assertTrue(protocol.matches(local, local))
        for field in local:
            self.assertFalse(protocol.matches(local, {k: v for k, v in local.items() if k != field}))
        self.assertFalse(protocol.matches(self.store._identity(), dict(self.row, **local)))
        self.assertFalse(protocol.matches(dict(self.row, **local), self.row))

    def test_app_mismatch(self):
        local = dict(self.row, schema_version=2, account_type='local', oauth_app_id='555', egress_code='mx_01')
        with self.assertRaises(protocol.Failure):
            protocol.check_export(dict(local, oauth_app_id='556'), local, 3, 1, fields.Datetime.now())

    def _local(self, role):
        import os
        self.enterContext(patch.dict(os.environ, MELI_MX_ENABLED='1', MELI_MX_CLIENT_ID='555',
                                     MELI_MX_CLIENT_SECRET='mock-secret' if role == 'source' else '',
                                     MELI_NODE_ROLE=role, MELI_MX_PROXY_URL='http://10.88.0.1:3128'))
        shop = self.store.create(dict(name='Local MX', account_type='local'))
        os.environ['MELI_MX_PILOT_STORE_IDS'] = str(shop.id)
        self.env.flush_all()
        return shop

    def test_refresh_once_after_lost_response(self):
        shop = self._local('source')
        shop.write(dict(state='connected', seller_id='333', refresh_token='one-use', token_version=1,
                        token_role='source', token_enabled=True, token_binding=dict(shop._identity(), seller_id='333')))
        self.env.flush_all()
        with patch.object(protocol.requests, 'Session') as Session:
            session = Session.return_value.__enter__.return_value
            session.post.side_effect = protocol.requests.ReadTimeout()
            shop._refresh_source()
            shop._refresh_source()
            session.post.assert_called_once()
            self.assertFalse(session.trust_env)
            self.assertEqual(session.post.call_args.kwargs['proxies']['https'], 'http://10.88.0.1:3128')
            self.assertEqual(session.post.call_args.kwargs['data']['client_id'], '555')
        shop.invalidate_recordset()
        self.assertEqual(shop.token_status, 'unknown')

    def test_replica_no_refresh_secret(self):
        shop = self._local('replica')
        ident = dict(shop._identity(), seller_id='444')
        shop.write(dict(state='connected', seller_id='444', token_role='replica', token_remote_id=17,
                        token_binding=ident, token_enabled=True))
        self.env.flush_all()
        data = dict(ident, id=17, version=1, access_token='local', status='healthy', expires_at=self.row['expires_at'])
        with patch.object(protocol, 'pull', return_value={'17': data}) as pull, patch.object(protocol, 'verify') as verify:
            shop._pull_stores()
            pull.assert_called_once_with({'17': -1}, local=True)
            verify.assert_called_once_with('local', ident)
        shop.invalidate_recordset()
        self.assertFalse(shop.refresh_token)
        self.assertEqual(shop._mx_access_token(), 'local')
        with self.assertRaises(UserError):
            shop._token()
        with self.assertRaises(protocol.Failure):
            shop._accept_export(dict(data, refresh_token='invalid'), True)
        with self.assertRaises(protocol.Failure):
            shop._accept_export(dict(data, expires_at=str(fields.Datetime.now() + timedelta(hours=7))), True)

    def test_bind_pending_local(self):
        shop = self._local('replica')
        data = dict(shop._identity(), seller_id='444', id=17, version=1, status='healthy', expires_at=self.row['expires_at'])
        with patch.object(protocol, 'pull', return_value={'17': data}) as pull:
            shop._bind_local(17, '444')
            pull.assert_called_once_with({'17': -2}, local=True)
        shop.invalidate_recordset()
        self.assertTrue(shop._bound())
        self.assertFalse(shop.token_enabled or shop.access_token or shop.refresh_token)
        self.assertEqual(shop.token_status, 'waiting')
        self.assertEqual(shop.token_remote_id, 17)
        with self.assertRaises(UserError):
            shop._mx_access_token()

    def test_duplicate_remote_rejected(self):
        shop = self._local('replica')
        self.store.write(dict(token_role='replica', token_remote_id=17))
        self.env.flush_all()
        data = dict(shop._identity(), seller_id='444', id=17, version=1, status='healthy', expires_at=self.row['expires_at'])
        with patch.object(protocol, 'pull', return_value={'17': data}), self.assertRaises(protocol.Failure):
            shop._bind_local(17, '444')
        shop.invalidate_recordset()
        self.assertFalse(shop.token_role)

    def test_metadata_only_before_confirm(self):
        shop = self._local('replica')
        data = dict(shop._identity(), seller_id='444', id=17, version=1, status='healthy', expires_at=self.row['expires_at'])
        for changes in ({'access_token': 'invalid'}, {'seller_id': '445'}, {'status': 'pending'}, {'oauth_app_id': '556'}):
            with patch.object(protocol, 'pull', return_value={'17': dict(data, **changes)}) as pull, self.assertRaises(protocol.Failure):
                shop._bind_local(17, '444')
            pull.assert_called_once_with({'17': -2}, local=True)
        shop.invalidate_recordset()
        self.assertFalse(shop.token_role)

    def test_source_confirmation_and_export_isolation(self):
        from types import SimpleNamespace
        from .. import export
        shop = self._local('source')
        attempt = SimpleNamespace(store_id=shop, app_id='555', token_version=0, stage='exchanging',
                                  expected_seller=False)
        grant = dict(user_id=444, token_type='Bearer', access_token='test', refresh_token='private', expires_in=21600)
        profile = dict(id=444, site_id='MLM', nickname='Local test')
        shop._accept_local_grant(grant, profile, attempt)
        self.assertEqual(shop.token_version, 1)
        self.assertFalse(shop.token_enabled)
        key = str(shop.id)
        payload = dict(schema_version=2, versions={key: -2})

        def select(request):
            self.env.flush_all()
            _, query, args = export._request(request)
            self.env.cr.execute(query, args)
            return {r['id']: r for r in self.env.cr.dictfetchall()}

        self.assertNotIn(shop.id, select(payload))
        shop.mx_confirm_seller = '445'
        with self.assertRaises(UserError):
            shop.action_enable_local_sync()
        shop.mx_confirm_seller = '444'
        shop.action_enable_local_sync()
        self.assertTrue(shop.token_enabled)
        self.assertEqual(shop.token_version, 1)
        self.assertNotIn(shop.id, select({key: -1}))
        self.assertIn(self.store.id, select({str(self.store.id): -2}))
        result = select(payload)
        self.assertNotIn(self.store.id, result)
        self.assertNotIn('access_token', result[shop.id])
        self.assertNotIn('refresh_token', result[shop.id])
        self.assertTrue(protocol.matches(shop._identity(), result[shop.id]))
        attempt.token_version = 1
        attempt.expected_seller = '444'
        shop._accept_local_grant(dict(grant, access_token='updated'), profile, attempt)
        self.assertEqual(shop.token_version, 2)
        self.assertTrue(shop.token_enabled)
        shop.token_binding = dict(shop._identity(), oauth_app_id='556')
        self.assertNotIn(shop.id, select(payload))

    def test_sample_only_uses_local_route(self):
        shop = self._local('replica')
        identity = dict(shop._identity(), seller_id='444')
        with patch.object(protocol.requests, 'Session') as Session:
            session = Session.return_value.__enter__.return_value
            response = session.get.return_value.__enter__.return_value
            response.status_code = 200
            response.json.side_effect = [dict(id=444, site_id='MLM'), dict(results=['MLM123']),
                                         dict(id='MLM123', seller_id=444, site_id='MLM')]
            self.assertEqual(protocol.verify('local', identity, sample=True), 'MLM123')
            self.assertFalse(session.trust_env)
            self.assertEqual([call.args[0] for call in session.get.call_args_list],
                             [protocol.API + path for path in ('/users/me', '/users/444/items/search', '/items/MLM123')])
            for call in session.get.call_args_list:
                self.assertFalse(call.kwargs['allow_redirects'])
                self.assertEqual(call.kwargs['proxies']['https'], 'http://10.88.0.1:3128')

    def test_v2_envelope_and_mixed_batches(self):
        import json
        import os
        shop = self._local('replica')
        identity = dict(shop._identity(), seller_id='444')
        shop.write(dict(state='connected', seller_id='444', token_role='replica', token_remote_id=17,
                        token_binding=identity, token_enabled=True))
        self.store.write(dict(token_role='replica', token_remote_id=3))
        self.env.flush_all()
        shops = self.store | shop
        with patch.object(protocol.subprocess, 'run') as ssh:
            ssh.return_value.returncode = 0
            ssh.return_value.stdout = '{}'
            shops._pull_stores(force=True)
            self.assertEqual([json.loads(call.kwargs['input']) for call in ssh.call_args_list],
                             [{'3': -1}, {'schema_version': 2, 'versions': {'17': -1}}])
            ssh.reset_mock()
            os.environ['MELI_MX_PILOT_STORE_IDS'] = ''
            shops._pull_stores(force=True)
            ssh.assert_called_once()
            self.assertEqual(json.loads(ssh.call_args.kwargs['input']), {'3': -1})
            data = self.store.token_dashboard('check')
            self.assertEqual(next(r for r in data if r['id'] == shop.id)['comparison'], 'route')

    def test_local_rotation_verify_retries_only_get(self):
        shop = self._local('source')
        shop.write(dict(state='connected', seller_id='333', refresh_token='old', token_version=1,
                        token_role='source', token_enabled=True, token_binding=dict(shop._identity(), seller_id='333')))
        self.env.flush_all()
        grant = dict(access_token='new', refresh_token='rotated', expires_in=21600)
        with patch.object(protocol, 'exchange', return_value=grant) as exchange, \
             patch.object(protocol, 'verify', side_effect=[protocol.Failure('verify_network'), None]) as verify:
            shop._refresh_source()
            shop.invalidate_recordset()
            self.assertEqual(shop.token_status, 'unverified')
            self.assertEqual(shop.refresh_token, 'rotated')
            self.assertEqual(shop.token_version, 2)
            shop.write(dict(token_retry_at=False, token_rotated_at=fields.Datetime.now() - timedelta(hours=4)))
            self.env.flush_all()
            shop._refresh_source()
            exchange.assert_called_once()
            self.assertEqual(verify.call_count, 2)
        shop.invalidate_recordset()
        self.assertEqual(shop.token_status, 'healthy')
        self.assertEqual(shop.token_version, 2)

    def test_interrupted_refresh_must_reauthorize(self):
        from types import SimpleNamespace
        shop = self._local('source')
        shop.write(dict(state='connected', seller_id='333', refresh_token='one-use', token_version=7,
                        token_role='source', token_enabled=True, token_binding=dict(shop._identity(), seller_id='333')))
        claims = self.env['meli.oauth.attempt'].sudo().create([
            dict(state_digest=stage, session_digest='session', user_id=shop.env.uid, company_id=shop.company_id.id,
                 store_id=shop.id, app_id='555', token_version=7, stage=stage,
                 expires_at=fields.Datetime.now() + timedelta(minutes=15))
            for stage in ('pending', 'exchanging')])
        self.env.flush_all()
        with patch.object(protocol, 'exchange', side_effect=RuntimeError('interrupted')) as exchange, \
             patch.object(protocol, 'verify') as verify:
            # Odoo's assertRaises rolls back the outer test savepoint too.
            try:
                shop._refresh_source()
            except RuntimeError as exc:
                self.assertEqual(str(exc), 'interrupted')
            else:
                self.fail('Expected interrupted exchange')
            shop.invalidate_recordset()
            self.assertEqual(shop.token_status, 'pending')
            attempt = shop.token_attempt
            self.assertTrue(attempt)
            with self.assertRaises(UserError):
                shop._reconcile_local_refresh('333', 7, attempt)
            shop.token_checked_at = fields.Datetime.now() - timedelta(minutes=6)
            self.env.flush_all()
            shop._refresh_source()
            shop._reconcile_local_refresh('333', 7, attempt)
            shop.invalidate_recordset()
            claims.invalidate_recordset()
            self.assertEqual(claims.mapped('stage'), ['superseded', 'superseded'])
            self.assertEqual((shop.token_status, shop.token_version), ('unknown', 7))
            self.assertFalse(shop.token_attempt or shop.token_verified_at or shop.token_retry_at)
            self.assertEqual(shop.refresh_token, 'one-use')
            with self.assertRaises(UserError):
                shop._reconcile_local_refresh('333', 7, attempt)
            shop._refresh_source()
            exchange.assert_called_once()
            verify.assert_not_called()
        fresh = SimpleNamespace(store_id=shop, app_id='555', token_version=7, stage='exchanging',
                                expected_seller='333')
        grant = dict(user_id=333, token_type='Bearer', access_token='fresh', refresh_token='new', expires_in=21600)
        shop._accept_local_grant(grant, dict(id=333, site_id='MLM'), fresh)
        self.assertEqual((shop.token_status, shop.token_version), ('healthy', 8))
        self.assertEqual(shop.refresh_token, 'new')

    def test_reconcile_rechecks_pending_snapshot_and_authority(self):
        import os
        shop = self._local('source')
        shop.write(dict(state='connected', seller_id='333', refresh_token='old', token_version=7,
                        token_role='source', token_enabled=True, token_binding=dict(shop._identity(), seller_id='333'),
                        token_status='pending', token_attempt='current',
                        token_checked_at=fields.Datetime.now() - timedelta(minutes=6)))
        self.env.flush_all()
        for args in (('333', 7, 'other'), ('333', 8, 'current'), ('334', 7, 'current')):
            with self.assertRaises(UserError):
                shop._reconcile_local_refresh(*args)
        with self.assertRaises(AccessError):
            shop.with_user(self.env.ref('base.public_user'))._reconcile_local_refresh('333', 7, 'current')
        with patch.dict(os.environ, MELI_NODE_ROLE='replica'), self.assertRaises(UserError):
            shop._reconcile_local_refresh('333', 7, 'current')
        shop.invalidate_recordset()
        self.assertEqual((shop.token_status, shop.token_attempt, shop.token_version), ('pending', 'current', 7))
