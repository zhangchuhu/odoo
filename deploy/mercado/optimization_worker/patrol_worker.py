"""Run one committed patrol checkpoint at a time on a verified Mercado server."""
import argparse
from configparser import ConfigParser
from contextlib import contextmanager, ExitStack
from copy import deepcopy
from datetime import timedelta
import fcntl
import logging
from pathlib import Path
from random import uniform
import sys
from threading import Event, Thread
import time

from psycopg2 import InterfaceError, OperationalError
from psycopg2.errors import DeadlockDetected, LockNotAvailable, SerializationFailure

from . import db_target

ROOT = Path(__file__).resolve().parents[3]
HEARTBEAT = 60
IDLE = 5
SAVE_CONFLICTS = (SerializationFailure, DeadlockDetected)
CONFLICTS = SAVE_CONFLICTS + (LockNotAvailable,)
SAVE_DELAYS = (.5, 1, 2, 4, 8)
SAVE_MARGIN = timedelta(seconds=30)
_logger = logging.getLogger(__name__)


class Worker:
    def __init__(self, odoo, registry, options):
        self.odoo = odoo
        self.registry = registry
        self.options = options
        self.next_due = 0

    @contextmanager
    def _transaction(self):
        self.registry = self.registry.check_signaling()
        with self.registry.cursor() as cr:
            db_target.check_cursor(cr, self.options)
            yield self.odoo.api.Environment(cr, self.odoo.SUPERUSER_ID, {})

    def _schedule(self, role):
        now = time.monotonic()
        if role != 'publish' and now >= self.next_due:
            with self._transaction() as env:
                env['meli.optimization.patrol.policy']._cron_patrol_due(self.odoo.fields.Datetime.now())
            self.next_due = now + 60

    def _wait_seconds(self, role, wake_at):
        if role != 'publish':
            wake_at = min(wake_at, self.next_due)
        return max(0, wake_at - time.monotonic())

    @contextmanager
    def _heartbeat(self, claim, role):
        stop = Event()
        deadline = None
        errors = []

        def pulse():
            nonlocal deadline
            try:
                next_renew = time.monotonic() + HEARTBEAT
                while not stop.wait(self._wait_seconds(role, next_renew)):
                    if time.monotonic() >= next_renew:
                        with self._transaction() as env:
                            until = env['meli.optimization.case']._patrol_renew(*claim)
                        if not until:
                            deadline = False
                            return
                        # Advertise a renewal only after the independent commit.
                        deadline = until
                        next_renew = time.monotonic() + HEARTBEAT
                    try:
                        self._schedule(role)
                    except CONFLICTS:
                        # Retry only the scheduler in a fresh transaction.
                        # Never discard an unrelated, successfully renewed step.
                        self.next_due = time.monotonic() + IDLE
            except Exception as exc:
                errors.append(exc)

        thread = Thread(target=pulse, daemon=True)
        thread.start()
        try:
            yield lambda: deadline
        finally:
            stop.set()
            thread.join()
        if errors:
            if claim[0] == 'run' and isinstance(errors[0], SAVE_CONFLICTS):
                # A pulse rollback is not a conflict in the scan write. Do
                # not replay an entire evaluation after a failed heartbeat.
                raise OperationalError('Patrol heartbeat conflict') from errors[0]
            raise errors[0]

    def _advance(self, claim, role):
        if claim[0] == 'run':
            return self._advance_scan(claim)
        with self._transaction() as env:
            with self._heartbeat(claim, role) as deadline:
                ui = env['meli.optimization.case'].with_context(_patrol_deadline=deadline)
                ui._patrol_advance(*claim)
            if deadline() is False:
                raise RuntimeError('Patrol lease lost')

    def _before_read(self, action):
        # A rolled-back claim can be polled again. Preparation only reads,
        # and must verify ownership afresh even on this second attempt.
        try:
            with self._transaction() as env:
                return action(env['meli.optimization.case'])
        except CONFLICTS:
            with self._transaction() as env:
                return action(env['meli.optimization.case'])

    def _advance_scan(self, claim):
        try:
            prepared = self._before_read(lambda ui: ui._patrol_scan_prepare(claim))
        except (OperationalError, InterfaceError):
            # No snapshot. The lease slot still holds the claimed revision.
            return self._defer_scan(claim, None)
        if not prepared:
            return
        snapshot, get = prepared
        result = {}
        if get is not None:
            from odoo.addons.meli_optimization.models.patrol_scan import read_scan_step
            try:
                with self._heartbeat(claim, 'scan') as deadline:
                    result = read_scan_step(snapshot, get)
            except (OperationalError, InterfaceError):
                return self._defer_scan(claim, snapshot['revision'])
            if deadline() is False:
                return
            if deadline():
                snapshot = dict(snapshot, lease_until=deadline())
        self._save_scan_result(claim, snapshot, result)

    def _save_scan_result(self, claim, snapshot, result):
        deadline = snapshot['lease_until']
        now = self.odoo.fields.Datetime.now
        evaluating = snapshot['stage'] == 'evaluate'
        # A long evaluation must still own the lease at its first pulse.
        margin = SAVE_MARGIN + timedelta(seconds=HEARTBEAT) if evaluating else SAVE_MARGIN
        try:
            if deadline - now() < margin:
                with self._transaction() as env:
                    deadline = env['meli.optimization.case']._patrol_renew(*claim)
                if not deadline:
                    return
            for attempt in range(len(SAVE_DELAYS) + 1):
                try:
                    with self._transaction() as env:
                        ui = env['meli.optimization.case']
                        options = dict(heartbeat=self._heartbeat(claim, 'scan')) if evaluating else {}
                        ui._patrol_scan_apply(claim, deepcopy(snapshot), deepcopy(result), **options)
                    return
                except SAVE_CONFLICTS:
                    if attempt == len(SAVE_DELAYS):
                        break
                    delay = SAVE_DELAYS[attempt] + uniform(0, .25)
                    if deadline - now() < margin + timedelta(seconds=delay):
                        break
                    time.sleep(delay)
        except (OperationalError, InterfaceError):
            # Commit outcome unknown. Never replay. The recovery transaction
            # checks the original revision and lease before changing anything.
            pass
        self._defer_scan(claim, snapshot['revision'])

    def _defer_scan(self, claim, revision):
        try:
            with self._transaction() as env:
                env['meli.optimization.case']._patrol_defer_scan(claim, revision)
        except (OperationalError, InterfaceError):
            _logger.warning('Patrol scan recovery failed for run %s, awaiting lease expiry', claim[1])

    def step(self, role: str) -> bool:
        self._schedule(role)
        claim = self._before_read(lambda ui: ui._patrol_claim(role, self.odoo.fields.Datetime.now()))
        if not claim:
            return False
        self._advance(claim, role)
        return True


@contextmanager
def role_lock(role):
    # A combined invocation must not bypass either launch agent's lock.
    roles = ('scan', 'publish') if role == 'all' else (role,)
    with ExitStack() as stack:
        for name in roles:
            lock = stack.enter_context((ROOT / f'.local/patrol-{name}.lock').open('a'))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main(argv=None):
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--once', action='store_true')
    mode.add_argument('--serve', action='store_true')
    parser.add_argument('--role', choices=('scan', 'publish', 'all'), default='all')
    args = parser.parse_args(argv)
    with role_lock(args.role):
        run(args)


def run(args):
    conf = ROOT / '.local/odoo.conf'
    options = ConfigParser(interpolation=None)
    options.read(conf)
    db_target.probe(options['options'])
    sys.path.insert(0, str(ROOT))
    import odoo
    from odoo.orm.registry import Registry
    odoo.tools.config.parse_config(['-c', str(conf), '--no-http', '--max-cron-threads=0'])
    worker = Worker(odoo, Registry('mercado'), options['options'])
    while True:
        try:
            busy = worker.step(args.role)
        except CONFLICTS:
            # Roll back and poll again. Never replay an external step here.
            if args.once:
                raise
            time.sleep(IDLE)
            continue
        if args.once:
            return
        if not busy:
            time.sleep(worker._wait_seconds(args.role, time.monotonic() + IDLE))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('Patrol worker stopped', type(exc).__name__, file=sys.stderr)
        sys.exit(2)
