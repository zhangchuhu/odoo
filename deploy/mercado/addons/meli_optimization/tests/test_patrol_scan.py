import io
import json
from datetime import timedelta, timezone
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user
from odoo.addons.meli_platform_adapter import transport

from ..domain.screening import timestamp
from ..models.optimization import PREFIX
from ..models.patrol_run import RUN
from .test_patrol_schedule import key, shop_vals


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
        cls.shop = cls.env['meli.independent.store'].create(shop_vals(391))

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
        self.orders = lambda index: page([])
        self.throttled = False
        self.enterContext(patch.object(type(self.shop), '_token', return_value='synthetic'))
        self.enterContext(patch.object(transport, 'send', side_effect=self.send))

    def send(self, method, path, *, token, query=(), **kw):
        self.assertEqual(method, 'GET')
        query = dict(query)
        if path.endswith('/items/search'):
            self.assertEqual(path, '/marketplace/users/392/items/search')
            data = self.catalog
        elif path == '/marketplace/orders/search':
            self.assertEqual([query[k] for k in ('seller.id', 'site', 'order.status', 'limit')], ['392', 'MLM', 'paid', '50'])
            self.ranges.append((timestamp(query['date_created.from']),
                                timestamp(query['date_created.to']) + timedelta(milliseconds=1)))
            if self.throttled:
                return transport.PlatformResponse(429, [('Retry-After', '75')], io.BytesIO())
            data = self.orders(len(self.ranges))
        else:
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
        self.job._patrol_advance(*claim)
        self.env.invalidate_all()

    def finish(self, run):
        for _ in range(100):
            if run.state in ('complete', 'incomplete'):
                return run
            self.step(run)
        self.fail('scan did not stop')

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
        self.orders = lambda index: page([dict(orders=[dict(id=10, seller=dict(id=392), status='cancelled')])],
                                         2, index - 1)
        self.assertEqual(self.finish(self.begin()).state, 'incomplete')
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
        self.assertTrue(change(dict(target, picture_ids=['external']))['unknown'])
        publication._set(dict(progress={}))
        self.assertTrue(change(target)['unknown'])
        verified = now - timedelta(days=1)
        self.env[PREFIX + 'effect.observation'].create(dict(
            company_id=self.env.company.id, shop_id=self.shop.id, item_id='MLM34', variant_key='listing',
            publication_id=publication.id, snapshot_id=snapshot.id, verified_at=verified,
            timezone_name='UTC', effective_on=verified.date(), evidence=dict(after=['blue']), change_kind='mixed'))
        self.assertEqual(change(target), dict(verified_at=verified.replace(tzinfo=timezone.utc), unknown=False))
        publication._set(dict(preview=dict(preview, target=dict(model='traditional', item_id='MLM34', parent_id='CBT12'))))
        self.assertEqual(change(dict(target, members=['2']))['verified_at'], verified.replace(tzinfo=timezone.utc))
        publication._set(dict(preview=dict(preview, target={})))
        self.assertTrue(change(target)['unknown'])
        publication._set(dict(state='failed'))
        self.assertEqual(change(target), dict(verified_at=None, unknown=False))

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
        def orders(index):
            if index <= 2:
                return page([], 2000 if index == 1 else 1200)
            if index < 15:
                first, total, base = 3, 600, 0
            elif index < 27:
                first, total, base = 15, 599, 600
            else:
                first, total, base = 27, 801, 1199
            offset = 50 * (index - first)
            rows = [dict(orders=[dict(id=base + i, seller=dict(id=392), status='cancelled')])
                    for i in range(offset + 1, min(offset + 50, total) + 1)]
            return page(rows, total, offset)

        self.orders = orders
        run = self.finish(self.begin(manual=True))
        self.assertEqual(run.state, 'incomplete')
        self.assertEqual(run.diagnostics['code'], 'order_search_changed')
        self.assertFalse(run.line_ids)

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
            lines = ui.workbench_patrol_lines(run.id)['rows']
            self.assertEqual(sorted(line['decision']['target']['label'] for line in lines
                                    if line['state'] != 'missed'), colors)
            self.assertEqual([line['orders'] for line in lines], [2, 2])
            blue = next(line for line in lines if line['decision']['target']['label'] == 'blue')
            self.assertEqual(blue['decision']['sku_sizes']['201'], 'M')
            self.assertEqual(blue['sku_qty']['201'], 0)
        result = ui.workbench_patrol_lines(filters=dict(state='missed', item_id='MLM34'))
        self.assertEqual((result['counts'], result['total']), ({'missed': 2}, 2))
        self.assertEqual(ui.workbench_patrol_lines(filters=dict(shop_id=other.id))['total'], 0)
