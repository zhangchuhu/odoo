from unittest.mock import patch

from odoo.tests import TransactionCase, tagged
from odoo.exceptions import AccessError, ValidationError


@tagged('post_install', '-at_install')
class ScreeningRunCase(TransactionCase):
    def setUp(self):
        super().setUp()
        self.config = self.env['ir.config_parameter'].sudo()
        for key in ('store_scope_v2', 'bulk_screening'):
            self.config.set_param('meli_optimization.' + key, '1')
        self.operator = self.env['res.users'].create(dict(name='Run', login='run-tester', group_ids=[
            (6, 0, [self.env.ref(g).id for g in ('meli_bff.group_reader','meli_optimization.group_editor',
                                                 'meli_oerp.group_mercadolibre_manager')])]))
        self.ui = self.env['meli.optimization.case'].with_user(self.operator)
        self.shops = self.env['meli.independent.store'].create([dict(name='Bulk', state='connected',
            seller_id=str(i), marketplace_seller_id=str(i+10), site='MLM', logistic_type='fulfillment',
            access_token='test-only') for i in range(201,205)])
        self.filters = dict(stock_op='gt',stock_value=15,sales_op='lt',sales_value=3,
                            window='previous_7_days',require_all_skus_in_stock=False)

    def preview(self):
        return self.ui.workbench_screen_run_preview(self.shops.ids, 'test-bulk', self.filters)

    def confirm(self):
        p = self.preview()
        return self.ui.workbench_screen_run_confirm(p['run_id'], p['digest'])

    def test_preview_only(self):
        with patch.object(type(self.ui), '_screen_collect', side_effect=AssertionError):
            p = self.preview()
            self.assertEqual(len(p['lines']), 4)
            self.assertEqual(p['criteria']['stock_min'], 16)
            self.assertEqual(p['criteria']['sales_max'], 2)
            self.assertNotIn('job_checkpoint', str(p))
            self.assertTrue(all(not row['batch_id'] for row in p['lines']))
            with self.assertRaises(AccessError):
                self.ui.screening_execute(p['lines'][0]['preview_id'], p['digest'])
            with self.assertRaises(ValidationError):
                self.ui.workbench_screen_run_preview([True], 'bad', self.filters)

    def test_freeze_and_double_confirm(self):
        p = self.preview()
        self.assertEqual(self.preview()['digest'], p['digest'])
        with self.assertRaises(ValidationError):
            self.ui.workbench_screen_run_confirm(p['run_id'], 'invalid')
        self.assertEqual(self.confirm()['state'], 'queued')
        self.assertEqual(self.confirm()['run_id'], p['run_id'])
        self.filters['stock_value'] = 4
        with self.assertRaises(ValidationError):
            self.preview()

    def test_revoke_and_change_seller(self):
        p = self.preview()
        self.shops[0].write({'seller_id':'998'})
        with self.assertRaises(AccessError):
            self.ui.workbench_screen_run_confirm(p['run_id'], p['digest'])
        with self.assertRaises(AccessError):
            self.ui.workbench_screen_run_retry(p['run_id'], -1)
        self.operator.active = False
        with self.assertRaises(AccessError):
            self.ui.workbench_screen_run_status(p['run_id'])
