from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import tagged

from ..models import optimization
from ..models.optimization import PREFIX
from .test_garment_generation import GarmentResultMixin
from .test_garment_selection import GarmentSelectionCase


@tagged('post_install', '-at_install')
class TestStylingFeedback(GarmentResultMixin, GarmentSelectionCase):
    def setUp(self):
        super().setUp()
        self.enable_cos()
        location = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(optimization.media_store, 'BASE', Path(location)))
        self.enterContext(patch.object(optimization, '_image_mode', return_value='cos_direct'))
        self.shop = self.env['meli.independent.store'].create(dict(
            name='Feedback', seller_id='833', marketplace_seller_id='933', site='MLM'))
        self.case._set({'shop_id': self.shop.id})
        self.api = self.ui.with_user(self.editor)
        result = self.api.workbench_garment_generate(self.selection(styling_mode='strict'), str(uuid4()))
        self.plan = self.env[PREFIX + 'artifact'].browse(result['generation_plan_id'])
        self.tasks = self.env[PREFIX + 'task'].browse(result['task_ids'])
        for i, task in enumerate(self.tasks):
            claim = task.claim(['image.generate'])
            task.complete(claim['lease_token'], claim['lease_epoch'], 'ok',
                          self.garment_response(task, self.plan, 140 + i))
        self.proposal = self.api.workbench_image_plan_propose(self.case.id, self.plan.id, self.tasks.ids)
        self.feedback = self.env[PREFIX + 'styling.feedback']
        self.today = fields.Date.today()

    def publish(self, sync=True):
        if sync:
            self.env['ir.config_parameter'].set_param('meli_optimization.effects.case_id', self.case.id)
        self.api.workbench_confirm(self.case.id, self.proposal['id'], self.proposal['digest'])
        preview = dict(target={'item_id': 'MLM123'}, shop_id=self.shop.id, snapshot_id=self.snap.id)
        publication = self.env[PREFIX + 'image.publication']._append(dict(
            case_id=self.case.id, company_id=self.company.id, actor_id=self.editor.id,
            proposal_id=self.proposal['id'], preview_digest='a'*64, preview=preview, state='published'))
        stamp = fields.Datetime.to_datetime(self.today) - timedelta(days=9, hours=-12)
        for _ in range(2):
            self.case._effect_record_publication(publication, stamp)
        return publication

    def summary(self):
        return self.ui._styling_weekly_summary(self.shop.id, 'unknown', 'strict', self.today)

    def test_events_do_not_capture_raw_inputs_or_repeat(self):
        self.publish(False)
        rows = self.feedback.search([('plan_id', '=', self.plan.id)])
        self.assertCountEqual(rows.mapped('action'), ['approve', 'publish'])
        self.assertEqual(set(rows.mapped('effective_mode')), {'strict'})
        self.assertTrue(all(row.version == 1 and row.look == {} for row in rows))
        self.assertEqual(self.summary()['status'], 'no_data')
        with self.assertRaises(AccessError):
            self.feedback.with_user(self.editor).create({})
        with self.assertRaises(AccessError):
            self.ui.with_company(self.other)._styling_weekly_summary(self.shop.id, 'unknown', 'strict', self.today)

    def test_complete_windows_confounds_and_ads_are_separate(self):
        self.publish()
        base = dict(company_id=self.company.id, shop_id=self.shop.id, item_id='MLM123')
        daily = self.env[PREFIX + 'effect.daily']
        for i in range(-7, 8):
            day = self.today + timedelta(days=i-9)
            for source, scope, values in (
                ('orders', 'listing', dict(orders=2, conversion_orders=1, day_basis='local')),
                ('visits', 'listing', dict(visits=0 if i < 0 else 10 if i else 1000, day_basis='local')),
                ('ads', 'ads', dict(impressions=100, clicks=5)),
            ):
                daily.create(dict(base, day=day, scope=scope, source=source, state='ok',
                                  values=values, pulled_at=fields.Datetime.now()))
        summary = self.summary()
        self.assertEqual(summary['status'], 'insufficient')
        self.assertEqual(summary['comparable'], 1)
        self.assertIsNone(summary['before']['conversion'])
        self.assertEqual(summary['after']['visits'], 70)
        self.assertEqual(summary['after']['conversion'], .2)
        self.assertEqual(summary['after']['ads']['ctr'], .05)
        self.env[PREFIX + 'effect.event'].create(dict(base, observed_on=self.today-timedelta(days=8),
            event_type='promotion', note='fixture', actor_id=self.editor.id))
        self.assertEqual(self.summary()['excluded']['promotion'], 1)

    def test_republication_price_and_stock(self):
        self.publish()
        observation = self.env[PREFIX + 'effect.observation'].search([('shop_id', '=', self.shop.id)])
        event = observation.publication_id
        other = self.env[PREFIX + 'image.publication']._append(dict(
            case_id=self.case.id, company_id=self.company.id, actor_id=self.editor.id,
            proposal_id=self.proposal['id'], preview_digest='b'*64, preview=event.preview, state='published'))
        self.case._effect_record_publication(other, observation.verified_at + timedelta(days=1))
        for i in range(2):
            self.env[PREFIX + 'effect.daily'].create(dict(
                company_id=self.company.id, shop_id=self.shop.id, item_id='MLM123',
                day=observation.effective_on + timedelta(days=i), scope=observation.variant_key,
                source='stock', state='ok', values=dict(price=10+i, stock=i), pulled_at=fields.Datetime.now()))
        excluded = self.summary()['excluded']
        for flag in ('publication', 'price', 'stock'):
            self.assertEqual(excluded[flag], 2)

    def test_generation_counts_are_independent_of_sync(self):
        self.publish(False)
        usage = self.case._manual_usage(self.plan.id)
        usage._set(dict(used_at=self.today - timedelta(days=9)))
        summary = self.summary()
        self.assertEqual(summary['approval_rate'], 1)
        self.assertEqual(summary['failure_rate'], 0)
        self.assertEqual(summary['calls_per_pass'], 1)
        self.assertEqual(summary['status'], 'no_data')

    def test_existing_observations_hidden_when_sync_paused(self):
        self.publish()
        self.env['ir.config_parameter'].set_param('meli_optimization.effects.case_id', '')
        self.assertEqual(self.summary()['status'], 'no_data')
