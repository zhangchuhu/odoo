from datetime import datetime, timedelta
from pathlib import Path
import plistlib
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import MagicMock, patch

from psycopg2.errors import LockNotAvailable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from optimization_worker import patrol_worker as worker


class TestPatrolWorker(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(worker, 'ROOT', Path(temp)))
        (worker.ROOT / '.local').mkdir()
        self.odoo = MagicMock()
        self.registry = self.odoo.orm.registry.Registry.return_value
        self.registry.check_signaling.return_value = self.registry

        def cursor():
            cr = MagicMock()
            cr.__enter__.return_value = cr
            return cr

        self.registry.cursor.side_effect = cursor
        self.ui = self.odoo.api.Environment.return_value.__getitem__.return_value
        self.ui.with_context.return_value = self.ui
        self.ui._patrol_claim.return_value = ('line', 5, 'secret')
        self.db = MagicMock()
        for p in [patch.dict(sys.modules, {'odoo': self.odoo, 'odoo.orm.registry': self.odoo.orm.registry}),
                  patch.object(worker, 'ConfigParser', MagicMock()), patch.object(worker, 'db_target', self.db),
                  patch.object(sys, 'path', list(sys.path))]:
            p.start()
            self.addCleanup(p.stop)

    def test_probe_and_check_each_transaction_before_work(self):
        events = []
        self.db.check_cursor.side_effect = lambda cr, options: events.append(cr)
        self.ui._patrol_advance.side_effect = lambda *claim: self.assertEqual(len(events), 3)
        worker.main(['--once', '--role', 'all'])
        self.db.probe.assert_called_once()
        self.assertEqual(self.registry.check_signaling.call_count, 3)
        self.assertEqual(len(set(events)), 3)
        self.ui._cron_patrol_due.assert_called_once()
        self.ui._patrol_advance.assert_called_once_with('line', 5, 'secret')

    def scan(self):
        self.claim = ('run', 5, 'secret')
        self.ui._patrol_claim.return_value = self.claim
        self.now = datetime(2026, 12, 30)
        self.odoo.fields.Datetime.now.return_value = self.now
        self.snapshot = dict(revision=7, lease_until=self.now + timedelta(seconds=300), stage='orders')
        self.get = MagicMock()
        self.ui._patrol_scan_prepare.return_value = (self.snapshot, self.get)
        self.scan_module = MagicMock()
        self.scan_module.read_scan_step.return_value = dict(orders={'MLM1': 2})
        self.enterContext(patch.dict(sys.modules, {
            'odoo.addons.meli_optimization.models.patrol_scan': self.scan_module,
        }))
        self.runner = worker.Worker(self.odoo, self.registry, {})

    def test_no_open_scan_cursor_on_get(self):
        self.scan()
        cursors, requests = [], []

        def read(snapshot, get):
            for path in ('/users/me', '/marketplace/users/1', '/marketplace/items/MLM1',
                         '/marketplace/orders/search', '/marketplace/orders/42'):
                get(path)
            return dict(ok=True)

        def get(path):
            self.assertTrue(cursors)
            self.assertTrue(all(cursor.__exit__.called for cursor in cursors))
            requests.append(path)

        self.registry.cursor.side_effect = lambda: cursors.append(MagicMock()) or cursors[-1]
        self.get.side_effect = get
        self.scan_module.read_scan_step.side_effect = read
        self.runner.step('scan')
        self.assertEqual(len(requests), 5)
        self.assertEqual(len(cursors), 4)
        self.ui._patrol_scan_apply.assert_called_once_with(self.claim, self.snapshot, {'ok': True})
        self.ui._patrol_advance.assert_not_called()

    def test_save_retry_no_http_replay(self):
        for error in (worker.SerializationFailure, worker.DeadlockDetected):
            for phase in ('flush', 'commit'):
                with self.subTest(error=error, phase=phase), patch.object(worker.time, 'sleep') as sleep:
                    self.scan()
                    attempts, committed = [], []

                    def save(claim, snapshot, result):
                        self.assertEqual(result['orders'].pop('MLM1'), 2)
                        attempts.append(self.db.check_cursor.call_args.args[0])
                        if len(attempts) == 1:
                            if phase == 'flush':
                                raise error()
                            attempts[-1].__exit__.side_effect = error()
                        else:
                            committed.append(snapshot['revision'] + 1)

                    self.ui._patrol_scan_apply.side_effect = save
                    self.runner.step('scan')
                    self.assertEqual(committed, [8])
                    self.assertEqual(len(set(attempts)), 2)
                    self.scan_module.read_scan_step.assert_called_once()
                    self.assertEqual(sleep.call_count, 1)
                    self.assertTrue(.5 <= sleep.call_args.args[0] <= .75)

    def test_takeover_during_backoff(self):
        self.scan()
        self.ui._patrol_scan_apply.side_effect = [worker.SerializationFailure(), dict(code='lease_lost')]
        with patch.object(worker.time, 'sleep'):
            self.runner.step('scan')
        self.assertEqual(self.ui._patrol_scan_apply.call_count, 2)
        self.ui._patrol_defer_scan.assert_not_called()
        self.scan_module.read_scan_step.assert_called_once()

    def test_save_exhaustion_is_deferred_without_replaying_http(self):
        self.scan()
        self.ui._patrol_scan_apply.side_effect = worker.DeadlockDetected()
        with patch.object(worker.time, 'sleep') as sleep:
            self.runner.step('scan')
        self.assertEqual(self.ui._patrol_scan_apply.call_count, 6)
        delays = [c.args[0] for c in sleep.call_args_list]
        self.assertEqual(len(delays), 5)
        for delay, minimum in zip(delays, (.5, 1, 2, 4, 8)):
            self.assertTrue(minimum <= delay <= minimum + .25)
        self.ui._patrol_defer_scan.assert_called_once_with(self.claim, 7)
        self.scan_module.read_scan_step.assert_called_once()

    def test_ambiguous_commit_only_rechecks_ownership(self):
        self.scan()

        def disconnect(*_):
            cursor = self.db.check_cursor.call_args.args[0]
            cursor.__exit__.side_effect = worker.OperationalError('secret')

        self.ui._patrol_scan_apply.side_effect = disconnect
        self.ui._patrol_defer_scan.side_effect = worker.SerializationFailure('secret')
        with self.assertLogs(worker.__name__, level='WARNING') as logs:
            self.runner.step('scan')
        self.assertNotIn('secret', str(logs.output))
        self.ui._patrol_defer_scan.assert_called_once_with(self.claim, 7)
        self.ui._patrol_scan_apply.assert_called_once()
        self.scan_module.read_scan_step.assert_called_once()

    def test_no_request_for_lost_or_local_scan(self):
        self.scan()
        self.ui._patrol_scan_prepare.side_effect = [None, (self.snapshot, None)]
        self.runner.step('scan')
        self.ui._patrol_scan_apply.assert_not_called()
        self.runner.step('scan')
        self.ui._patrol_scan_apply.assert_called_once_with(self.claim, self.snapshot, {})
        self.scan_module.read_scan_step.assert_not_called()

    def test_conflict_near_lease_expiry_defers_before_sleep(self):
        self.scan()

        def conflict(*_):
            self.odoo.fields.Datetime.now.return_value = self.now + timedelta(seconds=270)
            raise worker.SerializationFailure()

        self.ui._patrol_scan_apply.side_effect = conflict
        with patch.object(worker.time, 'sleep') as sleep:
            self.runner.step('scan')
        sleep.assert_not_called()
        self.ui._patrol_scan_apply.assert_called_once()
        self.ui._patrol_defer_scan.assert_called_once_with(self.claim, 7)

    def test_publish_not_replayed(self):
        self.ui._patrol_advance.side_effect = worker.SerializationFailure()
        with self.assertRaises(worker.SerializationFailure):
            worker.main(['--once', '--role', 'publish'])
        self.ui._patrol_advance.assert_called_once()
        self.ui._patrol_defer_scan.assert_not_called()

    def test_scan_waits_for_pulse_commit_before_save(self):
        self.scan()
        renewed = Event()
        cursors = []

        def read(*_):
            self.assertTrue(renewed.wait(2))
            return dict(ok=True)

        def renew(*_):
            cursors.append(self.db.check_cursor.call_args.args[0])
            renewed.set()
            return self.now + timedelta(seconds=300)

        self.ui._patrol_renew.side_effect = renew
        self.scan_module.read_scan_step.side_effect = read
        self.ui._patrol_scan_apply.side_effect = lambda *_: self.assertTrue(cursors[-1].__exit__.called)
        with patch.object(worker, 'HEARTBEAT', .01):
            self.runner.step('scan')
        self.assertTrue(cursors)
        self.ui._patrol_scan_apply.assert_called_once()

    def test_short_lease_must_renew_before_save(self):
        self.scan()
        self.snapshot['lease_until'] = self.now + timedelta(seconds=25)
        self.ui._patrol_renew.return_value = False
        self.runner.step('scan')
        self.ui._patrol_renew.assert_called_once_with(*self.claim)
        self.ui._patrol_scan_apply.assert_not_called()
        self.ui._patrol_defer_scan.assert_not_called()

    def test_evaluate_revalidates_lease_before_first_pulse_would_be_late(self):
        self.scan()
        self.snapshot.update(stage='evaluate', lease_until=self.now + timedelta(seconds=45))
        self.ui._patrol_scan_prepare.return_value = self.snapshot, None
        self.ui._patrol_renew.return_value = False
        self.runner.step('scan')
        self.ui._patrol_renew.assert_called_once_with(*self.claim)
        self.ui._patrol_scan_apply.assert_not_called()
        self.ui._patrol_defer_scan.assert_not_called()

    def test_claim_and_prepare_conflicts_retry_before_network(self):
        self.scan()
        self.ui._patrol_claim.side_effect = [worker.SerializationFailure(), self.claim]
        self.ui._patrol_scan_prepare.side_effect = [worker.DeadlockDetected(), (self.snapshot, self.get)]
        self.runner.step('scan')
        self.scan_module.read_scan_step.assert_called_once()
        self.ui._patrol_scan_apply.assert_called_once()

    def test_repeated_prepare_conflict_defers_only_current_lease(self):
        self.scan()
        for conflict in (worker.SerializationFailure, LockNotAvailable):
            with self.subTest(conflict=conflict):
                self.ui.reset_mock()
                self.ui._patrol_scan_prepare.side_effect = conflict()
                self.runner.step('scan')
                self.assertEqual(self.ui._patrol_scan_prepare.call_count, 2)
                self.ui._patrol_defer_scan.assert_called_once_with(self.claim, None)
                self.scan_module.read_scan_step.assert_not_called()

    def test_failed_scan_pulse_commit_defers_known_revision(self):
        for stage in ('orders', 'evaluate'):
            with self.subTest(stage=stage):
                self.scan()
                self.ui.reset_mock()
                self.snapshot['stage'] = stage
                renewed = Event()

                def renew(*_):
                    cursor = self.db.check_cursor.call_args.args[0]
                    cursor.__exit__.side_effect = worker.SerializationFailure()
                    renewed.set()
                    return self.now + timedelta(seconds=360)

                def evaluate(*_, heartbeat):
                    with heartbeat:
                        self.assertTrue(renewed.wait(2))

                self.ui._patrol_renew.side_effect = renew
                if stage == 'evaluate':
                    self.ui._patrol_scan_prepare.return_value = self.snapshot, None
                    self.ui._patrol_scan_apply.side_effect = evaluate
                else:
                    self.scan_module.read_scan_step.side_effect = lambda *_: self.assertTrue(renewed.wait(2))
                with patch.object(worker, 'HEARTBEAT', .01), patch.object(worker.time, 'sleep') as sleep:
                    self.runner.step('scan')
                sleep.assert_not_called()
                if stage == 'evaluate':
                    self.ui._patrol_scan_apply.assert_called_once()
                else:
                    self.scan_module.read_scan_step.assert_called_once()
                    self.ui._patrol_scan_apply.assert_not_called()
                self.ui._patrol_defer_scan.assert_called_once_with(self.claim, 7)

    def test_local_evaluate_runs_with_independent_heartbeat(self):
        self.scan()
        self.snapshot['stage'] = 'evaluate'
        self.ui._patrol_scan_prepare.return_value = self.snapshot, None
        renewed = Event()
        cursors = []

        def renew(*_):
            cursors.append(self.db.check_cursor.call_args.args[0])
            renewed.set()
            return self.now + timedelta(seconds=360)

        def evaluate(claim, snapshot, result, heartbeat=None):
            self.assertIsNotNone(heartbeat)
            main = self.db.check_cursor.call_args.args[0]
            with heartbeat as pulse:
                self.assertTrue(renewed.wait(2))
            self.assertNotIn(main, cursors)
            self.assertTrue(cursors[-1].__exit__.called)
            self.assertEqual(pulse(), self.now + timedelta(seconds=360))

        self.ui._patrol_renew.side_effect = renew
        self.ui._patrol_scan_apply.side_effect = evaluate
        with patch.object(worker, 'HEARTBEAT', .01):
            self.runner.step('scan')
        self.ui._patrol_scan_apply.assert_called_once()
        self.scan_module.read_scan_step.assert_not_called()

    def test_fail_closed(self):
        self.db.probe.side_effect = ValueError('endpoint')
        with self.assertRaisesRegex(ValueError, 'endpoint'):
            worker.main(['--once'])
        self.registry.cursor.assert_not_called()
        self.db.probe.side_effect = None
        self.db.check_cursor.side_effect = ValueError('deployment')
        with self.assertRaisesRegex(ValueError, 'deployment'):
            worker.main(['--once'])
        self.ui._cron_patrol_due.assert_not_called()
        self.ui._patrol_claim.assert_not_called()

    def test_schedule_once_a_minute_only_for_scan(self):
        self.ui._patrol_claim.return_value = None
        runner = worker.Worker(self.odoo, self.registry, {})
        with patch.object(worker.time, 'monotonic', return_value=100) as clock:
            self.assertFalse(runner.step('publish'))
            self.ui._cron_patrol_due.assert_not_called()
            self.assertFalse(runner.step('scan'))
            clock.return_value = 159
            runner.step('all')
            self.ui._cron_patrol_due.assert_called_once()
            clock.return_value = 160
            runner.step('all')
            self.assertEqual(self.ui._cron_patrol_due.call_count, 2)
        self.ui._patrol_advance.assert_not_called()

    def test_long_step_uses_another_checked_cursor(self):
        pulse = Event()

        def renew(*claim):
            pulse.set()
            return self.odoo.fields.Datetime.now()

        self.ui._patrol_renew.side_effect = renew
        self.ui._patrol_advance.side_effect = lambda *claim: self.assertTrue(pulse.wait(2))
        with patch.object(worker, 'HEARTBEAT', .01):
            worker.main(['--once', '--role', 'publish'])
        self.ui._cron_patrol_due.assert_not_called()
        self.ui._patrol_renew.assert_called_with('line', 5, 'secret')
        self.assertGreaterEqual(self.db.check_cursor.call_count, 3)

    def test_failed_renewal_rolls_back_advance(self):
        pulse = Event()
        transactions = []

        def cursor():
            transaction = MagicMock()
            transactions.append(transaction)
            return transaction

        self.registry.cursor.side_effect = cursor
        self.ui._patrol_renew.side_effect = lambda *claim: pulse.set()
        self.ui._patrol_advance.side_effect = lambda *claim: self.assertTrue(pulse.wait(2))
        with patch.object(worker, 'HEARTBEAT', .01), self.assertRaisesRegex(RuntimeError, 'lease lost'):
            worker.main(['--once', '--role', 'publish'])
        self.assertIsNone(transactions[0].__exit__.call_args.args[0])
        self.assertIs(transactions[1].__exit__.call_args.args[0], RuntimeError)

    def virtual_steps(self, seconds, *roles):
        """Drive the pulse inside each simulated advance without wall-clock sleeps."""
        runner = worker.Worker(self.odoo, self.registry, {})
        self.now = 0
        self.transactions = []

        def cursor():
            transaction = MagicMock()
            self.transactions.append(transaction)
            return transaction

        def advance(*claim):
            end = self.now + seconds

            def wait(delay):
                if self.now + delay > end:
                    self.now = end
                    return True
                self.now += delay
                return False

            stop.return_value.wait.side_effect = wait
            thread.call_args.kwargs['target']()

        self.registry.cursor.side_effect = cursor
        self.ui._patrol_advance.side_effect = advance
        with patch.object(worker.time, 'monotonic', side_effect=lambda: self.now), \
                patch.object(worker, 'Thread') as thread, patch.object(worker, 'Event') as stop:
            for role in roles:
                self.assertTrue(runner.step(role))

    def test_minute_tick_spans_two_59_second_steps(self):
        ticks = []
        self.ui._cron_patrol_due.side_effect = lambda *_: ticks.append(self.now)
        self.virtual_steps(59, 'scan', 'all')
        self.assertEqual(self.now, 118)
        self.assertEqual(ticks, [0, 60])

    def test_schedule_conflict_retries_without_rolling_back_renewed_advance(self):
        self.ui._cron_patrol_due.side_effect = [0, worker.SerializationFailure(), 1]
        self.virtual_steps(70, 'scan')
        self.ui._patrol_advance.assert_called_once()
        self.ui._patrol_renew.assert_called_once()
        self.assertEqual(self.ui._cron_patrol_due.call_count, 3)
        self.assertEqual(len(self.transactions), 6)
        self.assertIsNone(self.transactions[2].__exit__.call_args.args[0])
        self.assertIs(self.transactions[4].__exit__.call_args.args[0], worker.SerializationFailure)
        self.assertIsNone(self.transactions[5].__exit__.call_args.args[0])

    def test_schedule_database_mismatch_still_aborts_advance(self):
        self.db.check_cursor.side_effect = [None] * 4 + [ValueError('deployment')]
        with self.assertRaisesRegex(ValueError, 'deployment'):
            self.virtual_steps(70, 'all')
        self.ui._patrol_renew.assert_called_once()
        self.ui._cron_patrol_due.assert_called_once()
        self.assertIs(self.transactions[2].__exit__.call_args.args[0], ValueError)

    def test_launch_agents_and_exclusive_role_locks(self):
        from optimization_worker.patrol_launchd import build_plist

        root = worker.ROOT
        with self.assertRaises(ValueError):
            build_plist(root, 'all')
        for role in ('scan', 'publish'):
            plist = plistlib.loads(build_plist(root, role))
            self.assertEqual(plist['Label'], 'local.odoo.mercado-patrol-' + role)
            self.assertEqual(plist['ProgramArguments'], [str(root / '.venv/bin/python'), '-m',
                'optimization_worker.patrol_worker', '--serve', '--role', role])
            self.assertEqual(plist['WorkingDirectory'], str(root))
            self.assertEqual(plist['EnvironmentVariables']['PYTHONPATH'], str(root / 'deploy/mercado'))
            self.assertEqual(plist['StandardOutPath'], str(root / f'.local/patrol-{role}.log'))
            self.assertEqual(plist['StandardErrorPath'], str(root / f'.local/patrol-{role}-errors.log'))
            self.assertEqual(plist['Umask'], 0o077)
            self.assertTrue(plist['KeepAlive'] and plist['RunAtLoad'])
            with worker.role_lock(role):
                with self.assertRaises(BlockingIOError):
                    worker.main(['--once', '--role', role])
                with self.assertRaises(BlockingIOError):
                    worker.main(['--once', '--role', 'all'])
        self.db.probe.assert_not_called()
        with worker.role_lock('scan'):
            worker.main(['--once', '--role', 'publish'])
        worker.main(['--once'])
        self.assertEqual(self.db.probe.call_count, 2)
