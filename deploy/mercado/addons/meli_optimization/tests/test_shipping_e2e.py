"""End-to-end shipping plan roundtrip: create -> scan -> save -> push, with mocked platform traffic."""
import io
import json
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged
from odoo.exceptions import UserError

from odoo.addons.meli_bff import service as bff_service
from odoo.addons.meli_platform_adapter import transport as client
from odoo.addons.meli_optimization.domain import shipment_plan_push


def _resp(status, payload):
    return client.PlatformResponse(status, [('Content-Type', 'application/json')],
                                   io.BytesIO(json.dumps(payload).encode('utf-8')))


@tagged('post_install', '-at_install')
class ShippingE2ECase(TransactionCase):
    def setUp(self):
        super().setUp()
        self.store = self.env['meli.independent.store'].create({
            'name': 'E2E store', 'seller_id': '2675564144'})
        self.facade = self.env['meli.optimization.case']

    def _reference(self, inventory_id):
        return _resp(200, {'inventory_id': inventory_id,
                           'external_references': [{'type': 'item', 'id': 'MLM' + inventory_id}]})

    def _item(self, item_id):
        return _resp(200, {'id': item_id, 'title': 'Item ' + item_id,
                           'secure_thumbnail': 'http://img/' + item_id + '.jpg',
                           'price': 50, 'site_id': 'MLM'})

    def test_create_scan_save_push_roundtrip(self):
        plan = self.env['meli.shipping.plan'].create({'store_id': self.store.id, 'plan_name': 'Test shipment'})
        with patch.object(bff_service, 'inventory_item_reference',
                          side_effect=lambda env, store, c: self._reference(c)), \
             patch.object(bff_service, 'marketplace_item_read',
                          side_effect=lambda env, store, i: self._item(i)), \
             patch.object(shipment_plan_push, 'push_shipment_plan',
                          return_value={'plan_id': '100', 'inbound_id': '101', 'estimated_date_id': 'x'}):
            line1 = self.facade.workbench_shipping_plan_scan(plan.id, 'QVTV1')['line']
            line2 = self.facade.workbench_shipping_plan_scan(plan.id, 'QVTV2')['line']
            self.facade.workbench_shipping_plan_save(plan.id, [line1, line2])
            result = self.facade.workbench_shipping_plan_push(plan.id)

        self.assertTrue(result['success'])
        self.assertEqual(plan.state, 'pushed')
        self.assertEqual(plan.process_id, '101')
        lines = self.env['meli.shipping.plan.line'].search([('plan_id', '=', plan.id)])
        self.assertEqual(len(lines), 2)
        self.assertEqual(sorted(lines.mapped('inventory_id')), ['QVTV1', 'QVTV2'])

    def test_push_failure_then_retry(self):
        plan = self.env['meli.shipping.plan'].create({'store_id': self.store.id, 'plan_name': 'Test shipment'})
        self.env['meli.shipping.plan.line'].create({
            'plan_id': plan.id, 'seller_sku': 'SKU1', 'inventory_id': 'QVTV1', 'quantity': 1})
        with patch.object(shipment_plan_push, 'push_shipment_plan',
                          side_effect=shipment_plan_push.ShipmentPushError('bad')):
            with self.assertRaises(UserError):
                self.facade.workbench_shipping_plan_push(plan.id)
        self.assertEqual(plan.state, 'draft')
        with patch.object(shipment_plan_push, 'push_shipment_plan',
                          return_value={'plan_id': '200', 'inbound_id': '201', 'estimated_date_id': 'x'}):
            second = self.facade.workbench_shipping_plan_push(plan.id)
        self.assertTrue(second['success'])
        self.assertEqual(plan.state, 'pushed')
        self.assertEqual(plan.process_id, '201')
