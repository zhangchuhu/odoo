import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch
import uuid

from odoo import api, fields, sql_db, SUPERUSER_ID
from odoo.exceptions import AccessError, ConcurrencyError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .test_garment_selection import GarmentSelectionCase
from ..models import image_publish, optimization
from ..models.optimization import PREFIX, bounded


class GarmentResultMixin:
    def garment_response(self, task, plan, number):
        candidate = self.pair(task.case_id, number)
        aid, digest = str(candidate['artifact_id']), candidate['digest']
        first, *charts = task.payload['source_artifact_ids']
        target = task.payload['target_artifact_id']
        usage = dict(length_lock={'dress': dict(source_id=first, hem='lower_calf')},
                     generation_plan_id=str(plan.id), target_artifact_id=target, selected_reference_ids=[first],
                     digests={first: plan.payload['source_manifest'][0]['digest']},
                     excluded={chart: 'size_chart' for chart in charts},
                     roles={first: 'color_anchor'}, anchor_artifact_id=first, target_color='black', color_evidence={first:'black'})
        names = ('garment_construction', 'color_material', 'garment_details', 'identity_pose', 'accessories',
                 'scene_lighting_framing', 'text_layout')
        checks = [dict(name=n, status='passed', evidence='visible', observed_color=usage['target_color']) for n in names]
        binding = dict(request_id='fixture', candidate_sha256=digest, plan_digest='a'*64,
                       input_digest=bounded(dict(usage=usage, plan_digest=plan.digest)))
        skill = dict(candidate='candidate_1', decision='accept', critical_defects=[], primary_defect=None,
                     confidence=.9, scores=dict(garment_construction=90, color_material=90, garment_details=90,
                                                target_preservation=90, text_layout=None))
        report = dict(length_status='passed',
                      length_checks={'dress': dict(hem='lower_calf', match=True, evidence='ankles visible')},
                      usage=usage, review_image_ids=[target, first, aid], skill_report=skill, checks=checks,
                      quality_binding=binding, review_binding=dict(attempt_id='a'*32, review_seq=0, intent_id=None),
                      viewed_digests=dict(target=plan.payload['target_digests'][target], first=usage['digests'][first],
                                          candidate=digest))
        response = dict(schema_version='1', request_id='fixture',
                        evidence=[dict(id='e', source='fixture', observed_at='2026-11-15T00:00:00Z')],
                        image=dict(image_id='candidate', order=0, role='front', artifact_id=aid, sha256=digest,
                                   mime_type='image/png', width=24, height=24, source='fixture', evidence_ids=['e']),
                        visual_qc=dict(status='passed', candidate_sha256=digest, report=report))
        return response


@tagged('post_install', '-at_install')
class TestGarmentGeneration(GarmentResultMixin, GarmentSelectionCase):
    def setUp(self):
        super().setUp()
        self.artifacts = self.env[PREFIX + 'artifact']
        self.tasks = self.env[PREFIX + 'task']
        self.editor_ui = self.ui.with_user(self.editor)
        self.key = str(uuid.uuid4())

    def cos(self):
        self.enable_cos()
        location = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(optimization.media_store, 'BASE', Path(location)))
        self.enterContext(patch.object(optimization, '_image_mode', return_value='cos_direct'))

    def generate(self, selection, key=None):
        return self.editor_ui.workbench_garment_generate(selection, key or self.key)

    def counts(self):
        return [self.env[PREFIX + model].search_count([('case_id', '=', self.case.id)])
                for model in ('artifact', 'task', 'garment.request')]

    @property
    def styling_worker(self):
        group = self.env.ref('meli_optimization.group_styling_worker')
        if group not in self.reader.group_ids:
            self.reader.write({'group_ids': [(4, group.id)]})
        return self.ui.with_user(self.reader)

    def test_styling_fallback_preview_freeze_and_replay(self):
        self.cos()
        self.enterContext(patch.object(type(self.editor_ui), '_styling_modes',
                                       return_value=['strict', 'coordinate', 'restyle']))
        preview = self.editor_ui.workbench_garment_preview
        selection = self.selection(styling_mode='restyle')
        self.assertFalse(preview(selection)['allow_fallback'])
        for invalid in (1, 0, None, 'true'):
            with self.assertRaises(ValidationError):
                preview(dict(selection, allow_fallback=invalid))
        with self.assertRaises(ValidationError):
            self.generate(self.selection(styling_mode='strict', allow_fallback=True))
        for mode in ('coordinate', 'restyle'):
            request = dict(selection, styling_mode=mode, allow_fallback=True)
            self.assertTrue(preview(request)['allow_fallback'])
            key = str(uuid.uuid4())
            result = self.generate(request, key)
            plan = self.artifacts.browse(result['generation_plan_id'])
            self.assertTrue(plan.payload['allow_fallback'])
            self.assertFalse(plan.payload['allow_restyle'])
            self.assertEqual(result, self.generate(request, key))
            with self.assertRaises(ValidationError):
                self.generate(dict(request, allow_fallback=False), key)

    def test_styling_protected_plan_and_claim(self):
        with self.assertRaises(AccessError):
            self.editor_ui._styling_rpc('claim', {})
        self.cos()
        selection = self.selection(styling_mode='coordinate', allow_restyle=True)
        with self.assertRaises(ValidationError):
            self.generate(selection)
        with patch.object(type(self.editor_ui), '_styling_modes', return_value=['strict','coordinate','restyle']):
            with self.assertRaises(ValidationError):
                self.generate(dict(selection, allow_restyle=1))
            result = self.generate(selection)
            self.assertEqual(result, self.generate(selection))
            with self.assertRaises(ValidationError):
                self.generate(dict(selection, styling_mode='restyle', allow_restyle=False))
        plan = self.artifacts.browse(result['generation_plan_id'])
        self.assertEqual(plan.payload['styling_mode'], 'coordinate')
        self.assertTrue(plan.payload['allow_restyle'])
        self.assertFalse(plan.payload['allow_fallback'])
        job = self.env[PREFIX + 'styling.plan'].search([('plan_id', '=', plan.id)])
        self.assertEqual(job.state, 'pending')
        first = self.tasks.browse(result['task_ids'][0])
        self.assertFalse(first.claim(['image.generate']))
        self.assertFalse(first.claim(['image.generate'], styling_version=1))
        claim = self.styling_worker._styling_rpc('claim', {})
        self.assertEqual(claim['kind'], 'analysis')
        self.assertEqual(len(claim['targets']), 2)
        self.assertEqual(job.state, 'analyzing')
        request = {k: claim[k] for k in ('kind', 'id', 'lease_token', 'lease_epoch')}
        with self.assertRaises(AccessError):
            self.styling_worker._styling_rpc('complete', dict(request, lease_epoch=0, result={}))
        self.styling_worker._styling_rpc('fail', request)
        self.assertEqual(job.state, 'pending')

    @staticmethod
    def styling_result(claim):
        return dict(product=dict(category='dress', scene=['date']), scenes=[
            dict(target_id=t['id'], panel=0, display='person', framing='full', focus='outfit',
                 role=1, matched=True, adult=True, clear_front=True,
                 slots=dict(model=dict(owner='person', visibility='visible', evidence=t['id'],
                                       attributes=['identity']))) for t in claim['targets']])

    def test_styling_round_trip(self):
        self._styling_round_trip('shoes')

    def test_group_identity_finding_requires_operator_acceptance(self):
        self._styling_round_trip('identity_changed')

    def _styling_round_trip(self, finding):
        from ..domain.contracts import validate_styling_context
        self.cos()
        params = self.env['ir.config_parameter'].sudo()
        params.set_param('meli_optimization.styling_analysis_enabled', '1')
        with patch.object(type(self.editor_ui), '_styling_modes', return_value=['strict', 'coordinate', 'restyle']):
            result = self.generate(self.selection(styling_mode='restyle', allow_restyle=False))
        plan = self.artifacts.browse(result['generation_plan_id'])
        tasks = self.tasks.browse(result['task_ids'])
        job = self.case._styling_job(plan)
        claim = self.styling_worker._styling_rpc('claim', {})
        lease = {k: claim[k] for k in ('kind', 'id', 'lease_token', 'lease_epoch')}
        self.styling_worker._styling_rpc('heartbeat', lease)
        self.styling_worker._styling_rpc('complete', dict(lease, result=self.styling_result(claim)))
        self.assertEqual(job.state, 'anchor_pending')
        params.set_param('meli_optimization.styling_paused', '1')
        self.assertFalse(tasks[0].claim(['image.generate'], 1))
        params.set_param('meli_optimization.styling_paused', '0')
        self.assertFalse(tasks[1].claim(['image.generate'], 1))
        for i, task in enumerate(tasks):
            envelope = task.claim(['image.generate'], 1)
            context = envelope['styling_context']
            validate_styling_context(task._garment_selection(), task.payload['target_artifact_id'], context)
            self.assertEqual(context['anchor_artifact_id'], str(job.anchor_id.id) if i else None)
            task._set(dict(state='succeeded', result=self.garment_response(task, plan, 60+i)))
            job._set(dict(next_at=False))
            comparison = self.styling_worker._styling_rpc('claim', {})
        self.assertEqual(comparison['kind'], 'checking')
        self.assertEqual(comparison['look']['model_policy'], 'replace')
        items = {t['id']: 'pass' for t in comparison['targets']}
        first, second = list(items)
        items[second] = finding
        self.styling_worker._styling_rpc('complete', dict(comparison, result=dict(items=items)))
        slots = [dict(artifact_id=r['id'], digest=r['digest']) for r in comparison['targets']]
        with self.assertRaises(ValidationError):
            self.case._check_styling_approval(plan, slots)
        summary = self.case._styling_summary(plan)
        self.editor_ui.workbench_styling_review(self.case.id, plan.id, summary['digest'], second, 'other' if finding == 'identity_changed' else 'shoes')
        self.assertEqual(job.accepted[second]['actor'], self.editor.id)
        self.assertEqual(job.group_report['items'][second], finding)
        self.case._check_styling_approval(plan, slots)
        images = [t.result['image'] for t in tasks]
        payload = dict(styling_digest=self.case._styling_summary(plan)['digest'], generation_plan_id=plan.id,
                       desired_value=images, quality_resolutions=['passed', 'passed'])
        self.case._check_styling_publication(payload, images[::-1])
        with self.assertRaises(ValidationError):
            self.case._check_styling_publication(payload, images[1:])
        with self.assertRaises(ValidationError):
            self.case._check_styling_approval(plan, slots[1:])
        digest = self.case._styling_summary(plan)['digest']
        self.editor_ui.workbench_styling_recheck(self.case.id, plan.id, digest, [second])
        if finding == 'identity_changed':
            with self.assertRaises(ValidationError):
                self.case._check_styling_approval(plan, slots[1:])
            summary = self.case._styling_summary(plan)
            self.editor_ui.workbench_styling_review(self.case.id, plan.id, summary['digest'], second)
        self.case._check_styling_approval(plan, slots[1:])
        with self.assertRaises(ValidationError):
            self.case._check_styling_approval(plan, slots)

    def test_styling_anchor_failure_does_not_release_more_people(self):
        self.cos()
        with patch.object(type(self.editor_ui), '_styling_modes', return_value=['strict', 'coordinate', 'restyle']):
            result = self.generate(self.selection(styling_mode='restyle'))
        plan = self.artifacts.browse(result['generation_plan_id'])
        tasks = self.tasks.browse(result['task_ids'])
        claim = self.styling_worker._styling_rpc('claim', {})
        self.styling_worker._styling_rpc('complete', dict(claim, result=self.styling_result(claim)))
        tasks[0]._set(dict(state='failed'))
        self.assertFalse(self.styling_worker._styling_rpc('claim', {}))
        summary = self.case._styling_summary(plan)
        self.assertEqual(summary['diagnostic'], 'anchor_failed')
        self.assertFalse(tasks[1].claim(['image.generate'], 1))
        self.editor_ui.workbench_styling_abandon(self.case.id, plan.id, summary['digest'])
        self.assertEqual(tasks[1].state, 'cancelled')
        with self.assertRaises(ValidationError):
            self.case._check_styling_approval(plan, [])

    def test_styling_gallery_cron(self):
        self.cos()
        self.library._set(dict(gallery_state='complete'))
        evidence = self.env[PREFIX + 'styling.evidence'].sudo()
        self.assertEqual(evidence._cron_styling_backfill(), 0)
        self.env['ir.config_parameter'].sudo().set_param('meli_optimization.styling_analysis_enabled', '1')
        self.assertEqual(evidence._cron_styling_backfill(), 0)
        config = self.env['ir.config_parameter'].sudo()
        config.set_param('meli_optimization.styling_analysis_company_ids', str(self.company.id))
        self.assertGreater(evidence._cron_styling_backfill(), 0)
        self.assertEqual(evidence._cron_styling_backfill(), 0)
        config.set_param('meli_optimization.styling_daily_limit', '0')
        self.assertFalse(self.styling_worker._styling_rpc('claim', {}))
        config.set_param('meli_optimization.styling_daily_limit', '1')
        claim = self.styling_worker._styling_rpc('claim', {})
        self.assertEqual(claim['kind'], 'evidence')
        self.assertEqual(evidence._coverage()['consumed'], 1)
        self.assertFalse(self.env[PREFIX + 'styling.budget']._reserve(fields.Date.today()))
        self.styling_worker._styling_rpc('complete', dict(claim, result=self.styling_result(claim)))
        self.assertEqual(evidence.browse(claim['id']).state, 'ready')
        self.assertEqual(evidence._coverage()['ready'], 1)

    def test_two_plus_three_for_four(self):
        version = self.collect([3, 4, 5])
        self.cos()
        selection = self.selection(version, indices=[3, 1, 0, 2], anchor_ref=f'garment:{version.line_ids[1].id}')
        result = self.generate(selection)
        self.assertEqual(result, self.generate(selection))
        self.assertEqual(result['target_count'], 4)
        self.assertEqual(len(set(result['task_ids'])), 4)
        tasks = self.tasks.browse(result['task_ids'])
        plan = self.artifacts.browse(result['generation_plan_id'])
        p = plan.payload
        self.assertEqual(plan.digest, bounded(p))
        self.assertEqual((p['selection_version'], p['actor_id'], p['target_color']), (2, self.editor.id, None))
        self.assertEqual(p['color_policy'], 'reference-v2')
        frozen = p['source_artifact_ids']
        self.assertEqual(len(frozen), 5)
        self.assertEqual(frozen[:2], list(map(str, self.originals)))
        self.assertEqual(p['anchor_artifact_id'], frozen[3])
        self.assertTrue(set(frozen).isdisjoint(map(str, version.line_ids.artifact_id.ids)))
        inputs = self.artifacts.browse(list(map(int, frozen)))
        self.assertTrue(all(a.case_id == self.case and a.data for a in inputs))
        self.assertEqual([row['artifact_id'] for row in p['source_manifest']], frozen)
        self.assertEqual([row['digest'] for row in p['source_manifest']], inputs.mapped('digest'))
        self.assertEqual([row['order'] for row in p['source_manifest']], list(range(5)))
        self.assertEqual([row['origins'][0]['line_id'] for row in p['source_manifest'][2:]], version.line_ids.ids)
        self.assertEqual([t.payload['target_artifact_id'] for t in tasks], p['target_artifact_ids'])
        for task, index in zip(tasks, selection['indices']):
            self.assertEqual(task.payload['source_artifact_ids'], frozen)
            self.assertEqual(task.payload['generation_plan_id'], str(plan.id))
            ref = task.payload['target_artifact_id']
            target = self.artifacts.browse(int(ref))
            self.assertEqual(target.library_origin_id, self.library)
            self.assertEqual(target.digest, self.library.payload['images'][index]['sha256'])
            self.assertEqual(p['target_digests'][ref], target.digest)
        self.env.cr.execute('SELECT count(*) FROM mercado_cos_queue WHERE artifact_id = ANY(%s)',
                            [inputs.ids + list(map(int, p['target_artifact_ids']))])
        self.assertEqual(self.env.cr.fetchone(), (7,))

    def test_repeat_after_edit(self):
        version = self.collect([5])
        selection = self.selection(version, snapshot_ids=[], indices=[1])
        self.cos()
        first = self.generate(selection)
        self.editor_ui.workbench_garment_remove(version.garment_id.id, version.id, version.line_ids.ids)
        before = self.counts()
        self.assertEqual(first, self.generate(selection))
        with self.assertRaises(ValidationError):
            self.generate(selection, str(uuid.uuid4()))
        with self.assertRaises(ValidationError):
            self.generate(dict(selection, indices=[2]))
        self.assertEqual(self.counts(), before)
        task = self.tasks.browse(first['task_ids'])
        self.assertTrue(self.artifacts.browse(int(task.payload['source_artifact_ids'][0])).data)
        self.env['ir.config_parameter'].set_param('garment.enabled', '0')
        claim = task.claim(['image.generate'])
        task.checkpoint(claim['lease_token'], claim['lease_epoch'], 'initial', dict(request_id='unknown', state='unknown'))
        task.wait(claim['lease_token'], claim['lease_epoch'], 'wait', dict(code='image_result_unknown', message='unknown'))
        self.assertEqual(task.with_user(self.editor).retry_unknown_task()['task_id'], task.id)
        self.assertEqual(self.counts(), before)

    def test_manual_same_color_and_duplicate_anchor(self):
        garment = self.collect([3]).garment_id
        self.ui._garment_apply(self.identity, 'upload', [self.manual(garment, 1, 1)], self.editor.id)
        version = garment.current_version_id
        self.assertFalse(self.preview(version)['blockers'])
        self.cos()
        auto = self.generate(self.selection(version, indices=[2]), str(uuid.uuid4()))
        self.assertIsNone(self.artifacts.browse(auto['generation_plan_id']).payload['anchor_artifact_id'])
        alias = f'garment:{version.line_ids[-1].id}'
        result = self.generate(self.selection(version, anchor_ref=alias))
        p = self.artifacts.browse(result['generation_plan_id']).payload
        self.assertEqual(len(p['source_artifact_ids']), 3)
        self.assertEqual(p['anchor_artifact_id'], str(self.originals[0]))
        self.assertIn(alias, p['source_manifest'][0]['aliases'])
        self.assertEqual(len(p['source_manifest'][0]['origins']), 2)

    def test_reject_forged_inputs(self):
        old = self.collect([3])
        version = self.collect([1, 4])
        selection = self.selection(version)
        with self.assertRaises(AccessError):
            self.generate(selection)
        self.cos()
        before = self.counts()
        with self.assertRaises(AccessError):
            self.ui.with_user(self.reader).workbench_garment_generate(selection, self.key)
        with self.assertRaises(ValidationError):
            self.generate(selection, 'invalid')
        for values in [dict(snapshot_ids=[], garment=None), dict(expected_revision=42),
                       dict(snapshot_id=self.library.snapshot_id.id), dict(indices=[]),
                       dict(garment=dict(selection['garment'], line_ids=old.line_ids.ids)),
                       dict(generation_plan_id='42')]:
            with self.subTest(values=values), self.assertRaises(ValidationError):
                self.generate(dict(selection, **values))
        self.library._set(dict(collection_archived=True))
        with self.assertRaises(ValidationError):
            self.generate(selection)
        self.library._set(dict(collection_archived=False))
        # The duplicate alias must still have valid bytes even though the original wins.
        version.line_ids[0].artifact_id._set(dict(data=version.line_ids[1].artifact_id.data))
        with self.assertRaises(ValidationError):
            self.generate(selection)
        self.assertEqual(self.counts(), before)

    def test_no_half_batch(self):
        self.cos()
        before = self.counts()
        target = self.artifacts.browse(int(self.library.payload['images'][0]['artifact_id']))
        target._set(dict(digest='0' * 64))
        with self.assertRaises(ValidationError):
            self.generate(self.selection())
        target._set(dict(digest=self.library.payload['images'][0]['sha256']))
        original = type(self.tasks).create

        def fail_after_create(records, values):
            original(records, values)
            raise ValidationError('injected')

        with patch.object(type(self.tasks), 'create', fail_after_create), self.assertRaisesRegex(ValidationError, 'injected'):
            self.generate(self.selection())
        self.assertEqual(self.counts(), before)
        self.env.cr.execute('SELECT count(*) FROM mercado_cos_queue')
        self.assertEqual(self.env.cr.fetchone(), (0,))

    def test_reject_forged_tasks_and_results(self):
        version = self.collect([3])
        self.cos()
        result = self.generate(self.selection(version))
        task = self.tasks.browse(result['task_ids'][0])
        request = self.env[PREFIX + 'garment.request'].search([('plan_id', '=', result['generation_plan_id'])])
        self.assertEqual(request.response, result)
        with self.assertRaises(AccessError):
            request.with_user(self.editor).create({})
        plan = request.plan_id.payload
        copy_id = plan['source_artifact_ids'][-1]
        copy = self.artifacts.browse(int(copy_id))
        legacy = {k: plan[k] for k in ('case_id', 'snapshot_id', 'operation', 'source_artifact_ids', 'target_artifact_ids')}
        original = str(self.originals[0])
        forged = [task.payload, dict(task.payload, source_artifact_ids=[copy_id]),
                  dict(task.payload, target_artifact_id=copy_id)]
        for p in (plan, dict(legacy, target_artifact_ids=[original]),
                  dict(legacy, source_artifact_ids=[original], target_artifact_ids=[copy_id])):
            other = self.artifacts.create(dict(case_id=self.case.id, payload=p, digest=bounded(p)))
            forged.append(dict(task.payload, generation_plan_id=str(other.id),
                               source_artifact_ids=p['source_artifact_ids'], target_artifact_id=p['target_artifact_ids'][0]))
        for payload in forged:
            with self.assertRaises(ValidationError):
                self.editor_ui.workbench_task(self.case.id, 'image.generate', payload)
            with self.assertRaises(ValidationError):
                self.tasks.with_user(self.editor).with_context(default_payload=payload, _garment_guard=True).create(
                    dict(case_id=self.case.id, snapshot_id=self.snap.id, task_type='image.generate'))
        claim = task.claim(['image.generate'])
        response = dict(schema_version='1', request_id='fixture',
                        evidence=[dict(id='e', source='fixture', observed_at='2026-11-15T00:00:00Z')],
                        image=dict(image_id='candidate', order=0, role='front', artifact_id=copy_id, sha256=copy.digest,
                                   mime_type=copy.mime_type, width=24, height=24, source='fixture', evidence_ids=['e']),
                        visual_qc=dict(status='passed', candidate_sha256=copy.digest, report=dict(decision='accept')))
        with self.assertRaises(ValidationError):
            task.complete(claim['lease_token'], claim['lease_epoch'], 'copy-result', response)
        # An original can also be the canonical reference after deduplication.
        original = self.artifacts.browse(self.originals[0])
        reused = dict(response, image=dict(response['image'], artifact_id=str(original.id), sha256=original.digest),
                      visual_qc=dict(response['visual_qc'], candidate_sha256=original.digest))
        with self.assertRaises(ValidationError):
            task.complete(claim['lease_token'], claim['lease_epoch'], 'original-result', reused)
        task._set(dict(state='succeeded', result=response))
        with self.assertRaises(ValidationError):
            self.editor_ui.workbench_image_plan_propose(self.case.id, request.plan_id.id, task.ids)

    def _garment_review_fixture(self):
        self.cos()
        result = self.generate(self.selection(indices=[0]))
        task = self.tasks.browse(result['task_ids'])
        plan = self.artifacts.browse(result['generation_plan_id'])
        claim = task.claim(['image.generate'])
        token, epoch = claim['lease_token'], claim['lease_epoch']
        response = self.garment_response(task, plan, 22)
        return task, token, epoch, plan, response

    def test_original_chart_in_plan_is_ordered_optional_and_bound_to_evidence(self):
        task, token, epoch, plan, response = self._garment_review_fixture()
        task.complete(token, epoch, 'ok', response)
        first, second = task.payload['source_artifact_ids']
        original = self.artifacts.browse(int(second))
        before = self.counts()
        propose = self.editor_ui.workbench_image_plan_propose
        args = (self.case.id, plan.id, task.ids)
        proposal = propose(*args)
        payload = proposal['payload']
        self.assertEqual(payload['task_ids'], task.ids)
        self.assertEqual(payload['quality_resolutions'], ['passed', 'source_chart'])
        generated, chart = payload['desired_value']
        self.assertEqual(generated, response['image'])
        self.assertEqual(chart['artifact_id'], second)
        self.assertEqual(chart['sha256'], original.digest)
        self.assertEqual(chart['mime_type'], original.mime_type)
        self.assertEqual(chart['role'], 'size_chart')
        self.assertEqual(before, self.counts())
        slot = dict(index=0, task_id=task.id, artifact_id=second)
        moved = propose(*args, [slot])
        self.assertEqual(moved['payload']['desired_value'], [chart, generated])
        self.assertEqual(propose(*args, [])['payload']['desired_value'], [generated])
        for slots in ([dict(slot, artifact_id=first)], [dict(slot, artifact_id=task.payload['target_artifact_id'])],
                      [dict(slot, task_id=task.id + 10000)], [dict(slot, index=-1)], [slot, dict(slot, index=1)]):
            with self.subTest(slots=slots), self.assertRaises(ValidationError):
                propose(*args, slots)
        for bad in (dict(chart, sha256='0' * 64), dict(chart, artifact_id=first), generated):
            with self.assertRaises(ValidationError):
                self.case._validate_image_plan_proposal(dict(payload, desired_value=[generated, bad]))
        self.editor_ui.workbench_confirm(self.case.id, moved['id'], moved['digest'])
        # Exercise real upload preparation and preview ordering without a platform call.
        body, _ = self.editor_ui._image_publish_prepare_image(self.case, chart)
        self.assertIn(base64.b64decode(original.data), body)
        shop = SimpleNamespace(id=1, name='Test', company_id=self.company, site='MLM', seller_id='11',
                               marketplace_seller_id='22', logistic_type='remote')
        target = dict(model='traditional', parent_id=None, picture_ids=['pic'], picture_limit=12)
        with (patch.object(type(self.editor_ui), '_gallery_shop', return_value=shop),
              patch.object(type(self.editor_ui), '_variant_read_product', return_value={}),
              patch.object(image_publish, 'publishable_variants', return_value=['31']),
              patch.object(image_publish, 'collect_preflight', return_value=target)):
            preview = self.editor_ui.workbench_image_publish_preview(self.case.id, moved['id'], moved['digest'])
        self.assertEqual(preview['desired_value'], [chart, generated])

    def _overnight_review(self):
        task, token, epoch, plan, response = self._garment_review_fixture()
        image = response['image']
        report = response['visual_qc']['report']
        report['skill_report'].update(decision='reject', primary_defect='garment_details')
        report['checks'][2].update(status='failed', evidence='extra pocket')
        task.checkpoint(token, epoch, 'intent', dict(request_id='fixture', state='unknown'))
        candidate = dict(candidate_artifact_id=int(image['artifact_id']), candidate_sha256=image['sha256'],
                         candidate_attempt_id='a'*32, candidate_attempt_number=1)
        task.host_progress(token, epoch, 'fixture', 'review_required', review_seq=1,
                           review_kind='best_of_budget', **candidate)
        task.host_review_evidence(token, epoch, dict(request_id='fixture', review_seq=1, report=report, **candidate))
        task._set(dict(lease_expires_at=fields.Datetime.now() - timedelta(days=1)))
        self.env.invalidate_all()
        return task, token, epoch, plan, image, report

    def test_overnight_accept_saved_candidate_without_host(self):
        task, token, epoch, plan, image, report = self._overnight_review()
        decide = self.editor_ui.workbench_image_review_decide
        args = (self.case.id, task.id, 'manual_accept', 1, image['sha256'], bounded(report), '', 'f'*32)
        with self.assertRaises(ValidationError):
            decide(*args[:4], '0'*64, *args[5:])
        receipt = decide(*args)
        self.assertEqual(decide(*args), receipt)
        self.assertEqual(task.state, 'succeeded')
        self.assertFalse(task.lease_token)
        self.assertEqual(task.request_ids.state, 'succeeded')
        with self.assertRaises(ValidationError):
            task.heartbeat(token, epoch)
        self.assertEqual(task.result['image']['artifact_id'], image['artifact_id'])
        self.assertEqual(task.result['image']['sha256'], image['sha256'])
        self.assertEqual(task.result['visual_qc'], dict(status='manual_accepted',
            decision_event_id=receipt['event_id'], candidate_sha256=image['sha256'], report=report))
        self.editor_ui.workbench_image_plan_propose(self.case.id, plan.id, task.ids)

    def test_overnight_regenerate_requeues_original_slot_once(self):
        task, token, epoch, plan, image, report = self._overnight_review()
        decide = self.editor_ui.workbench_image_review_decide
        args = (self.case.id, task.id, 'regenerate', 1, image['sha256'], bounded(report), '', 'd'*32)
        receipt = decide(*args)
        self.assertEqual(task.state, 'queued')
        self.assertFalse(task.status_detail)
        self.assertTrue(task.request_ids.retry_superseded)
        claim = task.claim(['image.generate'])
        self.assertEqual(claim['lease_epoch'], epoch + 1)
        with self.assertRaises(ValidationError):
            task.heartbeat(token, epoch)
        self.assertEqual(decide(*args), receipt)
        self.assertEqual(task.state, 'running')
        with self.assertRaises(ValidationError):
            decide(*args[:-1], 'c'*32)

    def test_live_review_after_sync_uses_original_candidate(self):
        task, token, epoch, plan, image, report = self._overnight_review()
        task._set(dict(lease_expires_at=fields.Datetime.now() + timedelta(minutes=2)))
        self.snapshot(title='updated')
        receipt = self.editor_ui.workbench_image_review_decide(
            self.case.id, task.id, 'manual_accept', 1, image['sha256'], bounded(report), '', 'b'*32)
        self.assertEqual(task.status_detail['code'], 'image_decision_requested')
        self.assertEqual(task.status_detail['decision']['snapshot_id'], task.snapshot_id.id)
        self.assertEqual(task.status_detail['decision_event_id'], receipt['event_id'])

    def test_regenerate_after_sync_uses_original_inputs(self):
        task, token, epoch, plan, image, report = self._overnight_review()
        original = task.snapshot_id
        self.snapshot(title='updated')
        receipt = self.editor_ui.workbench_image_review_decide(
            self.case.id, task.id, 'regenerate', 1, image['sha256'], bounded(report), '', 'a'*32)
        self.assertEqual(receipt['state'], 'queued')
        claim = task.claim(['image.generate'])
        self.assertEqual(claim['snapshot_id'], original.id)
        self.assertEqual(claim['payload']['generation_plan_id'], str(plan.id))
        self.assertEqual(claim['lease_epoch'], epoch + 1)

    def test_overnight_review_retains_original_evidence_after_sync(self):
        task, token, epoch, plan, image, report = self._overnight_review()
        decide = self.editor_ui.workbench_image_review_decide
        args = (self.case.id, task.id, 'manual_accept', 1, image['sha256'], bounded(report), '', 'e'*32)
        with self.assertRaises(ValidationError):
            self.editor_ui.workbench_regenerate_expired_image(self.case.id, task.id, epoch)
        original = task.status_detail
        task._set(dict(status_detail=dict(original, review_evidence_event_id=False)))
        with self.assertRaises(ValidationError):
            decide(*args)
        task._set(dict(status_detail=original))
        task.request_ids._set(dict(retry_superseded=True))
        with self.assertRaises(ValidationError):
            decide(*args)
        task.request_ids._set(dict(retry_superseded=False))
        original_snapshot = task.snapshot_id
        self.snapshot(title='updated')
        receipt = decide(*args)
        self.assertEqual(receipt['state'], 'succeeded')
        self.assertEqual(task.snapshot_id, original_snapshot)
        task._validate_manual_review_decision(task.result)
        task._validate_manual_review_decision(task.result, snapshot=original_snapshot)
        with self.assertRaises(ValidationError):
            task._validate_manual_review_decision(task.result, snapshot=self.snap)
        self.assertEqual(task.result['image']['sha256'], image['sha256'])

    def test_length_mismatch_can_be_accepted_only_with_recorded_decision(self):
        task, token, epoch, plan, response = self._garment_review_fixture()
        image = response['image']
        qc = response['visual_qc']
        report = qc['report']
        report.update(length_status='failed',
                      length_checks={'dress': dict(hem='floor', match=False, evidence='covers shoes')})
        report['skill_report'].update(decision='reject', critical_defects=['wrong_length'], primary_defect='wrong_length')
        next(c for c in report['checks'] if c['name'] == 'garment_construction')['status'] = 'failed'
        with self.assertRaises(ValidationError):
            task._check_garment_result(response)
        task.checkpoint(token, epoch, 'intent', dict(request_id='fixture', state='unknown'))
        task.host_progress(token, epoch, 'fixture', 'review_required', review_seq=1)
        task.host_review_evidence(token, epoch, dict(request_id='fixture', review_seq=1,
            candidate_artifact_id=int(image['artifact_id']), candidate_sha256=image['sha256'],
            candidate_attempt_id='a'*32, candidate_attempt_number=1, report=report))
        receipt = self.editor_ui.workbench_image_review_decide(self.case.id, task.id, 'manual_accept', 1,
                                                               image['sha256'], bounded(report), '', 'd'*32)
        qc.update(status='manual_accepted', decision_event_id=receipt['event_id'])
        task.host_progress(token, epoch, 'fixture', 'resumed', 'd'*32, 1)
        task.checkpoint(token, epoch, 'finished', dict(request_id='fixture', state='succeeded'))
        task.complete(token, epoch, 'complete', response)
        self.assertEqual(task.result['visual_qc']['report']['length_status'], 'failed')
        self.editor_ui.workbench_image_plan_propose(self.case.id, plan.id, task.ids)

    def test_wrong_color_cannot_be_cleared_by_resuming_review(self):
        task, token, epoch, plan, response = self._garment_review_fixture()
        image = response['image']
        report = response['visual_qc']['report']
        wrong = dict(report, skill_report=dict(report['skill_report'], decision='reject',
                                               critical_defects=['wrong_color'], primary_defect='wrong_color'),
                     checks=[dict(c, status='failed', observed_color='white') if c['name'] == 'color_material' else c
                             for c in report['checks']])
        task.checkpoint(token, epoch, 'intent', dict(request_id='fixture', state='unknown'))
        task.host_progress(token, epoch, 'fixture', 'review_required', review_seq=1)
        task.host_review_evidence(token, epoch, dict(request_id='fixture', review_seq=1,
            candidate_artifact_id=int(image['artifact_id']), candidate_sha256=image['sha256'],
            candidate_attempt_id='a'*32, candidate_attempt_number=1, report=wrong))
        response['visual_qc']['report'] = wrong
        with self.assertRaises(ValidationError):
            task._check_garment_result(response)
        receipt = self.editor_ui.workbench_image_review_decide(self.case.id, task.id, 'manual_accept', 1,
                                                               image['sha256'], bounded(wrong), '', 'd'*32)
        task.host_progress(token, epoch, 'fixture', 'resumed', 'd'*32, 1)
        task.checkpoint(token, epoch, 'resolved', dict(request_id='fixture', state='succeeded'))
        with self.assertRaisesRegex(ValidationError, '错色'):
            task.complete(token, epoch, 'clean', dict(response, visual_qc=dict(response['visual_qc'], report=report)))
        response['visual_qc'].update(status='manual_accepted', decision_event_id=receipt['event_id'] + 1)
        with self.assertRaisesRegex(ValidationError, '人工确认记录'):
            task.complete(token, epoch, 'forged', response)
        response['visual_qc']['decision_event_id'] = receipt['event_id']
        task.complete(token, epoch, 'accepted', response)
        self.assertEqual(task.result['visual_qc']['report'], wrong)
        proposal = self.editor_ui.workbench_image_plan_propose(self.case.id, plan.id, task.ids)
        self.assertIn('manual_accepted', proposal['payload']['quality_resolutions'])

    def test_usage_tamper_and_wrong_color(self):
        task, token, epoch, plan, response = self._garment_review_fixture()
        report = response['visual_qc']['report']
        usage, binding = report['usage'], report['quality_binding']
        checks, skill = report['checks'], report['skill_report']
        first, second = task.payload['source_artifact_ids']
        target, aid, digest = task.payload['target_artifact_id'], response['image']['artifact_id'], response['image']['sha256']
        for change in [dict(length_checks={}), dict(length_status='unknown'),
                       dict(length_checks={'dress': dict(hem='floor', match=True, evidence='covers shoes')}),
                       dict(skill_report=dict(skill, primary_defect='wrong_length')),
                       dict(usage=None), dict(usage=dict(usage, digests={first: 'a'*64})),
                       dict(usage=dict(usage, excluded={})), dict(usage=dict(usage, target_color='white')),
                       dict(skill_report=dict(skill, primary_defect='wrong_color')),
                       dict(comparison_report=dict(skill, primary_defect='wrong_color')),
                       dict(comparison_report=dict(skill, candidate='candidate_2')),
                       dict(checks=[dict(c, observed_color='white') for c in checks]),
                       dict(checks=[dict(c, status='unknown') for c in checks]),
                       dict(review_image_ids=[target, second, aid]), dict(quality_binding=dict(binding, candidate_sha256='a'*64)),
                       dict(renderer='size-chart-v1', usage=None)]:
            bad = dict(response, visual_qc=dict(response['visual_qc'], report=dict(report, **change)))
            with self.subTest(change=change), self.assertRaises(ValidationError):
                task.complete(token, epoch, 'bad', bad)
        task.checkpoint(token, epoch, 'intent', dict(request_id='fixture', state='unknown'))
        task.host_progress(token, epoch, 'fixture', 'review_required', review_seq=1)
        pending = dict(report, checks=[dict(c, status='unknown') for c in checks])
        evidence = dict(request_id='fixture', review_seq=1, candidate_artifact_id=int(aid), candidate_sha256=digest,
                        candidate_attempt_id='a'*32, candidate_attempt_number=1, report=pending)
        with self.assertRaises(ValidationError):
            task.host_review_evidence(token, epoch, dict(evidence, report=dict(pending, usage={})))
        task.host_review_evidence(token, epoch, evidence)
        self.assertEqual(self.editor_ui.workbench_detail(self.case.id)['tasks'][0]['usage'], usage)
        task.checkpoint(token, epoch, 'resolved', dict(request_id='fixture', state='succeeded'))
        changed = dict(usage, excluded={second: 'altered'})
        altered = dict(report, usage=changed, quality_binding=dict(binding, input_digest=bounded(
            dict(usage=changed, plan_digest=plan.digest))))
        with self.assertRaises(ValidationError):
            task.complete(token, epoch, 'changed', dict(response, visual_qc=dict(response['visual_qc'], report=altered)))
        task.complete(token, epoch, 'ok', response)
        self.editor_ui.workbench_image_plan_propose(self.case.id, plan.id, task.ids)
        detail = self.editor_ui.workbench_detail(self.case.id)
        self.assertEqual(next(t for t in detail['tasks'] if t['id'] == task.id)['usage'], usage)
        payload = dict(schema_version='1', generation_plan_id=str(plan.id), image_artifact_id=aid)
        # Independent QC is read-only compatibility. New tasks remain disabled.
        values = dict(case_id=self.case.id, company_id=self.case.company_id.id,
                      snapshot_id=self.snap.id, task_type='image.qc', payload=payload)
        with self.assertRaises(ValidationError):
            self.tasks.create(values)
        qc = self.tasks.new(values)
        self.assertEqual(qc._envelope()['generation_usage'], usage)

    def test_old_plan_task_binding(self):
        old = self.ui.workbench_library_generate(self.case.id, self.library.id, [0], [], self.case.revision)
        task = self.tasks.browse(old['task_ids'])
        self.assertEqual(task.payload['source_artifact_ids'], list(map(str, self.originals)))
        values = dict(case_id=self.case.id, snapshot_id=self.snap.id, task_type='image.generate', payload=task.payload)
        for changes in (dict(generation_plan_id='999999999'), dict(target_artifact_id=str(self.originals[0])),
                        dict(source_artifact_ids=task.payload['source_artifact_ids'][::-1])):
            with self.assertRaises(ValidationError):
                self.tasks.create(dict(values, payload=dict(task.payload, **changes)))
        self.snapshot()
        with self.assertRaises(ValidationError):
            self.tasks.create(values)
        with self.assertRaises(ValidationError):
            self.tasks.create(dict(values, snapshot_id=self.snap.id))

    def test_source_chart_autosaves_same_slot_once(self):
        result, task, args, values = self._submit_chart(None)
        self.assertEqual(task.state, 'succeeded')
        image = task.result['image']
        self.assertEqual(image['role'], 'size_chart')
        self.assertEqual(image['source'], values['reference_id'])
        report = task.result['visual_qc']['report']
        self.assertEqual(report['columns'], {'vest_chest': ['90', '94']})
        self.assertEqual(report['mode'], 'automatic')
        counts = self.counts()
        self.assertEqual(task.skip(*args)['state'], 'succeeded')
        self.assertEqual(self.counts(), counts)
        self.editor_ui.workbench_image_plan_propose(self.case.id, result['generation_plan_id'], [task.id])

    def test_no_source_chart_omits_target(self):
        _, task, _, _ = self._submit_chart('reference_missing')
        self.assertEqual(task.state, 'skipped')
        self.assertEqual(task.status_detail['code'], 'size_chart_omitted')
        self.assertFalse(task.result)

    def _submit_chart(self, issue):
        self.cos()
        result = self.generate(self.selection(indices=[0]))
        task = self.tasks.browse(result['task_ids'])
        claim = task.claim(['image.generate'])
        token, epoch = claim['lease_token'], claim['lease_epoch']
        task.checkpoint(token, epoch, 'intent', dict(request_id='chart', state='unknown'))
        task.checkpoint(token, epoch, 'resolved', dict(request_id='chart', state='failed'))
        reference, model = task.payload['source_artifact_ids']
        values = dict(reference_id=reference, model_id=model, sizes=['S', 'M'], unit='cm',
                      measurements=dict(vest_chest=['90', '94']))
        refs = [reference, model, task.payload['target_artifact_id']]
        evidence = {k: v for k, v in task.payload.items() if k != 'schema_version'}
        evidence.update(input_hash=bounded(task.payload), snapshot_id=self.snap.id, chart_text=['Guía de tallas'],
                        size_chart_draft=dict(issue=issue, values=None if issue else values),
                        artifact_digests={ref: self.artifacts.browse(int(ref)).digest for ref in refs})
        args = (token, epoch, 'skip', dict(code='size_chart_review_required', message='尺码表',
                                           request_id='chart', evidence=evidence))
        task.skip(*args)
        return result, task, args, values

    def test_size_chart_after_gate_closes(self):
        result, task, _, values = self._submit_chart('reference_conflict')
        self.env['ir.config_parameter'].set_param('garment.enabled', '0')
        chart = self.editor_ui.with_context(default_dependency_ids=[(4, task.id)]).workbench_size_chart
        preview = chart(self.case.id, task.id, values)
        saved = chart(self.case.id, task.id, values, preview['review_digest'])
        self.assertEqual(saved, chart(self.case.id, task.id, values, preview['review_digest']))
        self.assertEqual(self.tasks.browse(saved['task_id']).payload, task.payload)
        self.assertFalse(self.tasks.browse(saved['task_id']).dependency_ids)
        self.editor_ui.workbench_image_plan_propose(self.case.id, result['generation_plan_id'], [saved['task_id']])

    @mute_logger('odoo.sql_db')
    def test_concurrent_duplicate(self):
        if self.env.cr.dbname != 'odoo_opt_test':
            self.skipTest('Requires disposable cluster')
        db = sql_db.db_connect(self.env.cr.dbname)
        with db.cursor() as setup:
            env = api.Environment(setup, SUPERUSER_ID, {})
            batch = env[PREFIX + 'batch'].create(dict(name='Generation race'))
            case, gallery = env[PREFIX + 'case'].create([dict(name=n, batch_id=batch.id) for n in ('A', 'B')])
            source = self.pair(case, 1)
            target = self.pair(gallery, 2)
            snap = env[PREFIX + 'snapshot'].create(dict(case_id=case.id, payload=dict(
                attributes=[dict(id='COLOR', value_name='Black')], source_image_artifact_ids=[str(source['artifact_id'])])))
            gallery_snap = env[PREFIX + 'snapshot'].create(dict(case_id=gallery.id, payload={}))
            payload = dict(images=[dict(artifact_id=str(target['artifact_id']), sha256=target['digest'],
                                        mime_type='image/png', width=24, height=24)])
            library = env[PREFIX + 'library']._append(dict(case_id=gallery.id, company_id=1, snapshot_id=gallery_snap.id,
                payload=payload, result_hash=bounded(payload), name='Race', site_id='MLM'))
            selection = dict(case_id=case.id, snapshot_id=snap.id, expected_revision=case.revision,
                             snapshot_ids=[source['artifact_id']], garment=None, anchor_ref=None,
                             library_id=library.id, indices=[0])
            setup.commit()
        self.addCleanup(self.cleanup_race, db, batch.id, [case.id, gallery.id])
        barrier = Barrier(2)

        def submit(ui):
            cr = ui.env.cr
            cr.execute("SET LOCAL lock_timeout='5s'")
            cr.execute('SELECT 1')
            barrier.wait(timeout=5)
            try:
                receipt = ui.workbench_garment_generate(selection, self.key)
                cr.commit()
                return receipt
            except ConcurrencyError:
                cr.rollback()

        # Independent committed fixtures use database media. The gate and COS are exercised above.
        with patch.object(type(self.ui), '_garment_access'):
            with db.cursor() as first, db.cursor() as second:
                writers = [api.Environment(cr, SUPERUSER_ID, {})[PREFIX + 'case'] for cr in (first, second)]
                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(submit, writers))
            self.assertEqual(results.count(None), 1)
            with db.cursor() as retry:
                env = api.Environment(retry, SUPERUSER_ID, {})
                winner = next(filter(None, results))
                self.assertEqual(env[PREFIX + 'case'].workbench_garment_generate(selection, self.key), winner)
                self.assertEqual(env[PREFIX + 'task'].search([('case_id', '=', case.id)]).ids, winner['task_ids'])

    @staticmethod
    def cleanup_race(db, batch_id, cases):
        with db.cursor() as cr:
            for table in ('patrol_usage', 'garment_request', 'task', 'artifact', 'library', 'snapshot'):
                cr.execute(f'DELETE FROM meli_optimization_{table} WHERE case_id=ANY(%s)', [cases])
            cr.execute('DELETE FROM meli_optimization_case WHERE id=ANY(%s)', [cases])
            cr.execute('DELETE FROM meli_optimization_batch WHERE id=%s', [batch_id])
            cr.commit()
