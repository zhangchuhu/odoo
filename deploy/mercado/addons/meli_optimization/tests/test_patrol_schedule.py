from datetime import date, datetime
from unittest.mock import patch
from uuid import uuid4

from psycopg2.errors import SerializationFailure

from odoo import api, fields, sql_db, SUPERUSER_ID
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged, TransactionCase
from odoo.tests.common import new_test_user
from odoo.tools import mute_logger

from ..models.optimization import PREFIX


DUE = datetime(2026, 12, 28, 18)
ENABLED = 'meli_optimization.patrol_enabled'


def key():
    return str(uuid4())


def shop_vals(number):
    return dict(name='Patrol shop', state='connected', seller_id=str(number), marketplace_seller_id=str(number + 1),
                site='MLM', logistic_type='fulfillment', access_token='synthetic')


@tagged('post_install', '-at_install')
class TestPatrolSchedule(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.editor = new_test_user(cls.env, 'patrol_editor',
                                   'meli_optimization.group_editor,meli_bff.group_reader,meli_oerp.group_mercadolibre_manager',
                                   context={'no_reset_password': True})
        cls.ui = cls.env[PREFIX + 'case'].with_user(cls.editor)
        cls.shop = cls.env['meli.independent.store'].create(shop_vals(221))
        cls.values = dict(shop_id=cls.shop.id, name='Morning')
        cls.config = cls.env['ir.config_parameter']

    def activate(self, values=None):
        saved = self.ui.workbench_patrol_save(values or self.values, 0, key())
        self.assertEqual(saved['state'], 'draft')
        with patch.object(fields.Datetime, 'now', return_value=datetime(2026, 12, 28, 17)):
            self.ui.workbench_patrol_resume(saved['id'], saved['rev'], key())
        return self.env[PREFIX + 'patrol.policy'].browse(saved['id'])

    def test_styling_policy_scope_defaults_and_freeze(self):
        smart = dict(self.values, styling_mode='coordinate', allow_restyle=True)
        with self.assertRaises(ValidationError):
            self.ui.workbench_patrol_save(smart, 0, key())
        self.config.set_param('meli_optimization.styling_shop_ids', str(self.shop.id))
        with self.assertRaises(ValidationError):
            self.ui.workbench_patrol_save(dict(smart, styling_mode='strict'), 0, key())
        self.config.set_param(ENABLED, '1')
        policy = self.activate(smart)
        self.ui.workbench_patrol_save(dict(self.values, id=policy.id), policy.revision, key())
        run = self.ui.workbench_patrol_run(policy.id, policy.revision, key())
        current = self.env[PREFIX + 'patrol.run'].browse(run['run_id'])
        self.ui.workbench_patrol_save(dict(self.values, id=policy.id, styling_mode='strict'), policy.revision, key())
        self.assertEqual(current.criteria['styling_mode'], 'coordinate')
        self.assertTrue(current.criteria['allow_restyle'])
        self.assertFalse(policy.allow_restyle)
        self.assertFalse(current.criteria['allow_fallback'])

    def test_fallback_policy_snapshot_and_replay(self):
        self.config.set_param('meli_optimization.styling_shop_ids', str(self.shop.id))
        self.config.set_param(ENABLED, '1')
        smart = dict(self.values, styling_mode='restyle', allow_fallback=True)
        for invalid in (dict(smart, styling_mode='strict'), dict(smart, allow_fallback=1)):
            with self.assertRaises(ValidationError):
                self.ui.workbench_patrol_save(invalid, 0, key())
        policy = self.activate(smart)
        self.assertTrue(policy.allow_fallback)
        preview_key = key()
        preview = self.ui.workbench_patrol_preview(smart, preview_key)
        with self.assertRaises(ValidationError):
            self.ui.workbench_patrol_preview(dict(smart, allow_fallback=False), preview_key)
        self.ui.workbench_patrol_save(dict(self.values, id=policy.id), policy.revision, key())
        run = self.ui.workbench_patrol_run(policy.id, policy.revision, key())
        self.ui.workbench_patrol_save(dict(smart, id=policy.id, allow_fallback=False), policy.revision, key())
        self.assertFalse(policy.allow_fallback)
        for snapshot in (preview, run):
            criteria = self.env[PREFIX + 'patrol.run'].browse(snapshot['run_id']).criteria
            self.assertTrue(criteria['allow_fallback'])
            self.assertFalse(criteria['allow_restyle'])

    def test_due_once_and_manual_replay(self):
        policy = self.activate()
        self.assertEqual(policy.next_run_at, DUE)
        self.assertFalse(self.env[PREFIX + 'patrol.run'].search_count([]))
        self.config.set_param('meli_optimization.patrol_publish_enabled', '1')
        self.assertEqual(policy._cron_patrol_due(DUE), 0)
        with self.assertRaises(AccessError):
            self.ui.workbench_patrol_run(policy.id, policy.revision, key())
        self.config.set_param('meli_optimization.patrol_publish_enabled', '0')
        self.config.set_param(ENABLED, '1')
        first, second = policy._cron_patrol_due(DUE), policy._cron_patrol_due(DUE)
        self.assertEqual((first, second), (1, 0))
        self.assertEqual(policy.next_run_at, datetime(2026, 12, 29, 18))
        runs = self.env[PREFIX + 'patrol.run']
        scheduled, = runs.search([])
        self.assertEqual(scheduled.business_date, date(2026, 12, 29))
        self.assertEqual(scheduled.actor_id, self.editor)
        self.assertEqual(scheduled.seller_id, self.shop.seller_id)
        self.assertEqual(scheduled.criteria['stock_gt'], 15)
        self.assertFalse(scheduled.started_at)
        scheduled._set(dict(state='complete'))
        args = policy.id, policy.revision, key()
        manual = self.ui.workbench_patrol_run(*args)
        self.assertNotEqual(manual['run_id'], scheduled.id)
        retry = self.ui.workbench_patrol_run(*args)
        self.assertEqual(retry['run_id'], manual['run_id'])
        self.assertEqual(runs.search_count([]), 2)
        with self.assertRaises(ValidationError):
            self.ui.workbench_patrol_preview(self.values, args[-1])
        cases_before_preview = self.ui.search_count([])
        self.config.set_param(ENABLED, '0')
        preview_args = dict(self.values, stock_gt=18), key()
        preview = self.ui.with_context(default_state='complete').workbench_patrol_preview(*preview_args)
        self.assertEqual(preview, self.ui.workbench_patrol_preview(*preview_args))
        read = runs.browse(preview['run_id'])
        self.assertEqual((read.mode, read.state, read.criteria['stock_gt']), ('preview', 'queued', 18))
        self.assertFalse(read.policy_id)
        self.assertEqual(self.ui.search_count([]), cases_before_preview)

    def test_catchup_coalescing_and_pause(self):
        policy = self.activate()
        self.config.set_param(ENABLED, '1')
        self.assertEqual(policy._cron_patrol_due(datetime(2027, 1, 2, 16)), 1)
        run, = self.env[PREFIX + 'patrol.run'].search([])
        self.assertEqual(run.business_date, date(2027, 1, 2))
        self.assertEqual(policy.next_run_at, datetime(2027, 1, 2, 18))
        line = self.env[PREFIX + 'patrol.line']._append(dict(run_id=run.id, item_id='MLM12', variant_key='blue',
                                                            state='approved'))
        run._set(dict(state='scanning'))
        self.assertEqual(policy._cron_patrol_due(policy.next_run_at), 0)
        self.assertEqual(policy.next_run_at, datetime(2027, 1, 3, 18))
        self.assertEqual(policy.diagnostic, 'scan_in_progress')
        self.assertEqual(policy.last_merge['run_id'], run.id)
        manual = policy.id, policy.revision, key()
        self.assertEqual(self.ui.workbench_patrol_run(*manual)['run_id'], run.id)
        self.assertEqual(run.search_count([]), 1)
        run._set(dict(state='complete'))
        pause = policy.id, policy.revision, key()
        receipt = self.ui.workbench_patrol_pause(*pause)
        self.assertEqual(self.ui.workbench_patrol_pause(*pause), receipt)
        self.assertFalse(policy.next_run_at)
        self.assertEqual(policy._cron_patrol_due(datetime(2027, 1, 4, 18)), 0)
        self.assertEqual(self.ui.workbench_patrol_run(*manual)['run_id'], run.id)
        self.assertEqual(line.state, 'approved')
        with self.assertRaises(ValidationError):
            self.ui.workbench_patrol_resume(policy.id, policy.revision, pause[-1])

    def test_changed_time_cannot_repeat_a_merged_business_day(self):
        policy = self.activate()
        self.config.set_param(ENABLED, '1')
        with patch.object(fields.Datetime, 'now', return_value=datetime(2026, 12, 28, 17, 30)):
            manual = self.ui.workbench_patrol_run(policy.id, policy.revision, key())
        self.assertEqual(policy._cron_patrol_due(DUE), 0)
        run = self.env[PREFIX + 'patrol.run'].browse(manual['run_id'])
        run._set(dict(state='complete'))
        with patch.object(fields.Datetime, 'now', return_value=datetime(2026, 12, 28, 18, 30)):
            updated = dict(self.values, id=policy.id, local_time='03:00', stock_gt=21)
            self.ui.workbench_patrol_save(updated, policy.revision, key())
        self.assertEqual(policy._cron_patrol_due(datetime(2026, 12, 28, 19)), 0)
        self.assertEqual(run.criteria['stock_gt'], 15)
        self.assertEqual(policy.next_run_at, datetime(2026, 12, 29, 19))

    def test_revoked_owner_blocks_scheduling_until_restored(self):
        policy = self.activate()
        self.config.set_param(ENABLED, '1')
        self.editor.write({'active': False})
        self.assertEqual(policy._cron_patrol_due(DUE), 0)
        self.assertTrue(policy.diagnostic)
        self.assertFalse(policy.last_run_id)
        self.editor.write({'active': True})
        self.assertEqual(policy._cron_patrol_due(datetime(2027, 1, 1, 18)), 1)
        self.assertEqual(policy.last_run_id.business_date, date(2027, 1, 2))
        self.assertFalse(policy.diagnostic)

    def test_validation_and_replay(self):
        save = self.ui.workbench_patrol_save
        for bad in [dict(stock_gt=True), dict(days_gt=-1), dict(orders_lt=0), dict(local_time='24:00'),
                    dict(timezone='Not/AZone'), dict(size_mode='both'), dict(actor_id=self.env.uid)]:
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                save(dict(self.values, **bad), 0, key())
        args = self.values, 0, key()
        saved = save(*args)
        with self.assertRaises(ValidationError):
            save(dict(self.values, name='Other'), 0, args[-1])
        values = dict(self.values, id=saved['id'], size_mode='intact', days_gt=0)
        update = values, saved['rev'], key()
        changed = save(*update)
        self.assertEqual(save(*args), saved)
        self.assertEqual(save(*update), changed)
        with self.assertRaises(ValidationError):
            save(values, saved['rev'], key())
        row, = self.ui.workbench_patrol_policies()['rows']
        self.assertEqual((row['days_gt'], row['size_mode'], row['rev']), (0, 'intact', changed['rev']))
        self.assertEqual((row['timezone'], row['local_time'], row['orders_lt']), ('Asia/Shanghai', '02:00', 3))

    def test_access_and_identity(self):
        policy = self.activate()
        self.config.set_param(ENABLED, '1')
        foreign = self.shop.create(dict(shop_vals(223), company_id=self.env['res.company'].create({'name': 'Other'}).id))
        with self.assertRaises(AccessError):
            self.ui.workbench_patrol_preview(dict(self.values, shop_id=foreign.id), key())
        with self.assertRaises(AccessError):
            self.ui.workbench_patrol_preview(dict(self.values, id=policy.id + 1), key())
        with self.assertRaises(AccessError):
            policy.with_user(self.editor).read(['name'])
        with self.assertRaises(AccessError):
            policy.create({})
        with self.assertRaises(ValidationError):
            self.ui.workbench_patrol_save(dict(self.values, id=policy.id, shop_id=self.shop.create(shop_vals(225)).id),
                                         policy.revision, key())
        self.shop.write({'seller_id': '333'})
        self.assertEqual(self.ui.workbench_patrol_policies()['total'], 0)
        with self.assertRaises(AccessError):
            self.ui.workbench_patrol_run(policy.id, policy.revision, key())
        self.assertEqual(policy._cron_patrol_due(DUE), 0)
        self.assertTrue(policy.diagnostic)


@tagged('post_install', '-at_install')
class TestPatrolScheduleRace(TransactionCase):
    def setUp(self):
        super().setUp()
        if self.env.cr.dbname != 'odoo_opt_test':
            self.skipTest('Requires disposable cluster')
        db = sql_db.db_connect(self.env.cr.dbname)
        with db.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            shop = env['meli.independent.store'].create(shop_vals(241))
            editor = new_test_user(env, 'patrol_race',
                                   'meli_optimization.group_editor,meli_bff.group_reader,meli_oerp.group_mercadolibre_manager',
                                   context={'no_reset_password': True})
            ui = env[PREFIX + 'case'].with_user(editor)
            saved = ui.workbench_patrol_save(dict(name='Race', shop_id=shop.id), 0, key())
            with patch.object(fields.Datetime, 'now', return_value=datetime(2026, 12, 28, 17)):
                self.saved = ui.workbench_patrol_resume(saved['id'], saved['rev'], key())
            env['ir.config_parameter'].set_param(ENABLED, '1')
            cr.commit()
        self.addCleanup(self.clean, db, shop.id, editor.id)
        self.db, self.shop_id, self.editor_id = db, shop.id, editor.id

    def test_two_transactions_due(self):
        with self.db.cursor() as first, self.db.cursor() as second:
            second.execute("SET LOCAL lock_timeout='2s'")
            policies = [api.Environment(c, SUPERUSER_ID, {})[PREFIX + 'patrol.policy'] for c in (first, second)]
            self.assertEqual([p._cron_patrol_due(DUE) for p in policies], [1, 0])
            first.commit()
            second.commit()
        with self.db.cursor() as cr:
            runs = api.Environment(cr, SUPERUSER_ID, {})[PREFIX + 'patrol.run']
            self.assertEqual(runs.search_count([('shop_id', '=', self.shop_id)]), 1)

    @mute_logger('odoo.sql_db')
    def test_stale_snapshot_cannot_reuse_merged_key_across_policies(self):
        def operator(cr):
            return api.Environment(cr, self.editor_id, {})[PREFIX + 'case']

        with self.db.cursor() as cr:
            ui = operator(cr)
            another = ui.workbench_patrol_save(dict(name='Second', shop_id=self.shop_id), 0, key())
            active = ui.workbench_patrol_resume(another['id'], another['rev'], key())
            initial = ui.workbench_patrol_run(self.saved['id'], self.saved['rev'], key())
            cr.commit()
        request = key()
        first = self.saved['id'], self.saved['rev'], request
        second = active['id'], active['rev'], request
        with self.db.cursor() as stale, self.db.cursor() as winner:
            stale.execute('SELECT 1')
            receipt = operator(winner).workbench_patrol_run(*first)
            self.assertEqual(receipt, dict(run_id=initial['run_id'], merged=True))
            winner.commit()
            with self.assertRaises(SerializationFailure):
                operator(stale).workbench_patrol_run(*second)
            stale.rollback()
        with self.db.cursor() as cr:
            ui = operator(cr)
            self.assertEqual(ui.workbench_patrol_run(*first), receipt)
            with self.assertRaises(ValidationError):
                ui.workbench_patrol_run(*second)
            runs = ui.env[PREFIX + 'patrol.run'].sudo()
            self.assertEqual(runs.search_count([('shop_id', '=', self.shop_id)]), 1)

    @staticmethod
    def clean(db, shop_id, editor_id):
        with db.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            cr.execute('UPDATE meli_optimization_patrol_policy SET last_run_id=NULL WHERE shop_id=%s', [shop_id])
            cr.execute('DELETE FROM meli_optimization_patrol_run WHERE shop_id=%s', [shop_id])
            cr.execute('DELETE FROM meli_optimization_patrol_policy WHERE shop_id=%s', [shop_id])
            cr.execute('DELETE FROM meli_independent_store WHERE id=%s', [shop_id])
            env['ir.config_parameter'].set_param(ENABLED, False)
            env['res.users'].browse(editor_id).unlink()
            cr.commit()
