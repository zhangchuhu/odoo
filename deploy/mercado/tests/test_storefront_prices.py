import importlib.util
import unittest
from pathlib import Path

path = Path(__file__).resolve().parents[1] / 'addons/meli_optimization/domain/storefront_prices.py'
spec = importlib.util.spec_from_file_location('storefront_prices', path)
prices = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prices)


class StorefrontPrices(unittest.TestCase):
    def setUp(self):
        self.item = dict(id='MLM123', site_id='MLM', seller_id=81, status='active',
                         original_price=35.80, price=34.01, currency_id='USD')
        self.fx = dict(currency_base='USD', currency_quote='MXN', ratio=19.7268)
        self.fx_calls = 0

    def get(self, path, params=None):
        if path == '/marketplace/items/MLM123':
            return self.item
        if path == '/currency_conversions/search':
            self.fx_calls += 1
            self.assertEqual(dict(params), {'from': 'USD', 'to': 'MXN'})
            return self.fx
        raise AssertionError(path)

    def read(self, cache=None):
        return prices.read_prices(self.get, 'MLM123', '81', {} if cache is None else cache)

    def test_discounted_and_regular_share_fx(self):
        cache = {}
        self.assertEqual(self.read(cache)['listing']['mxn'], 706.22)
        self.item.update(original_price=None, price=23)
        self.assertEqual(self.read(cache)['listing']['mxn'], 453.72)
        self.assertEqual(self.fx_calls, 1)

    def test_bad_fx_retains_native(self):
        self.fx.update(currency_base='MXN')
        result = self.read()['listing']
        self.assertEqual(result['amount'], 35.80)
        self.assertIsNone(result['mxn'])
        self.assertTrue(result['reason'])

    def test_mxn_half_cent(self):
        self.item.update(original_price=None, price='20.005', currency_id='MXN')
        self.assertEqual(self.read()['listing']['mxn'], 20.01)
        self.assertEqual(self.fx_calls, 0)

    def test_wrong_seller_and_site(self):
        for key, value in [('seller_id', 82), ('id', 'MLM321'), ('site_id', 'MLB')]:
            original = self.item.copy()
            self.item[key] = value
            for row in self.read().values():
                self.assertTrue(row['reason'])
                self.assertNotIn('amount', row)
            self.item = original

    def test_invalid_original_never_falls_back(self):
        self.item.update(original_price='NaN')
        self.assertNotIn('amount', self.read()['listing'])

    def test_untrusted_or_different_listing_url(self):
        from unittest.mock import patch
        urls = ['https://articulo.mercadolibre.com.mx.evil.test/MLM-123-test',
                'https://articulo.mercadolibre.com.mx/MLM-124-test',
                'https://u@articulo.mercadolibre.com.mx/MLM-123-test',
                'http://articulo.mercadolibre.com.mx/MLM-123-test']
        with patch.object(prices.http.client, 'HTTPSConnection') as connect:
            for url in urls:
                self.item['permalink'] = url
                self.assertIn('链接', self.read()['buyer']['reason'])
            connect.assert_not_called()

    def test_public_request_has_no_credentials_and_never_follows_redirect(self):
        from unittest.mock import patch
        self.item['permalink'] = 'https://articulo.mercadolibre.com.mx/MLM-123-test-_JM'
        with patch.object(prices.http.client, 'HTTPSConnection') as connect:
            client = connect.return_value
            client.getresponse.return_value.status = 302
            result = self.read()
            self.assertIn('跳转', result['buyer']['reason'])
            self.assertEqual(result['listing']['currency'], 'USD')
            client.request.assert_called_once_with('GET', '/MLM-123-test-_JM', headers={
                'Accept-Language': 'es-MX', 'Accept': 'text/html'})
            client.close.assert_called_once()

    def page(self, seller='81', price='1,234', extra='', offer_fields=None):
        import json
        url = 'https://articulo.mercadolibre.com.mx/MLM-123-test-_JM'
        offer = {'@type': 'Offer', 'url': url, 'availability': 'https://schema.org/InStock',
                 'priceCurrency': 'MXN', 'price': '1234.50', 'seller': {
                     '@type': 'Organization', 'identifier': seller}}
        offer.update(offer_fields or {})
        schema = json.dumps({'@type': 'Product', 'productID': 'MLM123', 'url': url, 'offers': offer})
        return f"""<html><head><link rel="canonical" href="{url}">
        <script type="application/ld+json">{schema}</script></head><body><main>
        <div class="ui-pdp-price"><div class="ui-pdp-price__second-line">{extra}
        <span class="andes-money-amount"><span class="andes-money-amount__currency-symbol">$</span>
        <span class="andes-money-amount__fraction">{price}</span><span class="andes-money-amount__cents">50</span>
        </span></div></div></main></body></html>""".encode()

    def test_visible_offer_must_match_schema(self):
        self.assertEqual(prices._page_amount(self.page(), 'MLM123', '81'), 1234.5)
        for body in (self.page(seller='82'), self.page(price='234'), self.page(extra='6 meses'),
                     self.page(offer_fields={'@type': 'AggregateOffer'}),
                     self.page(offer_fields={'validForMemberTier': 'plus'}),
                     self.page(offer_fields={'priceCurrency': 'USD'}),
                     self.page(offer_fields={'priceSpecification': {}})):
            self.assertIsNone(prices._page_amount(body, 'MLM123', '81'))
        self.assertIsNone(prices._page_amount(self.page(), 'MLM456', '81'))

    def test_page_success_independent_of_listing(self):
        from unittest.mock import patch
        self.item.update(permalink='https://articulo.mercadolibre.com.mx/MLM-123-test-_JM',
                         currency_id='invalid')
        with patch.object(prices.http.client, 'HTTPSConnection') as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.getheader.side_effect = lambda name, default: 'text/html' if name == 'Content-Type' else default
            response.read.return_value = self.page()
            result = self.read()
            self.assertEqual(result['buyer']['mxn'], 1234.5)
            self.assertTrue(result['listing']['reason'])

    def test_sale_price_needs_matching_page_and_item(self):
        row = dict(amount='1234.50', currency_id='MXN', price_type='standard')
        def get(path, params=None):
            self.assertEqual(path, '/items/MLM123/sale_price')
            self.assertEqual(params, {'context': 'channel_marketplace'})
            return row
        self.assertTrue(prices._confirmed_sale_price(get, 'MLM123', '81', 1234.5))
        row.update(item_id='MLM456')
        self.assertFalse(prices._confirmed_sale_price(get, 'MLM123', '81', 1234.5))
