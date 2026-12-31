from pathlib import Path
import sys
import tempfile
from unittest.mock import Mock, patch

from psycopg2.errors import SerializationFailure

from odoo import api, fields, sql_db, SUPERUSER_ID
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged, TransactionCase
from odoo.tests.common import new_test_user
from odoo.tools import mute_logger

from ..models import optimization
from ..models.optimization import PREFIX, bounded
from ..models.patrol_run import LINE, RUN
from ..models.patrol_usage import USAGE
from ..models.variant_workbench import _VARIANT_SNAPSHOT_GUARD
from .test_garment_selection import GarmentSelectionCase
from .test_patrol_case import listing
from .test_patrol_schedule import ENABLED, key, shop_vals

ITEM = 'MLM811902'


def platform(colors, identifier=ITEM):
    item, parent, scope = listing(colors)
    item.update(id=identifier)
    scope.update(item_id=identifier)
    scope['affected_sites'][0]['item_id'] = identifier
    return item, parent, scope


def lines(ui, shop, mode='manual', identifier=ITEM):
    rid = ui.workbench_patrol_preview(dict(name='Allocate', shop_id=shop.id), key())['run_id']
    run = ui.env[RUN].sudo().browse(rid)
    run._set(dict(mode=mode, state='complete', started_at=fields.Datetime.now()))
    for row in ui._patrol_targets(shop.id, identifier):
        assert not row['reason'], row
        target = row['target']
        identity = bounded(dict(company_id=shop.company_id.id, shop_id=shop.id, item_id=identifier,
                                members=target['members']))
        ui.env[LINE].sudo()._append(dict(run_id=run.id, item_id=identifier, parent_id='CBT456',
            signature=target['signature'], variant_key=target['variant_key'], members=target['members'],
            site_members=target['site_members'], variant_identity=identity, sku_qty=row['sku_qty'], reasons=[],
            state='pending' if mode == 'preview' else 'eligible', decision=dict(target=target, eligible=True)))
    return run.line_ids


class PatrolAllocationCase(GarmentSelectionCase):
    def setUp(self):
        super().setUp()
        self.editor.write({'group_ids': [(4, self.env.ref(group).id) for group in (
            'meli_bff.group_reader', 'meli_oerp.group_mercadolibre_manager')]})
        self.api = self.ui.with_user(self.editor)
        self.shop = self.env['meli.independent.store'].create(shop_vals(481))
        self.env['ir.config_parameter'].set_param(ENABLED, '1')
        self.platform = self.enterContext(patch.object(type(self.ui), '_variant_preflight',
                                                       return_value=platform([(1, 'blue')])))
        payload = dict(self.library.payload, research_candidate=dict(
            platform='temu', item_id='811902', visual_category='dress', sold_display='1k+ sold'))
        self.library._set(dict(payload=payload, result_hash=bounded(payload)))

    def ready(self, line, code='dress'):
        self.api._patrol_prepare(line)
        self.case = line.case_id
        image = self.pair(self.case, 19)
        self.originals = [image['artifact_id']]
        payload = dict(line.snapshot_id.payload, source_image_artifact_ids=list(map(str, self.originals)))
        pictures = payload['variant_scope']['picture_ids']
        payload.update(pictures=[dict(id=i) for i in pictures],
                       site_gallery=dict(source='site_variations', item_id=ITEM,
                                         site_variant_ids=line.site_members, picture_ids=pictures))
        if code:
            payload.update(category_code=code)
        self.snap = self.env[PREFIX + 'snapshot'].with_context(
            _variant_snapshot_guard=_VARIANT_SNAPSHOT_GUARD).create(dict(case_id=self.case.id, payload=payload))
        ref = dict(kind='snapshot', snapshot_id=self.snap.id, digests=[image['digest']], artifact_ids=self.originals)
        line._set(dict(snapshot_id=self.snap.id, state='ready', decision=dict(line.decision, reference=ref)))
        return line

    def extra_group(self, number, *, category='dress', images=None, sold='10'):
        if images is None:
            image = self.pair(self.library.case_id, number)
            images = [dict(artifact_id=str(image['artifact_id']), mime_type='image/png', sha256=image['digest'])]
        payload = dict(images=images, research_candidate=dict(platform='shein-us', item_id=str(number),
                                                              visual_category=category, sold_display=sold))
        return self.env[PREFIX + 'library']._append(dict(
            case_id=self.library.case_id.id, snapshot_id=self.library.snapshot_id.id, name=str(number),
            site_id='USA', payload=payload, result_hash=bounded(payload)))

    def bound_line(self, numbers):
        self.identity = dict(self.identity, color_name='Blue', color_key=f'id:{numbers[0]}')
        version = self.collect(numbers)
        gid = version.garment_id.id
        line = lines(self.api, self.shop)
        rows = [dict(shop_id=self.shop.id, item_id=ITEM, variant_key=line.variant_key)]
        with patch.object(optimization, '_image_mode', return_value='cos_direct'):
            preview = self.api.workbench_garment_binding_preview(gid, rows)
            if conflict := preview['rows'][0].get('conflict'):
                rows = [dict(rows[0], replace_id=conflict['id'], replace_rev=conflict['rev'])]
                preview = self.api.workbench_garment_binding_preview(gid, rows)
            self.api.workbench_garment_binding_apply(gid, rows, preview['digest'], key())
        self.api._patrol_prepare(line)
        self.api._patrol_reference_step(line)
        self.assertEqual(line.decision['reference']['kind'], 'bound')
        return line


@tagged('post_install', '-at_install')
class TestPatrolAllocation(PatrolAllocationCase):
    def test_occupied_links_to_archived_active_line_only(self):
        owner = self.ready(lines(self.api, self.shop))
        blocked = lines(self.api, self.shop)
        self.assertEqual(self.api._patrol_prepare(blocked)['code'], 'patrol_active')
        self.env['ir.config_parameter'].sudo().set_param(
            f'meli_optimization.patrol_history_archived.{self.env.company.id}.{self.shop.id}', str(owner.run_id.id))
        def current():
            return self.api.workbench_patrol_lines(blocked.run_id.id)['rows'][0]
        self.assertNotIn(owner.run_id.id, [r['id'] for r in self.api.workbench_patrol_runs()['rows']])
        link, = current()['active_patrols']
        self.assertEqual((link['run_id'], link['line_id']), (owner.run_id.id, owner.id))
        filters = dict(id=owner.id, shop_id=self.shop.id, item_id=owner.item_id)
        result = self.api.workbench_patrol_runs(run_id=owner.run_id.id, detail=dict(page=0, filters=filters))
        self.assertEqual([r['id'] for r in result['lines']['rows']], [owner.id])
        self.assertFalse(self.api.workbench_patrol_lines(blocked.run_id.id, filters=filters)['total'])
        owner._set(dict(state='skipped'))
        self.assertNotIn('active_patrols', current())

    def test_balanced_reservation(self):
        line = self.ready(lines(self.api, self.shop))
        second = lines(self.api, self.shop)
        self.assertEqual(self.api._patrol_prepare(second)['code'], 'patrol_active')
        usage = self.env[USAGE].browse(self.api._patrol_reserve(line))
        self.assertEqual((line.state, usage.state, usage.library_id), ('reserved', 'reserved', self.library))
        self.assertEqual(usage.indices, list(range(4)))
        self.assertEqual(usage.digests, [i['sha256'] for i in self.library.payload['images']])
        self.assertEqual(usage.reference, line.decision['reference'])
        self.assertEqual((usage.attempt, line.attempt), (1, 1))
        self.assertFalse(usage.task_ids)
        with self.assertRaisesRegex(ValidationError, '巡检'):
            self.api.workbench_library_generate(self.case.id, self.library.id, [1], [], self.case.revision)
        with patch.object(type(self.ui), '_garment_access', return_value=None):
            with self.assertRaisesRegex(ValidationError, '巡检'):
                self.api.workbench_garment_generate(self.selection(), key())
        self.assertEqual(usage.search_count([('case_id', '=', self.case.id)]), 1)
        usage._set(dict(state='used', used_at=fields.Datetime.now()))
        line._set(dict(state='skipped'))
        next_line = self.ready(lines(self.api, self.shop))
        self.assertIsNone(self.api._patrol_reserve(next_line))
        self.assertEqual(next_line.state, 'waiting_library')

    def test_preview_is_read_only(self):
        line = self.ready(lines(self.api, self.shop))
        line._set(dict(state='skipped'))
        preview = lines(self.api, self.shop, 'preview')
        preview.run_id._set(dict(state='scanning', checkpoint=dict(stage='evaluate', orders={})))
        before = [self.env[PREFIX + m].search_count([]) for m in ('task', 'case', 'patrol.usage')]
        for _ in range(2):
            self.api._patrol_scan_step(preview.run_id)
        self.assertEqual(preview.run_id.counts['estimated_images'], 4, preview.decision)
        self.assertEqual(preview.decision['allocation']['library_id'], self.library.id)
        self.assertEqual([self.env[PREFIX + m].search_count([]) for m in ('task', 'case', 'patrol.usage')], before)

    def test_preview_counts_unreleased_reservation_as_exception(self):
        held = self.ready(lines(self.api, self.shop))
        self.assertTrue(self.api._patrol_reserve(held))
        held._set(dict(state='check'))
        preview = lines(self.api, self.shop, 'preview')
        preview.run_id._set(dict(state='scanning', checkpoint=dict(stage='evaluate', orders={})))
        for _ in range(2):
            self.api._patrol_scan_step(preview.run_id)
        self.assertEqual(preview.state, 'check')
        self.assertEqual(preview.reasons, ['history_unknown'])
        self.assertEqual(preview.run_id.counts['exceptions'], 1)

    def test_rebinding_replaces_classification_evidence_on_unchanged_snapshot(self):
        self.enable_cos()
        old = self.bound_line([61])
        self.assertIsNone(self.api._patrol_reserve(old))
        tasks = self.env[PREFIX + 'task']
        dress = tasks.browse(old.decision['category']['task_ids'])
        dress._set(dict(state='succeeded', result=dict(facts=[dict(name='服装类别', value='连衣裙')])))
        old._set(dict(state='skipped'))
        new = self.bound_line([62])
        self.assertEqual(old.snapshot_id, new.snapshot_id)
        self.assertNotEqual(old.decision['reference']['artifact_ids'], new.decision['reference']['artifact_ids'])
        for state in ('succeeded', 'running', 'failed'):
            with self.subTest(state=state):
                dress._set(dict(state=state))
                classification = self.api._patrol_category(new, new.snapshot_id, preview=True)
                self.assertFalse(classification['code'])
                self.assertFalse(classification.get('pending'))
                self.assertFalse(classification['task_ids'])
        dress._set(dict(state='succeeded'))
        self.assertIsNone(self.api._patrol_reserve(new))
        shirt = tasks.browse(new.decision['category']['task_ids'])
        self.assertNotEqual(dress.id, shirt.id)
        self.assertNotEqual(dress.payload['patrol_images'], shirt.payload['patrol_images'])
        self.assertIsNone(self.api._patrol_reserve(new))
        self.assertEqual(new.decision['category']['task_ids'], shirt.ids)
        shirt._set(dict(state='succeeded', result=dict(facts=[dict(name='服装类别', value='衬衫')])))
        group = self.extra_group(63, category='shirt')
        self.assertTrue(self.api._patrol_reserve(new))
        self.assertEqual(new.decision['allocation']['library_id'], group.id)
        self.assertEqual(new.decision['category']['task_ids'], shirt.ids)

    def test_fresh_binding_supplies_only_verified_images_to_facts(self):
        with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[3]), *sys.path]):
            from optimization_worker.handlers import prepare, DomainError
            from optimization_worker.host_session import SessionStore
            from optimization_worker.facts_merge import merge_visual_facts

        self.enable_cos()
        line = self.bound_line([55, 56])
        snap = line.snapshot_id
        self.assertFalse(snap.payload.get('source_image_artifact_ids'))
        self.assertIsNone(self.api._patrol_reserve(line))
        task = self.env[PREFIX + 'task'].search([('case_id', '=', line.case_id.id)])
        self.assertEqual((task.task_type, task.snapshot_id), ('product.facts', snap))

        def artifact(ref):
            art = self.env[PREFIX + 'artifact'].browse(int(ref))
            return dict(artifact_id=art.id, digest=art.digest, data=art.data.decode(), mime_type=art.mime_type,
                        case_id=art.case_id.id, company_id=art.company_id.id)
        client = Mock()
        client.snapshot.return_value = dict(snapshot_id=snap.id, case_id=snap.case_id.id,
                                            company_id=snap.company_id.id, payload=snap.payload)
        client.artifact.side_effect = artifact
        context = prepare(client, task._envelope())
        with tempfile.TemporaryDirectory() as folder:
            store = SessionStore(Path(folder) / 'host.sqlite', 'synthetic')
            store.enqueue('patrol', task.task_type, task.payload, context)
            action = store.next(kinds={'product.facts'}, states={'prepared'})
            refs = list(map(str, line.decision['reference']['artifact_ids']))
            self.assertEqual(set(action['image_paths']), set(refs))
        with self.assertRaises(AccessError):
            task.with_user(self.editor).create(dict(case_id=line.case_id.id, snapshot_id=snap.id,
                                                    task_type='product.facts', payload=task.payload))
        client.artifact.side_effect = lambda ref: dict(artifact(ref), data=self.library.payload['images'][0]['sha256'])
        with self.assertRaises(DomainError):
            prepare(client, task._envelope())
        evidence = [dict(id='image:' + ref, source='artifact:' + ref + ':sha256:' + artifact(ref)['digest'],
                         observed_at='2026-12-28T00:00:00+00:00') for ref in refs]
        result = merge_visual_facts(context['snapshot'],
            [dict(name='服装类别', value='连衣裙', evidence_ids=[evidence[0]['id']])], [], evidence)
        task._set(dict(state='succeeded', result=result))
        self.assertTrue(self.api._patrol_reserve(line))
        self.assertEqual(line.decision['category']['code'], 'dress')
        self.assertEqual(line.snapshot_id, snap)

    def test_structured_and_legacy_category_evidence(self):
        line = self.ready(lines(self.api, self.shop), None)
        task = self.env[PREFIX + 'task']._append(dict(case_id=self.case.id, snapshot_id=self.snap.id,
            task_type='product.facts', payload={}, state='succeeded', result=dict(facts=[])))

        def classify(**values):
            facts = [dict(name=k, value=v, category='visual') for k, v in values.items()]
            task._set(dict(result=dict(facts=facts)))
            return self.api._patrol_category(line, self.snap, preview=True)['code']

        self.assertEqual(classify(category_code='womens_pants_set', 服装类别='背心'), 'womens_pants_set')
        self.assertEqual(classify(title='Conjunto de chaleco y pantalones',
                                  服装类别='女式上衣（Blusa）、裤子（Pantalón）',
                                  长度='裤长：CH 102厘米、M 103厘米'), 'womens_pants_set')
        self.assertFalse(classify(category_code='unknown', 服装类别='连衣裙'))
        self.assertFalse(classify(category_code='dress', visual_category_code='shirt'))
        self.assertFalse(classify(服装类别='女式上衣（Blusa）、裤子（Pantalón）'))
        self.assertEqual(classify(服装类别='半身长裙'), 'skirt')

    def test_reclassify_waiting_requires_original_reference_and_fresh_screen(self):
        line = self.ready(lines(self.api, self.shop), None)
        task = self.env[PREFIX + 'task']._append(dict(case_id=self.case.id, snapshot_id=self.snap.id,
            task_type='product.facts', payload={}, state='succeeded', result=dict(
                facts=[dict(name='服装类别', value='衬衫式连衣裙', category='visual')])))
        line._set(dict(state='waiting_category', reasons=['waiting_category'],
                       decision=dict(line.decision, eligible=False, category=dict(
                           code=None, source='ambiguous', task_ids=[task.id], snapshot_id=self.snap.id))))
        with patch.object(type(self.api), '_patrol_reference', return_value={}):
            with self.assertRaises(ValidationError):
                self.api._patrol_refresh_category(line)
        with patch.object(type(self.api), '_patrol_reference', return_value=line.decision['reference']):
            self.assertEqual(self.api._patrol_refresh_category(line), 'dress')
            self.assertEqual(line.state, 'classified')
            self.assertFalse(line.decision['eligible'])
            self.assertEqual(line.decision['category']['source'], 'product.facts')
            self.assertEqual(line.decision['corrections'][-1]['task_ids'], task.ids)
            with self.assertRaises(ValidationError):
                self.api._patrol_refresh_category(line)
        task._set(dict(result=dict(facts=[dict(name='category_code', value='shirt')])))
        self.assertEqual(self.api._patrol_category(line, self.snap, preview=True)['code'], 'shirt')

    def test_facts_then_correction_on_next_scan(self):
        line = self.ready(lines(self.api, self.shop), None)
        for _ in range(2):
            self.assertIsNone(self.api._patrol_reserve(line))
        task = self.env[PREFIX + 'task'].search([('case_id', '=', self.case.id)])
        self.assertEqual((task.task_type, task.snapshot_id), ('product.facts', self.snap))
        task._set(dict(state='succeeded', result=dict(facts=[dict(name='服装类别', value='set')])))
        self.assertIsNone(self.api._patrol_reserve(line))
        self.assertEqual(line.state, 'waiting_category')
        rid, rev = key(), line.revision
        with self.assertRaises(AccessError):
            self.ui.with_user(self.reader).workbench_patrol_category(line.id, 'dress', rev, rid)
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_category(line.id, 'set', rev, rid)
        response = self.api.workbench_patrol_category(line.id, 'dress', rev, rid)
        self.assertEqual(self.api.workbench_patrol_category(line.id, 'dress', rev, rid), response)
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_category(line.id, 'top', rev, rid)
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_category(line.id, 'top', rev, key())
        self.assertEqual(line.decision['category']['actor_id'], self.editor.id)
        again = lines(self.api, self.shop)
        self.api._patrol_prepare(again)
        again._set(dict(state='ready', decision=dict(again.decision, reference=line.decision['reference'])))
        self.assertTrue(self.api._patrol_reserve(again))
        self.assertEqual(again.decision['category']['source'], 'manual')

    def test_cross_platform_catalog_and_exact_facts(self):
        line = self.ready(lines(self.api, self.shop), None)
        task = self.env[PREFIX + 'task']._append(dict(case_id=self.case.id, snapshot_id=self.snap.id,
            task_type='product.facts', payload={}, state='succeeded', result=dict(
                facts=[dict(name='服装类别', value='连衣裙', category='visual', evidence_ids=['image:1'])])))
        self.extra_group(41, category='skirt')
        self.extra_group(42, images=list(reversed(self.library.payload['images'])))
        self.extra_group(43, images=[dict(artifact_id='999999999', sha256='1' * 64, mime_type='image/png')])
        self.extra_group(44)._set(dict(collection_archived=True))
        self.extra_group(45)._set(dict(gallery_state='primary_only'))
        missing = self.extra_group(47)
        self.env[PREFIX + 'artifact'].browse(int(missing.payload['images'][0]['artifact_id']))._set({'data': False})
        other = self.extra_group(46)
        groups = self.api._patrol_candidates(line, preview=False)
        self.assertEqual([g['library_id'] for g in groups], [self.library.id, other.id])
        task._set(dict(result=dict(facts=[dict(name='category', value='dress'), dict(name='类别', value='衬衫')])))
        self.assertIsNone(self.api._patrol_reserve(line))
        self.assertEqual(line.state, 'waiting_category')

    def test_manual_submission_checks_unreleased_reservation(self):
        line = self.ready(lines(self.api, self.shop))
        self.assertTrue(self.api._patrol_reserve(line))
        line._set(dict(state='check'))
        with self.assertRaisesRegex(ValidationError, '巡检'):
            self.api.workbench_library_generate(self.case.id, self.library.id, [1], [], self.case.revision)

    def test_dispatch_scarce_variant_first(self):
        self.platform.return_value = platform([(1, 'blue'), (2, 'pink')])
        first, second = lines(self.api, self.shop)
        self.ready(first)
        self.ready(second)
        extra = self.extra_group(49)
        self.env[USAGE]._append(dict(company_id=self.company.id, case_id=second.case_id.id,
            shop_id=self.shop.id, item_id=ITEM, variant_key=second.variant_key, variant_identity=second.variant_identity,
            origin='library', state='used', used_at=fields.Datetime.now(), library_id=extra.id,
            digests=[extra.payload['images'][0]['sha256']], **self.api._patrol_group(extra)))
        self.api._patrol_backfill(0)
        for _ in range(2):
            self.ui._patrol_advance(*self.ui._patrol_claim('scan', fields.Datetime.now()))
        self.assertEqual([l.decision['candidate_count'] for l in (first, second)], [2, 1])
        claim = self.ui._patrol_claim('scan', fields.Datetime.now())
        self.assertEqual(claim[1], second.id)
        self.ui._patrol_advance(*claim)
        self.assertEqual(second.state, 'reserved')
        self.assertEqual(second.decision['allocation']['library_id'], self.library.id)
        self.api._patrol_reserve(first)
        self.assertEqual(first.decision['allocation']['library_id'], extra.id)


@tagged('post_install', '-at_install')
class TestPatrolAllocationRace(TransactionCase):
    @mute_logger('odoo.sql_db')
    def test_two_policies_and_manual_submission(self):
        if self.env.cr.dbname != 'odoo_opt_test':
            self.skipTest('Requires disposable cluster')
        self.enterContext(patch.object(type(self.env[PREFIX + 'case']), '_variant_preflight',
            side_effect=lambda shop, item: platform([(1, 'blue')], item)))
        db = sql_db.db_connect(self.env.cr.dbname)
        with db.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            shop = env['meli.independent.store'].create(shop_vals(481))
            editor = new_test_user(env, 'patrol_allocator_race',
                                   'meli_optimization.group_editor,meli_bff.group_reader,meli_oerp.group_mercadolibre_manager',
                                   context={'no_reset_password': True})
            ui = env[PREFIX + 'case'].with_user(editor)
            first, second, other = [lines(ui, shop, identifier=i) for i in (ITEM, ITEM, 'MLM811903')]
            for line in (first, second):
                policy = ui.workbench_patrol_save(dict(shop_id=shop.id, name=str(line.id)), 0, key())
                line.run_id._set(dict(policy_id=policy['id']))
            env['ir.config_parameter'].set_param(ENABLED, '1')
            batch = env[PREFIX + 'batch'].create(dict(name='Synthetic'))
            gallery = env[PREFIX + 'case'].create(dict(name='Race', batch_id=batch.id, collection=True))
            snap = env[PREFIX + 'snapshot'].create(dict(case_id=gallery.id, payload=dict(title='Race')))
            for n in (70, 71):
                image = GarmentSelectionCase.pair(gallery, n)
                payload = dict(images=[dict(artifact_id=str(image['artifact_id']), mime_type='image/png',
                                            sha256=image['digest'])],
                               research_candidate=dict(platform='temu', item_id=str(n),
                                                       visual_category='womens_shorts_set', sold_display=str(n)))
                env[PREFIX + 'library']._append(dict(case_id=gallery.id, snapshot_id=snap.id, name=str(n),
                    site_id='MLM', payload=payload, result_hash=bounded(payload)))
            other_id, first_id, second_id = other.id, first.id, second.id
            gallery_id, shop_id, uid = gallery.id, shop.id, editor.id

        def cleanup():
            with db.cursor() as cr:
                env = api.Environment(cr, SUPERUSER_ID, {})
                cases = env[PREFIX + 'case'].search(['|', ('shop_id', '=', shop_id), ('id', '=', gallery_id)])
                batches = cases.batch_id.ids
                for table in ('usage', 'line', 'run', 'policy'):
                    cr.execute('DELETE FROM meli_optimization_patrol_' + table + ' WHERE shop_id=%s', [shop_id])
                for table in ('library', 'snapshot', 'artifact'):
                    cr.execute('DELETE FROM meli_optimization_' + table + ' WHERE case_id IN %s', [tuple(cases.ids)])
                cr.execute('DELETE FROM meli_optimization_case WHERE id IN %s', [tuple(cases.ids)])
                cr.execute('DELETE FROM meli_optimization_batch WHERE id IN %s', [tuple(batches)])
                cr.execute('DELETE FROM meli_optimization_variant_creation_fence WHERE target_key LIKE %s',
                           [f'{env.company.id}:{shop_id}:%'])
                cr.execute('DELETE FROM meli_independent_store WHERE id=%s', [shop_id])
                env['ir.config_parameter'].set_param(ENABLED, False)
                env['res.users'].browse(uid).unlink()
        self.addCleanup(cleanup)

        def prepare(cr, record_id):
            env = api.Environment(cr, uid, {})
            ui = env[PREFIX + 'case']
            line = env[LINE].sudo().browse(record_id)
            ui._patrol_prepare(line)
            if line.state == 'preparing':
                snapshot = env[PREFIX + 'snapshot'].with_context(
                    _variant_snapshot_guard=_VARIANT_SNAPSHOT_GUARD).create(dict(
                        case_id=line.case_id.id, payload=dict(line.snapshot_id.payload, category_code='womens_shorts_set')))
                line._set(dict(snapshot_id=snapshot.id, state='ready',
                               decision=dict(line.decision, reference=dict(kind='snapshot', snapshot_id=snapshot.id))))
            return line

        with db.cursor() as stale, db.cursor() as winner:
            stale.execute('SELECT 1')
            prepare(winner, first_id)
            prepare(winner, other_id)
            winner.commit()
            with self.assertRaises(SerializationFailure):
                prepare(stale, second_id)
            stale.rollback()
            self.assertEqual(prepare(stale, second_id).state, 'occupied')

        def reserve(cr, record_id):
            env = api.Environment(cr, uid, {})
            line = env[LINE].sudo().browse(record_id)
            usage_id = env[PREFIX + 'case']._patrol_reserve(line)
            return env[USAGE].sudo().browse(usage_id).source_item_id

        with db.cursor() as stale, db.cursor() as winner, db.cursor() as manual:
            stale.execute('SELECT 1')
            env = api.Environment(manual, uid, {})
            case = env[LINE].sudo().browse(first_id).case_id
            library = env[PREFIX + 'library'].search([('case_id', '=', gallery_id)], limit=1)
            args = case.id, library.id, [0], [], case.revision
            self.assertEqual(reserve(winner, first_id), '71')
            winner.commit()
            with self.assertRaises(SerializationFailure):
                reserve(stale, other_id)
            stale.rollback()
            self.assertEqual(reserve(stale, other_id), '70')
            with self.assertRaises(SerializationFailure):
                env[PREFIX + 'case'].workbench_library_generate(*args)
            manual.rollback()
            fresh = api.Environment(manual, uid, {})
            with self.assertRaisesRegex(ValidationError, '巡检'):
                fresh[PREFIX + 'case'].workbench_library_generate(*args)
            self.assertEqual(fresh[USAGE].sudo().search_count([('shop_id', '=', shop_id), ('item_id', '=', ITEM)]), 1)
