import unittest
from unittest.mock import Mock, patch

from odoo.exceptions import UserError
from odoo.addons.meli_optimization.models import title_gateway as gateway


class TitleGatewayTest(unittest.TestCase):
    def setUp(self):
        self.item = dict(id='MLM1', site_id='MLM', seller_id=2, cbt_item_id='CBT1',
                         title='Anterior', status='active', sold_quantity=0, category_id='MLM9',
                         tags=[], catalog_listing=False, variations=[])
        self.shop = Mock(site='MLM', seller_id='1', marketplace_seller_id='2', logistic_type='remote')
        self.data = {'/users/me': {'id': 1}, '/marketplace/users/1': {'user_id': 1,
                     'marketplaces': [dict(site_id='MLM', user_id=2, logistic_type='remote')]},
                     '/marketplace/items/MLM1': self.item,
                     '/categories/MLM9': dict(id='MLM9', settings=dict(max_title_length=60))}

    def preview(self, desired='Vestido para mujer'):
        result = dict(item_id='MLM1', desired_title=desired)
        gateway.collect_title_preview(self.data.__getitem__, self.shop, result, 'Anterior')
        return result

    def test_verified_unsold_item(self):
        self.assertEqual(self.preview()['status'], 'ready')
        self.assertEqual(self.preview('Anterior')['status'], 'already_current')
        self.item['title'] = 'Otro'
        self.assertEqual(self.preview()['status'], 'conflict')

    def test_unknown_sold_or_unsupported_listing(self):
        for key, value in [('sold_quantity', None), ('sold_quantity', False), ('sold_quantity', 1),
                           ('tags', ['user_product_listing']), ('catalog_listing', True),
                           ('status', 'paused'), ('seller_id', 3), ('variations', None)]:
            with self.subTest(key=key, value=value), patch.dict(self.item, {key: value}):
                with self.assertRaises(ValueError):
                    self.preview()

    def test_shared_colours(self):
        self.item['variations'] = [dict(id=i, attribute_combinations=[dict(id='COLOR', value_name=color)])
                                   for i, color in enumerate(('Azul', 'Negro'), 1)]
        self.assertEqual(self.preview()['colors'], ['Azul', 'Negro'])
        with self.assertRaises(ValueError):
            self.preview('Vestido negro')

    def test_candidate_length_and_complete_store_mapping(self):
        with self.assertRaises(ValueError):
            self.preview('a' * 61)
        self.data['/marketplace/users/1']['marketplaces'].append(dict(site_id='MLM', user_id=2, logistic_type='remote'))
        with self.assertRaises(ValueError):
            self.preview()

    def test_positive_variation_sales_override_inconsistent_total(self):
        self.item['variations'] = [dict(id=9, sold_quantity=1,
                                   attribute_combinations=[dict(id='SIZE', value_name='M')])]
        with self.assertRaises(ValueError):
            self.preview()

    def test_cbt_variations_without_catalog_flag(self):
        del self.item['catalog_listing']
        self.item.update(tags=['cbt_item'], catalog_product_id=None, variations=[
            dict(id=i, attribute_combinations=[dict(id='COLOR', value_name=color)])
            for i, color in enumerate(('Negro', 'Negro', 'Rojo', 'Rojo', 'Rojo'), 1)])
        self.assertEqual(self.preview()['status'], 'ready')
        for change in (dict(variations=[]), dict(tags=[]), dict(user_product_id='MLMU3'),
                       dict(catalog_product_id='MLM4'), dict(tags=['cbt_item', 'catalog_listing'])):
            with self.subTest(change=change), patch.dict(self.item, change), self.assertRaises(ValueError):
                self.preview()
        self.item['sold_quantity'] = 9
        del self.data['/categories/MLM9']
        result = dict(item_id='MLM1', desired_title='Otro')
        with self.assertRaisesRegex(ValueError, '9'):
            gateway.collect_title_preview(self.data.__getitem__, self.shop, result, 'Anterior')
        self.assertEqual(result['variation_count'], 5)
        self.assertEqual(result['colors'], ['Negro', 'Rojo'])
        self.assertEqual(self.preview('Anterior')['status'], 'already_current')
        self.item['title'] = 'Editado'
        self.assertEqual(self.preview()['status'], 'conflict')

    def test_oauth_errors_are_actionable_and_sanitized(self):
        with patch.object(gateway.transport, 'send') as send:
            response = send.return_value
            for status in (401, 403):
                response.status = status
                response.peek_json.return_value = {'error': 'forbidden', 'message': 'secret payload'}
                outcome = gateway.send_title(self.shop, 'MLM1', 'Nuevo')
                self.assertEqual(outcome['platform_error_code'], 'forbidden')
                self.assertIn('OAuth', outcome['reason'])
                self.assertNotIn('secret', outcome['reason'])
                with self.assertRaisesRegex(ValueError, 'OAuth'):
                    gateway.TitleGateway._title_publish_get(Mock(), self.shop, '/users/me')
            response.peek_json.return_value = {'error': 'secret payload'}
            self.assertIsNone(gateway.send_title(self.shop, 'MLM1', 'Nuevo')['platform_error_code'])

    def test_reader_only_preflight_cannot_be_queued(self):
        case = Mock(id=5, revision=1)
        proposal = Mock(id=4, case_id=case, input_revision=1, payload=dict(
            action='title', snapshot_id=3, scope='MLM1', before_value='Anterior', desired_value='Nuevo'))
        case._wb_snapshot.return_value = Mock(id=3, payload=dict(item_id='MLM1', site_id='MLM', title='Anterior'))
        self.shop.company_id = case.company_id
        case._gallery_shop.return_value = self.shop
        case._title_publish_get.side_effect = lambda shop, path: self.data[path]
        case._title_publish_shop.side_effect = gateway.PlatformError(403, 'Insufficient BFF permission')
        preview = gateway.TitleGateway._title_publish_preview_data(case, proposal)
        self.assertEqual(preview['status'], 'blocked')
        self.assertIn('写入权限', preview['reason'])
        self.assertEqual(preview['current_title'], 'Anterior')
        self.assertEqual(case._title_publish_shop.call_args.args[1], 'PUT')
        case._title_publish_get.side_effect = UserError('secret OAuth detail')
        preview = gateway.TitleGateway._title_publish_preview_data(case, proposal)
        self.assertEqual(preview['status'], 'blocked')
        self.assertIn('OAuth', preview['reason'])
        self.assertNotIn('secret', preview['reason'])

    def test_revoked_writer_and_token_are_rejected_before_put(self):
        case = Mock()
        preview = dict(status='ready', item_id='MLM1', desired_title='Nuevo')
        with patch.object(gateway.transport, 'send') as send:
            case._title_publish_shop.side_effect = gateway.PlatformError(403, 'Insufficient BFF permission')
            self.assertEqual(gateway.TitleGateway._title_publish_write(case, preview)['status'], 'rejected')
            case._title_publish_shop.side_effect = None
            case._title_publish_shop.return_value = self.shop
            self.shop._token.side_effect = UserError('secret OAuth detail')
            outcome = gateway.TitleGateway._title_publish_write(case, preview)
            self.assertEqual(outcome['status'], 'rejected')
            self.assertIn('OAuth', outcome['reason'])
            self.assertNotIn('secret', outcome['reason'])
            send.assert_not_called()

    def test_transport_only_writes_title(self):
        with patch.object(gateway.transport, 'send') as send:
            send.return_value.status = 200
            result = gateway.send_title(self.shop, 'MLM1', 'Vestido')
            self.assertEqual(result['status'], 'accepted')
            self.assertEqual(send.call_args.args, ('PUT', '/global/items/MLM1'))
            self.assertEqual(gateway.json.loads(send.call_args.kwargs['body']), {'title': 'Vestido'})
            send.return_value.status = 503
            self.assertEqual(gateway.send_title(self.shop, 'MLM1', 'Vestido')['status'], 'ambiguous')
            send.return_value.status = 403
            self.assertEqual(gateway.send_title(self.shop, 'MLM1', 'Vestido')['status'], 'rejected')
            send.side_effect = TimeoutError()
            self.assertEqual(gateway.send_title(self.shop, 'MLM1', 'Vestido')['status'], 'ambiguous')
