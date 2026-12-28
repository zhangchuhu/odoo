import base64
import hashlib
import logging
import re
import secrets
import time
from datetime import timedelta
from urllib.parse import urlencode
import requests
from markupsafe import escape
from psycopg2 import Error as DatabaseError
from odoo import fields, http, models, tools
from odoo.http import request
from odoo.exceptions import AccessDenied, UserError, ValidationError
from odoo.addons.meli_platform_adapter import api as platform_api, oauth
from odoo.addons.meli_platform_adapter.errors import PlatformError
from odoo.addons.meli_oerp.controllers.main import MercadoLibreLogin
from .models import MANAGER as GROUP
from .oauth_attempt import digest

KEY = 'meli_independent_oauth'
MX_PREFIX = 'store2_mx_'
MX_HOST = 'erp.yingshi.dev'
REDIRECT = 'https://' + MX_HOST + '/meli_login'
INVALID = 'Authorization unavailable or expired. Start again from the store page.'


def _redact_callback(record):
    # Odoo's CommonRequestHandler logs the complete request target via werkzeug.
    if '/meli_login' in str(record.msg) or '/meli_login' in str(record.args):
        record.msg = re.sub(r'(/meli_login/?)\?[^\s"]*', r'\1', record.getMessage())
        record.args = ()
    return True


def _suppress_legacy_code(record):
    # The installed connector logs the full code as an interpolated string.
    return not str(record.msg).startswith('Meli: Authorize: REDIRECT_URI:')


def _redact_store_sql(record):
    # Odoo interpolates the entire failed UPDATE, including both credentials.
    message = record.getMessage()
    if ('meli_independent_store' in message and ('access_token' in message or 'refresh_token' in message)
            and ('UPDATE ' in message or 'INSERT ' in message)):
        record.msg = 'Store credential update (SQL redacted)'
        record.args = ()
    return True


logging.getLogger('odoo.sql_db').addFilter(_redact_store_sql)
logging.getLogger('werkzeug').addFilter(_redact_callback)
logging.getLogger(MercadoLibreLogin.__module__).addFilter(_suppress_legacy_code)


def _private(response):
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


def _challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()


def _session_hash():
    # Odoo retains this random identifier on soft rotation and replaces it
    # on login/logout. Never persist a session cookie or its raw identifier.
    session_id = request.session.sid[:http.STORED_SESSION_BYTES]
    return tools.hmac(request.env(su=True), 'meli-local-session', (session_id, request.env.uid))


def _verifier(state_hash, session_hash):
    # Concurrent requests can overwrite each other's whole session file.
    # Derive the unique S256 verifier with a server secret instead of saving
    # it. Only a live, single-use attempt can authorize an exchange.
    return tools.hmac(request.env(su=True), 'meli-local-pkce', (session_hash, state_hash))


def _live_attempts(session_hash, state_hash=None):
    domain = [('user_id', '=', request.env.uid), ('session_digest', '=', session_hash),
              ('stage', 'in', ('pending', 'exchanging')), ('expires_at', '>', fields.Datetime.now())]
    if state_hash:
        domain.append(('state_digest', '=', state_hash))
    return request.env['meli.oauth.attempt'].sudo().search(domain, limit=1)


def _current_store(store):
    # Regular HTTP requests lack the active company context sent by RPC.
    # The first cids value selects a company but cannot grant membership.
    cookies = request.cookies.getlist('cids')
    if not cookies:
        return store if store.company_id == request.env.company else None
    if len(cookies) != 1 or not re.fullmatch(r'[1-9][0-9]*(?:[-,][1-9][0-9]*)*', cookies[0]):
        return None
    selected = re.split('[-,]', cookies[0])
    allowed = {str(company_id) for company_id in request.env.companies.ids}
    if selected[0] != str(store.company_id.id) or not set(selected) <= allowed:
        return None
    return store.with_context(allowed_company_ids=[store.company_id.id])


def _trusted_origin():
    return (request.httprequest.is_secure and request.httprequest.host == MX_HOST
            and request.httprequest.method == 'GET')


def _response_data(response):
    try:
        if response.status_code != 200:
            raise ValueError()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError()
        return data
    finally:
        response.close()


def _exchange_local(store, attempt_id, state_hash, session_hash, code):
    # A fresh snapshot under the refresh lock closes the claim/POST race.
    with store._token_transaction() as row:
        route, secret = row._local_authority()
        attempt = row.env['meli.oauth.attempt'].browse(attempt_id).exists()
        if not attempt._matches(row, state_hash, session_hash, 'exchanging'):
            return reply(INVALID)
        try:
            grant = _response_data(oauth.exchange({
                'grant_type': 'authorization_code', 'client_id': attempt.app_id,
                'client_secret': secret, 'code': code, 'redirect_uri': REDIRECT,
                'code_verifier': _verifier(state_hash, session_hash)}, route=route))
            seller = str(grant.get('user_id'))
            if (str(grant.get('token_type')).lower() != 'bearer'
                    or type(grant.get('expires_in')) is not int or not 0 < grant['expires_in'] <= 31536000
                    or not re.fullmatch(r'[1-9][0-9]*', seller)
                    or any(not isinstance(grant.get(k), str) or not grant[k].strip()
                           for k in ('access_token', 'refresh_token'))):
                raise ValueError()
            profile = _response_data(platform_api.request(
                'GET', '/users/me', token=grant['access_token'], timeout=30, route=route))
            if (str(profile.get('id')) != seller or profile.get('site_id') != 'MLM'
                    or not attempt._matches(row, state_hash, session_hash, 'exchanging')):
                raise ValueError()
            with row.env.cr.savepoint():
                row._accept_local_grant(grant, profile, attempt)
                attempt.stage = 'done'
        except (requests.RequestException, PlatformError):
            attempt.stage = 'unknown'
            return reply('No confirmed authorization result. Start a new authorization.', 502)
        except (ValueError, UserError):
            attempt.stage = 'rejected'
            return reply('Authorization failed. Check the seller and start a new authorization.')
    return _private(request.redirect('/odoo/meli.independent.store/%s' % store.id, code=303))


def reply(message, status=400):
    return _private(request.make_response(str(escape(message)), status=status,
                                          headers=[('Content-Type', 'text/plain; charset=utf-8')]))


def store_for_user(store_id):
    if not request.env.user.has_group(GROUP):
        return None
    return request.env['meli.independent.store'].search([('id', '=', store_id)], limit=1)


class CallbackErrors(models.AbstractModel):
    _inherit = 'ir.http'

    @classmethod
    def _handle_error(cls, exception):
        # HTTP dispatch normally forwards the complete URL to /web/login
        # before calling any auth='user' endpoint. Do not relay OAuth codes.
        if (isinstance(exception, (http.SessionExpiredException, AccessDenied))
                and request.httprequest.path.rstrip('/') == '/meli_login'):
            return reply('Session expired. Sign in and start a new authorization.', 401)
        return super()._handle_error(exception)


class StoreAuthorization(MercadoLibreLogin):
    @http.route('/meli/stores/<int:store_id>/authorize', type='http', auth='user', methods=['GET'])
    def start(self, store_id, **kw):
        store = store_for_user(store_id)
        if not store:
            return request.not_found()
        if store.account_type == 'local':
            return self._start_local(store)
        company = store.company_id.sudo()
        if not company.mercadolibre_client_id or not company.mercadolibre_secret_key:
            return reply('The Mercado Libre application credentials are missing.')
        state = 'store2_global_' + secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        redirect_uri = company.mercadolibre_redirect_uri
        request.session[KEY] = {'store': store.id, 'uid': request.env.uid, 'state': state,
                                'verifier': verifier, 'created': time.time(), 'redirect_uri': redirect_uri}
        url = 'https://global-selling.mercadolibre.com/authorization?' + urlencode({
            'client_id': company.mercadolibre_client_id, 'response_type': 'code',
            'redirect_uri': redirect_uri, 'state': state, 'code_challenge': _challenge(verifier),
            'code_challenge_method': 'S256'})
        return _private(request.redirect(url, local=False))

    def _start_local(self, store):
        store = _current_store(store)
        if not store or not _trusted_origin() or 'token_version' not in store._fields:
            return reply(INVALID)
        state = MX_PREFIX + secrets.token_urlsafe(32)
        state_hash = digest(state)
        session_hash = _session_hash()
        verifier = _verifier(state_hash, session_hash)
        try:
            app_id = store._begin_local_authorization(state_hash, session_hash)
        except (UserError, PlatformError, DatabaseError):
            return reply(INVALID)
        url = 'https://auth.mercadolibre.com.mx/authorization?' + urlencode({
            'client_id': app_id, 'response_type': 'code', 'redirect_uri': REDIRECT,
            'state': state, 'code_challenge': _challenge(verifier), 'code_challenge_method': 'S256'})
        return _private(request.redirect(url, local=False))

    def _finish_local(self, codes):
        if not _trusted_origin() or request.httprequest.path != '/meli_login':
            return reply(INVALID)
        state_hash = digest(codes['state'])
        session_hash = _session_hash()
        attempt = _live_attempts(session_hash, state_hash)
        if not attempt or attempt.stage != 'pending':
            return reply(INVALID)
        store = store_for_user(attempt.store_id.id)
        store = store and _current_store(store)
        if not store or 'token_version' not in store._fields:
            return reply(INVALID)
        cancelled = 'error' in codes or not codes.get('code')
        try:
            attempt_id = store._claim_local_authorization(state_hash, session_hash, cancelled)
            if not attempt_id:
                return reply('Authorization cancelled or denied.' if cancelled else INVALID)
            return _exchange_local(store, attempt_id, state_hash, session_hash, codes['code'])
        except (UserError, PlatformError, DatabaseError):
            # A failed commit must never trigger a second POST via ORM retry.
            return reply(INVALID)

    @http.route(['/meli_login'], type='http', auth='user', methods=['GET'], website=False, multilang=False)
    def index(self, **codes):
        args = request.httprequest.args
        if any(len(args.getlist(key)) != 1 for key in args) or request.httprequest.form:
            return reply(INVALID)
        state = codes.get('state', '')
        if state.startswith(MX_PREFIX):
            return self._finish_local(codes)
        if not state.startswith('store2_') and _live_attempts(_session_hash()):
            # meli_oerp uses str(datetime.now()) as its explicit legacy state.
            if not re.fullmatch(
                    r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d{6})?', state):
                return reply(INVALID)
        pending = request.session.get(KEY)
        if not pending and not state.startswith('store2_'):
            if 'error' in codes:
                return reply('Authorization was cancelled or denied.')
            result = super().index(**codes)
            # The legacy connector includes the code and both tokens in its
            # success HTML. Keep its exchange/side effects and discard that HTML.
            if codes.get('code') and result.status_code == 200:
                return _private(request.redirect('/odoo'))
            return _private(result)
        if (not pending or pending['uid'] != request.env.uid or
                time.time() - pending['created'] > 900 or not state.isascii() or
                not secrets.compare_digest(state, pending['state'])):
            return reply('Authorization session invalid or expired. Reopen the second store authorization link.')
        request.session.pop(KEY, None)
        store = store_for_user(pending['store'])
        if not store or store.account_type != 'global':
            return reply(INVALID)
        if codes.get('error') or not codes.get('code'):
            return reply('Authorization was cancelled or denied. Please retry from the store page.')
        company = store.company_id.sudo()
        try:
            response = oauth.exchange({
                'grant_type': 'authorization_code', 'client_id': company.mercadolibre_client_id,
                'client_secret': company.mercadolibre_secret_key, 'code': codes['code'],
                'redirect_uri': pending['redirect_uri'], 'code_verifier': pending['verifier']})
            response.raise_for_status()
            token = response.json()
            seller = str(token.get('user_id') or '')
            store._check_seller(seller)
            if not token.get('access_token') or not token.get('refresh_token'):
                return reply('Authorization returned incomplete credentials. Please retry.')
            response = platform_api.request('GET', '/users/me', token=token['access_token'], timeout=30)
            response.raise_for_status()
            profile = response.json()
            if str(profile.get('id')) != seller or profile.get('site_id') != 'CBT':
                return reply('Please authorize a Global Selling account matching this store.')
            store.sudo().write({'seller_id': seller, 'nickname': profile.get('nickname'),
                'access_token': token['access_token'], 'refresh_token': token['refresh_token'],
                'authorized_at': fields.Datetime.now(),
                'expires_at': fields.Datetime.now() + timedelta(seconds=int(token.get('expires_in', 21600))),
                'state': 'connected'})
        except ValidationError as error:
            return reply(str(error))
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return reply('Mercado Libre authorization could not be completed. Please retry from the store page.', 502)
        return _private(request.redirect('/odoo/meli.independent.store/%s' % store.id))
