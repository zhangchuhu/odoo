import io
import json
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged

from odoo.addons.meli_bff import service as bff_service
from odoo.addons.meli_bff.protocol import BffError
from odoo.addons.meli_platform_adapter import transport as client


def _resp(status, payload):
    body = json.dumps(payload).encode('utf-8')
    return client.PlatformResponse(status, [('Content-Type', 'application/json')], io.BytesIO(body))


@tagged('post_install', '-at_install')
class ReplenishmentBffCase(TransactionCase):
    def setUp(self):
        super().setUp()
        self.store = self.env['meli.independent.store'].create({
            'name': 'BFF test store', 'marketplace_seller_id': '3618161625'})

    def test_search_returns_page_with_user_product(self):
        payload = {'results': [{'identifiers': {'seller_sku': 'SKU1', 'user_product_id': 'MLMU123'}}], 'paging': {'total': 1}}
        with patch.object(type(self.store), '_token', return_value='fake'), \
             patch('odoo.addons.meli_bff.service.client.send', return_value=_resp(200, payload)):
            result = bff_service.replenishment_search(self.env, self.store, {'limit': 20, 'offset': 0})
        self.assertEqual(result.status, 200)
        self.assertEqual(result.json()['results'][0]['identifiers']['user_product_id'], 'MLMU123')

    def test_search_passes_pagination_params(self):
        payload = {'results': [], 'paging': {'total': 0}}
        with patch.object(type(self.store), '_token', return_value='fake'), \
             patch('odoo.addons.meli_bff.service.client.send', return_value=_resp(200, payload)) as mock_send:
            bff_service.replenishment_search(self.env, self.store, {'limit': 10, 'offset': 30})
        kwargs = mock_send.call_args.kwargs
        self.assertEqual(kwargs['method'], 'GET')
        self.assertIn('/marketplace/fbm/sellers/3618161625/user-products/replenishment', kwargs['path'])
        self.assertIn(('country', 'CN'), kwargs['query'])
        self.assertIn(('limit', '10'), kwargs['query'])
        self.assertIn(('offset', '30'), kwargs['query'])

    def test_search_missing_seller_raises(self):
        store = self.env['meli.independent.store'].create({'name': 'No marketplace seller'})
        with patch.object(type(store), '_token', return_value='fake'):
            with self.assertRaises(BffError):
                bff_service.replenishment_search(self.env, store, {'limit': 20, 'offset': 0})

    def test_search_invalid_structure_raises(self):
        with patch.object(type(self.store), '_token', return_value='fake'), \
             patch('odoo.addons.meli_bff.service.client.send', return_value=_resp(200, {'results': 'not-a-list'})):
            with self.assertRaises(BffError):
                bff_service.replenishment_search(self.env, self.store, {'limit': 20, 'offset': 0})

    def test_search_non_2xx_returns_response(self):
        with patch.object(type(self.store), '_token', return_value='fake'), \
             patch('odoo.addons.meli_bff.service.client.send', return_value=_resp(500, {'error': 'boom'})):
            result = bff_service.replenishment_search(self.env, self.store, {'limit': 20, 'offset': 0})
        self.assertEqual(result.status, 500)


@tagged('post_install', '-at_install')
class InboundBffCase(TransactionCase):
    def setUp(self):
        super().setUp()
        self.store = self.env['meli.independent.store'].create({
            'name': 'BFF test store', 'marketplace_seller_id': '3618161625'})

    def test_create_returns_process_id(self):
        with patch.object(type(self.store), '_token', return_value='fake'), \
             patch('odoo.addons.meli_bff.service.client.send',
                   return_value=_resp(202, {'process_id': 'P1'})) as mock_send:
            result = bff_service.inbound_create(self.env, self.store,
                                                {'items': [{'user_product_id': 'MLMU123', 'quantity': 3}]})
        self.assertEqual(result.status, 202)
        self.assertEqual(result.json()['process_id'], 'P1')
        kwargs = mock_send.call_args.kwargs
        self.assertEqual(kwargs['method'], 'POST')
        self.assertEqual(kwargs['path'], '/marketplace/fbm/inbounds')
        self.assertEqual(json.loads(kwargs['body']), {'items': [{'user_product_id': 'MLMU123', 'quantity': 3}]})

    def test_create_rejects_empty_items(self):
        with patch.object(type(self.store), '_token', return_value='fake'):
            with self.assertRaises(BffError):
                bff_service.inbound_create(self.env, self.store, {'items': []})

    def test_create_rejects_invalid_quantity(self):
        with patch.object(type(self.store), '_token', return_value='fake'):
            with self.assertRaises(BffError):
                bff_service.inbound_create(self.env, self.store,
                                           {'items': [{'user_product_id': 'MLMU123', 'quantity': 0}]})

    def test_create_propagates_upstream_error(self):
        with patch.object(type(self.store), '_token', return_value='fake'), \
             patch('odoo.addons.meli_bff.service.client.send', return_value=_resp(400, {'error': 'bad'})):
            result = bff_service.inbound_create(self.env, self.store,
                                                {'items': [{'user_product_id': 'MLMU123', 'quantity': 1}]})
        self.assertEqual(result.status, 400)
