"""Exercise the actual controller, session serialization and private token transactions offline."""
import base64
import hashlib
import logging
import os
from datetime import timedelta
from unittest.mock import Mock, patch
from urllib.parse import parse_qsl, urlsplit

import requests
from werkzeug.test import create_environ

from odoo import fields, http
from odoo.exceptions import AccessError
from odoo.tests import HttpCase, TransactionCase, tagged
from .. import controllers


def response(payload):
    result = Mock(status_code=200)
    result.json.return_value = payload
    return result


@tagged('post_install', '-at_install')
class TestLocalOAuth(TransactionCase):
    def setUp(self):
        super().setUp()
        self.registry_enter_test_mode()
        stores = self.env['meli.independent.store']
        if 'token_version' not in stores._fields:
            self.skipTest('OAuth round trip needs meli_token_sync')
        self.enterContext(patch.dict(os.environ, MELI_MX_ENABLED='1', MELI_NODE_ROLE='source',
                                    MELI_MX_PROXY_URL='http://10.88.0.1:3128',
                                    MELI_MX_CLIENT_ID='123', MELI_MX_CLIENT_SECRET='fake-secret'))
        admin = self.env.ref('base.user_admin')
        admin.group_ids |= self.env.ref(controllers.GROUP)
        self.first, self.second = stores.sudo().create([
            dict(name=name, account_type='local') for name in ('One', 'Two')])
        os.environ['MELI_MX_PILOT_STORE_IDS'] = '%s,%s' % (self.first.id, self.second.id)
        self.env.flush_all()
        self.session = http.Session({'uid': admin.id}, 'fake-session')
        self.user_env = self.env(user=admin)
        self.controller = controllers.StoreAuthorization()
        self.exchange = self.enterContext(patch.object(controllers.oauth, 'exchange'))
        self.profile = self.enterContext(patch.object(controllers.platform_api, 'request'))
        self.grant = dict(user_id=711, access_token='new-access', refresh_token='new-refresh',
                          token_type='Bearer', expires_in=21600)
        self.identity(711)

    def identity(self, seller):
        self.exchange.return_value = response(dict(self.grant, user_id=seller))
        self.profile.return_value = response(dict(id=seller, nickname='Test', site_id='MLM'))

    def session_snapshot(self):
        return http.Session(dict(self.session), self.session.sid)

    def call(self, store=None, query=(), session=None, env=None, origin='https://erp.yingshi.dev', cids=None):
        path = '/meli/stores/%s/authorize' % store.id if store else '/meli_login'
        environ = create_environ(path=path, base_url=origin, query_string=list(query),
                                 headers={'Cookie': 'cids=' + cids} if cids is not None else {})
        req = http.Request(http.HTTPRequest(environ))
        req.env = env or self.user_env
        req.db = None
        req.session = self.session if session is None else session
        with patch.object(controllers, 'request', req):
            if store:
                return self.controller.start(store.id)
            return self.controller.index(**req.httprequest.args.to_dict())

    def start(self, store, **kwargs):
        result = self.call(store, **kwargs)
        self.assertEqual(result.status_code, 303)
        url = urlsplit(result.location)
        self.assertEqual((url.scheme, url.netloc, url.path), ('https', 'auth.mercadolibre.com.mx', '/authorization'))
        params = dict(parse_qsl(url.query))
        self.assertEqual(params['redirect_uri'], 'https://erp.yingshi.dev/meli_login')
        self.assertEqual(params['code_challenge_method'], 'S256')
        self.assertRegex(params['state'], r'^store2_mx_[A-Za-z0-9_-]{43}$')
        self.assertNotIn('fake-secret', result.location)
        self.assertNotIn('code_verifier', params)
        return params

    def callback(self, params, **kwargs):
        return self.call(query=[('state', params['state']), ('code', 'fake-code')], **kwargs)

    def test_two_stores_reverse_callbacks(self):
        # Both tabs started from the same disk state before either saved.
        tab1, tab2 = self.session_snapshot(), self.session_snapshot()
        a = self.start(self.first, session=tab1)
        b = self.start(self.second, session=tab2)
        self.session = tab2  # last session save wins
        for params, store, seller in ((b, self.second, 812), (a, self.first, 711)):
            self.identity(seller)
            result = self.callback(params)
            self.assertEqual(result.status_code, 303)
            self.assertEqual(result.location, '/odoo/meli.independent.store/%s' % store.id)
            self.assertEqual(result.headers['Cache-Control'], 'no-store')
            self.assertEqual(result.headers['Referrer-Policy'], 'no-referrer')
            data = self.exchange.call_args.args[0]
            self.assertEqual(data['redirect_uri'], params['redirect_uri'])
            self.assertEqual(data['client_secret'], 'fake-secret')
            challenge = base64.urlsafe_b64encode(hashlib.sha256(data['code_verifier'].encode()).digest())
            self.assertEqual(challenge.rstrip(b'=').decode(), params['code_challenge'])
            self.assertIs(self.exchange.call_args.kwargs['route'], self.profile.call_args.kwargs['route'])
            self.assertIsNotNone(self.exchange.call_args.kwargs['route'])
            store.invalidate_recordset()
            self.assertEqual(store.seller_id, str(seller))
            self.assertEqual(store.token_version, 1)
            self.assertFalse(store.token_enabled)
            self.assertEqual(store.token_status, 'healthy')
        self.assertFalse(self.session.is_dirty)

    def test_wrong_browser_or_company(self):
        params = self.start(self.first)
        other = http.Session(dict(self.session), 'other-browser')
        self.assertEqual(self.callback(params, session=other).status_code, 400)
        company = self.env['res.company'].create({'name': 'Other company'})
        user = self.user_env.user.sudo()
        user.company_ids |= company
        self.env.flush_all()
        env = self.user_env(context={'allowed_company_ids': [company.id, self.first.company_id.id]})
        self.assertGreaterEqual(self.callback(params, env=env).status_code, 400)
        self.exchange.assert_not_called()

    def test_active_company_cookie_checked_twice(self):
        company = self.env['res.company'].create({'name': 'Second company'})
        user = self.user_env.user.sudo()
        user.company_ids |= company
        self.env.flush_all()
        switched = '%s-1' % company.id
        self.assertEqual(self.call(self.first, cids=switched).status_code, 400)
        params = self.start(self.first, cids='1-%s' % company.id)
        self.assertEqual(self.callback(params, cids=switched).status_code, 400)
        self.assertEqual(self.callback(params, cids='bad').status_code, 400)
        self.exchange.assert_not_called()
        self.assertEqual(self.callback(params, cids='1').status_code, 303)

    def test_expired_or_duplicate_state(self):
        params = self.start(self.first)
        for query in ([('code', 'test')], [('state', params['state'])] * 2 + [('code', 'test')],
                      [('state', params['state'])] + [('code', 'test')] * 2,
                      [('state', 'store2_mx_invalid'), ('code', 'test')]):
            self.assertEqual(self.call(query=query).status_code, 400)
        with self.assertRaises(AccessError):
            self.user_env['meli.oauth.attempt'].search([])
        attempt = self.env['meli.oauth.attempt'].sudo().search([('store_id', '=', self.first.id)])
        self.assertEqual(attempt.state_digest, hashlib.sha256(params['state'].encode()).hexdigest())
        attempt.expires_at = fields.Datetime.now() - timedelta(seconds=1)
        self.env.flush_all()
        self.assertEqual(self.callback(params).status_code, 400)
        self.exchange.assert_not_called()

    def test_cancel_and_supersede(self):
        old, new = self.start(self.first), self.start(self.first)
        self.assertEqual(self.callback(old).status_code, 400)
        result = self.call(query=[('state', new['state']), ('error', 'private-error')])
        self.assertNotIn(b'private-error', result.data)
        self.assertEqual(result.status_code, 400)
        self.assertEqual(self.callback(new).status_code, 400)
        self.exchange.assert_not_called()

    def test_concurrent_callback_exchanges_once(self):
        params = self.start(self.first)
        # Re-enter via another cursor with a pre-claim copy of the session,
        # while the first request is still waiting for its POST response.
        other = self.session_snapshot()
        def paused(*args, **kwargs):
            self.assertEqual(self.callback(params, session=other).status_code, 400)
            return response(self.grant)
        self.exchange.side_effect = paused
        self.assertEqual(self.callback(params).status_code, 303)
        self.assertEqual(self.callback(params).status_code, 400)
        self.exchange.assert_called_once()

    def test_wrong_seller_keeps_old_binding(self):
        self.assertEqual(self.callback(self.start(self.first)).status_code, 303)
        self.identity(712)
        self.assertGreaterEqual(self.callback(self.start(self.first)).status_code, 400)
        self.first.invalidate_recordset()
        self.assertEqual((self.first.seller_id, self.first.token_version), ('711', 1))
        self.identity(711)
        self.assertEqual(self.callback(self.start(self.first)).status_code, 303)
        self.first.invalidate_recordset()
        self.assertEqual(self.first.token_version, 2)

    def test_invalid_grant_or_profile(self):
        for change in ({'expires_in': True}, {'user_id': 0}, {'access_token': ''},
                       {'refresh_token': None}, {'token_type': 'wrong'}):
            self.exchange.return_value = response(dict(self.grant, **change))
            self.assertEqual(self.callback(self.start(self.first)).status_code, 400)
        self.profile.assert_not_called()
        self.identity(711)
        for profile in (dict(id=711, site_id='CBT'), dict(id=712, site_id='MLM')):
            self.profile.return_value = response(profile)
            self.assertEqual(self.callback(self.start(self.first)).status_code, 400)
        self.first.invalidate_recordset()
        self.assertFalse(self.first.seller_id or self.first.access_token or self.first.token_version)

    def test_refresh_in_progress(self):
        params = self.start(self.first)
        self.first.write({'token_status': 'pending', 'token_attempt': 'refresh'})
        self.env.flush_all()
        self.assertEqual(self.callback(params).status_code, 400)
        self.assertEqual(self.call(self.first).status_code, 400)
        self.exchange.assert_not_called()

    def test_lost_response_no_replay(self):
        params = self.start(self.first)
        other = self.session_snapshot()
        self.exchange.side_effect = requests.Timeout('synthetic-private-marker')
        result = self.callback(params)
        self.assertEqual(result.status_code, 502)
        self.assertNotIn(b'synthetic-private-marker', result.data)
        self.assertEqual(self.callback(params, session=other).status_code, 400)
        self.exchange.assert_called_once()
        attempt = self.env['meli.oauth.attempt'].sudo().search([('store_id', '=', self.first.id)])
        attempt.invalidate_recordset()  # claim and exchange use their own cursors
        self.assertEqual(attempt.stage, 'unknown')

    def test_source_gate_and_stale_version(self):
        self.assertGreaterEqual(self.call(self.first, origin='http://erp.yingshi.dev').status_code, 400)
        self.assertGreaterEqual(self.call(self.first, origin='https://other.test').status_code, 400)
        with patch.dict(os.environ, MELI_NODE_ROLE='replica'):
            self.assertGreaterEqual(self.call(self.first).status_code, 400)
        params = self.start(self.first)
        self.first.write({'token_version': 5})
        self.env.flush_all()
        self.assertEqual(self.callback(params).status_code, 400)
        self.exchange.assert_not_called()

    def test_global_and_legacy_callback(self):
        with patch.object(controllers.MercadoLibreLogin, 'index', return_value=http.Response('legacy')) as legacy:
            result = self.call(query=[('code', 'legacy-code')])
            self.assertEqual(result.location, '/odoo')
            self.assertNotIn(b'legacy', result.data)
            self.assertEqual(result.headers['Cache-Control'], 'no-store')
            self.start(self.first)
            self.assertEqual(self.call(query=[('code', 'missing-state')]).status_code, 400)
            legacy.assert_called_once()
        global_store = self.env['meli.independent.store'].create({'name': 'Cross border'})
        global_store.company_id.write(dict(mercadolibre_client_id='777', mercadolibre_secret_key='global'))
        params = dict(parse_qsl(urlsplit(self.call(global_store).location).query))
        self.assertTrue(params['state'].startswith('store2_global_'))
        self.profile.return_value = response(dict(id=711, site_id='CBT'))
        self.assertEqual(self.callback(params).status_code, 303)
        self.assertNotIn('route', self.exchange.call_args.kwargs)
        self.assertEqual(global_store.seller_id, '711')

    def test_callback_log_redaction(self):
        with self.assertLogs('werkzeug', level='INFO') as logs:
            for path in ('/meli_login', '/meli_login/'):
                logging.getLogger('werkzeug').info('"%s" %s', f'GET {path}?code=leak-marker&state=x HTTP/1.1', 303)
        self.assertNotIn('leak-marker', str(logs.output))
        with self.assertLogs('odoo.sql_db', level='INFO') as logs:
            logging.getLogger('odoo.sql_db').info('bad query: %s', 'UPDATE meli_independent_store SET access_token=leak-marker')
        self.assertNotIn('leak-marker', str(logs.output))
        with self.assertNoLogs(controllers.MercadoLibreLogin.__module__, level='INFO'):
            logging.getLogger(controllers.MercadoLibreLogin.__module__).info(
                'Meli: Authorize: REDIRECT_URI: example, code: leak-marker')


@tagged('post_install', '-at_install')
class TestOAuthHTTP(HttpCase):
    def test_expired_session_never_forwards_query(self):
        response = self.url_open('/meli_login?state=store2_mx_private-marker&code=private-marker',
                                 headers={'Accept-Language': 'es-MX'}, allow_redirects=False)
        self.assertEqual(response.status_code, 401)
        self.assertNotIn('Location', response.headers)
        self.assertNotIn('private-marker', response.text)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(response.headers['Referrer-Policy'], 'no-referrer')
