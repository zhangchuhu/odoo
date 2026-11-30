from datetime import date, timedelta
import importlib.util
from pathlib import Path
import unittest

path = Path(__file__).resolve().parents[1] / 'addons/meli_optimization/domain/effects.py'
spec = importlib.util.spec_from_file_location('effects', path)
effects = importlib.util.module_from_spec(spec)
spec.loader.exec_module(effects)


class EffectsTest(unittest.TestCase):
    def test_complete_dates_and_interruption(self):
        anchor = date(2026, 10, 1)
        result = effects.effect_windows(anchor, anchor + timedelta(days=19), anchor - timedelta(days=28))
        self.assertEqual(result['recent'], [('2026-10-13', '2026-10-20'), ('2026-10-06', '2026-10-13')])
        self.assertEqual([week['days'] for week in result['weeks']], [7, 7, 4])
        ended = effects.effect_windows(anchor, anchor + timedelta(days=19), None, anchor + timedelta(days=10))
        self.assertEqual([week['days'] for week in ended['weeks']], [7, 2])
        self.assertTrue(ended['weeks'][-1]['ended'])

    def test_weighted_metrics_and_unknown(self):
        rows = [{'day': '2026-10-02', 'source': 'orders', 'state': 'ok', 'values': {'orders': 1, 'units': 2, 'day_basis': 'UTC'}},
                {'day': '2026-10-02', 'source': 'visits', 'state': 'ok', 'values': {'visits': 5, 'day_basis': 'UTC'}},
                {'day': '2026-10-03', 'source': 'orders', 'state': 'ok', 'values': {'orders': 0, 'units': 0, 'day_basis': 'UTC'}},
                {'day': '2026-10-03', 'source': 'visits', 'state': 'ok', 'values': {'visits': 95, 'day_basis': 'UTC'}}]
        summarize = effects.summarize_effect_window
        self.assertEqual(summarize(rows, '2026-10-02', '2026-10-04', 'listing')['metrics']['conversion'], .01)
        self.assertIsNone(summarize(rows[:-1], '2026-10-02', '2026-10-04', 'listing')['metrics']['conversion'])

    def test_only_equal_visit_day_boundaries_can_supply_conversion(self):
        start, end = '2026-10-02T00:00:00-04:00', '2026-10-03T00:00:00-04:00'
        orders = {'day': '2026-10-02', 'source': 'orders', 'state': 'ok',
                  'values': {'orders': 2, 'units': 2, 'conversion_orders': 1, 'day_basis': 'America/Mexico_City',
                             'visit_start': start, 'visit_end': end}}
        visits = {'day': '2026-10-02', 'source': 'visits', 'state': 'ok',
                  'values': {'visits': 8, 'day_basis': 'platform_visits', 'start': start, 'end': end}}
        summarize = effects.summarize_effect_window
        self.assertEqual(summarize([orders, visits], '2026-10-02', '2026-10-03', 'listing')['metrics']['conversion'], .125)
        visits['values']['start'] = '2026-10-02T00:00:00-06:00'
        self.assertIsNone(summarize([orders, visits], '2026-10-02', '2026-10-03', 'listing')['metrics']['conversion'])

    def test_order_scope(self):
        lines = [{'item': {'id': 'MLM1', 'variation_id': '3'}, 'quantity': 2},
                 {'item': {'id': 'MLM1', 'variation_id': '4'}, 'quantity': 1}]
        result = effects.aggregate_orders([{'id': '10', 'status': 'paid', 'order_items': lines}], 'MLM1', {'3'}, {'3', '4'})
        self.assertEqual(result['listing'], ('ok', {'orders': 1, 'units': 3}))
        self.assertEqual(result['variant'], ('ok', {'orders': 1, 'units': 2}))
        lines[0]['item'].pop('variation_id')
        self.assertEqual(effects.aggregate_orders([{'id': '10', 'status': 'paid', 'order_items': lines}],
                         'MLM1', {'3'}, {'3', '4'})['variant'][0], 'partial')

    def test_unrelated_order_status_cannot_block_the_pilot_listing(self):
        unrelated = {'id': '10', 'status': 'unknown', 'order_items': [{'item': {'id': 'MLM2'}, 'quantity': 1}]}
        data = effects.aggregate_orders([unrelated], 'MLM1', {'3'}, {'3'})
        self.assertEqual(data['listing'], ('ok', {'orders': 0, 'units': 0}))

    def test_exact_visit_report_accepts_explicit_zero_with_matching_id_and_boundary(self):
        start = '2026-11-03T00:00:00-04:00'
        row = {'item_id': 'MLM1', 'date_from': start, 'date_to': start, 'total_visits': 0}
        self.assertEqual(effects.exact_visit_total([row], 'MLM1', start), 0)
        self.assertIsNone(effects.exact_visit_total([dict(row, item_id='MLM2')], 'MLM1', start))
        self.assertIsNone(effects.exact_visit_total([dict(row, date_to='2026-11-04T00:00:00-04:00')], 'MLM1', start))
