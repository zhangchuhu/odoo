"""Committed PostgreSQL races. Run only via run_optimization_odoo.py --patrol-concurrency."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import timedelta
import io
import json
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from psycopg2.errors import SerializationFailure

import odoo
from odoo import Command, fields
from odoo.addons.meli_optimization.models.patrol_run import RUN
from odoo.addons.meli_platform_adapter import transport
from odoo.tests.common import new_test_user
from odoo.tools import mute_logger

from deploy.mercado.optimization_worker import patrol_worker


ITEM = '/marketplace/items/MLM34'
ORDERS = '/marketplace/orders/search'
PLATFORM = {
    '/users/me': dict(id=391),
    '/marketplace/users/391': dict(user_id=391, marketplaces=[
        dict(site_id='MLM', user_id=392, logistic_type='fulfillment')]),
    '/marketplace/users/392/items/search': dict(seller_id=392, results=['MLM34'], paging=dict(limit=50, total=1)),
    # This listing always yields one diagnostic line, without image or category lookups.
    ITEM: dict(id='MLM34', site_id='MLM', seller_id=392, status='active', catalog_listing=True),
    ORDERS: dict(results=[dict(config=dict(items=[dict(id='MLM34')]), orders=[dict(id=123, seller=dict(id=392))])],
                 paging=dict(limit=50, total=1)),
}


def check_cluster(cr, directory):
    cr.execute("""SELECT current_database(), current_user, inet_server_addr(),
                         current_setting('data_directory'), pg_backend_pid(), txid_current()""")
    db, user, address, data, pid, xid = cr.fetchone()
    if ((db, user, address) != ('odoo_opt_test', 'odoo_test', None)
            or Path(data).resolve() != (Path(directory) / 'pg').resolve()):
        raise AssertionError('Expected the disposable optimization cluster')
    cr.execute("SET LOCAL lock_timeout = '3s'")
    return pid, xid


def probe(env, directory):
    # The shell cursor is connection B. Commit before each hand-off so B sees
    # the lease claimed by A and verification sees A's actual committed result.
    cr = env.cr
    other_pid, _ = check_cluster(cr, directory)
    check = TestCase()
    ui = env['meli.optimization.case']
    actor = new_test_user(env, 'patrol_race',
                          'meli_optimization.group_editor,meli_bff.group_reader,meli_oerp.group_mercadolibre_manager',
                          context={'no_reset_password': True})
    shop = env['meli.independent.store'].create(dict(
        name='Probe', state='connected', seller_id='391', marketplace_seller_id='392', site='MLM',
        logistic_type='fulfillment', access_token='synthetic', expires_at=fields.Datetime.now() + timedelta(hours=2)))
    cr.commit()
    worker = patrol_worker.Worker(odoo, env.registry, directory)
    cursors, commits, rollbacks = {}, [], []
    conflicts, attempts, calls = [], [], []
    race_requests = {}

    def worker_guard(cursor, options):
        pid, xid = check_cluster(cursor, options)
        check.assertNotEqual(pid, other_pid)
        cursors[xid] = cursor
        cursor.postcommit.add(lambda: commits.append(xid))
        cursor.postrollback.add(lambda: rollbacks.append(xid))

    def send(method, path, *, token, **kwargs):
        check.assertEqual(method, 'GET')
        check.assertTrue(token == 'synthetic')
        check.assertTrue(all(c.closed for c in cursors.values()), 'GET inside a worker transaction')
        calls.append(path)
        return transport.PlatformResponse(200, [], io.BytesIO(json.dumps(PLATFORM[path]).encode()))

    def step():
        check.assertTrue(worker.step('scan'), 'Expected a runnable scan')

    def start():
        result = ui.with_user(actor).workbench_patrol_preview(dict(name='Race', shop_id=shop.id), str(uuid4()))
        cr.commit()
        for _ in range(3):  # queued, catalog, observe
            step()
        return env[RUN].browse(result['run_id'])

    def race(run, scenario):
        stage, path = ('orders', ORDERS) if scenario == 'token' else ('verify', ITEM)
        checkpoint, revision = run.checkpoint, run.revision
        check.assertEqual(checkpoint['stage'], stage)
        cr.commit()
        paused, resume = Event(), Event()
        calls.clear()

        def pause():
            paused.set()
            check.assertTrue(resume.wait(15), 'Concurrent commit timed out')

        def waiting_get(method, url, **kwargs):
            response = send(method, url, **kwargs)
            if url == path:
                pause()
            return response

        def racing_apply(model, claim, snapshot, result):
            # A has a REPEATABLE READ snapshot but has not locked the run yet.
            model.env.cr.execute('SELECT txid_current()')
            xid, = model.env.cr.fetchone()
            attempts.append(xid)
            if len(attempts) > 1:
                return apply(model, claim, snapshot, result)
            pause()
            try:
                # PostgreSQL logs our intentional conflict as an error.
                with mute_logger('odoo.sql_db'):
                    return apply(model, claim, snapshot, result)
            except SerializationFailure as exc:
                check.assertEqual(exc.pgcode, '40001')
                conflicts.append(xid)
                raise

        with ExitStack() as stack:
            if scenario == 'conflict':
                apply = type(ui)._patrol_scan_apply
                stack.enter_context(patch.object(type(ui), '_patrol_scan_apply', racing_apply))
            else:
                stack.enter_context(patch.object(transport, 'send', waiting_get))
            if scenario == 'token':
                # Acquire before prepare, not just while the platform responds.
                cr.execute('SELECT id FROM meli_independent_store WHERE id=%s FOR UPDATE', [shop.id])
            pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
            future = pool.submit(step)
            future.add_done_callback(lambda _: paused.set())
            try:
                check.assertTrue(paused.wait(15), 'Worker did not reach race')
                if future.done():
                    future.result()
                    check.fail('Worker skipped race')
                cr.execute("SET LOCAL lock_timeout = '3s'")
                if scenario == 'token':
                    shop.token_checked_at = fields.Datetime.now()
                    cr.commit()  # renew the main connection snapshot after claim
                check.assertTrue(run.lease_id)
                deadline = run.lease_until
                if scenario == 'conflict':
                    cr.execute('UPDATE meli_optimization_patrol_run SET write_date=now() WHERE id=%s', [run.id])
                elif scenario == 'takeover':
                    old = run.lease_id
                    run._set(dict(lease_until=fields.Datetime.now() - timedelta(seconds=1)))
                    replacement = ui._patrol_claim('scan', fields.Datetime.now())
                    check.assertEqual(replacement[:2], ('run', run.id))
                    check.assertNotEqual(old, replacement[2])
                elif scenario == 'revoke':
                    actor.write({'group_ids': [Command.unlink(env.ref('meli_optimization.group_editor').id)]})
                cr.commit()
            finally:
                resume.set()
            future.result(timeout=15)

        check.assertEqual(calls, ['/users/me', '/marketplace/users/391', path])
        race_requests[scenario] = len(calls)
        check.assertLess(fields.Datetime.now(), deadline)
        if scenario == 'takeover':
            check.assertEqual((run.lease_id, run.revision, run.checkpoint), (replacement[2], revision, checkpoint))
            ui._patrol_lease(*replacement)
        else:
            check.assertFalse(run.lease_id)
            check.assertEqual(run.revision, revision + 1)
        if scenario == 'token':
            check.assertTrue(shop.token_checked_at)
            check.assertEqual(run.checkpoint['stage'], 'verify_catalog')
            check.assertEqual(run.checkpoint['orders'], {'MLM34': 1})
        elif scenario == 'conflict':
            check.assertEqual(len(attempts), 2)
            check.assertNotEqual(attempts[0], attempts[1])
            check.assertEqual(conflicts, [attempts[0]])
            check.assertIn(attempts[0], rollbacks)
            check.assertIn(attempts[1], commits)
            check.assertEqual(run.checkpoint['stage'], 'evaluate')
        elif scenario == 'revoke':
            check.assertEqual(run.state, 'incomplete')
            check.assertFalse(run.checkpoint)
            check.assertEqual(run.diagnostics['code'], 'authorization_or_identity')
        check.assertEqual(run.line_ids.mapped('item_id'), ['MLM34'] if scenario == 'conflict' else [])
        cr.commit()

    with patch.object(patrol_worker.db_target, 'check_cursor', worker_guard), patch.object(transport, 'send', send):
        run = start()
        race(run, 'token')
        step()  # verify_catalog
        race(run, 'conflict')
        step()  # evaluate one line
        step()  # finish the preview
        check.assertEqual(run.state, 'complete')
        check.assertEqual(run.line_ids.orders, 1)
        for scenario in ('takeover', 'revoke'):
            run = start()
            step()  # orders
            step()  # verify_catalog
            race(run, scenario)
    check.assertEqual(len(cursors), len(commits) + len(rollbacks))
    print(f'Patrol concurrency OK worker_transactions={len(cursors)} commits={len(commits)} '
          f'rollbacks={len(rollbacks)} conflicts_40001={len(conflicts)} save_retries={len(attempts)-1} '
          f'GETs_per_race={race_requests} HTTP_replays=0', flush=True)
