from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import unittest

path = Path(__file__).resolve().parents[1] / 'addons/meli_optimization/domain/activity_ads.py'
spec = importlib.util.spec_from_file_location('activity_ads', path)
activity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(activity)


class ActivityAdsTest(unittest.TestCase):
    def test_calendar_dates(self):
        now = datetime(2026, 3, 9, 4, tzinfo=timezone.utc)
        dates = activity.seven_day_range(now, 'America/New_York')
        self.assertEqual([dates[0], dates[-1]], ['2026-03-02', '2026-03-08'])

    def test_granular_totals(self):
        days = [dict(date=f'2026-03-0{i}', currency='MXN', clicks=2, impressions=10,
                     cost=0, ad_sales=4, direct_units=1, direct_sales=1) for i in range(1, 8)]
        self.assertEqual(activity.summarize_ads(days)['ctr'], .2)
        self.assertIsNone(activity.summarize_ads(days)['roas'])
        days[0]['currency'] = 'USD'
        days[1]['clicks'] = None
        result = activity.summarize_ads(days)
        self.assertEqual(result['reason'], 'mixed_currency')
        days[0]['currency'] = None
        self.assertEqual(activity.summarize_ads(days)['reason'], 'missing_currency')
        days[0]['currency'] = 'MXN'
        self.assertEqual(activity.summarize_ads(days)['reason'], 'incomplete_metrics')
        self.assertIsNone(result['cost'])
        self.assertIsNone(result['ctr'])
        self.assertEqual(result['impressions'], 70)
        self.assertFalse(activity.summarize_ads(days[:-1])['complete'])

    def test_scoped_status(self):
        rows = [dict(source='item', promotion_id='p', scope='item', status={'id': 'candidate'}),
                dict(source='item', promotion_id='q', offer_id='o', status='started'),
                dict(source='seller', id='s', status='started')]
        groups = activity.classify_promotions(rows)
        self.assertEqual([len(groups[key]) for key in ('eligible','enrolled','unknown')], [1,1,1])

    def test_unfinished_page(self):
        self.assertFalse(activity.promotion_page({'results': [], 'paging': {'offset':0,'total':2}})[1])

    def test_v2_item_array_contract(self):
        rows = [dict(id='p', type='DEAL', status='started')]
        parsed, complete = activity.promotion_page(rows, item_v2=True)
        self.assertTrue(complete)
        self.assertEqual(parsed[0]['promotion_id'], 'p')
        self.assertEqual(activity.promotion_page([], item_v2=True), ([], True))
        self.assertFalse(activity.promotion_page(rows)[1])
        for bad in [None, {}, dict(type='DOD', status=[]), dict(rows[0], promotion_id='q')]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                activity.promotion_page([bad], item_v2=True)

    def test_v2_item_wrapper_is_unverified(self):
        wrapper = dict(results=[], paging=dict(offset=0, total=0))
        self.assertEqual(activity.promotion_page(wrapper, item_v2=True), ([], False))
        self.assertEqual(activity.promotion_page(wrapper), ([], True))

    def test_v2_malformed_promotion_identifier(self):
        for invalid in [True, 1, None, {}, '  ']:
            row = dict(type='DEAL', status='started', offer_id='offer', promotion_id=invalid)
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                activity.promotion_page([row], item_v2=True)
