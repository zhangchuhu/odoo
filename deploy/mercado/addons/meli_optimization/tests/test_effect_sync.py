from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged
from odoo.exceptions import ValidationError
from ..models import effect_sources


@tagged('post_install', '-at_install')
class EffectSyncTests(TransactionCase):
    def test_sibling_enqueues_on_listing_owner_only(self):
        groups = ['meli_bff.group_reader','meli_optimization.group_editor','meli_oerp.group_mercadolibre_manager']
        user = self.env['res.users'].create(dict(name='Effect reader',login='effect-reader',
            group_ids=[(6,0,[self.env.ref(g).id for g in groups])]))
        ui = self.env['meli.optimization.case'].with_user(user)
        shop = self.env['meli.independent.store'].create(dict(name='Effects',seller_id='8',marketplace_seller_id='9',site='MLM'))
        def case(item, title):
            c = ui.browse(ui.workbench_create(dict(shop=shop.name,item_id=item,site_id='MLM',title=title))['id'])
            c._set(dict(shop_id=shop.id))
            return c
        owner, sibling, other = case('MLM1','Brown'),case('MLM1','Black'),case('MLM2','Other')
        self.env['ir.config_parameter'].sudo().set_param('meli_optimization.effects.case_id',owner.id)
        self.assertTrue(ui.workbench_effects(sibling.id)['identity']['can_sync'])
        jobs = ui.workbench_effect_sync(sibling.id)['sync_ids']
        self.assertTrue(jobs)
        self.assertEqual(self.env['meli.optimization.effect.sync'].browse(jobs).case_id.id,owner.id)
        self.assertEqual(set(jobs),set(ui.workbench_effect_sync(owner.id)['sync_ids']))
        with self.assertRaises(ValidationError):
            ui.workbench_effect_sync(other.id)

    def test_variants_share_order_fetch_and_keep_own_totals(self):
        shop=SimpleNamespace(site='MLM')
        item={'variations':[dict(id=11,available_quantity=3,attribute_combinations=[dict(id='SIZE',value_name='S')]),
                            dict(id=22,available_quantity=7,attribute_combinations=[dict(id='SIZE',value_name='L')])]}
        variants={'variant:brown':{'site_variant_ids':['11']},'variant:black':{'site_variant_ids':['22']}}
        order=dict(id=1,status='paid',date_created='2026-12-02T16:00:00Z',order_items=[
            dict(item=dict(id='MLM1',variation_id=22),quantity=2)])
        with patch.object(effect_sources,'_item',return_value=item), patch.object(effect_sources,'_dated_orders',return_value=[order]) as read, patch.object(effect_sources,'read_item_daily_visits',side_effect=effect_sources.SourceIssue('visit_day_missing')):
            args=shop,'MLM1',variants['variant:brown']
            results=effect_sources.fetch_day(*args,'orders',date(2026,12,2),variants=variants)
            read.assert_called_once()
            self.assertEqual([results[k][1]['units'] for k in ('listing','variant:brown','variant:black')],[2,0,2])
            stocks=effect_sources.fetch_day(*args,'stock',date(2026,12,2),variants=variants)
            self.assertEqual([stocks[k][1]['stock'] for k in variants],[3,7])
