import io
import json
from datetime import timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user
from odoo.addons.meli_platform_adapter import transport

from ..domain.patrol_filter import OrderEvidenceError
from ..domain.screening import timestamp
from ..models.optimization import PREFIX
from ..models.patrol_run import RUN
from ..models.patrol_scan import _order_page, read_scan_step
from .test_screening import paid_group, seven_day_orders
from .test_patrol_schedule import key, shop_vals


def advance_scan(job, claim):
    snapshot, get = job._patrol_scan_prepare(claim)
    result = read_scan_step(snapshot, get) if get is not None else {}
    return job._patrol_scan_apply(claim, snapshot, result)


def variation(identifier, color, quantity):
    return dict(id=identifier, picture_ids=[color], available_quantity=quantity,
                attribute_combinations=[dict(id='COLOR', value_name=color), dict(id='SIZE', value_name='M')])


def page(rows, total=None, offset=0):
    return dict(paging=dict(limit=50, offset=offset, total=len(rows) if total is None else total), results=rows)


@tagged('post_install', '-at_install')
class TestPatrolScan(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.actor = new_test_user(cls.env, 'patrol_scan',
                                  'meli_optimization.group_editor,meli_bff.group_reader,meli_oerp.group_mercadolibre_manager',
                                  context={'no_reset_password': True})
        cls.job = cls.env[PREFIX + 'case']
        cls.ui = cls.job.with_user(cls.actor)
        cls.shop = cls.env['meli.independent.store'].create(
            dict(shop_vals(391), expires_at=fields.Datetime.now() + timedelta(days=1)))

    def setUp(self):
        super().setUp()
        pictures = [dict(id=p, secure_url=f'https://http2.mlstatic.com/{p}.jpg') for p in ('blue', 'pink')]
        mapping = dict(item_id='MLM34', site_id='MLM', user_id=392, parent_id='CBT12',
                       parent_user_id=391, logistic_type='fulfillment')
        self.item = dict(id='MLM34', cbt_item_id='CBT12', site_id='MLM', seller_id=392, tags=[],
                         title='Dress', status='active', pictures=pictures, variations=[], available_quantity=16)
        self.parent = dict(id='CBT12', site_id='CBT', seller_id=391, category_id='CBT99', pictures=pictures,
                           marketplace_items=[mapping], variations=[])
        self.platform = {
            '/users/me': dict(id=391),
            '/marketplace/users/391': dict(user_id=391, marketplaces=[mapping]),
            '/marketplace/items/MLM34': self.item, '/marketplace/items/CBT12': self.parent,
            '/items/CBT12': self.parent,
            '/categories/CBT99': dict(id='CBT99', settings=dict(max_pictures_per_item=10, max_pictures_per_item_var=5)),
            '/categories/CBT99/attributes': [dict(id='COLOR', tags=dict(defines_picture=True))],
        }
        self.catalog = dict(page(['MLM34']), seller_id=392)
        self.ranges = []
        self.order_offsets = []
        self.detail_ids = []
        self.orders = lambda index: page([])
        self.throttled = False
        self.enterContext(patch.object(transport, 'send', side_effect=self.send))

    def send(self, method, path, *, token, query=(), **kw):
        self.assertEqual(method, 'GET')
        query = dict(query)
        if path.endswith('/items/search'):
            self.assertEqual(path, '/marketplace/users/392/items/search')
            data = self.catalog
        elif path == '/marketplace/orders/search':
            self.assertEqual([query[k] for k in ('seller.id', 'site', 'order.status', 'limit')], ['392', 'MLM', 'paid', '50'])
            self.order_offsets.append(int(query['offset']))
            self.ranges.append((timestamp(query['date_created.from']),
                                timestamp(query['date_created.to']) + timedelta(milliseconds=1)))
            if self.throttled:
                return transport.PlatformResponse(429, [('Retry-After', '75')], io.BytesIO())
            data = self.orders(len(self.ranges))
        else:
            if path.startswith('/marketplace/orders/'):
                self.detail_ids.append(path.rsplit('/', 1)[1])
            self.assertIn(path, self.platform)
            data = self.platform[path]
        return transport.PlatformResponse(200, [], io.BytesIO(json.dumps(data).encode()))

    def begin(self, manual=False):
        result = self.ui.workbench_patrol_preview(dict(name='Scan', shop_id=self.shop.id), key())
        run = self.env[RUN].browse(result['run_id'])
        if manual:
            run._set(dict(mode='manual'))
        return run

    def step(self, run):
        claim = self.job._patrol_claim('scan', fields.Datetime.now())
        self.assertTrue(claim)
        self.assertEqual(claim[:2], ('run', run.id))
        advance_scan(self.job, claim)
        self.env.invalidate_all()

    def finish(self, run):
        for _ in range(100):
            if run.state in ('complete', 'incomplete'):
                return run
            self.step(run)
        self.fail('scan did not stop')

    def test_archive_history_preserves_detail_and_future_runs(self):
        run = self.finish(self.begin())
        self.assertEqual(run.state, 'complete')
        before = self.ui.workbench_patrol_runs()
        params = self.env['ir.config_parameter'].sudo()
        prefix = f'meli_optimization.patrol_history_archived.{self.env.company.id}.'
        params.set_param(prefix + str(self.shop.id + 1), str(run.id))
        self.assertEqual(self.ui.workbench_patrol_runs()['total'], 1)
        params.set_param(prefix + str(self.shop.id), str(run.id))
        empty = self.ui.workbench_patrol_progress('history', before['version'])
        self.assertEqual((empty['rows'], empty['total'], empty['counts']), ([], 0, {}))
        self.assertEqual(self.ui.workbench_patrol_runs(run_id=run.id)['total'], 1)
        self.assertEqual(self.ui.workbench_patrol_lines(run.id)['total'], len(run.line_ids))
        new = self.begin()
        self.assertEqual([r['id'] for r in self.ui.workbench_patrol_runs()['rows']], [new.id])
        params.set_param(prefix + str(self.shop.id), f'{run.id},{new.id}')
        self.assertEqual(self.ui.workbench_patrol_runs()['total'], 1)
        new._set(dict(state='incomplete'))
        self.assertEqual(self.ui.workbench_patrol_runs()['total'], 0)
        params.set_param(prefix + str(self.shop.id), False)
        self.assertEqual(self.ui.workbench_patrol_runs()['total'], 2)

    def test_expiring_credential_stops_before_read(self):
        run = self.begin()
        self.shop.write(dict(expires_at=fields.Datetime.now() + timedelta(seconds=30)))
        with patch.object(transport, 'send', side_effect=AssertionError):
            self.finish(run)
        self.assertEqual(run.state, 'incomplete')
        self.assertEqual(run.diagnostics['code'], 'authorization_or_identity')

    def test_inline_advance_cannot_make_platform_requests(self):
        run = self.begin()
        self.step(run)
        self.assertEqual(run.checkpoint['stage'], 'catalog')
        with self.assertRaises(ValidationError):
            self.ui._patrol_scan_step(run)
        transport.send.assert_not_called()

    def test_patrol_matches_batch(self):
        _, fetch = seven_day_orders(self)
        run, cp = self._order_window()
        get = Mock(side_effect=fetch)
        _order_page(run, cp, get)
        _order_page(run, cp, get)
        self.assertEqual(cp['stage'], 'verify_catalog')
        self.assertEqual({i: cp['orders'].get(i, 0) for i in cp['items']}, {'MLM1': 2, 'MLM2': 2, 'MLM5': 0})
        self.assertEqual([call.args[0] for call in get.call_args_list],
                         ['/marketplace/orders/search'] * 2 + ['/marketplace/orders/14', '/marketplace/orders/15'])

    def test_109_groups(self):
        groups = [paid_group([i], ['MLM34'], 392) for i in range(1, 110)]
        self.orders = lambda i: page(groups[(i - 1) * 50:i * 50], 109, (i - 1) * 50)
        run = self.finish(self.begin())
        self.assertEqual(run.state, 'complete', run.diagnostics)
        self.assertEqual(run.line_ids.orders, 109)
        self.assertEqual(self.order_offsets, [0, 50, 100])
        self.assertFalse(self.detail_ids)

    def _order_window(self):
        end, _ = seven_day_orders(self)
        run = SimpleNamespace(marketplace_seller_id='9', site='MLM', started_at=end)
        cp = dict(version=2, stage='orders', offset=0, orders={}, items=['MLM1', 'MLM2', 'MLM5'],
                  splits=[], windows=[[(end - timedelta(hours=168)).isoformat(), end.isoformat()]])
        return run, cp

    def _pack_reader(self, count, change=None):
        calls = []
        group = paid_group(range(1, count + 1), ['MLM1', 'MLM2'])
        group['orders'][0]['buyer'] = 'PRIVATE'

        def get(path, query=()):
            oid = path.split('/')[-1]
            calls.append(oid)
            if oid == 'search':
                if len(calls) > 1 and change:
                    change(group)
                return page([group])
            return dict(id=oid, seller={'id': 9}, context={'site': 'MLM'}, status='paid', payment='PRIVATE',
                        date_created='2026-12-18T15:00:00Z',
                        order_items=[dict(item={'id': 'MLM1' if int(oid) % 2 else 'MLM2'}, buyer='PRIVATE')])
        return get, calls

    def test_resume_7_details(self):
        run, cp = self._order_window()
        get, calls = self._pack_reader(7)
        _order_page(run, cp, get)
        self.assertEqual(len(cp['details']), 5)
        self.assertNotIn('PRIVATE', json.dumps(cp))
        self.assertFalse(cp['orders'])
        self.assertEqual(cp['offset'], 0)
        saved = json.dumps(cp)
        cp = json.loads(saved)

        def interrupted(path, query=()):
            self.assertEqual(path, '/marketplace/orders/6')
            raise TimeoutError

        with self.assertRaises(TimeoutError):
            _order_page(run, cp, interrupted)
        self.assertEqual(cp, json.loads(saved))
        _order_page(run, cp, get)
        self.assertEqual(calls, ['search', '1', '2', '3', '4', '5', '6', '7', 'search'])
        self.assertEqual(cp['orders'], {'MLM1': 4, 'MLM2': 3})
        self.assertEqual(cp['stage'], 'verify_catalog')
        self.assertEqual((cp['groups_done'], cp['groups_total']), (1, 1))
        self.assertNotIn('details', cp)
        self.assertNotIn('order_page', cp)

    def test_page_change(self):
        def shuffle(group):
            group['config']['items'].reverse()
            group['orders'].reverse()
            group.update(buyer='UPDATED')

        run, cp = self._order_window()
        get, calls = self._pack_reader(11, shuffle)
        for _ in range(3):
            _order_page(run, cp, get)
        self.assertEqual(calls.count('search'), 2)
        self.assertEqual(cp['orders'], {'MLM1': 6, 'MLM2': 5})

        for change in [lambda g: g['orders'][0].update(id=123),
                       lambda g: g['config']['items'][0].update(id='MLM3')]:
            run, cp = self._order_window()
            get, _ = self._pack_reader(6, change)
            _order_page(run, cp, get)
            _order_page(run, cp, get)
            self.assertEqual(cp['order_restarts'], 1)
            self.assertFalse(cp['orders'])
            self.assertNotIn('details', cp)
            self.assertNotIn('order_page', cp)

        for bad in [dict(id=2), dict(status=None), dict(date_created=None), dict(seller={'id': 8})]:
            run, cp = self._order_window()
            get, _ = self._pack_reader(6, lambda g: g['orders'][0].update(bad))
            _order_page(run, cp, get)
            with self.assertRaises(OrderEvidenceError):
                _order_page(run, cp, get)

    def test_window_restart(self):
        run, cp = self._order_window()
        cp['digests'] = ['a', 'b', 'c']
        windows = list(cp['windows'])
        pages = [page([], 1001), page([paid_group([1], ['MLM1'])], 2), page([paid_group([2], ['MLM2'])], 3, 1)]
        get = Mock(side_effect=pages * 3)
        for attempt in range(1, 4):
            _order_page(run, cp, get)
            _order_page(run, cp, get)
            self.assertEqual((cp['groups_done'], cp['groups_total']), (1, 1001))
            if attempt == 3:
                with self.assertRaisesRegex(OrderEvidenceError, 'order_search_changed'):
                    _order_page(run, cp, get)
                break
            _order_page(run, cp, get)
            self.assertEqual(cp['order_restarts'], attempt)
            self.assertEqual(cp['windows'], windows)
            self.assertEqual(cp['digests'], ['a', 'b', 'c'])
            self.assertEqual(cp['items'], ['MLM1', 'MLM2', 'MLM5'])
            self.assertEqual((cp['groups_done'], cp.get('groups_total')), (0, None))
            for key in ('seen', 'splits', 'orders', 'offset', 'details', 'window_total'):
                self.assertFalse(cp.get(key), key)

    def test_redo_preserves_its_own_end_on_upgrade_and_drift(self):
        run, cp = self._order_window()
        end = run.started_at + timedelta(days=9)
        cp.update(end=end.isoformat())
        cp.pop('version')
        get = Mock(side_effect=[page([paid_group([1], ['MLM1'])], 2),
                                page([paid_group([2], ['MLM2'])], 3, 1),
                                page([paid_group([3], ['MLM1'])])])
        for _ in range(3):
            _order_page(run, cp, get)
        self.assertEqual(cp['order_restarts'], 1)
        self.assertEqual(cp['orders'], {'MLM1': 1})
        for request in get.call_args_list:
            params = dict(request.args[1])
            self.assertEqual(timestamp(params['date_created.from']), end - timedelta(days=7))
            self.assertEqual(timestamp(params['date_created.to']), end - timedelta(milliseconds=1))

    def test_legacy_order_checkpoint_restarts_once(self):
        run, cp = self._order_window()
        cp.pop('version')
        cp.update(offset=1, seen=['1'], orders={'MLM1': 100}, page_digest='old', details={'1': {}})
        get = Mock(side_effect=[page([paid_group([1], ['MLM1'])], 2), page([paid_group([2], ['MLM1'])], 2, 1)])
        _order_page(run, cp, get)
        _order_page(run, cp, get)
        self.assertEqual(cp['stage'], 'verify_catalog')
        self.assertEqual(cp['orders'], {'MLM1': 2})
        self.assertFalse(cp.get('order_restarts'))
        self.assertEqual([dict(c.args[1])['offset'] for c in get.call_args_list], ['0', '1'])

    def test_incomplete_never_means_zero(self):
        self.orders = lambda index: [page([], 1001), page([]), page([], 1)][index - 1]
        run = self.finish(self.begin(manual=True))
        end = run.started_at.replace(tzinfo=timezone.utc)
        start, mid = end - timedelta(days=7), end - timedelta(hours=84)
        self.assertEqual(self.ranges, [(start, end), (start, mid), (mid, end)])
        self.assertEqual(run.state, 'incomplete')
        self.assertFalse(run.line_ids.filtered(lambda row: row.state == 'eligible'))
        self.assertTrue(all(r['orders'] is None for r in self.ui.workbench_patrol_lines(run.id)['rows']))
        before = [self.env[PREFIX + model].search_count([]) for model in ('case', 'task')]
        self.orders = lambda index: page([])
        preview = self.finish(self.begin())
        self.assertEqual(preview.state, 'complete', preview.diagnostics)
        self.assertEqual([self.env[PREFIX + model].search_count([]) for model in ('case', 'task')], before)
        row, = self.ui.workbench_patrol_lines(preview.id)['rows']
        self.assertEqual(row['orders'], 0)
        self.assertFalse(row['decision']['eligible'])
        self.assertEqual(row['state'], 'check')
        self.assertEqual(preview.counts['matched_variants'], 0)
        self.assertEqual(preview.counts['exceptions'], 1)
        self.assertIn('颜色', row['decision']['reference']['reason'])
        self.assertEqual(row['decision']['reference']['kind'], 'snapshot')
        self.assertTrue(row['decision']['reference']['pending_archive'])
        self.assertIsNone(self.job._patrol_claim('scan', fields.Datetime.now()))

    def test_retry_preserves_window_and_stops_after_two_retries(self):
        run = self.begin()
        self.throttled = True
        with patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now()) as clock:
            while not self.ranges:
                self.step(run)
            for i in (1, 2):
                self.assertEqual(run.retry_count, i)
                self.assertEqual(run.next_retry_at, clock.return_value + timedelta(seconds=75))
                self.assertIsNone(self.job._patrol_claim('scan', clock.return_value))
                clock.return_value = run.next_retry_at
                self.step(run)
        self.assertEqual(self.ranges, [self.ranges[0]] * 3)
        self.assertEqual(run.state, 'incomplete')

    def test_missing_or_duplicate_evidence_and_catalog_drift(self):
        self.catalog['paging']['total'] = 1001
        self.assertEqual(self.finish(self.begin()).state, 'incomplete')
        self.catalog['paging']['total'] = 1
        self.platform['/users/me']['id'] = 411
        self.assertEqual(self.finish(self.begin()).state, 'incomplete')
        self.platform['/users/me']['id'] = 391
        self.orders = lambda index: page([paid_group([10], ['MLM35'], 392)], 2, index - 1)
        duplicate = self.finish(self.begin())
        self.assertEqual(duplicate.state, 'incomplete')
        self.assertEqual(duplicate.diagnostics['code'], 'invalid_order_identities')
        self.assertEqual(len(self.ranges), 2)
        self.orders = lambda index: page([])
        run = self.begin()
        while len(self.ranges) == 2:
            self.step(run)
        self.catalog['results'] = ['MLM35']
        self.assertEqual(self.finish(run).state, 'incomplete')

    def test_variants_share_paid_orders_and_isolate_missing_stock(self):
        self.item['variations'] = [variation(21, 'blue', 16), variation(22, 'pink', None)]
        self.parent['variations'] = [variation(1, 'blue', 100), variation(2, 'pink', 100)]
        run = self.begin(manual=True)

        def orders(index):
            self.platform['/marketplace/orders/123'] = dict(
                id=123, status='paid', date_created=self.ranges[-1][0].isoformat(), seller=dict(id=392),
                context=dict(site='MLM'), buyer={'name': 'PRIVATE'}, order_items=[dict(item=dict(id='MLM34'))])
            return page([dict(orders=[dict(id=123, seller=dict(id=392))], buyer='PRIVATE')])

        self.orders = orders
        while run.state in ('queued', 'scanning'):
            self.assertFalse(run.line_ids.filtered(lambda row: row.state == 'eligible'))
            self.step(run)
            self.assertNotIn('PRIVATE', str(run.checkpoint))
        self.assertEqual(run.state, 'complete', run.diagnostics)
        rows = self.ui.workbench_patrol_lines(run.id)['rows']
        self.assertEqual({tuple(row['members']): row['orders'] for row in rows}, {('1',): 1, ('2',): 1})
        blue, = self.ui.workbench_patrol_lines(run.id, filters=dict(state='eligible'))['rows']
        self.assertEqual(blue['sku_qty'], {'21': 16})
        self.assertEqual(self.ui.workbench_patrol_runs()['rows'][0]['counts']['matched_variants'], 1)
        self.assertFalse(run.checkpoint)
        with self.assertRaises(ValidationError):
            self.ui.workbench_patrol_lines(run.id, filters=dict(company_id=1))
        self.shop.write(dict(seller_id='411'))
        self.assertFalse(self.ui.workbench_patrol_runs()['total'])
        self.assertFalse(self.ui.workbench_patrol_lines(run.id)['total'])

    def publication_example(self):
        batch = self.env[PREFIX + 'batch'].create(dict(name='History'))
        case = self.job.create(dict(name='History', shop_id=self.shop.id, batch_id=batch.id))
        snapshot = self.env[PREFIX + 'snapshot'].create(dict(case_id=case.id, payload=dict(item_id='MLM34')))
        proposal = self.env[PREFIX + 'proposal'].create(dict(case_id=case.id, payload=dict(action='images')))
        now = fields.Datetime.now()
        target = dict(shop_id=self.shop.id, company_id=self.env.company.id, item_id='MLM34', parent_id='CBT12',
                      site='MLM', seller_id='391', members=['1'], picture_ids=['blue'])
        scope = dict(model='traditional', item_id='MLM34', parent_id='CBT12', selected_variant_id='1',
                     selected_group_variant_ids=['1'], variants=[dict(id='1'), dict(id='2')])
        preview = dict(shop_id=self.shop.id, seller_id='391', snapshot_id=snapshot.id, target=scope)
        publication = self.env[PREFIX + 'image.publication']._append(dict(
            case_id=case.id, proposal_id=proposal.id, actor_id=self.actor.id, preview_digest='abc',
            preview=preview, state='published', progress=dict(last_completed_at=str(now), uploaded=['blue'])))
        return publication, target, snapshot, now

    def test_latest_publication_step_without_effect(self):
        publication, target, _, now = self.publication_example()
        old = fields.Datetime.to_string(now - timedelta(days=15))
        recent = now - timedelta(days=1)
        new = fields.Datetime.to_string(recent)
        for reconciliation, completion in [(old, new), (new, old), ('invalid', new), (new, 'invalid')]:
            with self.subTest(reconciliation=reconciliation, completion=completion):
                publication._set(dict(progress=dict(reconciled_at=reconciliation, last_completed_at=completion,
                                                    uploaded=['blue'])))
                self.assertEqual(self.ui._patrol_last_change(target),
                                 dict(verified_at=recent.replace(tzinfo=timezone.utc), unknown=False))

    def test_publication_scope_time_and_gallery(self):
        publication, target, snapshot, now = self.publication_example()
        preview = publication.preview
        change = self.ui._patrol_last_change
        self.assertEqual(change(target), dict(verified_at=now.replace(tzinfo=timezone.utc), unknown=False))
        self.assertEqual(change(dict(target, members=['2'])), dict(verified_at=None, unknown=False))
        self.assertEqual(change(dict(target, picture_ids=['external'])),
                         dict(verified_at=now.replace(tzinfo=timezone.utc), unknown=False))
        publication._set(dict(progress={}))
        self.assertTrue(change(target)['unknown'])
        verified = now - timedelta(days=1)
        self.env[PREFIX + 'effect.observation'].create(dict(
            company_id=self.env.company.id, shop_id=self.shop.id, item_id='MLM34', variant_key='listing',
            publication_id=publication.id, snapshot_id=snapshot.id, verified_at=verified,
            timezone_name='UTC', effective_on=verified.date(), evidence=dict(after=['blue']), change_kind='mixed'))
        self.assertEqual(change(target), dict(verified_at=verified.replace(tzinfo=timezone.utc), unknown=False))
        publication._set(dict(preview=dict(preview, target=dict(model='traditional', item_id='MLM34', parent_id='CBT12'))))
        self.assertEqual(change(dict(target, members=['2'])), dict(verified_at=None, unknown=False))
        self.assertEqual(change(dict(target, members=[]))['verified_at'], verified.replace(tzinfo=timezone.utc))
        publication._set(dict(preview=dict(preview, target={})))
        self.assertEqual(change(target), dict(verified_at=None, unknown=False))
        publication._set(dict(state='failed'))
        self.assertEqual(change(target), dict(verified_at=None, unknown=False))

    def test_latest_success_excludes_unassigned_siblings_and_failed_attempts(self):
        publication, target, _, now = self.publication_example()
        scope = publication.preview['target']
        for index, (age, state, selected) in enumerate([
                (6, 'published', '1'), (2, 'published', '1'), (1, 'published', '2'),
                (0, 'published', None), (0, 'failed', '1')]):
            preview = dict(publication.preview, target=dict(scope, selected_variant_id=selected,
                           selected_group_variant_ids=[selected] if selected else []))
            self.env[PREFIX + 'image.publication']._append(dict(
                case_id=publication.case_id.id, proposal_id=publication.proposal_id.id, actor_id=self.actor.id,
                preview_digest='history-%d' % index, preview=preview, state=state,
                progress=dict(last_completed_at=str(now - timedelta(days=age)), uploaded=['old'])))
        publication._set(dict(state='failed'))
        self.assertEqual(self.ui._patrol_last_change(target),
                         dict(verified_at=(now - timedelta(days=2)).replace(tzinfo=timezone.utc), unknown=False))

    def test_detail_resume_and_revocation_discard_transient_evidence(self):
        def orders(index):
            for oid in range(1, 8):
                self.platform['/marketplace/orders/' + str(oid)] = dict(
                    id=oid, status='paid', date_created=self.ranges[-1][0].isoformat(),
                    seller=dict(id=392), context=dict(site='MLM'), buyer='PRIVATE',
                    order_items=[dict(item=dict(id='MLM34'))])
            return page([dict(orders=[dict(id=i, seller=dict(id=392))], buyer='PRIVATE') for i in range(1, 8)])

        self.orders = orders
        run = self.finish(self.begin())
        self.assertEqual(run.state, 'complete', run.diagnostics)
        self.assertEqual(run.line_ids.orders, 7)
        self.assertEqual(run.line_ids.state, 'missed')
        run = self.begin()
        for _ in range(10):
            self.step(run)
            self.assertNotIn('PRIVATE', str(run.checkpoint))
            if run.checkpoint.get('details'):
                break
        self.assertTrue(run.checkpoint['details'])
        self.shop.write(dict(seller_id='412'))
        self.step(run)
        self.assertEqual(run.state, 'incomplete')
        self.assertFalse(run.checkpoint)

    def test_split_counts_all_groups_and_cannot_split_final_millisecond(self):
        def orders(index):
            if index == 1:
                return page([], 1001)
            first = index <= 11
            offset = 50 * (index - (2 if first else 12))
            total = 500 if first else 501
            start = self.ranges[-1][0].isoformat()
            ids = range(offset + 1, min(offset + 50, total) + 1)
            groups = [dict(config=dict(items=[dict(id='MLM34')]), orders=[dict(
                id=i if first else i + 500, seller=dict(id=392), status='paid', date_created=start)]) for i in ids]
            return page(groups, total, offset)

        self.orders = orders
        run = self.finish(self.begin())
        self.assertEqual(run.state, 'complete', run.diagnostics)
        self.assertEqual(run.line_ids.orders, 1001)
        self.assertEqual(run.line_ids.reasons, ['orders_lt'])
        self.orders = lambda index: page([], 1001)
        run = self.finish(self.begin())
        self.assertEqual(run.state, 'incomplete')
        self.assertEqual(self.ranges[-1][1] - self.ranges[-1][0], timedelta(milliseconds=1))
        self.assertEqual(run.diagnostics['code'], 'order_window_exceeded')

    def test_second_observation_rejects_changed_stock(self):
        def change(index):
            self.item['available_quantity'] = 12
            return page([])

        self.orders = change
        run = self.finish(self.begin(manual=True))
        self.assertEqual(run.state, 'incomplete')
        self.assertEqual(run.diagnostics['code'], 'product_details_changed')
        self.assertFalse(run.line_ids)

    def test_foreign_order_page_cannot_prove_zero(self):
        self.orders = lambda index: dict(page([]), seller_id=405, site_id='MLB')
        run = self.finish(self.begin())
        self.assertEqual(run.state, 'incomplete')
        self.assertFalse(run.line_ids)

    def test_interrupted_evaluation_does_not_display_matches(self):
        run = self.begin(manual=True)
        for _ in range(15):
            self.step(run)
            if run.line_ids and run.line_ids.decision.get('eligible'):
                break
        self.assertEqual(run.state, 'scanning')
        self.assertTrue(run.line_ids.decision['eligible'])
        self.actor.active = False
        self.step(run)
        self.assertEqual(run.state, 'incomplete')
        self.actor.active = True
        row, = self.ui.workbench_patrol_lines(run.id)['rows']
        self.assertIsNone(row['orders'])
        self.assertIsNone(row['decision'].get('orders'))
        self.assertFalse(row['decision'].get('eligible'))

    def test_nested_split_cannot_borrow_orders_from_sibling(self):
        # The left child reported 1,200, but its two children only contain
        # 600 + 599. An extra group on the right hides the loss at the root.
        root = 1

        def orders(index):
            nonlocal root
            if self.ranges[-1] == self.ranges[0]:
                root = index
            index = index - root + 1
            if index <= 2:
                return page([], 2000 if index == 1 else 1200)
            if index < 15:
                first, total, base = 3, 600, 0
            elif index < 27:
                first, total, base = 15, 599, 600
            else:
                first, total, base = 27, 801, 1199
            offset = 50 * (index - first)
            rows = [paid_group([base + i], ['MLM35'], 392)
                    for i in range(offset + 1, min(offset + 50, total) + 1)]
            return page(rows, total, offset)

        self.orders = orders
        run = self.finish(self.begin(manual=True))
        self.assertEqual(run.state, 'incomplete')
        self.assertEqual(run.diagnostics['code'], 'order_search_changed')
        self.assertEqual(self.ranges.count(self.ranges[0]), 3)
        self.assertEqual(len(self.ranges), 3 * 26)
        self.assertFalse(run.line_ids)

    def test_scoped_reads_only_validate_selected_store(self):
        other = self.env['meli.independent.store'].create(shop_vals(601))
        ui = self.ui.with_context(optimization_scope_v2=True, meli_store_selection=self.shop.id)
        checked = []
        original = type(ui)._patrol_shop

        def check(record, shop_id, *args):
            checked.append(shop_id)
            return original(record, shop_id, *args)

        with patch.object(type(ui), '_patrol_shop', check):
            ui.workbench_patrol_policies()
            ui.workbench_patrol_runs()
            data = ui.workbench_patrol_lines(filters={'state': 'review'})
            self.assertEqual((data['total'], data['rows'], data['counts']), (0, [], {}))
        self.assertEqual(checked, [self.shop.id] * 3)
        self.assertFalse(ui.workbench_patrol_lines(filters={'shop_id': other.id})['rows'])

    def test_progress_is_conditional_and_rechecks_identity(self):
        ui = self.ui.with_context(optimization_scope_v2=True, meli_store_selection=self.shop.id)
        jobs = ui.workbench_patrol_policies()
        self.assertEqual(ui.workbench_patrol_progress('jobs', jobs['version']), {'unchanged': True})
        self.ui.workbench_patrol_save(dict(name='Daily', shop_id=self.shop.id), 0, key())
        self.assertEqual(ui.workbench_patrol_progress('jobs', jobs['version'])['total'], 1)
        run = self.begin()
        history = ui.workbench_patrol_runs()
        self.assertEqual(ui.workbench_patrol_progress('history', history['version']), {'unchanged': True})
        self.step(run)
        self.assertNotEqual(ui.workbench_patrol_progress('history', history['version'])['version'], history['version'])
        version = ui.workbench_patrol_runs(run_id=run.id)['version']
        self.assertEqual(ui.workbench_patrol_progress('detail', version, 0, run.id), {'unchanged': True})
        self.shop.write({'seller_id': '333'})
        self.assertFalse(ui.workbench_patrol_progress('detail', version, 0, run.id)['rows'])
        with self.assertRaises(ValidationError):
            ui.workbench_patrol_progress('invalid', version)

    def test_store_scoped_panel_counts_and_site_sizes(self):
        other = self.env['meli.independent.store'].create(shop_vals(601))
        for shop in (self.shop, other):
            self.ui.workbench_patrol_save(dict(name='Daily', shop_id=shop.id), 0, key())
        ui = self.ui.with_context(optimization_scope_v2=True, meli_store_selection=self.shop.id)
        self.assertEqual(ui.workbench_patrol_policies()['total'], 1)
        self.assertEqual(ui.workbench_patrol_policies()['shop']['id'], self.shop.id)

        for idx, (color, stock) in enumerate([('blue', [8, 0, 10]), ('pink', [6, 5, 6])]):
            for n, size in enumerate('SML'):
                for listing, base in [(self.item, 200), (self.parent, 100)]:
                    sku = variation(base + idx * 3 + n, color, stock[n])
                    sku['attribute_combinations'][1]['value_name'] = size
                    listing['variations'].insert(0, sku)
        self.orders = lambda index: page([dict(config=dict(items=[dict(id='MLM34')]), orders=[
            dict(id=i, seller=dict(id=392), status='paid', date_created=self.ranges[-1][0].isoformat(),
                 order_items=[dict(item=dict(id='MLM34'))]) for i in (123, 124)])])
        for mode, colors in [('any', ['blue', 'pink']), ('broken', ['blue']), ('intact', ['pink'])]:
            result = ui.workbench_patrol_preview(dict(name='Scan', shop_id=self.shop.id, size_mode=mode), key())
            run = self.finish(self.env[RUN].browse(result['run_id']))
            row, = ui.workbench_patrol_runs(run_id=run.id)['rows']
            self.assertEqual(row['counts']['matched_variants'], len(colors))
            self.assertEqual(sum(row['downstream'].values()), 2)
            detail = {'page': 0, 'filters': {'shop_id': self.shop.id, 'item_id': 'MLM34'}}
            combined = ui.workbench_patrol_runs(run_id=run.id, detail=detail)
            self.assertEqual(combined['lines'], ui.workbench_patrol_lines(run.id))
            self.assertEqual(ui.workbench_patrol_progress('detail', combined['version'], 0, run.id,
                                                         detail=detail), {'unchanged': True})
            lines = combined['lines']['rows']
            self.assertEqual(sorted(line['decision']['target']['label'] for line in lines
                                    if line['state'] != 'missed'), colors)
            self.assertEqual([line['orders'] for line in lines], [2, 2])
            blue = next(line for line in lines if line['decision']['target']['label'] == 'blue')
            self.assertEqual(blue['decision']['sku_sizes']['201'], 'M')
            self.assertEqual(blue['sku_qty']['201'], 0)
        result = ui.workbench_patrol_lines(filters=dict(state='missed', item_id='MLM34'))
        self.assertEqual((result['counts'], result['total']), ({'missed': 2}, 2))
        self.assertEqual(ui.workbench_patrol_lines(filters=dict(shop_id=other.id))['total'], 0)
