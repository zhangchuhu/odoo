from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from ..models.optimization import PREFIX, bounded
from ..models.variant_workbench import _VARIANT_SNAPSHOT_GUARD
from .test_garment_selection import GarmentSelectionCase
from .test_patrol_case import listing, make_line
from .test_patrol_schedule import ENABLED, key, shop_vals


@tagged('post_install', '-at_install')
class TestPatrolUsage(GarmentSelectionCase):
    def setUp(self):
        super().setUp()
        self.editor.write({'group_ids': [(4, self.env.ref(group).id) for group in (
            'meli_bff.group_reader', 'meli_oerp.group_mercadolibre_manager')]})
        self.api = self.ui.with_user(self.editor)
        self.shop = self.env['meli.independent.store'].create(shop_vals(481))
        self.env['ir.config_parameter'].set_param(ENABLED, '1')
        self.platform = self.enterContext(patch.object(type(self.api), '_variant_preflight',
            return_value=listing([(1, 'blue'), (2, 'pink')])))
        self.blue, self.pink = [r['target'] for r in self.api._patrol_targets(self.shop.id, 'MLM123')]
        preview = self.api.workbench_variant_preview(self.shop.id, 'MLM123')
        group = preview['item']['groups'][0]
        result, = self.api.workbench_variant_create(self.shop.id, 'MLM123', preview['digest'], [group['key']])
        self.case = self.ui.browse(result['case_id'])
        self.originals = [self.pair(self.case, n)['artifact_id'] for n in (1, 2)]
        payload = dict(self.ui._wb_snapshot(self.case).payload, source_image_artifact_ids=list(map(str, self.originals)))
        self.snap = self.env[PREFIX + 'snapshot'].with_context(
            _variant_snapshot_guard=_VARIANT_SNAPSHOT_GUARD).create(dict(case_id=self.case.id, payload=payload))
        gallery = dict(self.library.payload, research_candidate=dict(platform='shein-us', item_id='123'),
                       reference_item_id='123', selected_variant=dict(scope='variant', variant_key='black'))
        self.library._set(dict(payload=gallery, result_hash=bounded(gallery)))
        self.artifacts = self.env[PREFIX + 'artifact']
        # A separate committed User Product fixture also uses MLM123 without a shop.
        # Page only through this test's plans when checking isolated variant history.
        self.start = self.artifacts.search([], order='id desc', limit=1).id

    def legacy(self, index=1, **changes):
        clones = self.api._clone_library_targets(self.case, self.library, [index])
        payload = self.api._library_plan_payload(self.case, self.library, [index], self.originals, clones)
        payload.update(changes)
        return self.artifacts.create(dict(case_id=self.case.id, payload=payload, digest=bounded(payload)))

    def test_partial_manual_history_survives_reimport(self):
        plan = self.legacy()
        chart = self.artifacts.browse(self.originals[-1])
        self.env[PREFIX + 'task']._append(dict(case_id=self.case.id, snapshot_id=self.snap.id,
            task_type='image.generate', state='succeeded', payload=dict(generation_plan_id=str(plan.id)),
            result=dict(visual_qc=dict(report=dict(usage=dict(excluded={str(chart.id): 'size_chart'}))))))
        self.library._set(dict(collection_archived=True))
        replacement = self.library.copy_data()[0]
        replacement['payload']['images'].reverse()
        replacement['result_hash'] = bounded(replacement['payload'])
        new = self.env[PREFIX + 'library']._append(replacement)
        for _ in range(2):
            self.assertTrue(self.api._patrol_backfill(self.start)['done'])
        usage = self.env[PREFIX + 'patrol.usage'].search([('plan_id', '=', plan.id)])
        self.assertEqual(len(usage), 1)
        self.assertEqual(usage.used_at, plan.create_date)
        blue = self.api._patrol_history(self.blue)
        self.assertFalse(blue['unresolved'])
        self.assertEqual(blue['digests'], [self.library.payload['images'][1]['sha256']])
        self.assertIn(chart.digest, usage.reference['digests'])
        self.assertNotIn(chart.digest, blue['digests'])
        self.assertIn(self.api._patrol_group(new)['group_key'], blue['groups'])
        self.assertFalse(self.api._patrol_history(self.pink)['groups'])
        self.assertTrue(self.api._patrol_history(dict(self.blue, members=['9']))['unresolved'])
        self.assertEqual(self.api._patrol_history(dict(self.blue, members=['1', '3'])), blue)

    def test_unproven_plan_blocks_only_related_listing(self):
        plan = self.legacy(target_artifact_ids=[str(self.originals[0])])
        self.assertEqual(self.api._patrol_backfill(self.start)['unresolved'], [plan.id])
        self.assertTrue(self.api._patrol_history(self.blue)['unresolved'])
        self.assertFalse(self.api._patrol_history(dict(self.blue, item_id='MLM999'))['unresolved'])

    def test_manual_entry_points_index_and_replay(self):
        old = self.api.workbench_library_generate(self.case.id, self.library.id, [1], [], self.case.revision)
        with patch.object(type(self.api), '_garment_access', return_value=None):
            request_key = key()
            selected = self.selection(indices=[1])
            current = self.api.workbench_garment_generate(selected, request_key)
            self.assertEqual(self.api.workbench_garment_generate(selected, request_key), current)
        usages = self.env[PREFIX + 'patrol.usage'].search([('case_id', '=', self.case.id)], order='id')
        self.assertEqual(usages.plan_id.ids, [old['generation_plan_id'], current['generation_plan_id']])
        self.assertEqual(usages.mapped('task_ids'), [old['task_ids'], current['task_ids']])
        self.assertEqual(usages[1].request_key, request_key)
        self.assertFalse(self.api._patrol_backfill(self.start)['unresolved'])
        self.assertEqual(usages.search_count([('case_id', '=', self.case.id)]), 2)
        with self.assertRaises(AccessError):
            usages.with_user(self.editor).read(['id'])
        with self.assertRaises(AccessError):
            usages.write(dict(state='released'))

    def test_worker_resumes_company_backfill_before_reservation(self):
        cursor = self.api._patrol_backfill(0)['cursor']
        first, last = self.legacy(), self.legacy(2)
        page = self.api._patrol_backfill(cursor, 1)
        self.assertEqual((page['cursor'], page['done']), (first.id, False))
        lines = make_line(self.api, self.shop)
        line = lines[0]
        lines[1]._set(dict(state='skipped'))
        line._set(dict(state='ready', case_id=self.case.id, snapshot_id=self.snap.id))
        seen = []

        def reserve(ui, row):
            seen.append(ui._patrol_history(row.decision['target'])['digests'])
            row._set(dict(state='reserved'))

        with patch.object(type(self.ui), '_patrol_reserve', reserve, create=True):
            for _ in range(2):
                if line.state == 'ready':
                    self.ui._patrol_advance(*self.ui._patrol_claim('scan', fields.Datetime.now()))
        self.assertEqual(seen, [sorted(i['sha256'] for i in self.library.payload['images'][1:3])])
        self.assertTrue(self.env[PREFIX + 'patrol.usage'].search_count([('plan_id', '=', last.id)]))

    def test_reserved_attempt_links_once_and_retains_its_reference(self):
        line = make_line(self.api, self.shop)[0]
        line._set(dict(state='reserved', case_id=self.case.id, snapshot_id=self.snap.id, attempt=1))
        selected = self.selection(indices=[0, 1, 2, 3])
        resolved = self.api._garment_resolve(selected)
        plan = self.case.with_user(self.editor)._freeze_garment_plan(self.library, selected['indices'], resolved)
        request_key = key()
        self.env[PREFIX + 'garment.request']._append(dict(company_id=self.company.id, case_id=self.case.id,
            actor_id=self.editor.id, request_key=request_key, request_hash=bounded(selected), plan_id=plan.id))
        reference = dict(kind='snapshot', snapshot_id=self.snap.id, digests=[s['digest'] for s in resolved['sources']])
        usage = self.env[PREFIX + 'patrol.usage']._append(dict(company_id=self.company.id, case_id=self.case.id,
            shop_id=self.shop.id, item_id=line.item_id, variant_key=line.variant_key, variant_identity=line.variant_identity,
            line_id=line.id, attempt=1, request_key=request_key, origin='patrol', state='reserved',
            library_id=self.library.id, result_hash=self.library.result_hash, indices=selected['indices'],
            digests=[i['sha256'] for i in self.library.payload['images']], reference=reference,
            **self.api._patrol_group(self.library)))
        self.assertEqual(self.api._patrol_history(self.blue)['groups'], [usage.group_key])
        with self.assertRaises(ValidationError):
            self.api._patrol_record_plan(self.legacy(), usage.id)
        for _ in range(2):
            self.assertEqual(self.api._patrol_record_plan(plan, usage.id), usage.id)
        self.api._patrol_backfill(self.start)
        self.assertEqual((usage.state, usage.plan_id, usage.reference), ('used', plan, reference))
        self.assertEqual(usage.search_count([('plan_id', '=', plan.id)]), 1)

    def test_backfill_after_size_change_uses_original_identity(self):
        plan = self.legacy()
        previous = self.case.variant_identity
        self.platform.return_value = listing([(1, 'blue'), (3, 'blue')])
        line = make_line(self.api, self.shop)
        self.assertEqual(self.api._patrol_prepare(line)['case_id'], self.case.id)
        self.assertNotEqual(previous, self.case.variant_identity)
        self.assertFalse(self.api._patrol_backfill(self.start)['unresolved'])
        usage = self.env[PREFIX + 'patrol.usage'].search([('plan_id', '=', plan.id)])
        self.assertEqual(usage.variant_identity, previous)
        history = self.api._patrol_history(line.decision['target'])
        self.assertFalse(history['unresolved'])
        self.assertEqual(history['groups'], [usage.group_key])

    def test_unproven_composition_does_not_block_known_other_color(self):
        self.legacy(target_digests={})
        self.api._patrol_backfill(self.start)
        self.assertTrue(self.api._patrol_history(self.blue)['unresolved'])
        self.assertFalse(self.api._patrol_history(self.pink)['unresolved'])
        self.legacy(snapshot_id=0)
        self.api._patrol_backfill(self.start)
        self.assertTrue(self.api._patrol_history(self.pink)['unresolved'])

    def test_source_variant_survives_recollect_and_distinguishes_color(self):
        gallery = self.library.payload
        self.library._set(dict(payload=dict(gallery, selected_variant=dict(color='Blue'))))
        first = self.api._patrol_group(self.library)
        copy = self.library.copy_data()[0]
        copy['payload']['selected_variant'] = dict(library_id=str(self.library.id), product_url='https://example.com')
        recollect = self.env[PREFIX + 'library']._append(copy)
        self.assertEqual(self.api._patrol_group(recollect), first)
        recollect._set(dict(payload=dict(gallery, selected_variant=dict(color='Pink'))))
        self.assertNotEqual(self.api._patrol_group(recollect), first)

    def test_companies_have_independent_checkpoints(self):
        self.legacy()
        isolated = self.ui.with_company(self.other)
        self.assertEqual(isolated._patrol_backfill_step(), dict(cursor=0, done=True, unresolved=[]))
        self.assertIsNone(isolated._patrol_backfill_step())
        self.assertTrue(self.api._patrol_backfill_step()['cursor'])
        self.assertIsNone(self.api._patrol_backfill_step())

    def test_legacy_sku_matches_seller_sku_after_reimport(self):
        gallery = dict(self.library.payload, selected_variant=dict(sku='A'))
        self.library._set(dict(payload=gallery, result_hash=bounded(gallery)))
        self.legacy()
        self.api._patrol_backfill(self.start)
        history = self.api._patrol_history(self.blue)
        self.assertFalse(history['unresolved'])
        image = self.pair(self.library.case_id, 78)
        self.assertNotIn(image['digest'], history['digests'])
        for selection, expected in [(dict(sku='B'), False), (dict(seller_sku='A'), True)]:
            with self.subTest(selection=selection):
                copy = self.library.copy_data()[0]
                copy['payload'].update(selected_variant=selection, images=[dict(
                    gallery['images'][0], artifact_id=str(image['artifact_id']), sha256=image['digest'])])
                copy['result_hash'] = bounded(copy['payload'])
                new = self.env[PREFIX + 'library']._append(copy)
                group = self.api._patrol_group(new)['group_key']
                self.assertEqual(group in history['groups'], expected)
