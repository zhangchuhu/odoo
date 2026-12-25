from unittest.mock import patch
from datetime import datetime

from psycopg2.errors import NotNullViolation

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class ShippingPlanModelCase(TransactionCase):
    def setUp(self):
        super().setUp()
        self.store = self.env['meli.independent.store'].create({'name': 'Test store'})

    def test_create_generates_timestamp_name(self):
        with patch('odoo.fields.Datetime.now', return_value=datetime(2026, 12, 16, 18, 30, 45)):
            plan = self.env['meli.shipping.plan'].create({'store_id': self.store.id, 'plan_name': 'Test shipment'})
        self.assertEqual(plan.name, '20261216183045')

    def test_create_without_store_raises(self):
        with self.assertRaises(NotNullViolation):
            self.env['meli.shipping.plan'].create({'plan_name': 'Test shipment'})

    def test_line_requires_plan(self):
        with self.assertRaises(NotNullViolation):
            self.env['meli.shipping.plan.line'].create({'seller_sku': 'SKU1', 'user_product_id': 'U1', 'quantity': 1})

    def test_worker_read_write_access(self):
        company = self.env['res.company'].create({'name': 'Other workbench company'})
        worker = self.env['res.users'].create({'name': 'Shipping worker', 'login': 'sp-worker',
            'company_id': company.id, 'company_ids': [(6, 0, company.ids)],
            'group_ids': [(6, 0, [self.env.ref('meli_optimization.group_worker').id])]})
        plan = self.env['meli.shipping.plan'].with_user(worker).with_context(allowed_company_ids=company.ids)
        plan.check_access('read')
        plan.check_access('write')
        plan.check_access('create')

    def test_access_csv_registers_both_models(self):
        access = self.env['ir.model.access'].sudo().search([
            ('model_id.model', 'in', ['meli.shipping.plan', 'meli.shipping.plan.line'])])
        self.assertGreaterEqual(len(access), 4)
