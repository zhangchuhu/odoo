from datetime import datetime, timedelta
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged
from odoo.exceptions import AccessError


@tagged('post_install', '-at_install')
class ProductPrices(TransactionCase):
    def setUp(self):
        super().setUp()
        groups = ['meli_bff.group_reader', 'meli_optimization.group_editor', 'meli_oerp.group_mercadolibre_manager']
        user = self.env['res.users'].create(dict(name='Prices', login='prices', group_ids=[(6, 0, [self.env.ref(g).id for g in groups])]))
        self.ui = self.env['meli.optimization.case'].with_user(user)
        self.shop = self.env['meli.independent.store'].create(dict(name='Prices', seller_id='8', marketplace_seller_id='9', site='MLM'))
        self.prices = self.env['meli.optimization.product.price']
        self.amount = dict(amount=10, mxn=200, currency='USD', source='listing', fx_rate=20)
        self.fail = dict(reason='授权失效')

    def test_attempt_order_and_missing_fx(self):
        start = datetime(2026, 1, 1)
        save = lambda when, value: self.prices._observe(self.shop, 'MLM1', 'listing', start + timedelta(seconds=when), value)
        save(3, self.fail)
        result = save(2, self.amount)
        self.assertEqual(result['mxn'], 200)
        self.assertEqual(result['reason'], '授权失效')
        result = save(4, dict(amount=11, currency='USD', mxn=None, reason='汇率暂不可用'))
        self.assertIsNone(result['mxn'])
        self.assertEqual(save(1, self.amount)['amount'], 11)
        with self.assertRaises(AccessError):
            self.prices.with_user(self.ui.env.user).create({})

    def test_sync_deduplicates_and_preserves_snapshot(self):
        ids = []
        for name in ('A', 'B'):
            result = self.ui.workbench_create(dict(shop=self.shop.name, item_id='MLM1', site_id='MLM', title=name))
            ids.append(result['id'])
        before = self.ui.workbench_detail(ids[0])
        with patch.object(type(self.ui), '_fetch_product_prices', return_value=dict(listing=self.amount, buyer=self.fail)) as read:
            results = self.ui.workbench_sync_product_prices(ids + ids)['results']
        self.assertEqual(read.call_count, 1)
        self.assertEqual(results[0]['case_ids'], ids)
        self.assertEqual(results[0]['status'], 'partial')
        after = self.ui.workbench_detail(ids[0])
        self.assertEqual(after['snapshot'], before['snapshot'])
        self.assertEqual(after['revision'], before['revision'])
        self.assertEqual(after['prices']['listing']['amount'], 10)
        self.assertEqual(after['prices']['buyer']['reason'], '授权失效')

    def test_store_and_variant_binding(self):
        first = self.ui.workbench_create(dict(shop=self.shop.name, item_id='MLM1', title='A'))
        case = self.ui.browse(first['id'])
        case._set(dict(shop_id=self.shop.id, variant_identity='verified', variant_item_id='MLM2', variant_members=['12']))
        with patch.object(type(self.ui), '_fetch_product_prices') as read:
            result = self.ui.workbench_sync_product_prices([case.id])
        read.assert_not_called()
        self.assertEqual(result['results'][0]['status'], 'failed')
        other = self.env['meli.independent.store'].create(dict(name='Second', seller_id='80', marketplace_seller_id='90', site='MLM'))
        self.prices._observe(other, 'MLM2', 'listing', datetime(2026, 1, 1), self.amount)
        binding = dict(item_id='MLM2', site_id='MLM', shop_id=self.shop.id)
        self.assertEqual(self.ui._local_product_prices(case, binding)['listing'], {})
        self.prices._observe(self.shop, 'MLM2', 'listing', datetime(2026, 1, 1), self.amount)
        self.assertEqual(self.ui._local_product_prices(case, binding)['listing']['scope'], 'item')
        binding['seller_id'] = '90'
        self.assertEqual(self.ui._local_product_prices(case, binding)['listing'], {})

    def test_rate_limit_bounded_and_forbidden_terminal(self):
        from ..models import product_prices
        from unittest.mock import Mock
        for statuses, wait_count in (([429, 403], 1), ([403], 0)):
            replies = [Mock(status=s, headers=[('Retry-After', '0')]) for s in statuses]
            with patch.object(type(self.shop), '_token', return_value='fixture'), \
                 patch.object(product_prices.transport, 'send', side_effect=replies) as send, \
                 patch.object(product_prices.time, 'sleep') as sleep:
                result = self.ui._fetch_product_prices(self.shop, 'MLM1', {})
            self.assertEqual(send.call_count, len(statuses))
            self.assertEqual(sleep.call_count, wait_count)
            self.assertTrue(result['listing']['reason'])

    def test_prepared_page_verifies_rate_and_rechecks_groups(self):
        from decimal import Decimal
        from odoo.exceptions import ValidationError
        ids = [self.ui.workbench_create(dict(shop=self.shop.name, item_id=item, title=item))['id']
               for item in ('MLM1', 'MLM1', 'MLM2')]
        rate = dict(currency_base='USD', currency_quote='MXN', ratio='19.7268')
        with patch.object(type(self.ui), '_price_get', return_value=rate) as get:
            page = self.ui.workbench_prepare_price_sync(ids)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(page['groups'], [ids[:2], ids[2:]])
        with patch.object(type(self.ui), '_fetch_product_prices', return_value=dict(listing=self.amount, buyer=self.fail)) as fetch:
            for group in page['groups']:
                self.ui.workbench_sync_product_prices(group, page['fx_token'])
                self.assertEqual(fetch.call_args.args[-1]['USD/MXN'][0], Decimal('19.7268'))
            with self.assertRaises(ValidationError):
                self.ui.workbench_sync_product_prices(ids[:1], page['fx_token'])
            with self.assertRaises(ValidationError):
                self.ui.workbench_sync_product_prices(ids[:2], 'wrong')

    def test_credentials_failure_persists_without_changing_case(self):
        from odoo.exceptions import UserError
        record = self.ui.workbench_create(dict(shop=self.shop.name, item_id='MLM1', title='A'))
        with patch.object(type(self.shop), '_token', side_effect=UserError('expired fixture')):
            self.ui.workbench_sync_product_prices([record['id']])
        detail = self.ui.workbench_detail(record['id'])
        for observation in detail['prices'].values():
            self.assertEqual(observation['reason'], '店铺授权失效')
            self.assertTrue(observation['attempt_at'])
        self.assertEqual(record['revision'], detail['revision'])

    def test_list_metrics_require_complete_week_and_keep_zero(self):
        case = self.ui.browse(self.ui.workbench_create(dict(shop=self.shop.name, item_id='MLM1', site_id='MLM', title='A'))['id'])
        jobs = self.ui.workbench_prepare_metric_sync(case.ids)['jobs']
        self.assertEqual(len(jobs), 8)
        def read():
            return self.ui._list_metrics(case, self.ui._wb_snapshot(case).payload)
        path = 'odoo.addons.meli_optimization.models.list_metrics'
        with patch(path + '._item', return_value={'variations': [], 'available_quantity': 0}):
            self.ui.workbench_sync_list_metric(case.ids, 'stock')
        self.assertEqual(read()['stock'], 0)
        order = {'id': 1, 'status': 'paid', 'order_items': [{'item': {'id': 'MLM1'}, 'quantity': 2}]}
        with patch(path + '._dated_orders', return_value=[order]):
            for job in jobs[1:-1]:
                self.ui.workbench_sync_list_metric(case.ids, 'orders', job['day'])
            self.assertIsNone(read()['units'])
            self.ui.workbench_sync_list_metric(case.ids, 'orders', jobs[-1]['day'])
        self.assertEqual(read()['units'], 14)

    def test_list_stock_uses_current_variant_only(self):
        from ..models.list_metrics import stock_quantity
        item = {'variations': [{'id': 1, 'available_quantity': 3}, {'id': 2, 'available_quantity': 7}]}
        self.assertEqual(stock_quantity(item, {'site_variant_ids': ['2']}), 7)
        with self.assertRaises(ValueError):
            stock_quantity(item, {'site_variant_ids': ['3']})

    def test_variant_sales_and_listing_unassigned_units(self):
        from ..models.list_metrics import order_breakdown, weekly_sales
        def order(oid, status, variation, quantity):
            return dict(id=oid, status=status, order_items=[dict(item=dict(id='MLM1', variation_id=variation), quantity=quantity)])
        orders = [order(1, 'paid', 11, 2), order(2, 'paid', '12', 1), order(3, 'paid', 13, 4),
                  order(4, 'paid', None, 5), order(5, 'paid', 88, 2), order(6, 'cancelled', 11, 10)]
        day = order_breakdown(orders, 'MLM1', lambda: {'variations': [{'id': i} for i in (11, 12, 13)]})
        days = [day] + [{'units': 0}] * 6
        for ids, expected in ((['11', '12'], 3), (['13'], 4), (['14'], 0)):
            value = weekly_sales(days, {'site_variant_ids': ids})
            self.assertEqual((value['units'], value['unassigned']), (expected, 7))
        self.assertEqual(weekly_sales(days, None)['units'], 14)
        self.assertIsNone(weekly_sales([{'units': 1}] + days[1:], {'site_variant_ids': ['11']})['units'])
        self.assertEqual(weekly_sales([{'units': 0}] * 7, {'site_variant_ids': ['11']})['units'], 0)

    def _page_cases(self, count):
        rows = [self.ui.workbench_create(dict(shop=self.shop.name, item_id='MLM1', site_id='MLM', title=str(i)))
                for i in range(count)]
        return self.ui.browse([r['id'] for r in rows]), {r['id']: r['snapshot']['payload'] for r in rows}

    def test_page_prices_exact_identity_and_bounded_reads(self):
        other = self.shop.create(dict(name='Second', site='MLM', marketplace_seller_id='90'))
        cases, payloads = self._page_cases(20)
        first, second, invalid, wrong = cases[:4]
        first._set(dict(shop_id=self.shop.id))
        payloads[second.id] = dict(payloads[second.id], shop=other.name)
        payloads[invalid.id] = dict(payloads[invalid.id], seller_id='90')
        payloads[wrong.id] = dict(payloads[wrong.id], company_id=-1)
        when = datetime(2026, 1, 1)
        self.prices._observe(self.shop, 'MLM1', 'listing', when, self.amount)
        self.prices._observe(self.shop, 'MLM1', 'listing', when + timedelta(days=1), self.fail)
        self.prices._observe(other, 'MLM1', 'listing', when, dict(self.amount, amount=23))
        expected = {c.id: self.ui._local_product_prices(c, payloads[c.id]) for c in cases}
        self.env.invalidate_all()
        start = self.env.cr.sql_log_count
        bindings = self.ui._page_bindings(cases, payloads)
        prices = self.ui._page_prices(bindings)
        self.assertLessEqual(self.env.cr.sql_log_count - start, 9)
        self.assertEqual(prices[first.id]['listing']['amount'], 10)
        self.assertEqual(prices[first.id]['listing']['reason'], self.fail['reason'])
        self.assertEqual(prices[second.id]['listing']['amount'], 23)
        self.assertNotIn(invalid.id, bindings)
        self.assertNotIn(wrong.id, bindings)
        for case in cases:
            self.assertEqual(prices.get(case.id, dict(listing={}, buyer={})), expected[case.id])
        self.shop.create(dict(name=self.shop.name, site='MLM', marketplace_seller_id='99'))
        self.assertEqual(set(self.ui._page_bindings(cases, payloads)), {first.id, second.id})

    def test_invisible_explicit_shop_does_not_fall_back_to_namesake(self):
        cases, payloads = self._page_cases(2)
        cases[0]._set({'shop_id': self.shop.id})
        other = self.shop.create(dict(name=self.shop.name, site='MLM', marketplace_seller_id='99'))
        self.env['ir.rule'].create({
            'name': 'Exclude one shop', 'model_id': self.env['ir.model']._get_id('meli.independent.store'),
            'domain_force': "[('id', '!=', %d)]" % self.shop.id})
        bindings = self.ui._page_bindings(cases, payloads)
        self.assertNotIn(cases[0].id, bindings)
        self.assertEqual(bindings[cases[1].id][0].id, other.id)

    def test_page_skips_malformed_legacy_shop(self):
        cases, payloads = self._page_cases(3)
        payloads[cases[0].id]['shop'] = ['Prices']
        payloads[cases[1].id]['shop'] = {'name': 'Prices'}
        self.assertEqual(set(self.ui._page_bindings(cases, payloads)), {cases[2].id})

    def test_page_metrics_by_variant_and_day(self):
        cases, payloads = self._page_cases(4)
        for index, case in enumerate(cases):
            payloads[case.id]['variant_scope'] = {'key': str(index), 'site_variant_ids': [str(index)]}
        bindings = self.ui._page_bindings(cases, payloads)
        _, days = self.ui._list_window(self.shop)
        for day in days[:6]:
            self.ui._save_list_metric(self.shop, 'MLM1', 'listing', 'orders', day, {'units': 0}, datetime.now())
        incomplete = self.ui._page_metrics(bindings, payloads)
        self.assertTrue(all(m['units'] is None and m['days_read'] == 6 for m in incomplete.values()))
        self.ui._save_list_metric(self.shop, 'MLM1', 'listing', 'orders', days[-1],
                                  {'units': 6, 'by_site_id': {'0': 1, '1': 3}, 'unassigned': 2}, datetime.now())
        metrics = self.ui._page_metrics(bindings, payloads)
        self.assertEqual([metrics[c.id]['units'] for c in cases], [1, 3, 0, 0])
        for c in cases:
            self.assertEqual(metrics[c.id]['unassigned'], 2)
            self.assertEqual(metrics[c.id]['end'], str(days[-1]))
            self.assertEqual(metrics[c.id], self.ui._list_metrics(c, payloads[c.id]))

    def test_page_metrics_latest_valid_stock(self):
        from ..models.list_metrics import stock_scope
        cases, payloads = self._page_cases(2)
        first, second = cases
        payloads[first.id]['variant_scope'] = {'site_variant_ids': ['100']}
        payloads[second.id].update(variant_scope={'site_variant_ids': ['200']}, available_quantity=0)
        bindings = self.ui._page_bindings(cases, payloads)
        for day, state, units in [(2, 'ok', 11), (1, 'ok', 9), (3, 'partial', 19)]:
            self.env['meli.optimization.effect.daily'].create(dict(
                company_id=self.shop.company_id.id, shop_id=self.shop.id, item_id='MLM1',
                day=datetime(2025, 1, day).date(), source='stock', state=state, policy_version=2,
                scope=stock_scope(payloads[first.id]['variant_scope']), values={'stock': units},
                pulled_at=datetime(2025, 1, day)))
        result = self.ui._page_metrics(bindings, payloads)
        self.assertEqual(result[first.id]['stock'], 11)
        self.assertEqual(result[second.id]['stock'], 0)
        self.assertTrue(result[second.id]['stock_snapshot'])
        for c in cases:
            self.assertEqual(result[c.id], self.ui._list_metrics(c, payloads[c.id]))
        without_stock = self.ui._page_metrics(bindings, payloads, include_stock=False)
        self.assertNotIn('stock', without_stock[first.id])
