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
