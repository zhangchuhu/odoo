from pathlib import Path
import plistlib
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import MagicMock, patch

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
        self.registry.cursor.side_effect = lambda: MagicMock()
        self.ui = self.odoo.api.Environment.return_value.__getitem__.return_value
        self.ui.with_context.return_value = self.ui
        self.ui._patrol_claim.return_value = ('run', 5, 'secret')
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
        self.ui._patrol_advance.assert_called_once_with('run', 5, 'secret')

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
        self.ui._patrol_renew.assert_called_with('run', 5, 'secret')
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
