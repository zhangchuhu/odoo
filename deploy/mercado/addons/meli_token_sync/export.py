"""Forced SSH command on the OAuth host. Only explicitly enabled stores."""
import json
import sys
from contextlib import closing
from datetime import datetime, timedelta

import psycopg2
from psycopg2.extras import RealDictCursor


def export(versions):
    if not isinstance(versions, dict) or len(versions) > 500:
        raise ValueError
    result = {}
    with closing(psycopg2.connect(dbname='mercado', user='ubuntu', host='/var/run/postgresql',
                                  port=5432, connect_timeout=5)) as conn:
        conn.set_session(readonly=True, isolation_level='REPEATABLE READ')
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SET LOCAL statement_timeout = '5s'")
            cur.execute("""SELECT id, company_id, seller_id, marketplace_seller_id, site, logistic_type,
                         token_version AS version, token_status AS status, expires_at, authorized_at
                         FROM meli_independent_store WHERE token_role='source' AND token_enabled
                         AND state='connected' AND company_id=1
                         AND token_binding @> jsonb_build_object(
                            'company_id', company_id, 'seller_id', seller_id,
                            'marketplace_seller_id', marketplace_seller_id, 'site', site,
                            'logistic_type', logistic_type)""")
            for row in cur.fetchall():
                key = str(row['id'])
                if key not in versions:
                    continue
                # -2 is metadata only, -1 forces readback. No refresh credentials
                # or application secrets are selected, even on a full sync.
                version = versions[key]
                if type(version) is not int:
                    raise ValueError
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
