"""A site SKU, a CBT variation and a stable image group have separate identities."""
from copy import deepcopy
import importlib
import unittest

import test_optimization_domain  # Installs the isolated addon namespace.

publish = importlib.import_module('optimization_unit.domain.image_publish')


def variation(identifier, size, pattern, qty):
    return dict(id=identifier, available_quantity=qty,
                picture_ids=['a', 'b'] if pattern == 'Solid' else ['c'],
                attribute_combinations=[dict(id='COLOR', value_name='Blue'),
                                        dict(id='PATTERN', value_name=pattern),
                                        dict(id='SIZE', value_name=size)])


class PatrolTargetTest(unittest.TestCase):
    def setUp(self):
        self.shop = dict(company_id=1, shop_id=5, site='MLM', seller_id='11',
                         marketplace_seller_id='22', logistic_type='fulfillment', account_type='global')
        pictures = [dict(id=p, secure_url=f'https://http2.mlstatic.com/{p}.jpg') for p in 'abc']
        self.parent = dict(id='CBT12', site_id='CBT', seller_id=11, category_id='CBT99', pictures=pictures,
                           marketplace_items=[dict(item_id='MLM34', site_id='MLM', user_id=22,
                                                   parent_id='CBT12', parent_user_id=11, logistic_type='fulfillment')],
                           variations=[variation(2, 'L', 'Solid', 99), variation(1, 'M', 'Solid', 99),
                                       variation(3, 'M', 'Floral', 99)])
        self.item = dict(id='MLM34', cbt_item_id='CBT12', site_id='MLM', seller_id=22, tags=[],
                         title='Dress', status='active', pictures=deepcopy(pictures),
                         variations=[variation(21, 'M', 'Solid', 8), variation(23, 'M', 'Floral', 7),
                                     variation(22, 'L', 'Solid', 0)])
        self.scope = self.preflight()

    def preflight(self):
        data = {
            '/users/me': {'id': 11},
            '/marketplace/users/11': dict(user_id=11, marketplaces=self.parent['marketplace_items']),
            '/marketplace/items/MLM34': self.item, '/marketplace/items/CBT12': self.parent,
            '/items/CBT12': deepcopy(self.parent),
            '/categories/CBT99': dict(id='CBT99', settings=dict(max_pictures_per_item=10, max_pictures_per_item_var=5)),
            '/categories/CBT99/attributes': [dict(id=key, tags=dict(defines_picture=True))
                                             for key in ('COLOR', 'PATTERN')],
        }
        return publish.collect_preflight(data.__getitem__, 'MLM34', 'MLM', '11', '22', 'fulfillment')

    def rows(self):
        module = importlib.import_module('optimization_unit.domain.patrol_target')
        return module.verified_targets(self.shop, self.item, self.parent, self.scope)

    def test_paused_source_only_and_cdn_identity(self):
        module = importlib.import_module('optimization_unit.domain.patrol_target')
        self.item['status'] = 'paused'
        self.assertEqual(self.rows()[0]['reason'], 'inactive')
        def source():
            return module.verified_targets(self.shop, self.item, self.parent, self.scope, for_source_binding=True)
        self.assertEqual(source()[0]['target']['site_members'], ['21', '22'])
        self.item['status'] = 'closed'
        self.assertEqual(source()[0]['reason'], 'inactive')
        self.item.update(status='paused', seller_id=999)
        self.assertEqual(source()[0]['reason'], 'ownership_unverified')
        gallery = importlib.import_module('optimization_unit.domain.gallery_evidence_v2')
        def photo(prefix):
            return gallery.gallery_image_identity(
                'https://http2.mlstatic.com/D_' + prefix + '983133-CBT114785265792_082026-F.jpg',
                'mercado-libre-mx')
        self.assertEqual(photo(''), photo('NQ_NP_2X_'))

    def test_signature_does_not_merge_patterns(self):
        solid, other = self.rows()
        self.assertEqual((solid['reason'], other['reason']), ('', ''))
        blue, floral = solid['target'], other['target']
        self.assertNotEqual(blue['variant_key'], floral['variant_key'])
        self.assertNotEqual(blue['label'], floral['label'])
        self.assertEqual((blue['members'], blue['site_members']), (['1', '2'], ['21', '22']))
        self.assertEqual(solid['sku_qty'], {'21': 8, '22': 0})
        self.assertEqual(other['sku_qty'], {'23': 7})
        self.parent['variations'].append(variation(4, 'XL', 'Solid', 99))
        self.item['variations'].append(variation(24, 'XL', 'Solid', 10))
        self.scope = self.preflight()
        blue_plus_xl = self.rows()[0]['target']
        self.assertEqual(blue['variant_key'], blue_plus_xl['variant_key'])
        self.assertEqual(blue_plus_xl['members'], ['1', '2', '4'])
        self.item['variations'].pop()
        ambiguous, unaffected = self.rows()
        self.assertEqual(ambiguous['reason'], 'group_unverified')
        self.assertEqual(unaffected['reason'], '')
        self.scope['affected_sites'].append(dict(site_id='MLB', item_id='MLB56'))
        self.assertEqual(self.rows()[0]['reason'], 'cross_site')

    def test_default_group_uses_listing_quantity_and_checks_site_gallery(self):
        self.item.update(variations=[], available_quantity=16)
        self.parent.update(variations=[])
        self.scope = self.preflight()
        row, = self.rows()
        self.assertEqual(row['reason'], '')
        self.assertEqual(row['target']['variant_key'], 'default')
        self.assertEqual(row['target']['members'], [])
        self.assertEqual(row['sku_qty'], {'MLM34': 16})
        self.item['pictures'].reverse()
        self.assertEqual(self.rows()[0]['reason'], 'group_unverified')

    def test_unmatched_site_group_cannot_be_ignored(self):
        extra = variation(24, 'L', 'Striped', 11)
        extra['picture_ids'] = ['b']
        self.item['variations'].append(extra)
        self.assertEqual({r['reason'] for r in self.rows()}, {'group_unverified'})

    def test_ambiguous_gallery_does_not_merge_patterns(self):
        self.item['variations'][1]['picture_ids'] = ['a', 'b']
        self.parent['variations'][2]['picture_ids'] = ['a', 'b']
        self.scope = self.preflight()
        self.assertEqual([r['reason'] for r in self.rows()], ['group_unverified', 'group_unverified'])

    def test_missing_quantity_is_unknown(self):
        self.item['variations'][0].pop('available_quantity')
        self.assertEqual(self.rows()[0]['sku_qty'], {'21': None, '22': 0})

    def test_duplicate_id_wrong_site_attribute_or_image_order_is_not_verified(self):
        original = deepcopy(self.item)
        for change in ('duplicate', 'pattern', 'order', 'unknown_color'):
            with self.subTest(change=change):
                self.item = deepcopy(original)
                variant = self.item['variations'][0]
                if change == 'duplicate':
                    variant['id'] = 23
                elif change == 'pattern':
                    variant['attribute_combinations'][1]['value_name'] = 'Floral'
                elif change == 'order':
                    variant['picture_ids'].reverse()
                else:
                    variant['attribute_combinations'].pop(0)
                self.assertEqual(self.rows()[0]['reason'], 'group_unverified')

    def test_requires_exact_preflight_scope_and_live_shop_identity(self):
        for obj, field, new_value, reason in (
            (self.scope, 'model', 'user_product', 'unsupported_model'),
            (self.scope, 'affected_sites', [], 'cross_site'),
            (self.scope['affected_sites'][0], 'item_id', 'MLM35', 'cross_site'),
            (self.scope['affected_sites'][0], 'logistic_type', 'other', 'cross_site'),
            (self.shop, 'seller_id', '12', 'ownership_unverified'),
            (self.item, 'seller_id', 23, 'ownership_unverified'),
            (self.item, 'status', 'paused', 'inactive'),
            (self.shop, 'account_type', 'local', 'unsupported_model'),
            (self.scope, 'picture_groups', [], 'group_unverified'),
        ):
            with self.subTest(field=field):
                old, obj[field] = obj[field], new_value
                rows = self.rows()
                self.assertTrue(rows)
                self.assertEqual({row['reason'] for row in rows}, {reason})
                obj[field] = old
