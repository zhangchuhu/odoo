import unittest
from unittest.mock import MagicMock, patch
from optimization_worker import odoo_launchd

LOCAL = dict(db_host='127.0.0.1', db_user='ubuntu', db_name='mercado', db_port='5433',
             http_interface='127.0.0.1', http_port='8069')
CLOUD = dict(LOCAL, db_user='mercado_app', db_port='15432')
CLOUD_ID = ('mercado', 'mercado_app', 5432, 'mercado-cvm-gz', False, 'off', 'production', 16)


class TargetTests(unittest.TestCase):
    def test_cloud_mode_does_not_spawn_old_postgres_even_when_down(self):
        odoo_launchd.validate_config(CLOUD)
        with patch.object(odoo_launchd.subprocess, 'run') as run, \
                patch('psycopg2.connect', side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                odoo_launchd.prepare_database(odoo_launchd.Path('/app'), dict(CLOUD, db_password='test'))
            run.assert_not_called()

    def test_local_launch_keeps_local_script(self):
        with patch.object(odoo_launchd.subprocess, 'run') as run, \
                patch('psycopg2.connect') as connect:
            connect.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = (
                'mercado', 'ubuntu', 5433, '', False, 'off', None, 16)
            odoo_launchd.prepare_database(odoo_launchd.Path('/app'), dict(LOCAL, db_password='test'))
            run.assert_called_once_with(['/app/.local/database.command'], check=True, timeout=35)

    def test_never_start_if_environment_can_redirect_odoo(self):
        for variable in ('PGPORT', 'PGUSER', 'PGDATABASE', 'PGHOST', 'PGHOSTADDR',
                         'PGSERVICE', 'PGOPTIONS', 'PGHOST_REPLICA', 'PGPORT_REPLICA'):
            with self.subTest(variable=variable), patch.dict('os.environ', {variable: 'override'}), \
                    patch.object(odoo_launchd.subprocess, 'run') as run:
                with self.assertRaises(ValueError):
                    odoo_launchd.validate_config(CLOUD)
                run.assert_not_called()
        with self.assertRaises(ValueError):
            odoo_launchd.validate_config(dict(CLOUD, db_replica_host='127.0.0.1'))

    def test_rejects_config_mismatch(self):
        for change in (dict(db_host='localhost'), dict(db_name='postgres'), dict(db_user='ubuntu'),
                       dict(db_port='5433'), dict(db_port='5432'), dict(db_user=None)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                odoo_launchd.validate_config(dict(CLOUD, **change))

    def test_validates_identity_and_fails_closed_for_trial_and_replica(self):
        from optimization_worker.db_target import check_cursor
        cur = MagicMock()
        cur.fetchone.return_value = CLOUD_ID
        check_cursor(cur, dict(CLOUD, db_name=['mercado'], db_port=15432))
        for pos, bad in enumerate(('postgres', 'ubuntu', 15432, '', True, 'on', 'trial', 15)):
            cur.fetchone.return_value = CLOUD_ID[:pos] + (bad,) + CLOUD_ID[pos+1:]
            with self.subTest(pos=pos), self.assertRaises(ValueError):
                check_cursor(cur, CLOUD)
        cur.fetchone.return_value = CLOUD_ID
        with self.assertRaises(ValueError):
            check_cursor(cur, LOCAL)
