from contextlib import contextmanager, nullcontext
from datetime import timedelta
from unittest.mock import patch

from odoo import api, fields, sql_db, SUPERUSER_ID
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from ..models.optimization import PREFIX
from ..models.patrol_run import RUN, LINE
from .test_patrol_schedule import key, shop_vals


@tagged('post_install', '-at_install')
class TestPatrolDispatch(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.actor = new_test_user(cls.env, 'patrol_dispatcher',
                                  'meli_optimization.group_editor,meli_bff.group_reader,meli_oerp.group_mercadolibre_manager',
                                  context={'no_reset_password': True})
        cls.job = cls.env[PREFIX + 'case']
        cls.shop = cls.env['meli.independent.store'].create(shop_vals(271))
        cls.now = fields.Datetime.now()

    def preview(self, shop=None):
        values = dict(name='Dispatch', shop_id=(shop or self.shop).id)
        result = self.job.with_user(self.actor).workbench_patrol_preview(values, key())
        return self.env[RUN].browse(result['run_id'])

    def handler(self, method='_patrol_scan_step', fn=None):
        def advance(ui, row):
            self.assertEqual(ui.env.uid, self.actor.id)
            self.assertFalse(ui.env.su)
            self.assertEqual(ui.env.companies.ids, [self.shop.company_id.id])
            row._set(dict(state='complete'))
            return dict(state=row.state)
        return patch.object(type(self.job), method, fn or advance, create=True)

    def prepare_scan(self):
        run = self.preview()
        run._set(dict(state='scanning', started_at=self.now, checkpoint=dict(stage='verify', offset=0)))
        claim = self.job._patrol_claim('scan', self.now)
        with patch.object(type(self.job), '_patrol_scan_snapshot', return_value=({}, lambda *_: None), create=True):
            snapshot, get = self.job._patrol_scan_prepare(claim)
        self.assertTrue(callable(get))
        return run, claim, snapshot

    def test_apply_rechecks_scope(self):
        for change in ('seller', 'actor', 'lease'):
            with self.subTest(change=change):
                run, claim, snapshot = self.prepare_scan()
                if change == 'lease':
                    run._set(dict(lease_until=self.now))
                    replacement = self.job._patrol_claim('scan', self.now)
                elif change == 'seller':
                    self.shop.write(dict(seller_id='999'))
                else:
                    self.actor.write(dict(active=False))
                with patch.object(type(self.job), '_patrol_scan_values', side_effect=AssertionError, create=True):
                    outcome = self.job._patrol_scan_apply(claim, snapshot, {})
                if change == 'lease':
                    self.assertEqual(outcome['code'], 'lease_lost')
                    self.assertEqual(run.lease_id, replacement[-1])
                    self.assertEqual(run.revision, snapshot['revision'])
                    self.assertEqual(run.checkpoint['offset'], 0)
                else:
                    self.assertEqual(outcome['code'], 'authorization_or_identity')
                    self.assertEqual(run.state, 'incomplete')
                    self.assertFalse(run.lease_id or run.checkpoint)
                    self.shop.write(dict(seller_id='271'))
                    self.actor.write(dict(active=True))

    def test_apply_once(self):
        run, claim, snapshot = self.prepare_scan()
        self.shop.write(dict(name='Updated shop'))

        def apply(ui, row, result):
            self.assertEqual(ui.env.uid, self.actor.id)
            self.assertFalse(ui.env.su)
            row.env[LINE]._append(dict(run_id=row.id, item_id='MLM1', variant_key='default'))
            return dict(checkpoint=dict(stage='evaluate'))

        with patch.object(type(self.job), '_patrol_scan_values', apply, create=True):
            self.assertEqual(self.job._patrol_scan_apply(claim, snapshot, {})['state'], 'scanning')
            self.assertEqual(self.job._patrol_scan_apply(claim, snapshot, {})['code'], 'lease_lost')
        self.assertEqual(len(run.line_ids), 1)
        self.assertEqual(run.checkpoint['stage'], 'evaluate')
        self.assertEqual(run.revision, snapshot['revision'] + 1)
        self.assertFalse(run.lease_id)

    def test_expired_apply_rolls_back_lines(self):
        run, claim, snapshot = self.prepare_scan()

        def slow(ui, row, result):
            row.env[LINE]._append(dict(run_id=row.id, item_id='MLM1', variant_key='default'))
            clock.return_value += timedelta(seconds=301)
            return dict(checkpoint=dict(stage='evaluate'))

        with patch.object(fields.Datetime, 'now', return_value=self.now) as clock, \
                patch.object(type(self.job), '_patrol_scan_values', slow, create=True):
            self.assertEqual(self.job._patrol_scan_apply(claim, snapshot, {})['code'], 'lease_lost')
            self.assertIsNone(self.job._patrol_scan_prepare(claim))
        self.assertEqual(run.revision, snapshot['revision'])
        self.assertEqual(run.checkpoint['stage'], 'verify')
        self.assertFalse(run.line_ids)

    def test_defer_cannot_touch_completed_or_replaced_claim(self):
        run, claim, snapshot = self.prepare_scan()
        run._set(dict(lease_until=self.now))
        replacement = self.job._patrol_claim('scan', self.now)
        self.assertEqual(self.job._patrol_defer_scan(claim, snapshot['revision'])['code'], 'lease_lost')
        self.assertEqual(run.lease_id, replacement[-1])
        self.assertFalse(run.next_retry_at or run.diagnostics)
        run._set(dict(diagnostics=dict(db_deferrals=2)))
        with patch.object(type(self.job), '_patrol_scan_snapshot', return_value=({}, lambda *_: None), create=True):
            snapshot, _ = self.job._patrol_scan_prepare(replacement)
        with patch.object(type(self.job), '_patrol_scan_values', return_value=dict(checkpoint=dict(stage='evaluate')),
                          create=True):
            self.job._patrol_scan_apply(replacement, snapshot, {})
        self.assertFalse(run.diagnostics or run.lease_id)
        self.assertEqual(self.job._patrol_defer_scan(replacement, snapshot['revision'])['code'], 'lease_lost')
        self.assertFalse(run.next_retry_at or run.diagnostics)

    def test_prepare_recovery_rechecks_slot_revision_and_token(self):
        run, claim, _ = self.prepare_scan()
        revision = run.revision
        run._set(dict(revision=revision + 1))
        self.assertEqual(self.job._patrol_defer_scan(claim, None)['code'], 'lease_lost')
        run._set(dict(lease_until=self.now))
        replacement = self.job._patrol_claim('scan', self.now)
        self.assertEqual(self.job._patrol_defer_scan(claim, None)['code'], 'lease_lost')
        self.assertEqual(run.lease_id, replacement[-1])
        self.assertFalse(run.next_retry_at or run.diagnostics)
        self.job._patrol_defer_scan(replacement, None)
        self.assertEqual(run.revision, revision + 2)
        self.assertEqual(run.diagnostics['db_deferrals'], 1)
        self.assertFalse(run.lease_id)

    def test_evaluate_lost_or_expired_pulse_rolls_back_lines(self):
        run = self.preview()
        run._set(dict(state='scanning', started_at=self.now, checkpoint=dict(stage='evaluate')))
        claim = self.job._patrol_claim('scan', self.now)
        snapshot, _ = self.job._patrol_scan_prepare(claim)

        def simulate(ui, row, lines):
            row.env[LINE]._append(dict(run_id=row.id, item_id='MLM1', variant_key='default'))
            clock.return_value += timedelta(seconds=elapsed)
            return {}

        for elapsed, renewal in ((60, False), (400, self.now + timedelta(seconds=400))):
            with self.subTest(elapsed=elapsed), patch.object(fields.Datetime, 'now', return_value=self.now) as clock, \
                    patch.object(type(self.job), '_patrol_simulate', simulate):
                outcome = self.job._patrol_scan_apply(claim, snapshot, {}, heartbeat=nullcontext(lambda: renewal))
                self.assertEqual(outcome['code'], 'lease_lost')
                self.assertFalse(run.line_ids)
                self.assertEqual(run.revision, snapshot['revision'])
                self.assertEqual(run.lease_id, claim[-1])

    def test_unknown_stage_never_reads_platform(self):
        run = self.preview()
        run._set(dict(state='scanning', started_at=self.now, checkpoint=dict(stage='obsolete')))
        claim = self.job._patrol_claim('scan', self.now)
        with patch.object(type(self.job), '_patrol_scan_snapshot', side_effect=AssertionError, create=True):
            snapshot, get = self.job._patrol_scan_prepare(claim)
        self.assertIsNone(get)
        self.job._patrol_scan_apply(claim, snapshot, {})
        self.assertEqual(run.state, 'incomplete')
        self.assertEqual(run.diagnostics['code'], 'invalid_evidence')
        self.assertFalse(run.lease_id or run.checkpoint)

    def test_prepare_rejects_revoked_actor_without_read(self):
        run = self.preview()
        claim = self.job._patrol_claim('scan', self.now)
        self.actor.write(dict(active=False))
        snapshot, get = self.job._patrol_scan_prepare(claim)
        self.assertIsNone(get)
        self.job._patrol_scan_apply(claim, snapshot, {})
        self.assertEqual(run.state, 'incomplete')
        self.assertEqual(run.diagnostics['code'], 'authorization_or_identity')
        self.assertFalse(run.lease_id)

    def test_defer_only_own_revision_and_limit_consecutive_failures(self):
        run = self.preview()
        cp = dict(stage='orders', offset=50)
        run._set(dict(state='scanning', checkpoint=cp, started_at=self.now, retry_count=1))
        with patch.object(fields.Datetime, 'now', return_value=self.now) as clock:
            for count in range(1, 4):
                claim = self.job._patrol_claim('scan', clock.return_value)
                revision = run.revision
                self.assertEqual(self.job._patrol_defer_scan(claim, revision - 1)['code'], 'lease_lost')
                self.assertEqual(run.lease_id, claim[-1])
                self.job._patrol_defer_scan(claim, revision)
                self.assertEqual(run.retry_count, 1)
                self.assertEqual(run.diagnostics['db_deferrals'], count)
                self.assertFalse(run.lease_id)
                if count < 3:
                    self.assertEqual(run.checkpoint, cp)
                    self.assertEqual(run.next_retry_at, clock.return_value + timedelta(seconds=30))
                    self.assertFalse(self.job._patrol_claim('scan', clock.return_value))
                    clock.return_value = run.next_retry_at
        self.assertEqual(run.state, 'incomplete')
        self.assertEqual(run.diagnostics['code'], 'db_conflict_exhausted')
        self.assertFalse(run.checkpoint or run.next_retry_at)

    def test_reclaimed_lease_cannot_complete(self):
        first = self.preview()
        self.preview()
        other_shop = self.shop.create(shop_vals(273))
        self.preview(other_shop)
        with self.handler():
            original = self.job._patrol_claim('scan', self.now)
            self.assertEqual(original[:2], ('run', first.id))
            self.assertEqual(first.lease_until, self.now + timedelta(seconds=300))
            next_shop = self.env[RUN].browse(self.job._patrol_claim('all', self.now)[1]).shop_id
            self.assertEqual(next_shop, other_shop)
            self.job._patrol_claim('scan', self.now)
            self.assertIsNone(self.job._patrol_claim('scan', self.now))
            first._set(dict(lease_until=self.now))
            replacement = self.job._patrol_claim('scan', self.now)
            self.assertEqual(replacement[:2], original[:2])
            self.assertNotEqual(original[-1], replacement[-1])
            revision = first.revision
            self.assertEqual(self.job._patrol_advance(*original)['code'], 'lease_lost')
            self.assertEqual(first.revision, revision)
            self.assertEqual(self.job._patrol_advance(*replacement)['state'], 'complete')
            self.assertGreater(first.revision, revision)
            self.assertFalse(first.lease_id)

    def test_no_uninstalled_hooks_preview_lines_or_early_release(self):
        run = self.preview()
        line = self.env[LINE]._append(dict(run_id=run.id, item_id='A', variant_key='default', state='eligible'))
        with patch.object(type(self.job), '_patrol_scan_step', None, create=True), self.handler('_patrol_prepare'):
            self.assertIsNone(self.job._patrol_claim('scan', self.now))
            run._set(dict(state='complete'))
            self.assertIsNone(self.job._patrol_claim('scan', self.now))
            run._set(dict(mode='manual', state='incomplete'))
            self.assertIsNone(self.job._patrol_claim('scan', self.now))
            run._set(dict(state='complete'))
            line._set(dict(next_retry_at=self.now + timedelta(seconds=2)))
            self.assertIsNone(self.job._patrol_claim('scan', self.now))
            self.assertIsNone(self.job._patrol_claim('publish', self.now + timedelta(seconds=2)))
            self.assertEqual(self.job._patrol_claim('scan', self.now + timedelta(seconds=2))[:2], ('line', line.id))

    def test_expiry_during_step_rolls_back_changes(self):
        run = self.preview()

        def slow(ui, row):
            row._set(dict(state='complete'))
            clock.return_value += timedelta(seconds=301)
            return {}

        with self.handler(fn=slow), patch.object(fields.Datetime, 'now', return_value=self.now) as clock:
            claim = self.job._patrol_claim('scan', self.now)
            self.assertEqual(self.job._patrol_advance(*claim)['code'], 'lease_lost')
            self.assertEqual(run.state, 'queued')
            self.assertFalse(self.job._patrol_renew(*claim))

    def test_renew_and_recheck_identity(self):
        run = self.preview()
        with self.handler(), patch.object(fields.Datetime, 'now', return_value=self.now) as clock:
            with self.assertRaises(AccessError):
                self.job.with_user(self.actor)._patrol_claim('scan', self.now)
            claim = self.job._patrol_claim('scan', self.now)
            clock.return_value += timedelta(seconds=200)
            self.assertTrue(self.job._patrol_renew(*claim))
            clock.return_value += timedelta(seconds=110)
            self.assertIsNone(self.job._patrol_claim('scan', clock.return_value))
            self.shop.write(dict(seller_id='999'))
            self.assertEqual(self.job._patrol_advance(*claim)['code'], 'authorization_or_identity')
            self.assertNotEqual(run.state, 'complete')

    def test_publish_uses_approver_and_rechecks_revision(self):
        run = self.preview()
        run._set(dict(mode='manual', state='complete', actor_id=SUPERUSER_ID))
        line = self.env[LINE]._append(dict(run_id=run.id, item_id='A', variant_key='default',
                                           approved_by=self.actor.id, state='approved'))
        with self.handler('_patrol_publish_step'):
            self.assertIsNone(self.job._patrol_claim('scan', self.now))
            claim = self.job._patrol_claim('publish', self.now)
            self.assertEqual(claim[:2], ('line', line.id))
            line._set(dict(revision=line.revision + 1))
            self.assertEqual(self.job._patrol_advance(*claim)['code'], 'lease_lost')
            self.assertFalse(self.job._patrol_renew(*claim))
            claim = self.job._patrol_claim('all', self.now + timedelta(seconds=301))
            self.assertEqual(self.job._patrol_advance(*claim)['state'], 'complete')

    def test_both_queues_rotate(self):
        complete = self.preview()
        complete._set(dict(state='complete', mode='manual'))
        line = self.env[LINE]._append(dict(run_id=complete.id, item_id='B', variant_key='default', state='eligible'))
        pending = self.preview(self.shop.create(shop_vals(275)))
        with self.handler(), self.handler('_patrol_prepare'):
            self.assertEqual(self.job._patrol_claim('all', self.now)[:2], ('line', line.id))
            self.assertEqual(self.job._patrol_claim('all', self.now)[:2], ('run', pending.id))


@tagged('post_install', '-at_install')
class TestPatrolDispatchRace(TransactionCase):
    def race_fixture(self):
        if self.env.cr.dbname != 'odoo_opt_test':
            self.skipTest('Requires disposable cluster')
        now = fields.Datetime.now()
        db = sql_db.db_connect(self.env.cr.dbname)

        def scheduler(cr):
            cr.execute("SET LOCAL lock_timeout='2s'")
            return api.Environment(cr, SUPERUSER_ID, {})[PREFIX + 'case']

        with db.cursor() as cr:
            job = scheduler(cr)
            shop = job.env['meli.independent.store'].create(shop_vals(279))
            actor = new_test_user(job.env, 'patrol_pulse',
                                  'meli_optimization.group_editor,meli_bff.group_reader,meli_oerp.group_mercadolibre_manager',
                                  context={'no_reset_password': True})
            values = dict(name='Pulse', shop_id=shop.id)
            run_id = job.with_user(actor).workbench_patrol_preview(values, key())['run_id']

        def cleanup():
            with db.cursor() as cr:
                cr.execute('DELETE FROM meli_optimization_patrol_lease WHERE shop_id=%s', [shop.id])
                cr.execute('DELETE FROM meli_optimization_patrol_run WHERE id=%s', [run_id])
                cr.execute('DELETE FROM meli_independent_store WHERE id=%s', [shop.id])
                scheduler(cr).env['res.users'].browse(actor.id).unlink()

        self.addCleanup(cleanup)
        return db, scheduler, now, run_id, actor.id

    def test_evaluate_uses_committed_renewal_after_initial_deadline(self):
        db, scheduler, now, run_id, _ = self.race_fixture()
        with db.cursor() as cr:
            scheduler(cr).env[RUN].browse(run_id)._set(dict(
                state='scanning', started_at=now, checkpoint=dict(stage='evaluate')))

        @contextmanager
        def heartbeat():
            nonlocal pulse_cr
            with db.cursor() as pulse_cr:
                yield lambda: deadline
            # Publish the new deadline only after the heartbeat commit.
            deadline = renewed

        def simulate(ui, row, lines):
            nonlocal renewed
            clock.return_value += timedelta(seconds=210)
            renewed = scheduler(pulse_cr)._patrol_renew(*claim)
            self.assertTrue(renewed)
            clock.return_value += timedelta(seconds=110)
            return {}

        renewed = pulse_cr = None
        with patch.object(type(self.env[PREFIX + 'case']), '_patrol_simulate', simulate), \
                patch.object(fields.Datetime, 'now', return_value=now) as clock:
            with db.cursor() as cr:
                claim = scheduler(cr)._patrol_claim('scan', now)
                snapshot, _ = scheduler(cr)._patrol_scan_prepare(claim)
            with db.cursor() as cr:
                result = scheduler(cr)._patrol_scan_apply(claim, snapshot, {}, heartbeat=heartbeat())
                self.assertEqual(result['state'], 'complete')
            with db.cursor() as cr:
                saved = scheduler(cr).env[RUN].browse(run_id)
                self.assertEqual(saved.state, 'complete')
                self.assertFalse(saved.lease_id)

    def test_independent_renewal_does_not_invalidate_advancing_snapshot(self):
        db, scheduler, now, run_id, actor_id = self.race_fixture()
        deadline = None

        def slow(ui, row):
            nonlocal deadline
            self.assertEqual(ui.env.uid, actor_id)
            clock.return_value += timedelta(seconds=210)
            with db.cursor() as heartbeat:
                deadline = scheduler(heartbeat)._patrol_renew(*claim)
            clock.return_value += timedelta(seconds=110)
            with db.cursor() as contender:
                self.assertIsNone(scheduler(contender)._patrol_claim('scan', clock.return_value))
            row._set(dict(state='complete'))
            return dict(state='complete')

        with patch.object(type(self.env[PREFIX + 'case']), '_patrol_scan_step', slow, create=True), \
                patch.object(fields.Datetime, 'now', return_value=now) as clock:
            with db.cursor() as first, db.cursor() as second:
                claim = scheduler(first)._patrol_claim('scan', now)
                self.assertEqual(claim[:2], ('run', run_id))
                self.assertIsNone(scheduler(second)._patrol_claim('scan', now))
            with db.cursor() as advance:
                ui = scheduler(advance).with_context(_patrol_deadline=lambda: deadline)
                self.assertEqual(ui._patrol_advance(*claim)['state'], 'complete')
            with db.cursor() as verify:
                saved = scheduler(verify).env[RUN].browse(run_id)
                self.assertEqual(saved.state, 'complete')
                self.assertFalse(saved.lease_id)
