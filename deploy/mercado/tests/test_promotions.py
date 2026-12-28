"""Global Selling fixtures, no network calls."""
import io
import json
import unittest
from unittest.mock import patch

from odoo.addons.meli_platform_adapter import transport
from odoo.addons.meli_platform_adapter.errors import PlatformError
from odoo.addons.meli_platform_adapter.promotion_api import Campaigns

from odoo.addons.meli_platform_adapter.promotions import quote
from odoo.addons.meli_platform_adapter.registry.builtin import REGISTRY
from odoo.addons.meli_platform_adapter.registry import RegistryError

ITEM = dict(id='MLM4523245572', site_id='MLM', seller_id=123, status='active',
            price=30.8, currency_id='USD')
SMART = dict(id='P-MLM1', status='candidate', type='SMART', allow_combination=False)
DEAL = dict(id='P-MLM2', status='candidate', type='DEAL', allow_combination=False)
BASE = dict(id=ITEM['id'], original_price=30.8, currency_id='USD', status='candidate')
OFFER = dict(BASE, price=27.72, offer_id='CANDIDATE-MLM4523245572-75592487439',
             seller_percentage=8.3, meli_percentage=1.7)
RANGE = dict(BASE, price=0, max_discounted_price=29.25, min_discounted_price=10.64,
             suggested_discounted_price=27.72)


class Promotions(unittest.TestCase):
    def test_smart_counts_both_contributions(self):
        result, body = quote(ITEM, SMART, OFFER, 10, True)
        self.assertEqual(result['listing_discount_pct'], 10)
        self.assertEqual(result['seller_pct'], 8.3)
        self.assertEqual(result['platform_pct'], 1.7)
        self.assertEqual(body, dict(promotion_id='P-MLM1', promotion_type='SMART', offer_id=OFFER['offer_id']))
        self.assertIsNone(quote(ITEM, SMART, OFFER, 10, False)[1])
        self.assertIsNone(quote(ITEM, SMART, OFFER, 9, True)[1])

    def test_deal_uses_highest_legal_price_and_exact_comparison(self):
        result, body = quote(ITEM, DEAL, RANGE, 10, True)
        self.assertEqual(body, dict(promotion_id='P-MLM2', promotion_type='DEAL', deal_price=29.25))
        self.assertEqual(result['listing_discount_pct'], 5.032468)
        self.assertIsNone(quote(ITEM, DEAL, RANGE, 5.03246, True)[1])
        self.assertIsNone(quote(ITEM, DEAL, RANGE, None, True)[1])

    def test_no_guessing(self):
        for change in (dict(price=None), dict(price=True), dict(price=27.7199),
                       dict(price=27.71), dict(seller_percentage=8.4), dict(meli_percentage=None),
                       dict(offer_id='CANDIDATE-MLM7-1'), dict(currency_id='MXN'),
                       dict(original_price=29), dict(id='MLM9'), dict(status='started'),
                       dict(end_date='2001-01-01T00:00:00Z')):
            with self.subTest(change=change):
                self.assertIsNone(quote(ITEM, SMART, dict(OFFER, **change), 10, True)[1])
        for change in (dict(min_discounted_price=30), dict(max_discounted_price=None),
                       dict(max_discounted_price=30.81), dict(max_discounted_price='29.25')):
            self.assertIsNone(quote(ITEM, DEAL, dict(RANGE, **change), 10, True)[1])
        for change in (dict(status='participating'), dict(allow_combination=True),
                       dict(type='SELLER_COUPON_CAMPAIGN'), dict(type='PRICE_DISCOUNT')):
            self.assertIsNone(quote(ITEM, dict(DEAL, **change), RANGE, 10, True)[1])

    def test_lightning_does_not_allocate_stock(self):
        row, body = quote(ITEM, dict(DEAL, type='LIGHTNING'), dict(RANGE, price=24.89), 30, True)
        self.assertEqual(row['price'], 24.89)
        self.assertEqual(row['reason'], 'stock_required')
        self.assertIsNone(body)

    def test_schema_cannot_force_price_or_seller(self):
        args = dict(item_id=ITEM['id'], max_discount_pct=10)
        REGISTRY.validate('promotions.discount_details', args)
        for extra in (dict(deal_price=12), dict(user_id=55), dict(max_discount_pct=True),
                      dict(max_discount_pct=100)):
            with self.assertRaises(RegistryError):
                REGISTRY.validate('promotions.discount_details', dict(args, **extra))
        with self.assertRaises(RegistryError):
            REGISTRY.validate('promotions.enroll', args)


class CampaignApiTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.events = [SMART]
        self.model = 'listing_price'
        self.rows = [OFFER]
        self.response = {}
        self.status = 200
        self.api = Campaigns('fake', 123, ITEM['id'])
        patched = patch.object(transport, 'send', side_effect=self.send)
        patched.start()
        self.addCleanup(patched.stop)

    def send(self, method, path, **kwargs):
        self.calls.append((method, path))
        if path.startswith('/marketplace/items/'):
            data = dict(ITEM, available_quantity=50)
        else:
            self.assertEqual(kwargs['extra_headers'], {'version': 'v2'})
            if path.endswith('/pricing-model'):
                data = dict(pricing_model=self.model)
            else:
                self.assertIn(('user_id', '123'), kwargs['query'])
                if method == 'POST':
                    data = self.response
                elif path.endswith('/items'):
                    self.assertIn(('item_id', ITEM['id']), kwargs['query'])
                    data = dict(results=self.rows, paging=dict(offset=0, total=len(self.rows)))
                elif path.endswith('/P-MLM1'):
                    data = dict(SMART, deadline_date='2099-01-01T00:00:00Z', status='started')
                else:
                    data = self.events
        return transport.PlatformResponse(self.status if method == 'POST' else 200, [],
                                          io.BytesIO(json.dumps(data).encode()))

    def test_model_and_target_guards(self):
        self.model = 'net_proceeds'
        with self.assertRaises(PlatformError):
            self.api.load()
        self.assertEqual(len(self.calls), 2)
        self.model = 'listing_price'
        for events in ([SMART, SMART], [dict(SMART, variation_id=5)], [dict(SMART, id='../other')]):
            self.events = events
            self.api.load()
            self.assertIsNone(self.api.evaluate(events[0], 10, True)[1])
        self.assertFalse(any('/promotions/' in path for _, path in self.calls))

    def test_incomplete_or_misbound_details_never_match(self):
        self.api.load()
        for rows in ([], [OFFER, OFFER], [dict(OFFER, seller_id=456)], [dict(OFFER, id='MLM1')],
                     [dict(OFFER, promotion_id='P-MLM2')], [dict(OFFER, user_product_id='bad')]):
            self.rows = rows
            row, body = self.api.evaluate(SMART, 10, True)
            self.assertEqual(row['reason'], 'detail_unavailable')
            self.assertIsNone(body)

    def test_http_success_is_not_confirmation(self):
        row, body = self.api.load().evaluate(SMART, 10, True)
        self.response = dict(offer_id='OFFER-MLM4523245572-42')
        for status, state in ((422, 'rejected'), (503, 'unverified'), (200, 'unverified')):
            self.status = status
            self.assertEqual(self.api.submit(row, body)['state'], state)
        self.rows = [dict(OFFER, status='started', offer_id='OFFER-MLM4523245572-43')]
        self.assertEqual(self.api.submit(row, body)['state'], 'unverified')
        self.rows = [dict(OFFER, status='started', **self.response)]
        self.assertEqual(self.api.submit(row, body)['state'], 'confirmed')
        self.assertEqual(sum(method == 'POST' for method, _ in self.calls), 5)
