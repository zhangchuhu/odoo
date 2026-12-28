"""Forced SSH command on the OAuth host. Only explicitly enabled stores."""
import json
import os
import sys
from contextlib import closing
from datetime import datetime, timedelta

import psycopg2
from psycopg2.extras import RealDictCursor


GLOBAL = """
    SELECT id, company_id, seller_id, marketplace_seller_id, site, logistic_type,
           token_version AS version, token_status AS status, expires_at, authorized_at
    FROM meli_independent_store
    WHERE account_type='global' AND token_role='source' AND token_enabled
      AND state='connected' AND company_id=1
      AND seller_id <> '' AND marketplace_seller_id <> '' AND site <> '' AND logistic_type <> ''
      AND coalesce(token_binding->>'account_type', 'global')='global'
      AND coalesce(token_binding->>'schema_version', '1')='1'
      AND NOT (token_binding ?| array['oauth_app_id','egress_code'])
      AND token_binding @> jsonb_build_object(
           'company_id', company_id, 'seller_id', seller_id,
           'marketplace_seller_id', marketplace_seller_id, 'site', site,
           'logistic_type', logistic_type)
"""

LOCAL = """
    SELECT id, 2 AS schema_version, company_id, account_type, seller_id, site, oauth_app_id, egress_code,
           token_version AS version, token_status AS status, expires_at, authorized_at
    FROM meli_independent_store
    WHERE account_type='local' AND token_role='source' AND token_enabled
      AND state='connected' AND company_id=1 AND site='MLM' AND egress_code='mx_01'
      AND seller_id ~ '^[0-9]+$' AND oauth_app_id=%s AND id=ANY(%s)
      AND token_version > 0 AND (token_status <> 'healthy' OR token_verified_at IS NOT NULL)
      AND token_binding @> jsonb_build_object(
           'schema_version', 2, 'company_id', company_id, 'account_type', account_type,
           'seller_id', seller_id, 'site', site, 'oauth_app_id', oauth_app_id, 'egress_code', egress_code)
"""


def _request(payload):
    if not isinstance(payload, dict):
        raise ValueError
    versions, query, args = payload, GLOBAL, ()
    if 'schema_version' in payload:
        if (set(payload) != {'schema_version', 'versions'} or type(payload['schema_version']) is not int
                or payload['schema_version'] != 2 or os.getenv('MELI_NODE_ROLE') != 'source'
                or os.getenv('MELI_MX_ENABLED') != '1'):
            raise ValueError
        app_id = os.environ['MELI_MX_CLIENT_ID']
        ids = [int(value) for value in os.environ['MELI_MX_PILOT_STORE_IDS'].split(',')]
        if not app_id.isascii() or not app_id.isdigit() or not all(i > 0 for i in ids):
            raise ValueError
        versions, query, args = payload['versions'], LOCAL, (app_id, ids)
    if not isinstance(versions, dict) or len(versions) > 500:
        raise ValueError
    for key, version in versions.items():
        if not key.isascii() or not key.isdigit() or type(version) is not int or version < -2:
            raise ValueError
    return versions, query, args


def export(payload):
    versions, query, args = _request(payload)
    result = {}
    with closing(psycopg2.connect(dbname='mercado', user='ubuntu', host='/var/run/postgresql',
                                  port=5432, connect_timeout=5)) as conn:
        conn.set_session(readonly=True, isolation_level='REPEATABLE READ')
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SET LOCAL statement_timeout = '5s'")
            cur.execute(query, args)
            for row in cur.fetchall():
                key = str(row['id'])
                if key not in versions:
                    continue
                # -2 is metadata only, -1 forces readback. No refresh credentials
                # or application secrets are selected, even on a full sync.
                version = versions[key]
                if (row['status'] == 'healthy' and row['expires_at']
                        and row['expires_at'] > datetime.utcnow() + timedelta(minutes=5)
                        and -2 < version < row['version']):
                    cur.execute("SELECT access_token FROM meli_independent_store WHERE id=%s", (row['id'],))
                    row['access_token'] = cur.fetchone()['access_token']
                result[key] = row
    return result


if __name__ == '__main__':
    try:
        print(json.dumps(export(json.loads(sys.stdin.buffer.read(32768))), default=str))
    except Exception:
        sys.exit(1)
