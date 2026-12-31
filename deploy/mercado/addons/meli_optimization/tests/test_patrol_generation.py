from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from ..models import optimization
from ..models.optimization import PREFIX, bounded
from ..models.patrol_usage import USAGE
from .test_garment_generation import GarmentResultMixin
from .test_patrol_allocation import ITEM, PatrolAllocationCase, lines
from .test_patrol_schedule import ENABLED, key


class PatrolGenerationCase(GarmentResultMixin, PatrolAllocationCase):
    def setUp(self):
        super().setUp()
        self.enable_cos()
        access = type(self.api)._garment_access

        def local_access(ui, write=False):
            # Check the production gate, but keep all fixture bytes in the test DB.
            with patch.object(optimization, '_image_mode', return_value='cos_direct'):
                access(ui, write)

        self.enterContext(patch.object(type(self.api), '_garment_access', local_access))
        self.tasks = self.env[PREFIX + 'task']

    def reserve(self):
        line = self.bound_line([55, 56])
        self.assertIsNone(self.api._patrol_reserve(line))
        task = self.tasks.browse(line.decision['category']['task_ids'])
        task._set(dict(state='succeeded', result=dict(facts=[dict(name='服装类别', value='连衣裙')])))
        usage = self.env[USAGE].browse(self.api._patrol_reserve(line))
        self.assertEqual(usage.state, 'reserved')
        return line, usage

    def succeed(self, task, plan, number):
        claim = task.claim(['image.generate'])
        result = self.garment_response(task, plan, number)
        task.complete(claim['lease_token'], claim['lease_epoch'], 'ok', result)


@tagged('post_install', '-at_install')
class TestPatrolGeneration(PatrolGenerationCase):
    def advance(self, line):
        now = line.next_retry_at or fields.Datetime.now()
        with patch.object(fields.Datetime, 'now', return_value=now):
            claim = self.ui._patrol_claim('scan', now)
            self.assertEqual(claim[:2], ('line', line.id))
            return self.ui._patrol_advance(*claim)

    def check_unused_release(self, line, usage, code):
        for _ in range(2):
            self.assertEqual(self.advance(line)['code'], code)
            self.assertEqual((line.state, usage.state), ('reserved', 'reserved'))
            self.assertTrue(line.next_retry_at)
            with self.assertRaises(ValidationError):
                self.api._patrol_guard_manual(line.case_id)
        self.assertEqual(self.advance(line)['code'], code)
        self.assertEqual((line.state, usage.state), ('check', 'released'))
        self.assertFalse(line.next_retry_at)
        self.assertEqual(line.reasons, [code])
        self.assertFalse(self.env[PREFIX + 'garment.request'].search([('request_key', '=', usage.request_key)]))
        self.assertFalse(self.tasks.search([('case_id', '=', line.case_id.id), ('task_type', '=', 'image.generate')]))

    def check_inactive_before_reservation(self, line, stage):
        self.assertEqual(line.state, stage)
        self.editor.active = False
        self.platform.reset_mock()
        for _ in range(2):
            self.assertEqual(self.advance(line)['code'], 'authorization_or_identity')
            self.assertEqual(line.state, stage)
            self.assertTrue(line.next_retry_at)
        self.advance(line)
        self.assertEqual((line.state, line.reasons), ('check', ['authorization_or_identity']))
        self.assertFalse(line.next_retry_at)
        self.assertFalse(line.decision['eligible'])
        self.assertEqual(line.run_id.actor_id, self.editor)
        self.platform.assert_not_called()
        self.assertFalse(self.env[USAGE].search([('line_id', '=', line.id)]))
        self.assertFalse(self.tasks.search([('case_id', '=', line.case_id.id)]))
        self.editor.active = True
        self.api._patrol_guard_manual(line.case_id)
        self.assertEqual(self.api._patrol_prepare(lines(self.api, self.shop))['case_id'], line.case_id.id)

    def test_inactive_owner_preparing(self):
        line = lines(self.api, self.shop)
        self.api._patrol_prepare(line)
        self.check_inactive_before_reservation(line, 'preparing')

    def test_inactive_owner_ready(self):
        self.check_inactive_before_reservation(self.bound_line([55, 56]), 'ready')

    def test_inactive_owner_ready_waits_for_outstanding_facts(self):
        line = self.bound_line([55, 56])
        self.assertIsNone(self.api._patrol_reserve(line))
        task = self.tasks.browse(line.decision['category']['task_ids'])
        self.editor.active = False
        for _ in range(3):
            self.advance(line)
        self.assertEqual((line.state, task.state), ('ready', 'queued'))
        task._set(dict(state='failed'))
        request = self.env[PREFIX + 'external.request']._append(dict(
            company_id=self.company.id, task_id=task.id, request_id='uncertain', state='unknown'))
        self.advance(line)
        self.assertEqual(line.state, 'ready')
        request._set(dict(state='failed'))
        self.advance(line)
        self.assertEqual(line.state, 'check')

    def test_inactive_owner_stale_preparation_keeps_dispatch_fenced(self):
        line, usage = self.reserve()
        self.api._patrol_generate_step(line)
        line._set(dict(state='preparing'))
        self.editor.active = False
        for _ in range(3):
            self.advance(line)
        self.assertEqual((line.state, usage.state), ('preparing', 'used'))
        # Neither a stale attempt number nor terminal tasks prove that a
        # previously dispatched attempt was resolved by an authorized actor.
        line._set(dict(attempt=0))
        self.tasks.browse(usage.task_ids)._set(dict(state='failed'))
        self.advance(line)
        self.assertEqual((line.state, usage.state), ('preparing', 'used'))
        self.assertTrue(line.next_retry_at)
        with self.assertRaises(ValidationError):
            self.api._patrol_guard_manual(line.case_id)

    def test_inactive_owner_releases_only_unused_reservation(self):
        line, usage = self.reserve()
        self.editor.active = False
        self.platform.reset_mock()
        self.check_unused_release(line, usage, 'authorization_or_identity')
        self.platform.assert_not_called()
        self.editor.active = True
        self.api._patrol_guard_manual(line.case_id)
        self.assertTrue(self.api._patrol_prepare(lines(self.api, self.shop))['case_id'])

    def test_missing_target_releases_only_unused_reservation(self):
        line, usage = self.reserve()
        self.platform.side_effect = ValidationError('平台商品信息读取失败 (HTTP 404)')
        self.check_unused_release(line, usage, 'target_unverified')
        self.api._patrol_guard_manual(line.case_id)

    def test_inactive_owner_preserves_request_without_receipt_or_usage_links(self):
        line, usage = self.reserve()
        response = self.api._patrol_generate_step(line)
        request = self.env[PREFIX + 'garment.request'].search([('request_key', '=', usage.request_key)])
        request._set(dict(response=None))
        line._set(dict(state='reserved'))
        usage._set(dict(state='reserved', plan_id=False, task_ids=None))
        self.editor.active = False
        for _ in range(3):
            self.advance(line)
        self.assertEqual((line.state, usage.state), ('reserved', 'reserved'))
        self.assertEqual(request.plan_id.id, response['generation_plan_id'])
        self.assertTrue(line.next_retry_at)
        self.assertFalse(request.response)

    def test_inactive_owner_preserves_committed_dispatch(self):
        line, usage = self.reserve()
        response = self.api._patrol_generate_step(line)
        line._set(dict(state='reserved'))
        self.editor.active = False
        for _ in range(3):
            self.advance(line)
        self.assertEqual((line.state, usage.state), ('reserved', 'used'))
        self.assertEqual(usage.task_ids, response['task_ids'])
        self.editor.active = True
        with self.assertRaises(ValidationError):
            self.api._patrol_guard_manual(line.case_id)
        self.assertEqual(self.advance(line), response)
        self.assertEqual(line.state, 'generating')

    def check_storage_retry(self, chart):
        line, usage = self.reserve()
        self.api._patrol_generate_step(line)
        tasks = self.tasks.browse(usage.task_ids)
        for n, task in enumerate(tasks, 81):
            self.succeed(task, usage.plan_id, n)
        ref = (self.api._default_source_charts(tasks)[0]['artifact_id'] if chart
               else tasks[0].result['image']['artifact_id'])

        def read(cur, aid, company, digest, legacy):
            if aid == int(ref):
                raise OSError('COS offline')
            return legacy()

        with patch.object(optimization, '_image_mode', return_value='cos_direct'), \
                patch.object(optimization.media_store, 'read', side_effect=read):
            self.advance(line)
        self.assertEqual(line.state, 'generating')
        self.assertEqual(line.reasons, ['generation_unavailable'])
        self.assertTrue(line.next_retry_at)
        self.assertNotIn('generation', line.decision)
        result = self.advance(line)
        self.assertEqual((line.state, result['failed']), ('review', []))
        self.assertEqual([s['task_id'] for s in result['slots'][:-1]], usage.task_ids)
        self.assertEqual(result['slots'][-1]['kind'], 'source_chart')
        self.assertEqual(line.attempt, 1)

    def test_generated_binary_outage_is_not_failed_qc(self):
        self.check_storage_retry(False)

    def test_source_chart_binary_outage_defers_collection(self):
        self.check_storage_retry(True)

    def test_crash_after_commit_and_rebind(self):
        line, usage = self.reserve()
        ref = usage.reference
        first = self.ui._patrol_advance(*self.ui._patrol_claim('scan', fields.Datetime.now()))
        self.assertEqual((line.state, usage.state), ('generating', 'used'))
        self.assertEqual(usage.plan_id.id, first['generation_plan_id'])
        line._set(dict(state='reserved'))  # Replay a stale checkpoint after a lost response.
        self.env.invalidate_all()
        self.collect([57])
        with patch.object(type(self.ui), '_variant_preflight', side_effect=AssertionError):
            replay = self.api._patrol_generate(line, usage)
        self.assertEqual(first, replay)
        self.assertEqual(len(set(first['task_ids'])), len(usage.indices))
        self.assertEqual(self.tasks.search_count([('case_id', '=', line.case_id.id),
                                                  ('task_type', '=', 'image.generate')]), len(usage.indices))
        frozen = usage.plan_id.payload['source_manifest']
        self.assertEqual([s['origins'][0]['version_id'] for s in frozen], [ref['version_id']] * 2)
        tasks = self.tasks.browse(first['task_ids'])
        for number, task in enumerate(tasks, 81):
            self.succeed(task, usage.plan_id, number)
        result = self.api._patrol_collect(line)
        self.assertEqual(result['state'], 'review')
        self.assertEqual([s['task_id'] for s in result['slots'] if s['kind'] == 'generated'], tasks.ids)
        self.assertEqual([s['kind'] for s in result['slots']].count('source_chart'), 1)
        self.api.workbench_garment_binding_unbind(ref['binding_id'], ref['binding_rev'], key())
        self.assertEqual(self.api._patrol_collect(line)['state'], 'review')
        self.assertEqual(usage.state, 'used')

    def test_progress_detects_one_task_while_group_remains_generating(self):
        line, usage = self.reserve()
        first = self.api._patrol_generate_step(line)
        a, b, c, d = self.tasks.browse(first['task_ids'])
        a._set(dict(state='running', lease_expires_at=fields.Datetime.now() + timedelta(minutes=5)))
        run_id = line.run_id.id
        version = self.api.workbench_patrol_runs(run_id=run_id)['version']
        a._set(dict(lease_expires_at=fields.Datetime.now() + timedelta(minutes=6)))
        self.assertEqual(self.api.workbench_patrol_progress('detail', version, 0, run_id), {'unchanged': True})
        b._set(dict(state='skipped'))
        update = self.api.workbench_patrol_progress('detail', version, 0, run_id)
        self.assertNotEqual(update['version'], version)
        self.assertEqual(update['rows'][0]['downstream']['generating'], 1)

    def test_waiting_image_detail_and_progress_version(self):
        line, _ = self.reserve()
        tasks = self.tasks.browse(self.api._patrol_generate_step(line)['task_ids'])
        tasks._set(dict(state='running', lease_epoch=1,
                        lease_expires_at=fields.Datetime.now() - timedelta(minutes=1),
                        status_detail={'code': 'host_color_required'}))
        rid = line.run_id.id
        detail = dict(page=0, filters={})
        initial = self.api.workbench_patrol_runs(run_id=rid, detail=detail)
        self.assertEqual(initial['rows'][0]['downstream']['image_waiting'], 1)
        progress = initial['lines']['rows'][0]['image_progress']
        self.assertEqual(progress['waiting'], len(tasks))
        self.assertIn('颜色', progress['interruptions'][0]['reason'])
        self.assertFalse(progress['interruptions'][0]['can_recover'])

        def poll(version):
            return self.api.workbench_patrol_progress('detail', version, 0, rid, detail=detail)

        self.assertEqual(poll(initial['version']), {'unchanged': True})
        tasks[0]._set(dict(state='waiting', status_detail={'code': 'image_result_unknown'}))
        update = poll(initial['version'])
        self.assertNotEqual(update['version'], initial['version'])
        tasks[0]._set(dict(lease_epoch=2))
        renewed = poll(update['version'])
        self.assertNotEqual(renewed['version'], update['version'])
        self.assertEqual(renewed['lines']['rows'][0]['image_progress']['interruptions'][0]['epoch'], 2)
        self.assertEqual(poll(renewed['version']), {'unchanged': True})

    def test_live_image_progress_and_scoped_review(self):
        line, usage = self.reserve()
        first = self.api._patrol_generate_step(line)
        a, b, c, d = self.tasks.browse(first['task_ids'])
        def progress(state):
            run, = self.api.workbench_patrol_runs(run_id=line.run_id.id)['rows']
            self.assertEqual(run['downstream'][state], 1)
            row, = self.api.workbench_patrol_lines(line.run_id.id, filters={'state': state})['rows']
            self.assertEqual(row['image_progress']['state'], state)
            return row['image_progress']
        self.assertEqual(progress('image_queued')['queued'], 4)
        self.succeed(a, usage.plan_id, 81)
        b._set(dict(state='skipped'))
        claim = c.claim(['image.generate'])
        token, epoch = claim['lease_token'], claim['lease_epoch']
        self.assertEqual(progress('generating')['running'], 1)
        response = self.garment_response(c, usage.plan_id, 82)
        image = response['image']
        report = response['visual_qc']['report']
        report['skill_report'].update(decision='reject', primary_defect='garment_details')
        report['checks'][2].update(status='failed', evidence='纽扣位置不一致')
        c.checkpoint(token, epoch, 'intent', dict(request_id='fixture', state='unknown'))
        c.host_progress(token, epoch, 'fixture', 'review_required', review_seq=1)
        self.assertFalse(progress('image_review')['reviews'][0]['can_decide'])
        c.host_review_evidence(token, epoch, dict(request_id='fixture', review_seq=1,
            candidate_artifact_id=int(image['artifact_id']), candidate_sha256=image['sha256'],
            candidate_attempt_id='a'*32, candidate_attempt_number=1, report=report))
        current = progress('image_review')
        self.assertEqual([current[k] for k in ('total','succeeded','skipped','queued','review')], [4,1,1,1,1])
        self.assertFalse(self.api.workbench_patrol_lines(line.run_id.id, filters={'state':'generating'})['rows'])
        candidate, = current['reviews']
        self.assertTrue(candidate['can_decide'])
        self.assertNotIn('request_id', str(candidate))
        self.assertEqual(candidate['checks'][0]['evidence'], '纽扣位置不一致')
        self.api.workbench_image_review_decide(line.case_id.id, candidate['task_id'], 'regenerate',
            candidate['seq'], candidate['sha256'], candidate['hash'], '', 'e'*32)
        self.assertEqual(progress('generating')['review'], 0)
        d._set(dict(state='failed'))
        self.api.browse(line.case_id.id)._create_image_tasks(line.snapshot_id, [d.payload])
        self.assertEqual(progress('generating')['queued'], 1)
        self.assertEqual(progress('generating')['total'], 4)

    def test_overnight_review_finishes_group_without_changing_other_images(self):
        line, usage = self.reserve()
        first = self.api._patrol_generate_step(line)
        tasks = self.tasks.browse(first['task_ids'])
        for number, sibling in enumerate(tasks[1:], 81):
            self.succeed(sibling, usage.plan_id, number)
        siblings = tasks[1:].mapped('result')
        task = tasks[0]
        claim = task.claim(['image.generate'])
        token, epoch = claim['lease_token'], claim['lease_epoch']
        candidate = self.garment_response(task, usage.plan_id, 84)
        image, report = candidate['image'], candidate['visual_qc']['report']
        report['skill_report'].update(decision='reject', primary_defect='wrong_color', critical_defects=['wrong_color', 'layout_changed'])
        report['checks'][1].update(status='failed', observed_color='white', evidence='unexpected color')
        task.checkpoint(token, epoch, 'intent', dict(request_id='fixture', state='unknown'))
        task.host_progress(token, epoch, 'fixture', 'review_required', review_seq=1)
        task.host_review_evidence(token, epoch, dict(request_id='fixture', review_seq=1,
            candidate_artifact_id=int(image['artifact_id']), candidate_sha256=image['sha256'],
            candidate_attempt_id='a'*32, candidate_attempt_number=1, report=report))
        task._set(dict(lease_expires_at=fields.Datetime.now() - timedelta(days=1)))
        self.env.invalidate_all()
        self.assertFalse(task.claim(['image.generate']))
        row, = self.api.workbench_patrol_lines(line.run_id.id, filters={'state':'image_review'})['rows']
        item, = row['image_progress']['reviews']
        self.assertTrue(item['can_decide'])
        self.assertTrue(item['wrong_color'])
        self.assertTrue(item['composition_changed'])
        receipt = self.api.workbench_image_review_decide(line.case_id.id, item['task_id'], 'manual_accept',
            item['seq'], item['sha256'], item['hash'], '', 'c'*32)
        self.assertEqual(receipt['state'], 'succeeded')
        result = self.api._patrol_collect(line)
        self.assertEqual(result['state'], 'review')
        self.assertEqual([s['task_id'] for s in result['slots'] if s['kind'] == 'generated'], tasks.ids)
        self.assertEqual(self.api._patrol_manual_reviews(result['slots']),
                         {str(image['artifact_id']): {'composition_changed': True}})
        self.assertEqual(tasks[1:].mapped('result'), siblings)

    def test_partial_retry_unknown_and_bad_qc(self):
        line, usage = self.reserve()
        first = self.api._patrol_generate_step(line)
        a, b, c, d = self.tasks.browse(first['task_ids'])
        a._set(dict(state='failed'))
        self.succeed(b, usage.plan_id, 65)
        c._set(dict(state='skipped'))
        d._set(dict(state='succeeded', result=dict(image={})))
        replacement = self.api.browse(line.case_id.id)._create_image_tasks(line.snapshot_id, [a.payload])
        self.assertEqual(self.api._patrol_collect(line)['state'], 'generating')
        self.succeed(replacement.sudo(), usage.plan_id, 66)
        request = self.env[PREFIX + 'external.request']._append(dict(
            company_id=self.company.id, task_id=a.id, request_id='lost', state='unknown'))
        self.assertEqual(self.api._patrol_collect(line)['state'], 'generating')
        request._set(dict(retry_superseded=True))
        result = self.api._patrol_collect(line)
        self.assertEqual(result['state'], 'review')
        self.assertEqual([s['task_id'] for s in result['slots'][:2]], [replacement.id, b.id])
        self.assertEqual(result['failed'], [3])
        self.assertEqual(result['skipped'], [2])
        self.assertFalse(result['pending'])

    def test_snapshot_and_all_failed(self):
        line = self.ready(lines(self.api, self.shop))
        line._set(dict(state='preparing'))
        self.api._patrol_reference_step(line)
        usage = self.env[USAGE].browse(self.api._patrol_reserve(line))
        first = self.api._patrol_generate(line, usage)
        self.assertEqual(usage.plan_id.payload['source_artifact_ids'], list(map(str, self.originals)))
        self.tasks.browse(first['task_ids'])._set(dict(state='failed'))
        result = self.api._patrol_collect(line)
        self.assertEqual((result['state'], result['slots'], result['failed']), ('failed', [], usage.indices))
        self.assertEqual(usage.state, 'used')

    def test_disable_and_cross_site_before_dispatch(self):
        line, usage = self.reserve()
        self.env['ir.config_parameter'].set_param(ENABLED, '0')
        self.api._patrol_generate_step(line)
        self.assertEqual((line.state, usage.state), ('reserved', 'reserved'))
        self.env['ir.config_parameter'].set_param(ENABLED, '1')
        self.platform.return_value[2]['affected_sites'].append(dict(site_id='MLA'))
        self.api._patrol_generate_step(line)
        self.assertEqual((line.state, usage.state), ('needs_review', 'released'))
        self.assertFalse(usage.plan_id)

    def test_stale_reservation_cannot_generate_partial_gallery(self):
        line, usage = self.reserve()
        self.library._set(dict(payload=dict(self.library.payload, images=self.library.payload['images'][1:])))
        self.api._patrol_generate_step(line)
        self.assertEqual((line.state, usage.state), ('needs_review', 'released'))
        self.assertFalse(usage.plan_id)

    def test_lost_submission_rolls_back_then_reuses_uuid(self):
        line, usage = self.reserve()
        request_key = usage.request_key
        submit = type(self.api)._submit_garment_plan

        def lost(case, *args, **kwargs):
            submit(case, *args, **kwargs)
            raise TimeoutError

        with patch.object(type(self.api), '_submit_garment_plan', lost):
            self.api._patrol_generate_step(line)
        self.assertEqual((line.state, usage.state), ('reserved', 'reserved'))
        self.assertFalse(usage.plan_id)
        requests = self.env[PREFIX + 'garment.request']
        self.assertFalse(requests.search([('request_key', '=', request_key)]))
        replay = self.api._patrol_generate_step(line)
        self.assertEqual(requests.search([('request_key', '=', request_key)]).plan_id.id, replay['generation_plan_id'])
        self.assertEqual(usage.task_ids, replay['task_ids'])

    def test_changed_reference_before_submit_rechecks_classification(self):
        line, usage = self.reserve()
        self.collect([57, 58])
        self.api._patrol_generate_step(line)
        self.assertEqual((line.state, usage.state), ('preparing', 'released'))
        self.api._patrol_reference_step(line)
        self.assertNotEqual(line.decision['reference']['version_id'], usage.reference['version_id'])
        self.assertIsNone(self.api._patrol_reserve(line))
        new = self.tasks.browse(line.decision['category']['task_ids'])
        self.assertEqual(new.state, 'queued')
        new._set(dict(state='succeeded', result=dict(facts=[dict(name='服装类别', value='连衣裙')])))
        second = self.env[USAGE].browse(self.api._patrol_reserve(line))
        self.assertEqual(second.attempt, 2)
        self.assertNotEqual(second.request_key, usage.request_key)
        self.api._patrol_generate_step(line)
        self.assertEqual(second.state, 'used')

    def test_stock_change_before_dispatch(self):
        line, usage = self.reserve()
        self.platform.return_value[0]['variations'][0]['available_quantity'] = 0
        self.api._patrol_generate_step(line)
        self.assertEqual((line.state, usage.state), ('missed', 'released'))
        self.assertEqual(line.reasons, ['stock_gt'])
        self.assertEqual(line.decision['stock'], 0)
        self.assertFalse(line.decision['eligible'])
        self.assertFalse(usage.plan_id)

    def test_binding_lost_before_submit_blocks_snapshot_fallback(self):
        line, usage = self.reserve()
        ref = usage.reference
        self.api.workbench_garment_binding_unbind(ref['binding_id'], ref['binding_rev'], key())
        self.api._patrol_generate_step(line)
        self.assertEqual((line.state, usage.state), ('needs_review', 'released'))
        self.assertFalse(usage.plan_id)

    def bind_gallery(self, line, number, replace=None):
        self.identity = dict(self.identity, color_name='Blue', color_key=f'id:{number}')
        version = self.collect([number])
        gid = version.garment_id.id
        row = dict(shop_id=line.shop_id.id, item_id=line.item_id, variant_key=line.variant_key)
        if replace:
            row.update(replace_id=replace.id, replace_rev=replace.revision)
        preview = self.api.workbench_garment_binding_preview(gid, [row])
        receipt = self.api.workbench_garment_binding_apply(gid, [row], preview['digest'], key())
        return self.api._bindings().browse(receipt['binding_ids'])

    def fallback(self, same_source):
        line = self.ready(lines(self.api, self.shop))
        binding = self.bind_gallery(line, 61)
        version = binding.garment_id.current_version_id
        self.ui._garment_apply(binding.garment_id._identity_values(), 'remove',
                               [dict(line_id=version.line_ids.id)], self.editor.id, expected_version=version.id)
        if same_source:
            self.identity = dict(platform='mercado-libre-mx', item_key=line.item_id, color_name='Blue', color_key='id:6')
            self.collect([62, 63])
        line._set(dict(state='preparing'))
        self.api._patrol_reference_step(line)
        usage = self.env[USAGE].browse(self.api._patrol_reserve(line))
        self.assertEqual(usage.reference['kind'], 'same_source' if same_source else 'snapshot')
        self.assertFalse(usage.reference['binding_id'])
        return line, usage, binding

    def test_same_source_fallback_remains_reviewable_after_rebinding(self):
        line, usage, binding = self.fallback(True)
        first = self.api._patrol_generate_step(line)
        for number, task in enumerate(self.tasks.browse(first['task_ids']), 81):
            self.succeed(task, usage.plan_id, number)
        self.assertEqual(self.api._patrol_collect(line)['state'], 'review')
        self.bind_gallery(line, 64, binding)
        self.assertEqual(self.api._patrol_collect(line)['state'], 'review')
        self.assertEqual(usage.reference['target_binding_id'], binding.id)
        self.assertEqual(usage.reference['target_binding_rev'], 1)
        self.assertEqual(usage.state, 'used')

    def test_snapshot_fallback_remembers_empty_binding(self):
        line, usage, binding = self.fallback(False)
        self.api._patrol_generate_step(line)
        self.assertEqual(usage.state, 'used')
        self.assertEqual(usage.reference['target_binding_id'], binding.id)
        self.assertEqual(usage.reference['target_binding_rev'], binding.revision)
        self.api.workbench_garment_binding_unbind(binding.id, binding.revision, key())
        self.tasks.browse(usage.task_ids)._set(dict(state='failed'))
        self.assertEqual(self.api._patrol_collect(line)['state'], 'failed')

    def test_interrupted_images_only_requeue_missing_output(self):
        line, usage = self.reserve()
        a, b, c, d = self.tasks.browse(self.api._patrol_generate_step(line)['task_ids'])
        self.succeed(a, usage.plan_id, 82)
        for task, code in [(b, 'image_result_unknown'), (c, 'image_checkpoint_invalid')]:
            claim = task.claim(['image.generate'])
            token, epoch = claim['lease_token'], claim['lease_epoch']
            task.checkpoint(token, epoch, 'intent', dict(request_id=code, state='unknown'))
            task._set({'lease_expires_at': fields.Datetime.now() - timedelta(seconds=1)})
            proof = task.recover_lease(code, token, epoch, 'e'*32)
            task.wait(proof['lease_token'], proof['lease_epoch'], 'wait', dict(code=code, message='interrupted'))
        with patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now() + timedelta(minutes=2)):
            self.tasks.retry_unknown_tasks_batch(['image.generate'])
        self.assertEqual(a.state, 'succeeded')
        self.assertEqual(b.state, 'queued')
        self.assertEqual(c.state, 'waiting')
        self.assertEqual(d.state, 'queued')

    def test_recover_expired_image_request_once(self):
        line, usage = self.reserve()
        a, b, c, d = self.tasks.browse(self.api._patrol_generate_step(line)['task_ids'])
        self.succeed(a, usage.plan_id, 82)
        claim = b.claim(['image.generate'])
        token, epoch = claim['lease_token'], claim['lease_epoch']
        b.checkpoint(token, epoch, 'intent', dict(request_id='original', state='unknown'))
        recover = self.api.workbench_patrol_recover_image
        with self.assertRaises(ValidationError):
            recover(line.id, a.id, epoch)
        with self.assertRaises(ValidationError):
            recover(line.id, b.id, epoch)
        b._set({'lease_expires_at': fields.Datetime.now() - timedelta(seconds=1)})
        def progress():
            return self.api._patrol_image_progress(line, details=True)[line.id]
        self.assertEqual(progress()['interruptions'][0]['number'], 2)
        self.assertIn(b.id, self.tasks.image_recovery_queue())
        with self.assertRaises(ValidationError):
            recover(line.id, b.id, epoch + 1)
        self.assertEqual(recover(line.id,b.id,epoch),recover(line.id,b.id,epoch))
        self.assertTrue(progress()['interruptions'][0]['requested'])
        with self.assertRaises(ValidationError):
            b.recover_lease('other', token, epoch, 'a'*32)
        proof = b.recover_lease('original', token, epoch, 'a'*32)
        self.assertEqual(b.recover_lease('original', token, epoch, 'a'*32), proof)
        self.assertEqual(proof['lease_epoch'], epoch + 1)
        self.assertNotIn(b.id, self.tasks.image_recovery_queue())
        self.assertEqual(progress()['interruptions'], [])
        self.assertEqual(b.request_ids.mapped('request_id'), ['original'])
        self.assertFalse(b.request_ids.retry_superseded)
        self.assertEqual(a.state, 'succeeded')
        self.assertEqual(c.state, 'queued')
        with self.assertRaises(ValidationError):
            b.heartbeat(token, epoch)
        b._set(dict(status_detail={'code':'host_review_required'},lease_expires_at=fields.Datetime.now()-timedelta(seconds=1)))
        self.assertNotIn(b.id, self.tasks.image_recovery_queue())
        with self.assertRaises(ValidationError):
            b.recover_lease('original', proof['lease_token'], epoch+1, 'b'*32)

    def test_image_result_checkpoint_requires_original_worker_and_skips_fresh_claim(self):
        line, usage = self.reserve()
        first = self.api._patrol_generate_step(line)
        task = self.tasks.browse(first['task_ids'][0])
        worker = self.env['res.users'].create(dict(name='Image worker', login='checkpoint-worker',
            group_ids=[(6, 0, [self.env.ref('meli_optimization.group_worker').id])]))
        owned = task.with_user(worker)
        claim = owned.claim(['image.generate'])
        token, epoch = claim['lease_token'], claim['lease_epoch']
        owned.checkpoint(token, epoch, 'start', dict(request_id='saved', state='unknown'))
        owned.checkpoint(token, epoch, 'result', dict(request_id='saved', state='succeeded'))
        task._set({'lease_expires_at': fields.Datetime.now() - timedelta(seconds=1)})
        self.assertFalse(owned.claim(['image.generate']))
        self.assertIn(task.id, self.tasks.with_user(worker).image_recovery_queue())
        self.assertNotIn(task.id, self.tasks.image_recovery_queue())
        with self.assertRaises(ValidationError):
            task.recover_lease('saved', token, epoch, '1'*32)
        proof = owned.recover_lease('saved', token, epoch, '2'*32)
        owned.complete(proof['lease_token'], proof['lease_epoch'], 'done', self.garment_response(task, usage.plan_id, 81))
        self.assertEqual(task.state, 'succeeded')
        self.assertNotIn(task.id, self.tasks.with_user(worker).image_recovery_queue())
        with self.assertRaises(ValidationError):
            owned.recover_lease('saved', token, epoch, '2'*32)


@tagged('post_install', '-at_install')
class TestLibraryBinding(PatrolGenerationCase):
    def bind(self, confirm=True):
        self.assertTrue(hasattr(self.api, 'workbench_library_binding_preview'))
        rows = [dict(shop_id=self.shop.id, item_id=ITEM)]
        preview = self.api.workbench_library_binding_preview(self.library.id, rows)
        self.assertTrue(preview['can_apply'], preview)
        args = [self.library.id, rows, preview['digest'], key(), confirm]
        result = self.api.workbench_library_binding_apply(*args)
        self.assertEqual(result, self.api.workbench_library_binding_apply(*args))
        return result['binding_ids'][0]

    def test_binding_preview_and_generation_without_classification(self):
        self.bind()
        preview = lines(self.api, self.shop, 'preview')
        self.assertEqual(self.api._patrol_simulate(preview.run_id, preview)['generatable'], 1)
        self.assertEqual(preview.decision['selection']['mode'], 'binding')
        line = self.bound_line([55, 56])
        usage = self.env[USAGE].browse(self.api._patrol_reserve(line))
        self.assertEqual(usage.library_id, self.library)
        self.assertEqual(line.decision['selection']['available'], 1)
        self.assertEqual(line.decision['selection']['mode'], 'binding')
        self.api._patrol_generate(line, usage)
        self.assertEqual(line.state, 'generating', line.decision)
        records = self.api.workbench_library_binding_list(self.library.id)
        self.assertEqual(records['rows'][0]['usage'], 'used')
        self.assertFalse(self.api._patrol_candidates(line, preview=True))
        self.assertIn(usage.group_key, self.api._patrol_history(line.decision['target'])['groups'])

    def test_changed_bindings_release_before_submit(self):
        line = self.ready(lines(self.api, self.shop), 'skirt')
        with self.assertRaises(ValidationError):
            self.bind(False)
        bid = self.bind()
        usage = self.env[USAGE].browse(self.api._patrol_reserve(line))
        args = [bid, 1, key()]
        result = self.api.workbench_library_binding_unbind(*args)
        self.assertEqual(self.api.workbench_library_binding_unbind(*args), result)
        self.api._patrol_generate(line, usage)
        self.assertEqual((line.state, usage.state), ('ready', 'released'))
        self.assertFalse(usage.plan_id)
        self.api._patrol_reserve(line)
        self.assertEqual(line.state, 'waiting_library')

    def test_existing_product_facts_require_confirmation_without_patrol_reference(self):
        line = self.ready(lines(self.api, self.shop), None)
        line._set(dict(decision=dict(line.decision, reference=None)))
        self.env[PREFIX + 'task']._append(dict(case_id=self.case.id, snapshot_id=self.snap.id,
            task_type='product.facts', payload={}, state='succeeded', result=dict(
                facts=[dict(name='服装类别', value='半身裙', category='visual')])))
        with self.assertRaises(ValidationError):
            self.bind(False)

    def test_duplicate_and_unverified_rejected(self):
        self.bind()
        rows = [dict(shop_id=self.shop.id, item_id=ITEM)]
        for invalid in (rows, rows * 2, [dict(rows[0], item_id='MLM2')]):
            preview = self.api.workbench_library_binding_preview(self.library.id, invalid)
            self.assertFalse(preview['can_apply'])
            with self.assertRaises(ValidationError):
                self.api.workbench_library_binding_apply(self.library.id, invalid, preview['digest'], key(), True)

    def test_archived_after_reservation_falls_back_to_eligible_gallery(self):
        self.bind()
        line = self.bound_line([55, 56])
        usage = self.env[USAGE].browse(self.api._patrol_reserve(line))
        self.library._set(dict(collection_archived=True))
        self.api._patrol_generate(line, usage)
        self.assertEqual((line.state, usage.state), ('ready', 'released'))
        self.assertFalse(usage.plan_id)
        self.api._patrol_reserve(line)
        self.assertTrue(line.decision['category']['pending'])

    def test_binding_is_not_exclusive_and_exhaustion_returns_to_ordinary_pool(self):
        other = self.extra_group(66, sold='100000')
        line = self.ready(lines(self.api, self.shop))
        self.bind()
        usage = self.env[USAGE].browse(self.api._patrol_reserve(line))
        self.assertEqual(usage.library_id, self.library)
        usage._set(dict(state='used', used_at=fields.Datetime.now()))
        line._set(dict(state='skipped'))
        other_line = self.ready(lines(self.api, self.shop))
        result = self.env[USAGE].browse(self.api._patrol_reserve(other_line))
        self.assertEqual(result.library_id, other)
        self.assertEqual(other_line.decision['selection']['mode'], 'automatic')
        self.assertEqual(other_line.decision['selection']['used'], 1)

    def test_same_listing_several_groups_and_reader_access(self):
        from odoo.exceptions import AccessError
        original = self.library
        self.bind()
        self.library = self.extra_group(67, category=None)
        self.bind()
        line = self.ready(lines(self.api, self.shop))
        self.assertEqual(len(self.api._patrol_candidates(line, preview=True)), 2)
        self.assertEqual(self.api.workbench_library_binding_list(original.id)['total'], 1)
        with self.assertRaises(AccessError):
            self.api.with_user(self.reader).workbench_library_binding_list(original.id)
        self.assertEqual(self.api.workbench_library_binding_list(self.library.id)['total'], 1)

    def test_batch_multiple_shops_and_recollection_follow_stable_source(self):
        from .test_garment_binding import store, target
        payload = dict(self.library.payload, reference_item_id='811902')
        self.library._set(dict(payload=payload, result_hash=bounded(payload)))
        second = self.env['meli.independent.store'].create(store(710))
        shops = {shop.id: shop for shop in (self.shop, second)}
        rows = [dict(shop_id=self.shop.id, item_id=ITEM), dict(shop_id=second.id, item_id='MLM11'),
                dict(shop_id=second.id, item_id='MLM12')]

        def verify(shop_id, item_id):
            return [dict(target=target(shops[shop_id], item_id), reason='')]

        with patch.object(type(self.api), '_patrol_targets', side_effect=verify):
            preview = self.api.workbench_library_binding_preview(self.library.id, rows)
            response = self.api.workbench_library_binding_apply(self.library.id, rows, preview['digest'], key())
            self.assertEqual(len(response['binding_ids']), 3)
        replacement = self.extra_group(71)
        payload = dict(replacement.payload, research_candidate=self.library.payload['research_candidate'],
                       reference_item_id='811902', selected_variant=dict(library_id=self.library.id))
        replacement._set(dict(payload=payload, result_hash=bounded(payload)))
        self.library._set(dict(collection_archived=True))
        self.assertEqual(self.api.workbench_library_binding_list(replacement.id)['total'], 3)
        line = self.ready(lines(self.api, self.shop), 'skirt')
        self.assertEqual(self.api._patrol_candidates(line, preview=True)[0]['library_id'], replacement.id)
        self.assertFalse(self.api._library_preferences(target(second, ITEM)))

    def test_variant_history_does_not_consume_sibling_or_reset_on_rebind(self):
        from .test_patrol_allocation import platform
        self.platform.return_value = platform([(1, 'blue'), (2, 'pink')])
        bid = self.bind()
        blue, pink = lines(self.api, self.shop).sorted('id')
        self.ready(blue)
        usage = self.env[USAGE].browse(self.api._patrol_reserve(blue))
        usage._set(dict(state='used', used_at=fields.Datetime.now()))
        blue._set(dict(state='skipped'))
        self.assertEqual(self.api.workbench_library_binding_list(self.library.id)['rows'][0]['usage'], 'partial')
        self.api.workbench_library_binding_unbind(bid, 1, key())
        self.bind()
        self.assertFalse(self.api._patrol_candidates(blue, preview=True))
        self.assertEqual(self.api._patrol_candidates(pink, preview=True)[0]['library_id'], self.library.id)
