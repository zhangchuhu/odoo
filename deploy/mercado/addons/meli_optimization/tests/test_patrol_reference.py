from datetime import timedelta
from unittest.mock import Mock, patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from ..models import optimization, screening, snapshot_gallery
from ..models.optimization import PREFIX, bounded
from .test_garment_selection import GarmentSelectionCase
from .test_patrol_case import listing, make_line
from .test_patrol_schedule import ENABLED, key, shop_vals


@tagged('post_install', '-at_install')
class TestPatrolReference(GarmentSelectionCase):
    def setUp(self):
        super().setUp()
        self.editor.write({'group_ids': [(4, self.env.ref(group).id) for group in (
            'meli_bff.group_reader', 'meli_oerp.group_mercadolibre_manager')]})
        self.api = self.ui.with_user(self.editor)
        self.shop = self.env['meli.independent.store'].create(shop_vals(481))
        self.env['ir.config_parameter'].set_param(ENABLED, '1')
        self.item, self.parent, self.scope = listing([(1, 'blue')])
        self.enterContext(patch.object(type(self.api), '_variant_preflight',
                                      return_value=(self.item, self.parent, self.scope)))
        mapping = dict(item_id='MLM123', site_id='MLM', user_id=482, parent_id='CBT456',
                       parent_user_id=481, logistic_type='fulfillment')
        self.parent.update(marketplace_items=[mapping])
        platform = {'/users/me': dict(id=481), '/marketplace/users/481': dict(user_id=481, marketplaces=[mapping]),
                    '/marketplace/items/MLM123': self.item, '/marketplace/items/CBT456': self.parent}
        self.enterContext(patch.object(type(self.shop), '_token', return_value='synthetic'))
        self.enterContext(patch.object(snapshot_gallery.transport, 'send', side_effect=lambda method, path, **kw:
                                       Mock(status=200, **{'json.return_value': platform[path]})))
        self.download = self.enterContext(patch.object(snapshot_gallery, 'fetch', return_value=(self.png(8), 'image/png')))
        self.identity = dict(self.identity, color_name='Blue')
        self.enable_cos()

    def bind(self, version, anchor=None):
        target = self.api._patrol_targets(self.shop.id, 'MLM123')[0]['target']
        rows = [dict(shop_id=self.shop.id, item_id='MLM123', variant_key=target['variant_key'])]
        if anchor:
            rows[0]['anchor_line_id'] = anchor.id
        gid = version.garment_id.id
        with patch.object(optimization, '_image_mode', return_value='cos_direct'):
            preview = self.api.workbench_garment_binding_preview(gid, rows)
            self.assertTrue(preview['can_apply'], preview)
            return self.api.workbench_garment_binding_apply(gid, rows, preview['digest'], key())['binding_ids'][0]

    def same_source(self, number):
        self.identity = dict(platform='mercado-libre-mx', item_key='MLM123',
                             color_name='BLUE', color_key=f'id:{number}')
        return self.collect([number])

    def preview_ref(self):
        line = make_line(self.api, self.shop, 'preview')
        self.api._patrol_decide(line.run_id, line, 0)
        return line.decision['reference']

    def prepare(self):
        line = make_line(self.api, self.shop)
        result = self.api._patrol_prepare(line)
        self.assertIn('snapshot_id', result)
        return line

    def screening_case(self):
        criteria = dict(site_id='MLM', timezone='America/Mexico_City', start='2026-11-01T00:00:00-06:00',
                        end='2026-11-08T00:00:00-06:00', sales_max=2, stock_min=10, sales_policy='paid_gross_units')
        preview = self.api.screening_preview(self.shop.id, key(), criteria)
        with patch.object(screening, 'collect_shop', return_value=([dict(self.item)], [], dict(orders_complete=True))):
            for _ in range(6):
                result = self.api.screening_execute(preview['id'], preview['digest'])
                if result.get('job_state') != 'running':
                    break
        self.assertEqual(result.get('matched'), 1, result)
        return self.api.browse(result['case_ids'])

    def check_screening_reference(self, prearchive):
        case = self.screening_case()
        if prearchive:
            self.api.workbench_archive_snapshot_gallery(case.id, case.revision)
        initial = self.api._wb_snapshot(case)
        line = self.prepare()
        self.assertEqual(line.case_id, case)
        self.assertEqual(line.snapshot_id, initial)
        result = self.api._patrol_reference_step(line)
        self.assertEqual(line.state, 'ready', result)
        self.assertEqual(line.snapshot_id == initial, prearchive)
        ref = result['reference']
        self.assertEqual((ref['kind'], ref['snapshot_id']), ('snapshot', line.snapshot_id.id))
        self.assertEqual(ref['artifact_ids'], list(map(int, line.snapshot_id.payload['source_image_artifact_ids'])))
        self.assertEqual(self.download.call_count, 1)
        self.api._patrol_resolve_inputs(line, ref)

    def test_existing_screening_archive_is_trusted(self):
        self.check_screening_reference(True)

    def test_new_screening_archive_is_trusted(self):
        self.check_screening_reference(False)

    def test_screening_archive_requires_original_screening_evidence(self):
        case = self.screening_case()
        self.api.workbench_archive_snapshot_gallery(case.id, case.revision)
        line = self.prepare()
        snapshot = line.snapshot_id
        original = snapshot.payload
        for change in (dict(screening_id=False), dict(screening_digest='other'),
                       dict(company_id=0), dict(source=dict(variant_groups_checked=True)),
                       dict(screening_criteria={}), dict(shop_id=self.shop.id + 1)):
            with self.subTest(change=change):
                payload = dict(original, **change)
                snapshot._set(dict(payload=payload, digest=bounded(payload)))
                self.assertEqual(self.api._patrol_reference(line, preview=False)['kind'], 'blocked')

    def test_second_round_uses_original_then_company(self):
        line = self.prepare()
        first = self.api._patrol_reference(line, preview=False)
        original = line.snapshot_id
        original_ids = [int(i) for i in original.payload['source_image_artifact_ids']]
        line._set(dict(state='published'))
        generated = self.pair(line.case_id, 9)
        self.env[PREFIX + 'task']._append(dict(
            case_id=line.case_id.id, snapshot_id=original.id, task_type='image.generate', payload={},
            state='succeeded', result=dict(image=dict(artifact_id=str(generated['artifact_id']), sha256=generated['digest']))))
        proposal = self.env[PREFIX + 'proposal'].create(dict(case_id=line.case_id.id, payload=dict(action='images')))
        scope = dict(model='traditional', item_id='MLM123', parent_id='CBT456', selected_variant_id='1',
                     selected_group_variant_ids=['1'])
        self.env[PREFIX + 'image.publication']._append(dict(
            case_id=line.case_id.id, proposal_id=proposal.id, actor_id=self.editor.id, preview_digest='abc',
            preview=dict(shop_id=self.shop.id, seller_id='481', snapshot_id=original.id, target=scope),
            state='published', progress=dict(last_completed_at=str(fields.Datetime.now() - timedelta(days=16)),
                                             uploaded=['pink'])))
        for record in (self.item, self.parent):
            record['variations'][0]['picture_ids'] = ['pink']
        self.scope['picture_groups'][0]['picture_ids'] = ['pink']
        line = self.prepare()
        line._set(dict(state='skipped'))
        self.download.return_value = (self.png(9), 'image/png')
        self.api.workbench_archive_snapshot_gallery(line.case_id.id, line.case_id.revision)
        line = self.prepare()
        current = line.snapshot_id
        self.assertNotEqual(current, original)
        active_ids = [int(i) for i in current.payload['source_image_artifact_ids']]
        self.assertEqual(self.env[PREFIX + 'artifact'].browse(active_ids).digest, generated['digest'])
        second = self.api._patrol_reference(line, preview=False)
        self.assertEqual(second['artifact_ids'], original_ids)
        self.assertTrue(set(second['artifact_ids']).isdisjoint([generated['artifact_id'], *active_ids]))
        resolved = self.api._patrol_resolve_inputs(line, second)
        plan = self.api.browse(line.case_id.id)._freeze_garment_plan(self.library, [0], resolved)
        self.assertEqual(plan.payload['snapshot_id'], current.id)
        self.assertEqual(plan.payload['source_manifest'][0]['origins'][0]['snapshot_id'], original.id)
        with self.assertRaises(ValidationError):
            self.api.workbench_garment_preview(self.selection(case_id=line.case_id.id, snapshot_id=current.id,
                expected_revision=line.case_id.revision, snapshot_ids=original_ids))
        version = self.collect([2, 3])
        binding = self.bind(version)
        third = self.api._patrol_reference(line, preview=False)
        self.assertEqual([r['kind'] for r in (first, second, third)], ['snapshot', 'snapshot', 'bound'])
        self.assertEqual((third['binding_id'], third['line_ids']), (binding, version.line_ids.ids))
        self.assertEqual(self.download.call_count, 2)
        with self.assertRaises(ValidationError):
            self.api._patrol_resolve_inputs(line, second)

    def test_preview_is_read_only_and_empty_binding_can_fall_back(self):
        ref = self.preview_ref()
        self.assertEqual(ref['kind'], 'snapshot')
        self.assertTrue(ref['pending_archive'])
        self.assertFalse(self.ui.search_count([('shop_id', '=', self.shop.id)]))
        version = self.collect([4])
        self.bind(version)
        same = self.same_source(5)
        self.assertEqual(self.preview_ref()['kind'], 'bound')
        self.ui._garment_apply(version.garment_id._identity_values(), 'remove',
                               [dict(line_id=version.line_ids.id)], self.editor.id, expected_version=version.id)
        fallback = self.preview_ref()
        self.assertEqual((fallback['kind'], fallback['version_id']), ('same_source', same.id))
        self.assertTrue(fallback['reason'])
        self.same_source(6)
        self.assertEqual(self.preview_ref()['kind'], 'blocked')
        self.download.assert_not_called()

    def test_bound_gallery_supplies_color_without_manual_anchor(self):
        self.identity = dict(self.identity, color_name='White')
        version = self.collect([4, 5])
        self.bind(version)
        line = self.prepare()
        ref = self.api._patrol_reference(line, preview=False)
        self.assertEqual(ref['kind'], 'bound', ref)
        inputs = self.api._patrol_resolve_inputs(line, ref)
        self.assertIsNone(inputs['anchor_ref'])
        self.assertIsNone(inputs['target_color'])
        self.assertEqual([s['ref'] for s in inputs['sources']], [f'garment:{i}' for i in version.line_ids.ids])
        self.download.assert_not_called()

    def test_anchor_relocated_by_digest_then_lost_or_unbound(self):
        version = self.same_source(5)
        binding = self.bind(version, version.line_ids)
        updated = self.collect([6, 5])
        self.assertEqual(self.preview_ref()['anchor_ref'], f'garment:{updated.line_ids[1].id}')
        with patch.object(optimization, '_image_mode', return_value='cos_direct'):
            self.assertEqual(self.preview_ref()['kind'], 'blocked')
        self.collect([6])
        self.assertEqual(self.preview_ref()['kind'], 'blocked')
        with patch.object(optimization, '_image_mode', return_value='cos_direct'):
            self.api.workbench_garment_binding_unbind(binding, 1, key())
        self.assertEqual(self.preview_ref()['kind'], 'snapshot')
        self.download.assert_not_called()

    def test_bound_permission_failure_never_falls_back(self):
        self.bind(self.collect([4]))
        with patch.object(type(self.api), '_garment_for_edit', side_effect=AccessError('denied')):
            self.assertEqual(self.preview_ref()['kind'], 'blocked')
        self.download.assert_not_called()

    def test_preparing_worker_requires_verified_reference(self):
        line = self.prepare()
        self.download.side_effect = ValueError('timeout')
        result = self.ui._patrol_advance(*self.ui._patrol_claim('scan', fields.Datetime.now()))
        self.assertEqual(result['state'], 'preparing')
        self.assertTrue(line.next_retry_at)
        self.assertEqual(line.decision['reference']['kind'], 'blocked')
        self.download.side_effect = None
        self.ui._patrol_advance(*self.ui._patrol_claim('scan', line.next_retry_at))
        self.assertEqual(line.state, 'ready')
        self.assertEqual(line.decision['reference']['snapshot_id'], line.snapshot_id.id)
        self.assertEqual(line.decision['reference']['kind'], 'snapshot')
        self.assertFalse(line.next_retry_at)

    def test_non_variant_uses_verified_listing_color(self):
        self.item.update(variations=[], attributes=[dict(id='COLOR', value_name='Blue')])
        self.parent.update(variations=[])
        version = self.same_source(6)
        line = self.prepare()
        ref = self.api._patrol_reference(line, preview=False)
        self.assertEqual((ref['kind'], ref['version_id']), ('same_source', version.id))
        self.assertIsNone(self.api._patrol_resolve_inputs(line, ref)['target_color'])
        self.download.assert_not_called()

    def test_only_generated_images_block_even_in_preview(self):
        line = self.prepare()
        generated = self.pair(line.case_id, 8)
        self.env[PREFIX + 'task']._append(dict(
            case_id=line.case_id.id, snapshot_id=line.snapshot_id.id, task_type='image.generate', payload={},
            state='succeeded', result=dict(image=dict(artifact_id=str(generated['artifact_id']), sha256=generated['digest']))))
        self.assertEqual(self.api._patrol_reference(line, preview=False)['kind'], 'blocked')
        line._set(dict(state='skipped'))
        self.assertEqual(self.preview_ref()['kind'], 'blocked')
        self.assertEqual(self.download.call_count, 1)

    def test_same_color_different_pattern_requires_binding(self):
        item, parent, scope = listing([(1, 'blue'), (2, 'pink')])
        for record in (item, parent):
            for row, pattern in zip(record['variations'], ('floral', 'solid')):
                attrs = row['attribute_combinations']
                attrs[0]['value_name'] = 'blue'
                attrs.append(dict(id='PATTERN', value_name=pattern))
        self.item.update(item)
        self.parent.update(parent)
        self.scope.update(scope)
        self.same_source(5)
        lines = make_line(self.api, self.shop, 'preview')
        for line in lines:
            self.api._patrol_decide(line.run_id, line, 0)
            self.assertEqual(line.decision['reference']['kind'], 'blocked')

    def test_pending_same_listing_collection_cannot_trigger_archive(self):
        job = self.job(self.ui)
        job.write(dict(destination='garment', state='waiting_cos', target=dict(
            platform='mercado-libre-mx', listing='MLM123'), observed_metadata=dict(color_name='Blue')))
        ref = self.preview_ref()
        self.assertEqual(ref['kind'], 'blocked')
        self.assertTrue(ref['retryable'])
        job.write(dict(observed_metadata=dict(color_name='Pink')))
        self.assertEqual(self.preview_ref()['kind'], 'snapshot')
        self.download.assert_not_called()

    def test_generated_company_copy_is_excluded_and_chart_alone_is_insufficient(self):
        version = self.collect([1, 2])
        self.bind(version)
        self.env[PREFIX + 'task']._append(dict(
            case_id=self.case.id, snapshot_id=self.snap.id, task_type='image.generate', payload={},
            state='succeeded', result=dict(image=dict(artifact_id=str(self.originals[0]),
                sha256=version.line_ids[0].digest))))
        ref = self.preview_ref()
        self.assertEqual(ref['line_ids'], version.line_ids[1].ids)
        self.env[PREFIX + 'task']._append(dict(
            case_id=self.case.id, snapshot_id=self.snap.id, task_type='image.generate', payload={},
            state='succeeded', result=dict(visual_qc=dict(report=dict(usage=dict(
                excluded={str(self.originals[1]): 'size_chart'}))))))
        self.assertEqual(self.preview_ref()['kind'], 'snapshot')
        self.download.assert_not_called()

    def test_published_cdn_copy_with_different_bytes_is_not_a_reference(self):
        version = self.same_source(5)
        photo = dict(artifact_id=str(version.line_ids.artifact_id.id),
                     source='https://http2.mlstatic.com/D_NQ_NP_123456-MLM987654321_022024-O.webp')
        version.garment_id.last_collect_id.write(dict(images=[photo]))
        proposal = self.env[PREFIX + 'proposal'].create(dict(case_id=self.case.id, payload=dict(action='images')))
        self.env[PREFIX + 'image.publication']._append(dict(
            case_id=self.case.id, proposal_id=proposal.id, actor_id=self.editor.id, preview_digest='abc',
            preview=dict(snapshot_id=self.snap.id), state='published',
            progress=dict(uploaded=['123456-MLM987654321_022024'])))
        self.assertEqual(self.preview_ref()['kind'], 'snapshot')
        self.download.assert_not_called()

    def test_default_color_change_cannot_reuse_archived_originals(self):
        self.item.update(variations=[], attributes=[dict(id='COLOR', value_name='Blue')])
        self.parent.update(variations=[])
        line = self.prepare()
        first = self.api._patrol_reference(line, preview=False)
        self.assertEqual(first['kind'], 'snapshot', first)
        original = line.snapshot_id
        line._set(dict(state='skipped'))
        self.item['attributes'][0]['value_name'] = ' BLUE '
        self.assertEqual(self.preview_ref()['snapshot_id'], original.id)

        self.item['attributes'][0]['value_name'] = 'Pink'
        ref = self.preview_ref()
        self.assertEqual(ref['kind'], 'blocked', ref)
        current = self.prepare()
        self.assertEqual(current.case_id, line.case_id)
        self.assertEqual(current.decision['target']['picture_ids'], line.decision['target']['picture_ids'])
        self.assertEqual(self.api._patrol_reference_step(current)['state'], 'check')
        with self.assertRaises(ValidationError):
            self.api._patrol_resolve_inputs(current, first)
        self.assertEqual(self.api._wb_snapshot(line.case_id), original)
        self.assertEqual(self.download.call_count, 2)

    def test_default_color_changes_before_archive(self):
        self.item.update(variations=[], attributes=[dict(id='COLOR', value_name='Blue')])
        self.parent.update(variations=[])
        line = self.prepare()
        before = line.snapshot_id
        self.item['attributes'][0]['value_name'] = 'Pink'
        ref = self.api._patrol_reference(line, preview=False)
        self.assertEqual(ref['kind'], 'blocked', ref)
        self.assertEqual(self.api._wb_snapshot(line.case_id), before)
        self.download.assert_not_called()
