import importlib
import unittest
from datetime import datetime, timedelta, timezone

import test_optimization_domain  # Installs the isolated addon namespace.


END = datetime(2026, 12, 25, 15, tzinfo=timezone.utc)
START = END - timedelta(hours=168)
FILTERS = dict(stock_gt=15, orders_lt=3, days_gt=14, size_mode='any')
SCOPE = dict(site='MLM', seller_id='9', start=START, end=END)


def order(oid, created=START, status='paid'):
    return dict(id=oid, date_created=created.isoformat(), status=status, seller={'id': 9})


def group(orders, *items):
    return dict(orders=orders, config={'items': [dict(id=item) for item in items]})


def detail(oid, *items):
    return dict(order(oid), context={'site': 'MLM'},
                order_items=[dict(item={'id': item}, quantity=1) for item in items])


class PatrolFilterTest(unittest.TestCase):
    def setUp(self):
        self.patrol = importlib.import_module('optimization_unit.domain.patrol_filter')

    def test_blue_only_and_paid_window(self):
        variants = {'blue': {'S': 8, 'M': 0, 'L': 10}, 'pink': {'S': 6, 'M': 5, 'L': 6}}

        def decision(qty, orders=2, verified=None, **options):
            return self.patrol.evaluate(qty, orders, verified, END, dict(FILTERS, **options))

        blue, pink = [decision(qty) for qty in variants.values()]
        self.assertEqual((blue['stock'], blue['broken'], blue['zero_skus']), (18, True, ['M']))
        self.assertEqual((pink['stock'], pink['broken'], pink['zero_skus']), (17, False, []))
        self.assertTrue(blue['eligible'] and pink['eligible'])
        for mode, expected in [('broken', ['blue']), ('intact', ['pink'])]:
            self.assertEqual([color for color, qty in variants.items()
                              if decision(qty, size_mode=mode)['eligible']], expected)
        cutoff = END - timedelta(days=14)
        sku = {'MLM11': 16}
        decisions = [decision({'MLM11': 15}), decision(sku), decision(sku, orders=3),
                     decision(sku, verified=cutoff), decision(sku, verified=cutoff - timedelta(seconds=1)),
                     decision(sku, verified=None)]
        self.assertEqual([d['eligible'] for d in decisions], [False, True, False, False, True, True])
        self.assertFalse(decision({'S': 20, 'M': None})['eligible'])

        groups = [group([order(42)], 'MLM11', 'MLM11', 'MLM12'),
                  group([order(43, END)], 'MLM11'),
                  group([order(44, START - timedelta(milliseconds=1))], 'MLM11'),
                  group([order(45, status='cancelled')], 'MLM12')]
        groups[0]['config']['items'][0].update(variation_id=7, quantity=2)
        groups[0]['config']['items'][1].update(variation_id=8, quantity=1)
        self.assertEqual(self.patrol.paid_pairs(groups, self.fail, SCOPE), {('MLM11', '42'), ('MLM12', '42')})

    def test_unknown_data_never_becomes_zero_or_intact(self):
        for invalid in (None, -1, 0.0, False, '0'):
            with self.subTest(invalid=invalid):
                data = self.patrol.evaluate({'S': 18, 'M': invalid}, 0, None, END, FILTERS)
                self.assertFalse(data['eligible'])
                self.assertEqual((data['stock'], data['broken'], data['zero_skus']), (None, None, []))
                self.assertIn('stock_unknown', data['reasons'])
        data = self.patrol.evaluate({'S': 18, 'M': 0, 'L': None}, None, None, END, FILTERS)
        self.assertEqual((data['stock'], data['broken'], data['zero_skus']), (None, True, ['M']))
        self.assertFalse(data['eligible'])
        self.assertIn('orders_unknown', data['reasons'])
        self.assertIsNone(self.patrol.evaluate({}, 0, None, END, FILTERS)['stock'])
        for invalid in (None, -1, False, '0'):
            self.assertFalse(self.patrol.evaluate({'S': 16}, invalid, None, END, FILTERS)['eligible'])

    def test_custom_thresholds_and_all_exclusion_reasons(self):
        filters = dict(stock_gt=20, orders_lt=1, days_gt=30, size_mode='broken')
        result = self.patrol.evaluate({'S': 20}, 1, END - timedelta(days=29), END, filters)
        self.assertFalse(result['eligible'])
        self.assertCountEqual(result['reasons'], ['stock_gt', 'orders_lt', 'days_gt', 'size_mode'])

    def test_pack_uses_order_details_and_collapses_duplicate_lines(self):
        groups = [group([order(42), order(43)], 'MLM11', 'MLM12')]
        details = {'42': detail(42, 'MLM12'), '43': detail(43, 'MLM11', 'MLM11')}
        pairs = self.patrol.paid_pairs(groups, details.__getitem__, SCOPE)
        self.assertEqual(pairs, {('MLM12', '42'), ('MLM11', '43')})
        details['42'] = detail(42, 'MLM13')
        with self.assertRaises(ValueError):
            self.patrol.paid_pairs(groups, details.__getitem__, SCOPE)

    def test_search_without_status_or_date_needs_verified_detail(self):
        groups = [group([dict(id=42, seller={'id': 9})], 'MLM11')]
        good = detail(42, 'MLM11')
        self.assertEqual(self.patrol.paid_pairs(groups, {'42': good}.__getitem__, SCOPE), {('MLM11', '42')})
        for change in (dict(id=41), dict(seller={'id': 8}), dict(context={'site': 'MLB'}),
                       dict(status=None), dict(date_created=None), dict(order_items=[])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.patrol.paid_pairs(groups, {'42': dict(good, **change)}.__getitem__, SCOPE)

    def test_reject_overlapping_pages_even_when_order_was_excluded(self):
        first = group([order(42, status='cancelled')], 'MLM11')
        overlap = group([order('42')], 'MLM12')
        scope = dict(SCOPE, seen=set())
        self.assertEqual(self.patrol.paid_pairs([first], self.fail, scope), set())
        with self.assertRaises(ValueError):
            self.patrol.paid_pairs([overlap], self.fail, scope)
        with self.assertRaises(ValueError):
            self.patrol.paid_pairs([first, overlap], self.fail, SCOPE)

    def test_invalid_search_identity_or_items_cannot_prove_zero_orders(self):
        for row in (group([], 'MLM11'), group([order(42)], 'MLB11'),
                    group([dict(order(42), seller={'id': 8})], 'MLM11'),
                    group([dict(order(42), context={'site': 'MLB'})], 'MLM11'),
                    group([order('bad')], 'MLM11'), group([order(42, status='unknown')], 'MLM11')):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.patrol.paid_pairs([row], self.fail, SCOPE)

    def test_large_valid_policy_interval_remains_an_exclusion(self):
        result = self.patrol.evaluate({'S': 19}, 1, START, END, dict(FILTERS, days_gt=2147483647))
        self.assertEqual(result['reasons'], ['days_gt'])

    def test_missing_time_cannot_turn_cancelled_order_into_paid(self):
        row = dict(id=42, seller={'id': 9}, status='cancelled')
        groups = [group([row], 'MLM11')]
        self.assertEqual(self.patrol.paid_pairs(groups, self.fail, SCOPE), set())

    def test_incomplete_group_detail_cannot_prove_zero_orders(self):
        groups = [group([order(42), order(43)], 'MLM11', 'MLM12')]
        details = {'42': detail(42, 'MLM12'), '43': detail(43, 'MLM12')}
        seen = set()
        with self.assertRaises(ValueError):
            self.patrol.paid_pairs(groups, details.__getitem__, dict(SCOPE, seen=seen))
        self.assertEqual(seen, set())

    def test_bad_order_timestamp_does_not_leak_source_data(self):
        groups = [group([dict(order(42), date_created='sensitive')], 'MLM11')]
        with self.assertRaises(ValueError) as error:
            self.patrol.paid_pairs(groups, self.fail, SCOPE)
        self.assertNotIn('sensitive', str(error.exception))

    def test_pack_search_and_detail_must_agree_on_creation_instant(self):
        groups = [group([order(42), order(43)], 'MLM11', 'MLM12')]
        details = {'42': detail(42, 'MLM11'), '43': detail(43, 'MLM12')}
        for created in (END, START + timedelta(milliseconds=1)):
            with self.subTest(created=created):
                scope = dict(SCOPE, seen={'41'})
                details['43']['date_created'] = created.isoformat()
                with self.assertRaises(self.patrol.OrderEvidenceError):
                    self.patrol.paid_pairs(groups, details.__getitem__, scope)
                self.assertEqual(scope['seen'], {'41'})
        scope = dict(SCOPE, seen={'41'})
        details['43']['date_created'] = '2026-12-18T09:00:00-06:00'
        pairs = self.patrol.paid_pairs(groups, details.__getitem__, scope)
        self.assertEqual(pairs, {('MLM11', '42'), ('MLM12', '43')})
        self.assertEqual(scope['seen'], {'41', '42', '43'})

    def test_missing_search_fields_and_conflicts(self):
        def ref(oid):
            return dict(id=oid, seller={'id': 9})

        rows = [
            group([ref(1)], 'MLM11'), group([ref(2)], 'MLM11', 'MLM12'),
            group([ref(3), ref(4)], 'MLM12'), group([ref(5), ref(6)], 'MLM13', 'MLM14'),
        ]
        scope = dict(SCOPE, seen=set(), wanted={'MLM11', 'MLM12'})
        pairs = self.patrol.filtered_paid_pairs(rows, self.fail, scope)
        self.assertEqual(pairs, {('MLM11', '1'), ('MLM11', '2'), ('MLM12', '2'), ('MLM12', '3'), ('MLM12', '4')})
        with self.assertRaises(self.patrol.OrderEvidenceError):
            self.patrol.filtered_paid_pairs([group([ref(6)], 'MLM12')], self.fail, scope)
        self.assertNotIn('filtered_search', scope)

        good = detail(7, 'MLM11')
        good['order_items'][0]['quantity'] = 5
        missing = [dict(orders=[ref(7)])]
        for key in ('date_created', 'status', 'context', 'seller', 'order_items'):
            bad = {k: v for k, v in good.items() if k != key}
            with self.subTest(key=key), self.assertRaises(self.patrol.OrderEvidenceError):
                self.patrol.filtered_paid_pairs(missing, {'7': bad}.__getitem__, scope)
        self.assertEqual(self.patrol.filtered_paid_pairs(missing, {'7': good}.__getitem__, scope), {('MLM11', '7')})
        for bad in (order(8, status='cancelled'), order(8, END), order(8, START - timedelta(milliseconds=1)),
                    dict(ref(8), status=None), dict(ref(8), date_created=None), dict(ref(8), seller={'id': 8}),
                    dict(ref(8), context={'site': 'MLB'}), dict(ref(8), site_id='MLB')):
            with self.subTest(bad=bad), self.assertRaises(self.patrol.OrderEvidenceError):
                self.patrol.filtered_paid_pairs([group([bad], 'MLM11')], self.fail, scope)
