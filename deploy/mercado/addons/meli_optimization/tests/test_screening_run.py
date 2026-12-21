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

    def claim(self, now=None):
        from odoo import fields
        return self.ui.sudo()._claim_screen_line(now or fields.Datetime.now())

    def advance(self, claim):
        return self.ui.sudo()._advance_screen_line(*claim)

    def test_restart_after_commit(self):
        run = self.confirm()
        claim = self.claim()
        self.assertFalse(self.claim())
        with patch.object(type(self.ui), '_screen_collect', return_value=([], [], dict(orders_complete=True))):
            self.advance(claim)
            self.assertFalse(self.advance(claim))
        result = self.ui.workbench_screen_run_status(run['run_id'])
        self.assertEqual(result['lines'][0]['state'], 'succeeded')
        self.assertEqual(result['totals']['matched'], 0)

    def test_expired_lease(self):
        from datetime import timedelta
        from odoo import fields
        self.confirm()
        old = self.claim()
        new = self.claim(fields.Datetime.now()+timedelta(seconds=121))
        self.assertEqual(new[0],old[0])
        self.assertNotEqual(new[1],old[1])
        self.assertFalse(self.advance(old))

    def test_failed_shop_continues(self):
        from ..domain.screening import ScreeningCheckError
        run = self.confirm()
        with patch.object(type(self.ui), '_screen_collect', side_effect=ScreeningCheckError(
                'listing_search', 'platform_http_error', 'rate limit', {'http_status':429})):
            self.advance(self.claim())
        first, second, third, fourth = run['lines']
        self.shops[1].write({'seller_id':'811'})
        self.advance(self.claim())
        with patch.object(type(self.ui), '_screen_collect', return_value=([], [], dict(orders_complete=True))):
            self.advance(self.claim())
            self.advance(self.claim())
        view = self.ui.workbench_screen_run_status(run['run_id'])
        self.assertEqual([r['state'] for r in view['lines']], ['retry','succeeded','succeeded'])
        self.assertIsNone(view['lines'][0]['counts'])
        self.assertEqual(view['lines'][0]['attempts'],1)
        self.assertFalse(self.claim())

    def test_cancel_between_steps(self):
        run = self.confirm()
        claim = self.claim()
        self.ui.workbench_screen_run_cancel(run['run_id'])
        with patch.object(type(self.ui), '_screen_collect', side_effect=AssertionError):
            self.advance(claim)
        self.assertEqual(self.ui.workbench_screen_run_status(run['run_id'])['state'],'cancelled')

    def test_flags_block_new_runs_not_history(self):
        run = self.confirm()
        pending = self.ui.workbench_screen_run_preview(self.shops.ids,'pending',self.filters)
        for key in ('bulk_screening','store_scope_v2'):
            self.config.set_param('meli_optimization.'+key,'0')
            with self.assertRaises(AccessError):
                self.ui.workbench_screen_run_confirm(pending['run_id'],pending['digest'])
            with self.assertRaises(AccessError):
                self.ui.workbench_screen_run_preview(self.shops.ids,'blocked',self.filters)
            self.assertEqual(self.ui.workbench_screen_runs()['rows'][0]['run_id'],run['run_id'])
            self.config.set_param('meli_optimization.'+key,'1')

    def test_four_shop_partial_retry(self):
        from ..domain.screening import ScreeningCheckError
        from datetime import timedelta
        from odoo import fields
        run = self.confirm()
        items = [dict(id=f'MLM{i}', seller_id='211', site_id='MLM', title='Dress',
                      available_quantity=20, variations=[dict(id=i, available_quantity=20)],
                      _verified_parent_id=f'CBT{i}', _verified_variant_groups=[dict(
                          key='pink', label='Pink', variant_ids=[str(i)], site_variant_ids=[str(i)], stock=20,
                          picture_ids=['p1'], picture_urls=['https://http2.mlstatic.com/a.jpg'], sizes=['S'])])
                 for i in range(510,526)]
        evidence = dict(orders_complete=True, variant_groups_checked=True)
        with patch.object(type(self.ui), '_screen_collect',return_value=(items, [], evidence)):
            existing = self.ui.screening_preview(self.shops[0].id,'before-bulk',run['criteria'])
            self.ui.screening_execute(existing['id'],existing['digest'])
            self.advance(self.claim())
        with patch.object(type(self.ui), '_screen_collect',return_value=([], [], evidence)):
            self.advance(self.claim())
        with patch.object(type(self.ui), '_screen_collect',side_effect=ScreeningCheckError(
                'order_search','platform_http_error','limit',{'http_status':429,'retry_after':80})):
            self.advance(self.claim())
        self.shops[3].write({'seller_id':'799'})
        self.advance(self.claim())
        self.assertFalse(self.claim(fields.Datetime.now()+timedelta(seconds=40)))
        with patch.object(type(self.ui), '_screen_collect',return_value=([], [], evidence)):
            self.advance(self.claim(fields.Datetime.now()+timedelta(seconds=90)))
        view = self.ui.workbench_screen_run_status(run['run_id'])
        self.assertEqual(view['state'],'partial')
        self.assertEqual(view['totals']['matched'],16)
        self.assertEqual(view['totals']['existing'],16)
        self.assertEqual(view['totals']['created'],0)
        self.assertEqual(view['lines'][1]['counts']['matched'],0)
        self.assertEqual(view['lines'][2]['attempts'],1)
        self.assertTrue(view['restricted'])
        self.assertEqual(len(view['lines']),3)
        self.assertEqual(len({row['batch_id'] for row in view['lines'][:3]}),3)

    def test_invalid_db_value_does_not_block_other_stores(self):
        from psycopg2 import DataError
        run = self.confirm()
        with patch.object(type(self.ui), '_screen_collect', side_effect=DataError('invalid')):
            self.advance(self.claim())
        self.assertEqual(self.ui.workbench_screen_run_status(run['run_id'])['lines'][0]['state'], 'failed')
        self.assertEqual(self.claim()[0], run['lines'][1]['id'])

    def test_hidden_rebound_logistics(self):
        run = self.confirm()
        self.env['meli.optimization.screening.run.line'].browse(run['lines'][0]['id'])._set({'site':'MLB'})
        self.assertEqual(len(self.ui.workbench_screen_run_status(run['run_id'])['lines']), 3)

    def test_token_must_match_frozen_identity(self):
        from contextlib import nullcontext
        from odoo.addons.meli_accounts.credentials import StoreCredentialStorage
        with patch.object(StoreCredentialStorage,'refresh_context',return_value=nullcontext(self.shops[1])):
            with self.assertRaises(AccessError):
                self.ui._screen_run_token(self.shops[0])
