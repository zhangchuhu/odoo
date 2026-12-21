from odoo.tests import TransactionCase, tagged
from odoo.exceptions import AccessError


@tagged('post_install', '-at_install')
class StoreScopeCase(TransactionCase):
    def setUp(self):
        super().setUp()
        self.env['ir.config_parameter'].sudo().set_param('meli_optimization.store_scope_v2', '1')
        self.ui = self.env['meli.optimization.case']
        self.shops = self.env['meli.independent.store'].create([
            dict(name='Same', state='connected', seller_id=str(i), marketplace_seller_id=str(i+100),
                 site='MLM', logistic_type='fulfillment') for i in range(41, 45)])
        self.shop = self.shops[0]
        self.batch = self.env['meli.optimization.batch'].create({'name': 'test'})
        self.case = self.ui.create(dict(name='Scoped', shop_id=self.shop.id, batch_id=self.batch.id))

    def scoped(self, key):
        return self.ui.with_context(optimization_scope_v2=True, meli_store_selection=key)

    def test_empty_and_same_name(self):
        stores = self.ui.workbench_store_scope()['stores']
        self.assertTrue(set(self.shops.ids) <= {s['id'] for s in stores})
        self.assertEqual(self.scoped(self.shops[1].id).workbench_overview()['total'], 0)
        self.assertEqual(self.scoped(self.shop.id).workbench_overview()['total'], 1)

    def test_existing_only_batch(self):
        empty = self.env['meli.optimization.batch'].create({'name': 'all existing'})
        self.env['meli.optimization.screening']._append(dict(company_id=self.env.company.id,
            shop_id=self.shop.id, batch_id=empty.id, seller_id='141', criteria={}, request_key='test', digest='abc',
            outcome={'result_list_counts': {'matched': 16, 'created': 0, 'existing': 16}}))
        self.assertIn(empty.id, self.scoped(self.shop.id).workbench_overview()['screening_batch_ids'])
        self.assertNotIn(empty.id, self.scoped(self.shops[1].id).workbench_overview()['screening_batch_ids'])

    def test_other_company_and_forged_id(self):
        for key in (True, '42', -1, self.shops[1].id):
            with self.assertRaises(AccessError):
                self.scoped(key)._wb_case(self.case.id)
        with self.assertRaises(AccessError):
            self.scoped(self.shops[1].id).workbench_prepare_metric_sync([self.case.id])
        with self.assertRaises(AccessError):
            self.scoped(self.shops[1].id).workbench_overview(batch_id=self.batch.id)

    def test_legacy_unassigned(self):
        legacy = self.ui.create(dict(name='old', batch_id=self.batch.id))
        self.assertIn(legacy.id, [v['id'] for v in self.ui._audit_unassigned_cases()])
        with self.assertRaises(AccessError):
            self.scoped('unassigned')._wb_case(legacy.id, True)
        self.assertFalse(legacy.shop_id)

    def test_four_stores_share_reference_gallery(self):
        snap = self.env['meli.optimization.snapshot'].create({'case_id': self.case.id, 'payload': {'item_id': 'MLM10'}})
        entry = self.env['meli.optimization.library']._append(dict(company_id=self.env.company.id,
            case_id=self.case.id, snapshot_id=snap.id, site_id='MLM', name='shared-test', result_hash='123',
            payload={'images': [], 'source': {}}))
        for s in self.shops:
            self.assertEqual([r['id'] for r in self.scoped(s.id).workbench_library('shared-test')['rows']], [entry.id])
        entry._set({'collection_archived': True})
        self.assertFalse(self.scoped(self.shop.id).workbench_library('shared-test')['rows'])

    def test_manual_uses_validated_store_only(self):
        ui = self.scoped(self.shop.id)
        payload = dict(shop='different name', item_id='MLM9123', title='manual entry')
        detail = ui.workbench_create(payload)
        self.assertEqual(self.ui.browse(detail['id']).shop_id, self.shop)
        with self.assertRaises(AccessError):
            self.scoped('unassigned').workbench_create(payload)

    def test_no_credential_is_not_available(self):
        if 'token_role' not in self.shop._fields:
            self.skipTest('Token sync module not installed')
        self.shop.sudo().write(dict(token_role='replica', token_enabled=True))
        from unittest.mock import patch
        with patch.object(type(self.ui), '_screen_shop', return_value=self.shop), \
             patch.object(type(self.shop), '_bound', return_value=True):
            self.assertFalse(next(s['available'] for s in self.ui.workbench_store_scope()['stores'] if s['id']==self.shop.id))
