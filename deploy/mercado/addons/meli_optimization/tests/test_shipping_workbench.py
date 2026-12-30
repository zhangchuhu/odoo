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
class WorkbenchShippingPlanCase(TransactionCase):
    def setUp(self):
        super().setUp()
        self.store = self.env['meli.independent.store'].create({
            'name': 'Test store', 'seller_id': '2675564144'})
        self.plan = self.env['meli.shipping.plan'].create({'store_id': self.store.id, 'plan_name': 'Test shipment'})
        self.facade = self.env['meli.optimization.case']

    def _inventory_reference(self):
        return _resp(200, {'inventory_id': 'QVTV1',
                           'external_references': [{'type': 'item', 'id': 'MLM123'}]})

    def _item(self):
        return _resp(200, {'id': 'MLM123', 'title': 'Test item',
                           'secure_thumbnail': 'http://img/1.jpg', 'price': 100, 'site_id': 'MLM'})

    def test_scan_resolves_inventory_to_line_preview(self):
        with patch.object(bff_service, 'inventory_item_reference', return_value=self._inventory_reference()), \
             patch.object(bff_service, 'marketplace_item_read', return_value=self._item()):
            result = self.facade.workbench_shipping_plan_scan(self.plan.id, 'QVTV1')
        self.assertTrue(result['success'])
        line = result['line']
        self.assertEqual(line['inventory_id'], 'QVTV1')
        self.assertEqual(line['item_id'], 'MLM123')
        self.assertEqual(line['user_product_id'], 'MLM123')
        self.assertEqual(line['title'], 'Test item')
        self.assertEqual(line['quantity'], 1)
        # scan 只返回预览，不落库
        self.assertEqual(self.env['meli.shipping.plan.line'].search_count([('plan_id', '=', self.plan.id)]), 0)

    def test_scan_unknown_inventory_returns_error(self):
        with patch.object(bff_service, 'inventory_item_reference',
                          return_value=_resp(404, {'error': 'not found'})):
            with self.assertRaises(UserError):
                self.facade.workbench_shipping_plan_scan(self.plan.id, 'UNKNOWN')
        self.assertEqual(self.env['meli.shipping.plan.line'].search_count([('plan_id', '=', self.plan.id)]), 0)

    def test_save_persists_lines(self):
        result = self.facade.workbench_shipping_plan_save(self.plan.id, [
            {'inventory_id': 'QVTV1', 'seller_sku': 'SKU1', 'quantity': 2},
        ])
        self.assertTrue(result['success'])
        lines = self.env['meli.shipping.plan.line'].search([('plan_id', '=', self.plan.id)])
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0].inventory_id, 'QVTV1')
        self.assertEqual(lines[0].quantity, 2)

    def test_push_sets_pushed_and_process_id(self):
        self.env['meli.shipping.plan.line'].create({
            'plan_id': self.plan.id, 'seller_sku': 'SKU1', 'inventory_id': 'QVTV1', 'quantity': 2})
        with patch.object(shipment_plan_push, 'push_shipment_plan',
                          return_value={'plan_id': '100', 'inbound_id': '101', 'estimated_date_id': 'x'}):
            result = self.facade.workbench_shipping_plan_push(self.plan.id)
        self.assertTrue(result['success'])
        self.assertEqual(self.plan.state, 'pushed')
        self.assertEqual(self.plan.process_id, '101')

    def test_push_failure_keeps_draft(self):
        self.env['meli.shipping.plan.line'].create({
            'plan_id': self.plan.id, 'seller_sku': 'SKU1', 'inventory_id': 'QVTV1', 'quantity': 2})
        with patch.object(shipment_plan_push, 'push_shipment_plan',
                          side_effect=shipment_plan_push.ShipmentPushError('boom')):
            with self.assertRaises(UserError):
                self.facade.workbench_shipping_plan_push(self.plan.id)
        self.assertEqual(self.plan.state, 'draft')

    def test_push_requires_inventory_id(self):
        self.env['meli.shipping.plan.line'].create({
            'plan_id': self.plan.id, 'seller_sku': 'SKU1', 'inventory_id': '', 'quantity': 1})
        with self.assertRaises(UserError):
            self.facade.workbench_shipping_plan_push(self.plan.id)

    def test_shipping_labels_use_printed_codes_and_collapse_repeats(self):
        import base64
        try:
            import pymupdf
            from docx import Document
        except ImportError:
            self.skipTest('Optional shipping label dependencies are not installed')
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            for index, code in enumerate(('MLB2', 'MLB2', 'MLA1')):
                y = 20 + 70 * index
                page.draw_rect((20, y, 135, y + 55), fill=(0, 0, 0),
                               color=None if index == 2 else (0, 0, 0))
                page.insert_text((30, y + 22), code, color=(1, 1, 1))
            content = pdf.tobytes()
        items = [{'inventory_id': 'MLA1', 'quantity': 2}, {'inventory_id': 'MLB2', 'quantity': 1}]
        with patch.object(type(self.facade), '_shipping_download_labels_pdf', return_value=content):
            labels = self.facade.workbench_shipping_plan_labels(self.plan.id, items, '123')['labels']
            result = self.facade.workbench_shipping_plan_labels_word(self.plan.id, items, '123')
        self.assertEqual([(x['inventory_id'], x['quantity']) for x in labels], [('MLB2', 1), ('MLA1', 2)])
        self.assertTrue(all(base64.b64decode(x['png_b64']).startswith(b'\x89PNG') for x in labels))
        doc = Document(io.BytesIO(base64.b64decode(result['docx_b64'])))
        self.assertEqual(len(doc.inline_shapes), 3)

    def test_label_tools_optional_for_registry_startup(self):
        import runpy
        import sys
        from odoo.addons.meli_optimization.domain import label_pdf
        with patch.dict(sys.modules, {'pymupdf': None, 'fitz': None, 'docx': None}):
            runpy.run_path(label_pdf.__file__)
            with patch.object(type(self.facade), '_shipping_download_labels_pdf', return_value=b''):
                with self.assertRaisesRegex(UserError, 'PyMuPDF'):
                    self.facade.workbench_shipping_plan_labels(self.plan.id, [{'inventory_id': 'MLB2'}], '123')
