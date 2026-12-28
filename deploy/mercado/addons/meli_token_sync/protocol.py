"""OAuth and SSH boundaries. Never put response bodies or headers in errors."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess

import requests

from odoo.addons.meli_platform_adapter import routing
from odoo.addons.meli_platform_adapter.errors import PlatformError

API = 'https://api.mercadolibre.com'
IDENTITY = ('company_id', 'seller_id', 'marketplace_seller_id', 'site', 'logistic_type')
BLOCKED = {'identity', 'invalid_grant', 'invalid_client', 'unknown', 'pending', 'unverified'}
CONFIG = Path.home() / '.config' / 'meli-token-sync' / 'ssh_config'


class Failure(Exception):
    def __init__(self, code, delay=0):
        self.code = code
        self.delay = delay
        super().__init__(code)


def matches(expected, remote):
    if not isinstance(expected, dict) or not isinstance(remote, dict):
        return False
    if expected.get('account_type') == 'local':
        seller = expected.get('seller_id')
        app = expected.get('oauth_app_id')
        if not all(isinstance(v, str) and v.isascii() and v.isdigit() for v in (seller, app)):
            return False
        required = dict(schema_version=2, company_id=1, account_type='local', seller_id=seller,
                        site='MLM', oauth_app_id=app, egress_code='mx_01')
        return all(type(row.get(k)) is type(v) and row[k] == v
                   for row in (expected, remote) for k, v in required.items())
    for row in (expected, remote):
        if (row.get('account_type', 'global') != 'global' or row.get('schema_version', 1) != 1
                or row.get('egress_code') or row.get('oauth_app_id')):
            return False
    return all(expected.get(key) and expected[key] == remote.get(key) for key in IDENTITY)


def _local_proxy(identity):
    try:
        proxy = routing.route_for_identity(identity).proxies
    except PlatformError:
        raise Failure('route') from None
    if not proxy or not proxy.get('https'):
        raise Failure('route')
    return proxy


def verify(token, identity, sample=False):
    if not matches(identity, identity):
        raise Failure('identity')
    local = identity.get('account_type') == 'local'
    with requests.Session() as session:
        options = {}
        if local:
            session.trust_env = False
            options['proxies'] = _local_proxy(identity)
        session.headers['Authorization'] = 'Bearer ' + token

        def get(path, params=None):
            try:
                with session.get(API + path, params=params, timeout=(4, 10), allow_redirects=False, **options) as response:
                    if response.status_code == 401:
                        raise Failure('unauthorized')
                    if response.status_code != 200:
                        raise Failure('verify_http_' + str(response.status_code))
                    data = response.json()
                    if not isinstance(data, dict):
                        raise Failure('unverified')
                    return data
            except (requests.RequestException, ValueError):
                raise Failure('verify_network') from None

        seller = identity['seller_id']
        profile = get('/users/me')
        if str(profile.get('id')) != seller or (local and profile.get('site_id') != 'MLM'):
            raise Failure('identity')
        child = seller if local else identity['marketplace_seller_id']
        prefix = '' if local else '/marketplace'
        if not local:
            mapping = get('/marketplace/users/' + seller)
            markets = mapping.get('marketplaces')
            if str(mapping.get('user_id')) != seller or not isinstance(markets, list):
                raise Failure('identity')
            eligible = [m for m in markets if isinstance(m, dict)
                        and str(m.get('user_id')) == child and m.get('site_id') == identity['site']
                        and m.get('logistic_type') == identity['logistic_type']]
            if len(eligible) != 1:
                raise Failure('identity')
        if sample:
            items = get(prefix + '/users/' + child + '/items/search', {'limit': 1}).get('results')
            if not isinstance(items, list):
                raise Failure('unverified')
            if not items:
                raise Failure('no_sample')
            item_id = items[0]
            if not isinstance(item_id, str) or not item_id.startswith(identity['site']) or not item_id[3:].isdigit():
                raise Failure('identity')
            item = get(prefix + '/items/' + item_id)
            if (item.get('id') != item_id or str(item.get('seller_id')) != child
                    or item.get('site_id') != identity['site']):
                raise Failure('identity')
            return item_id


def exchange(company, seller, refresh_token, *, identity=None):
    options = {}
    if identity is not None:
        if not matches(identity, identity) or identity.get('account_type') != 'local' or identity['seller_id'] != seller:
            raise Failure('identity')
        options['proxies'] = _local_proxy(identity)
        try:
            routing.require_node('source')
            client_id, secret = routing.local_app()
        except PlatformError:
            raise Failure('invalid_client') from None
        if client_id != identity['oauth_app_id'] or not secret:
            raise Failure('invalid_client')
    else:
        client_id, secret = company.mercadolibre_client_id, company.mercadolibre_secret_key
    # The intent is already committed. Once sent, a lost reply must never lead
    # to a second exchange of the same refresh token.
    with requests.Session() as session:
        session.trust_env = False
        try:
            with session.post(API + '/oauth/token', data={
                'grant_type': 'refresh_token', 'refresh_token': refresh_token,
                'client_id': client_id,
                'client_secret': secret,
            }, timeout=(8, 30), allow_redirects=False, **options) as response:
                if response.status_code == 429 and identity is None:
                    retry = response.headers.get('Retry-After', '')
                    raise Failure('rate_limited', max(300, int(retry) if retry.isdigit() else 300))
                data = response.json()
                if not isinstance(data, dict):
                    raise Failure('unknown')
                if response.status_code in (400, 401) and data.get('error') in ('invalid_grant', 'invalid_client'):
                    raise Failure(data['error'])
                if response.status_code != 200:
                    raise Failure('unknown')
        except requests.ConnectTimeout:
            raise Failure('connect_timeout') from None
        except (requests.RequestException, ValueError):
            raise Failure('unknown') from None
    if str(data.get('user_id')) != seller:
        raise Failure('identity')
    if (type(data.get('expires_in')) is not int or not 0 < data['expires_in'] <= 31536000
            or not all(isinstance(data.get(k), str) and data[k] for k in ('access_token', 'refresh_token'))):
        raise Failure('unknown')
    if identity is not None and (str(data.get('token_type')).lower() != 'bearer'
                                 or data['refresh_token'] == refresh_token):
        raise Failure('unknown')
    return data


def pull(versions, *, local=False):
    payload = dict(schema_version=2, versions=versions) if local else versions
    # A dedicated key is restricted to the read-only exporter on the server.
    try:
        result = subprocess.run(
            ['/usr/bin/ssh', '-F', str(CONFIG), '-v', 'meli-token-source'],
            input=json.dumps(payload), capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise Failure('ssh_timeout') from None
    except OSError:
        raise Failure('ssh_config') from None
    if result.returncode:
        stage = 'connect'
        for marker, name in [('Connection established.', 'tcp'), ('Remote protocol version', 'banner'),
                             ('SSH2_MSG_NEWKEYS received', 'key_exchange'), ('Authenticated to ', 'authenticated'),
                             ('Entering interactive session', 'session')]:
            if marker in result.stderr:
                stage = name
        raise Failure('ssh_' + stage)
    try:
        data = json.loads(result.stdout)
        if not isinstance(data, dict) or set(data) - set(versions):
            raise Failure('invalid_export')
        for key, row in data.items():
            if (not isinstance(row, dict) or 'refresh_token' in row or 'client_secret' in row
                    or (versions[key] == -2 and 'access_token' in row)
                    or (row.get('account_type', 'global') != ('local' if local else 'global'))):
                raise Failure('invalid_export')
        return data
    except ValueError:
        raise Failure('invalid_export') from None


def check_export(row, identity, remote_id, version, now):
    if not isinstance(row, dict) or type(row.get('id')) is not int or row.get('id') != remote_id or not matches(identity, row):
        raise Failure('identity')
    if 'refresh_token' in row or 'client_secret' in row:
        raise Failure('invalid_export')
    if type(row.get('version')) is not int or row['version'] < max(1, version):
        raise Failure('version_regression')
    if row.get('status') != 'healthy':
        code = row.get('status')
        raise Failure(code if code in BLOCKED else 'source_unavailable')
    try:
        expiry = datetime.fromisoformat(row['expires_at'])
        if expiry <= now + timedelta(minutes=5):
            raise Failure('source_expiring')
    except (KeyError, TypeError, ValueError):
        raise Failure('invalid_export') from None
    return expiry
