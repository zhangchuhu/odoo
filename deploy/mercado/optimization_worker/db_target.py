"""Validate the configured endpoint and the connected server before any Mercado job."""
import os
from configparser import ConfigParser
from contextlib import closing
from pathlib import Path

IDENTITY_SQL = """SELECT current_database(), current_user, inet_server_port(),
    current_setting('cluster_name'), pg_is_in_recovery(), current_setting('transaction_read_only'),
    current_setting('mercado.deployment', true), current_setting('server_version_num')::int / 10000"""
LOCAL = ('mercado', 'ubuntu', 5433, '', False, 'off', None, 16)
CLOUD = ('mercado', 'mercado_app', 5432, 'mercado-cvm-gz', False, 'off', 'production', 16)


def expected_identity(options):
    overrides = ('PGHOST', 'PGHOSTADDR', 'PGPORT', 'PGDATABASE', 'PGUSER', 'PGPASSWORD',
                 'PGHOST_REPLICA', 'PGPORT_REPLICA', 'PGSERVICE', 'PGSERVICEFILE', 'PGOPTIONS')
    if any(key in os.environ for key in overrides):
        raise ValueError('PostgreSQL environment override refused')
    if options.get('db_replica_host') or options.get('db_replica_port'):
        raise ValueError('Unexpected database replica')
    # Odoo's parsed configuration uses a list, ConfigParser uses a string.
    if options.get('db_host') != '127.0.0.1' or options.get('db_name') not in ('mercado', ['mercado']):
        raise ValueError('Unexpected Mercado endpoint')
    endpoint = (str(options.get('db_port')), options.get('db_user'))
    if endpoint == ('5433', 'ubuntu'):
        return LOCAL
    if endpoint == ('15432', 'mercado_app'):
        return CLOUD
    raise ValueError('Unexpected Mercado role or port')


def check_cursor(cur, options):
    expected = expected_identity(options)
    cur.execute(IDENTITY_SQL)
    if cur.fetchone() != expected:
        raise ValueError('Unexpected PostgreSQL target or deployment state')


def connect_checked(options):
    import psycopg2
    expected_identity(options)
    connection = psycopg2.connect(host=options['db_host'], port=options['db_port'],
                                  dbname='mercado', user=options['db_user'],
                                  password=options['db_password'], connect_timeout=5)
    try:
        connection.autocommit = True
        with connection.cursor() as cur:
            check_cursor(cur, options)
        return connection
    except Exception:
        connection.close()
        raise


def probe(options):
    with closing(connect_checked(options)):
        pass


if __name__ == '__main__':
    conf = ConfigParser(interpolation=None)
    conf.read(Path(__file__).resolve().parents[3] / '.local/odoo.conf')
    probe(conf['options'])
