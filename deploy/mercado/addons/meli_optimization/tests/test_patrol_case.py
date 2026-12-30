from datetime import timedelta, timezone
from unittest.mock import patch

from psycopg2.errors import SerializationFailure, UniqueViolation

from odoo import api, fields, sql_db, SUPERUSER_ID
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user
from odoo.tools import mute_logger

from ..domain import canonical_hash
from ..domain.variant_groups import traditional_groups
from ..models.optimization import PREFIX
from ..models.patrol_run import LINE, RUN
from .test_patrol_scan import variation
from .test_patrol_schedule import ENABLED, key, shop_vals


def listing(rows):
    pictures = [dict(id=p, secure_url=f'https://http2.mlstatic.com/{p}.jpg') for p in ('blue', 'pink')]
    item = dict(id='MLM123', cbt_item_id='CBT456', site_id='MLM', seller_id=482, tags=[],
                title='Dress', status='active', pictures=pictures, available_quantity=22,
                variations=[variation(i + 100, color, 22) for i, color in rows])
    parent = dict(id='CBT456', site_id='CBT', seller_id=481, pictures=pictures,
                  variations=[variation(i, color, 22) for i, color in rows])
    scope = dict(model='traditional', parent_id=parent['id'], target_id=parent['id'], item_id=item['id'],
                 picture_ids=['blue', 'pink'], picture_groups=traditional_groups(parent),
                 affected_sites=[dict(site_id='MLM', item_id=item['id'], logistic_type='fulfillment')])
    return item, parent, scope


def make_line(ui, shop, mode='manual'):
    run_id = ui.workbench_patrol_preview(dict(name='Check', shop_id=shop.id), key())['run_id']
    run = ui.env[RUN].sudo().browse(run_id)
    run._set(dict(mode=mode, state='complete', started_at=fields.Datetime.now()))
    for row in ui._patrol_targets(shop.id, 'MLM123'):
        assert not row['reason'], row
        target = row['target']
        identity = canonical_hash(dict(company_id=shop.company_id.id, shop_id=shop.id, item_id='MLM123',
                                       members=target['members']))
        ui.env[LINE].sudo()._append(dict(run_id=run.id, item_id='MLM123', parent_id='CBT456',
                                         signature=target['signature'], variant_key=target['variant_key'],
                                         members=target['members'], site_members=target['site_members'],
                                         variant_identity=identity, sku_qty=row['sku_qty'], reasons=[],
                                         state='pending' if mode == 'preview' else 'eligible',
                                         decision=dict(target=target, stock=sum(row['sku_qty'].values()), eligible=True)))
    return run.line_ids


@tagged('post_install', '-at_install')
class TestPatrolCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.actor = new_test_user(cls.env, 'patrol_case',
                                  'meli_optimization.group_editor,meli_bff.group_reader,meli_oerp.group_mercadolibre_manager',
                                  context={'no_reset_password': True})
        cls.job = cls.env[PREFIX + 'case']
        cls.ui = cls.job.with_user(cls.actor)
        cls.shop = cls.env['meli.independent.store'].create(shop_vals(481))
        cls.env['ir.config_parameter'].set_param(ENABLED, '1')

    def setUp(self):
        super().setUp()
        self.platform = self.enterContext(patch.object(type(self.job), '_variant_preflight'))
        self.platform.return_value = listing([(1, 'blue')])

    def manual(self):
        preview = self.ui.workbench_variant_preview(self.shop.id, 'MLM123')
        rows = self.ui.workbench_variant_create(self.shop.id, 'MLM123', preview['digest'],
                                                [g['key'] for g in preview['item']['groups']])
        return self.ui.browse([row['case_id'] for row in rows])

    def preview(self):
        lines = make_line(self.ui, self.shop, 'preview')
        for line in lines:
            self.ui._patrol_decide(line.run_id, line, 0)
        return lines

    def legacy_case(self):
        batch = self.env[PREFIX + 'batch'].create(dict(name='Legacy'))
        case = self.job.create(dict(name='Legacy', shop_id=self.shop.id, batch_id=batch.id))
        self.env[PREFIX + 'snapshot'].create(dict(case_id=case.id, payload=dict(item_id='MLM123')))
        return case

    def test_unscoped_legacy_case_and_changed_snapshot_do_not_set_interval(self):
        self.legacy_case()
        case = self.manual()
        item, parent, scope = self.platform.return_value
        for record in (item, parent):
            record['variations'][0]['picture_ids'] = ['blue', 'pink']
        scope['picture_groups'] = traditional_groups(parent)
        line = self.preview()
        self.assertEqual((line.state, line.reasons), ('preview', []))
        self.assertFalse(line.last_verified_at)
        self.assertEqual(self.ui._patrol_prepare(make_line(self.ui, self.shop))['case_id'], case.id)

    def test_legacy_case_with_unresolved_publication_still_blocks(self):
        legacy = self.legacy_case()
        proposal = self.env[PREFIX + 'proposal'].create(dict(case_id=legacy.id, payload=dict(action='images')))
        self.env[PREFIX + 'image.publication']._append(dict(case_id=legacy.id, proposal_id=proposal.id,
            actor_id=self.actor.id, preview_digest='uncertain', preview={}, state='reconciliation_required'))
        self.assertEqual(self.preview().state, 'occupied')

    def test_filter_miss_precedes_history_and_group_uncertainty(self):
        self.legacy_case()
        for qty, orders, mode, reason in [({'101': 15}, 0, 'any', 'stock_gt'),
                                         ({'101': 30}, 3, 'any', 'orders_lt'),
                                         ({'101': 30}, 0, 'broken', 'size_mode'),
                                         ({}, 4, 'any', 'orders_lt')]:
            with self.subTest(qty=qty, orders=orders, mode=mode):
                line = make_line(self.ui, self.shop, 'preview')
                line.run_id._set(dict(criteria=dict(line.run_id.criteria, size_mode=mode, stock_gt=15, orders_lt=3)))
                line._set(dict(sku_qty=qty, reasons=[] if qty else ['group_unverified']))
                with patch.object(type(self.ui), '_patrol_lineage', side_effect=AssertionError('history read')):
                    self.ui._patrol_decide(line.run_id, line, orders)
                self.assertEqual((line.state, line.reasons), ('missed', [reason]))
                self.assertFalse(line.decision['eligible'])

    def test_stock_drop_before_prepare_skips_history(self):
        line = make_line(self.ui, self.shop)
        self.platform.return_value[0]['variations'][0]['available_quantity'] = 0
        with patch.object(type(self.ui), '_patrol_lineage', side_effect=AssertionError('history read')):
            self.ui._patrol_prepare(line)
        self.assertEqual((line.state, line.reasons), ('missed', ['stock_gt']))
        self.assertEqual(line.sku_qty, {'101': 0})
        self.assertFalse(line.case_id)

    def test_size_append_keeps_history(self):
        case = self.manual()
        old_snapshot = self.ui._wb_snapshot(case)
        old_identity = case.variant_identity
        proposal = self.ui.env[PREFIX + 'proposal'].create(dict(case_id=case.id, payload=dict(action='title')))
        confirmation = proposal.confirm(proposal.digest)
        self.platform.return_value = listing([(1, 'blue'), (2, 'blue')])
        self.assertEqual(self.preview().state, 'preview')
        self.assertTrue(confirmation.is_valid())
        self.assertEqual(case.variant_identity, old_identity)
        line = make_line(self.ui, self.shop)
        result = self.job._patrol_advance(*self.job._patrol_claim('scan', fields.Datetime.now()))
        self.assertEqual(result['case_id'], case.id)
        self.assertEqual(result['revision'], case.revision)
        self.assertEqual(line.state, 'preparing')
        self.assertNotEqual(old_snapshot.id, line.snapshot_id.id)
        self.assertEqual(old_snapshot.payload['variant_scope']['variant_ids'], ['1'])
        self.assertEqual(line.snapshot_id.payload['variant_scope']['site_variant_ids'], ['101', '102'])
        self.assertFalse(confirmation.is_valid())
        self.assertEqual(case.variant_identity, line.variant_identity)
        history = self.ui._patrol_lineage(line.decision['target'])
        self.assertEqual(history['case_ids'], [case.id])
        self.assertIn(old_identity, history['identities'])
        self.assertFalse(history['conflict'])
        line._set(dict(state='skipped'))
        same = self.ui._patrol_prepare(make_line(self.ui, self.shop))
        self.assertEqual(same['snapshot_id'], line.snapshot_id.id)
        self.assertEqual(self.job.search_count([('shop_id', '=', self.shop.id)]), 1)

    def test_split_merge_disjoint_and_parent_change(self):
        self.platform.return_value = listing([(1, 'blue'), (2, 'blue')])
        case = self.manual()
        self.platform.return_value = listing([(1, 'blue'), (2, 'pink')])
        for line in make_line(self.ui, self.shop):
            self.assertEqual(self.ui._patrol_prepare(line)['code'], 'identity_review')
        self.assertEqual(self.preview().mapped('state'), ['check', 'check'])
        self.platform.return_value = listing([(3, 'blue')])
        self.assertEqual(self.ui._patrol_prepare(make_line(self.ui, self.shop))['code'], 'identity_review')
        self.assertEqual(case.variant_members, ['1', '2'])
        target = self.ui._patrol_targets(self.shop.id, 'MLM123')[0]['target']
        self.assertTrue(self.ui._patrol_lineage(dict(target, parent_id='CBT999', members=['1']))['conflict'])

    def assert_site_split_blocked(self, case, site_id):
        original = self.ui._wb_snapshot(case)
        self.platform.return_value = listing([(1, 'blue'), (3, 'pink')])
        self.platform.return_value[0]['variations'][1]['id'] = site_id
        decisions = []
        for _ in range(2):
            preview = self.preview()
            lines = make_line(self.ui, self.shop)
            results = [self.ui._patrol_prepare(line) for line in lines]
            decisions.append((preview.mapped('state'), [r.get('code') for r in results]))
        self.assertEqual(decisions, [(['check', 'check'], ['identity_review', 'identity_review'])] * 2)
        self.assertEqual(self.ui._wb_snapshot(case), original)
        self.assertEqual(self.job.search_count([('shop_id', '=', self.shop.id)]), 1)

    def test_site_split_blocks_both_colors_across_scans(self):
        self.platform.return_value = listing([(1, 'blue'), (2, 'blue')])
        self.assert_site_split_blocked(self.manual(), 102)

    def test_removed_site_sku_cannot_reappear_under_other_color(self):
        self.platform.return_value = listing([(1, 'blue'), (2, 'blue')])
        case = self.manual()
        self.platform.return_value = listing([(1, 'blue')])
        line = make_line(self.ui, self.shop)
        self.assertEqual(self.ui._patrol_prepare(line)['case_id'], case.id)
        self.assertEqual(line.state, 'preparing')
        line._set(dict(state='skipped'))
        self.assert_site_split_blocked(case, 102)

    def test_site_only_remap_retains_old_site_sku_evidence(self):
        self.platform.return_value[0]['variations'][0]['id'] = 102
        case = self.manual()
        self.platform.return_value = listing([(1, 'blue')])
        line = make_line(self.ui, self.shop)
        self.assertEqual(self.ui._patrol_prepare(line)['case_id'], case.id)
        self.assertEqual(line.state, 'preparing')
        line._set(dict(state='skipped'))
        self.assert_site_split_blocked(case, 102)

    def test_merge_never_reassigns_members(self):
        self.platform.return_value = listing([(1, 'blue'), (2, 'pink')])
        cases = self.manual()
        self.platform.return_value = listing([(1, 'blue'), (2, 'blue')])
        self.assertEqual(self.ui._patrol_prepare(make_line(self.ui, self.shop))['code'], 'identity_review')
        self.assertEqual(cases.mapped('variant_members'), [['1'], ['2']])

    def test_preview_and_prepare_respect_manual_occupancy(self):
        case = self.manual()
        snapshot = self.ui._wb_snapshot(case)
        task = self.env[PREFIX + 'task']._append(dict(case_id=case.id, snapshot_id=snapshot.id,
                                                       task_type='image.generate', payload={}, state='running'))
        self.assertEqual(self.preview().state, 'occupied')
        task._set(dict(state='failed'))
        request = self.env[PREFIX + 'external.request']._append(
            dict(task_id=task.id, request_id='unknown', state='unknown'))
        self.assertEqual(self.preview().state, 'occupied')
        request._set(dict(retry_superseded=True))
        self.assertEqual(self.preview().state, 'preview')
        proposal = self.env[PREFIX + 'proposal'].create(dict(case_id=case.id, payload=dict(action='images')))
        self.assertEqual(self.preview().state, 'occupied')
        self.env[PREFIX + 'image.publication']._append(dict(case_id=case.id, proposal_id=proposal.id,
            actor_id=self.actor.id, preview_digest='old', preview={}, state='reconciliation_required'))
        self.platform.return_value = listing([(1, 'blue'), (2, 'blue')])
        for line in (self.preview(), make_line(self.ui, self.shop)):
            if line.state == 'eligible':
                self.ui._patrol_prepare(line)
            self.assertEqual(line.state, 'occupied')
            self.assertEqual(line.case_id, case)
            self.assertFalse(line.decision['eligible'])
        self.assertEqual(self.ui._wb_snapshot(case), snapshot)

    def test_history_follows_chain_after_last_original_member_removed(self):
        case = self.manual()
        snap = self.ui._wb_snapshot(case)
        proposal = self.env[PREFIX + 'proposal'].create(dict(case_id=case.id, payload=dict(action='images')))
        when = fields.Datetime.now() - timedelta(days=16)
        scope = dict(model='traditional', item_id='MLM123', parent_id='CBT456', selected_variant_id='1',
                     selected_group_variant_ids=['1'])
        preview = dict(target=scope, shop_id=self.shop.id, snapshot_id=snap.id, seller_id='481')
        self.env[PREFIX + 'image.publication']._append(dict(case_id=case.id, proposal_id=proposal.id,
            actor_id=self.actor.id, preview_digest='old', preview=preview, state='published',
            progress=dict(last_completed_at=str(when), uploaded=['blue'])))
        for rows in ([(1, 'blue'), (2, 'blue')], [(2, 'blue')]):
            self.platform.return_value = listing(rows)
            line = make_line(self.ui, self.shop)
            self.assertEqual(self.ui._patrol_prepare(line)['case_id'], case.id)
            self.assertEqual(line.state, 'preparing')
            line._set(dict(state='skipped'))
        history = self.ui._patrol_last_change(line.decision['target'])
        self.assertEqual(history, dict(verified_at=when.replace(tzinfo=timezone.utc), unknown=False))

    def test_reassigned_shop_cannot_reuse_previous_seller_snapshot(self):
        case = self.manual()
        self.shop.write(dict(seller_id='489', marketplace_seller_id='490'))
        item, parent, scope = self.platform.return_value
        item['seller_id'], parent['seller_id'] = 490, 489
        self.assertEqual(self.preview().state, 'check')
        self.assertEqual(self.ui._patrol_prepare(make_line(self.ui, self.shop))['code'], 'identity_review')
        self.assertEqual(case.revision, 1)

    def test_target_changes_or_inconsistent_member_evidence_cannot_create(self):
        line = make_line(self.ui, self.shop)
        self.platform.return_value = listing([(2, 'blue')])
        self.assertEqual(self.ui._patrol_prepare(line)['code'], 'identity_review')
        line = make_line(self.ui, self.shop)
        line._set(dict(members=['3']))
        self.assertEqual(self.ui._patrol_prepare(line)['code'], 'identity_review')
        self.assertFalse(self.job.search_count([('shop_id', '=', self.shop.id)]))

    def test_default_and_partial_unique_exclusion(self):
        self.platform.return_value = listing([])
        preview = self.preview()
        self.assertFalse(preview.case_id)
        self.assertFalse(self.job.search_count([('shop_id', '=', self.shop.id)]))
        with self.assertRaises(ValidationError):
            self.ui._patrol_prepare(preview)
        first, second = make_line(self.ui, self.shop), make_line(self.ui, self.shop)
        first.run_id._set(dict(state='incomplete'))
        with self.assertRaises(ValidationError):
            self.ui._patrol_prepare(first)
        self.assertFalse(self.job.search_count([('shop_id', '=', self.shop.id)]))
        first.run_id._set(dict(state='complete'))
        self.ui._patrol_prepare(first)
        self.assertEqual(first.snapshot_id.payload['variant_scope']['key'], 'default')
        self.ui._patrol_prepare(second)
        self.assertEqual(second.state, 'occupied')
        self.assertEqual(second.case_id, first.case_id)
        first._set(dict(state='unknown'))
        with mute_logger('odoo.sql_db'), self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            second._set(dict(state='review'))
            self.env.flush_all()
        with self.assertRaises(AccessError):
            first.case_id.with_user(self.actor).write(dict(variant_history=[]))


@tagged('post_install', '-at_install')
class TestPatrolCaseRace(TransactionCase):
    @mute_logger('odoo.sql_db')
    def test_contending_scans_share_one_case(self):
        if self.env.cr.dbname != 'odoo_opt_test':
            self.skipTest('Requires disposable cluster')
        self.enterContext(patch.object(type(self.env[PREFIX + 'case']), '_variant_preflight',
                                       return_value=listing([(1, 'blue')])))
        db = sql_db.db_connect(self.env.cr.dbname)
        with db.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            shop = env['meli.independent.store'].create(shop_vals(481))
            editor = new_test_user(env, 'patrol_case_race',
                                   'meli_optimization.group_editor,meli_bff.group_reader,meli_oerp.group_mercadolibre_manager',
                                   context={'no_reset_password': True})
            ui = env[PREFIX + 'case'].with_user(editor)
            first, second = (make_line(ui, shop).id for _ in range(2))
            env['ir.config_parameter'].set_param(ENABLED, '1')

        def cleanup():
            with db.cursor() as cr:
                env = api.Environment(cr, SUPERUSER_ID, {})
                cases = env[PREFIX + 'case'].search([('shop_id', '=', shop.id)])
                batches = cases.batch_id.ids
                cr.execute('DELETE FROM meli_optimization_patrol_line WHERE shop_id=%s', [shop.id])
                cr.execute('DELETE FROM meli_optimization_patrol_run WHERE shop_id=%s', [shop.id])
                if cases:
                    cr.execute('DELETE FROM meli_optimization_proposal WHERE case_id IN %s', [tuple(cases.ids)])
                    cr.execute('DELETE FROM meli_optimization_snapshot WHERE case_id IN %s', [tuple(cases.ids)])
                    cr.execute('DELETE FROM meli_optimization_case WHERE shop_id=%s', [shop.id])
                    cr.execute('DELETE FROM meli_optimization_batch WHERE id IN %s', [tuple(batches)])
                cr.execute('DELETE FROM meli_optimization_variant_creation_fence WHERE target_key=%s',
                           [f'{env.company.id}:{shop.id}:MLM123'])
                cr.execute('DELETE FROM meli_independent_store WHERE id=%s', [shop.id])
                env['ir.config_parameter'].set_param(ENABLED, False)
                env['res.users'].browse(editor.id).unlink()

        self.addCleanup(cleanup)

        def prepare(cr, line_id):
            env = api.Environment(cr, editor.id, {})
            return env[PREFIX + 'case']._patrol_prepare(env[LINE].sudo().browse(line_id))

        with db.cursor() as stale, db.cursor() as winner:
            stale.execute('SELECT 1')
            prepare(winner, first)
            winner.commit()
            with self.assertRaises(SerializationFailure):
                prepare(stale, second)
            stale.rollback()
            prepare(stale, second)
        with db.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            lines = env[LINE].browse([first, second])
            self.assertEqual(lines.mapped('state'), ['preparing', 'occupied'])
            self.assertEqual(len(lines.case_id), 1)
            self.assertEqual(env[PREFIX + 'case'].search_count([('shop_id', '=', shop.id)]), 1)
            case_id = lines.case_id.id
            lines._set(dict(state='skipped'))
            next_id = make_line(env[PREFIX + 'case'].with_user(editor.id), lines.shop_id).id

        # FOR UPDATE alone does not make a newly inserted manual proposal
        # visible to a previously opened REPEATABLE READ transaction.
        with db.cursor() as stale, db.cursor() as manual:
            stale.execute('SELECT 1')
            env = api.Environment(manual, editor.id, {})
            env[PREFIX + 'proposal'].create(dict(case_id=case_id, payload=dict(action='images')))
            manual.commit()
            with self.assertRaises(SerializationFailure):
                prepare(stale, next_id)
            stale.rollback()
            self.assertEqual(prepare(stale, next_id)['code'], 'manual_active')
