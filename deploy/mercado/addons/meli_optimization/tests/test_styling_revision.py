from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from ..domain.contracts import STYLING_CHECKS, STYLING_USAGE
from ..models.optimization import PREFIX, bounded
from ..models.patrol_usage import USAGE
from .test_patrol_review import PatrolReviewCase
from .test_patrol_schedule import key


@tagged('post_install', '-at_install')
class TestStylingRevision(PatrolReviewCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(type(self.api), '_styling_modes',
                                       return_value=['strict', 'coordinate', 'restyle'], create=True))

    def advance(self, line):
        claim = self.ui._patrol_claim('scan', line.next_retry_at or fields.Datetime.now())
        self.assertEqual(claim[:2], ('line', line.id))
        result = self.ui._patrol_advance(*claim)
        self.env.invalidate_all()
        return result

    def restyle(self, line, mode='coordinate'):
        review = self.api.workbench_patrol_review(line.id)
        args = (line.id, review['plan_id'], line.revision, review['digest'], mode, key())
        receipt = self.api.workbench_patrol_restyle(*args)
        self.assertEqual(self.api.workbench_patrol_restyle(*args), receipt)
        self.assertEqual(receipt['state'], 'preparing')
        self.assertEqual(line.redo_checkpoint['kind'], 'restyle')
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_approve(line.id, review['digest'], False, review['revision'], key())
        self.advance(line)
        self.advance(line)

    def test_patrol_generation_legacy_fallback_hash(self):
        line, usage = self.reserve()
        run = line.run_id
        criteria = dict(run.criteria, styling_mode='restyle', allow_restyle=False)
        criteria.pop('allow_fallback', None)
        run._set(dict(criteria=criteria))
        result = self.api._patrol_generate_step(line)
        self.assertFalse(usage.plan_id.payload['allow_fallback'])
        expected = dict(line_id=line.id, attempt=line.attempt, case_id=line.case_id.id,
                        snapshot_id=line.snapshot_id.id, expected_revision=line.decision['expected_revision'],
                        reference=usage.reference, allocation=line.decision['allocation'],
                        styling_mode='restyle', allow_restyle=False)
        request = self.env[PREFIX + 'garment.request'].search([('request_key', '=', usage.request_key)])
        self.assertEqual(request.request_hash, bounded(expected))
        self.assertEqual(result, self.api._patrol_generate_step(line))
        run._set(dict(criteria=dict(criteria, allow_fallback=True)))
        with self.assertRaises(ValidationError):
            self.api._patrol_generate_step(line)

    def test_patrol_restyle_explicit_fallback(self):
        line, original = self.generated()
        review = self.api.workbench_patrol_review(line.id)
        args = (line.id, original.plan_id.id, line.revision, review['digest'], 'restyle', key())
        receipt = self.api.workbench_patrol_restyle(*args, allow_fallback=True)
        self.assertEqual(receipt, self.api.workbench_patrol_restyle(*args, allow_fallback=True))
        for flag in (False, 1):
            with self.assertRaises(ValidationError):
                self.api.workbench_patrol_restyle(*args, allow_fallback=flag)
        for _ in range(3):
            self.advance(line)
        usage = self.api._patrol_current_usage(line)
        self.assertTrue(usage.plan_id.payload['allow_fallback'])
        self.assertFalse(usage.plan_id.payload['allow_restyle'])

    def test_restyle_preserves_originals_and_recovers_after_failure(self):
        line, original = self.generated()
        old = self.api.workbench_patrol_review(line.id)
        self.api.workbench_patrol_save_draft(line.id, old['slots'][1:3], old['digest'], line.revision, key())
        draft = self.api.workbench_patrol_review(line.id)
        self.assertEqual(draft['excluded_indices'], [0, 3])
        self.restyle(line)
        usage = self.api._patrol_current_usage(line)
        self.assertEqual(usage.restyle_of_usage_id, original)
        self.assertEqual(usage.attempt, 2)
        self.assertEqual(usage.state, 'reserved')
        self.assertEqual(self.api._patrol_counts(line.run_id)['current'][usage.group_key], 1)
        for field in ('reference', 'indices', 'digests', 'group_key', 'variant_key', 'variant_identity'):
            self.assertEqual(usage[field], original[field])
        self.assertNotEqual(usage.request_key, original.request_key)
        self.advance(line)
        self.assertNotEqual(usage.plan_id, original.plan_id)
        payload = usage.plan_id.payload
        self.assertEqual(payload['styling_mode'], 'coordinate')
        self.assertFalse(payload['allow_restyle'])
        self.assertFalse(payload['allow_fallback'])
        self.assertEqual(len(usage.task_ids), len(original.task_ids))
        self.assertEqual([s['digest'] for s in payload['source_manifest']],
                         [s['digest'] for s in original.plan_id.payload['source_manifest']])
        self.tasks.browse(usage.task_ids)._set(dict(state='failed'))
        self.advance(line)
        self.assertEqual(self.api._patrol_current_usage(line), original)
        restored = self.api.workbench_patrol_review(line.id)
        self.assertEqual(restored['slots'], draft['slots'])
        self.assertNotEqual(restored['digest'], draft['digest'])
        self.assertEqual(restored['versions'][1]['state'], 'failed')
        self.restyle(line, 'restyle')
        self.assertEqual(line.attempt, 3)
        self.send.assert_not_called()

    def test_restyle_requires_current_unapproved_terminal_plan(self):
        line, usage = self.generated()
        review = self.api.workbench_patrol_review(line.id)
        def submit(plan_id=usage.plan_id.id, mode='restyle', digest=review['digest']):
            return self.api.workbench_patrol_restyle(line.id, plan_id, line.revision, digest, mode, key())
        for kwargs in (dict(mode='strict'), dict(mode='invalid'), dict(digest='stale'), dict(plan_id=1 + usage.plan_id.id)):
            with self.assertRaises(ValidationError):
                submit(**kwargs)
        with self.assertRaises(AccessError):
            self.ui.workbench_patrol_restyle(line.id, usage.plan_id.id, line.revision, review['digest'], 'restyle', key())
        unknown = self.env[PREFIX + 'external.request']._append(dict(
            company_id=self.company.id, task_id=usage.task_ids[0], request_id='unknown', state='unknown'))
        with self.assertRaises(ValidationError):
            submit()
        unknown._set(dict(state='failed'))
        self.api.workbench_patrol_approve(line.id, review['digest'], False, line.revision, key())
        with self.assertRaises(ValidationError):
            submit()

    def test_eligibility_lost_never_allocates(self):
        line, original = self.generated()
        self.platform.return_value[0]['variations'][0]['available_quantity'] = 1
        self.restyle(line)
        self.assertEqual(line.state, 'missed')
        self.assertEqual(self.env[USAGE].search([('line_id', '=', line.id)]), original)
        self.send.assert_not_called()

    def test_all_six_directions_and_whole_version_selection(self):
        line, original = self.generated()
        # This fixture supplies the completed worker results. It exercises actual
        # reservation, task creation, version selection and manifest reconstruction.
        self.enterContext(patch.object(type(self.api), '_require_passed_image_qc'))
        for attempt, mode in enumerate(('coordinate', 'restyle', 'strict', 'restyle', 'coordinate', 'strict'), 2):
            self.restyle(line, mode)
            self.assertEqual(line.state, 'reserved', line.decision.get('redo'))
            self.advance(line)
            usage = self.api._patrol_current_usage(line)
            self.assertEqual(line.attempt, attempt)
            self.assertEqual(line.state, 'generating', line.decision.get('generation_error'))
            self.assertEqual(usage.plan_id.payload['styling_mode'], mode)
            self.assertFalse(usage.plan_id.payload['allow_restyle'])
            self.assertEqual(usage.reference, original.reference)
            self.assertEqual(usage.indices, original.indices)
            self.assertEqual(usage.digests, original.digests)
            self.assertEqual(usage.variant_identity, original.variant_identity)
            self.assertEqual(usage.plan_id.payload['target_color'], original.plan_id.payload['target_color'])
            for index, task in enumerate(self.tasks.browse(usage.task_ids)):
                result = self.garment_response(task, usage.plan_id, 110 + attempt * 5 + index)
                usage_rows = result['visual_qc']['report']['usage']
                usage_rows['excluded'] = {ref: 'duplicate' for ref in usage_rows['excluded']}
                task._set(dict(state='succeeded', result=result))
            if mode != 'strict':
                self.api._styling_job(usage.plan_id)._set(dict(state='reviewed'))
            self.advance(line)
            self.assertEqual(line.state, 'review')
            if attempt == 2:
                self.select(line, original)
                self.select(line, usage)
        self.assertEqual(self.api._patrol_counts(line.run_id)['current'][original.group_key], 1)
        self.select(line, original)
        restored = self.api.workbench_patrol_review(line.id)
        self.assertEqual(len(restored['versions']), 7)
        self.assertTrue(all(s['task_id'] in original.task_ids for s in restored['slots']))
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_save_draft(line.id, restored['versions'][-1]['slots'],
                                                 restored['digest'], line.revision, key())
        self.restyle(line)
        self.assertEqual(line.attempt, 8)
        self.send.assert_not_called()

    def select(self, line, usage):
        current = self.api.workbench_patrol_review(line.id)
        args = (current['root_plan_id'], usage.plan_id.id, line.revision, current['digest'], key())
        receipt = self.api.workbench_select_styling_version(*args)
        self.assertEqual(receipt, self.api.workbench_select_styling_version(*args))
        self.assertEqual(line.attempt, usage.attempt)
        self.assertEqual(line.manifest['plan_id'], usage.plan_id.id)
        self.assertEqual(receipt['digest'], self.api.workbench_patrol_review(line.id)['digest'])
        self.assertFalse(line.confirmation_id)

    def test_revoked_authorization_during_recheck_never_reserves(self):
        line, original = self.generated()
        review = self.api.workbench_patrol_review(line.id)
        self.api.workbench_patrol_restyle(line.id, original.plan_id.id, line.revision, review['digest'], 'restyle', key())
        self.editor.active = False
        for _ in range(3):
            with patch.object(fields.Datetime, 'now', return_value=line.next_retry_at or fields.Datetime.now()):
                self.advance(line)
        self.assertEqual(line.state, 'check')
        self.assertEqual(line.reasons, ['authorization_or_identity'])
        self.assertFalse(line.redo_checkpoint)
        self.assertEqual(self.env[USAGE].search([('line_id', '=', line.id)]), original)
        self.assertEqual(original.state, 'used')
        self.send.assert_not_called()


@tagged('post_install', '-at_install')
class TestStylingPartialReview(PatrolReviewCase):
    def setUp(self):
        super().setUp()
        self.line, self.usage = self.reserve()
        run = self.line.run_id
        run._set(dict(criteria=dict(run.criteria, styling_mode='coordinate', allow_restyle=False)))
        with patch.object(type(self.api), '_styling_modes', return_value=['strict', 'coordinate']):
            self.api._patrol_generate_step(self.line)
        self.plan = self.usage.plan_id
        self.job = self.api._styling_job(self.plan)
        self.images = self.tasks.browse(self.usage.task_ids)
        self.api.env.user.sudo().write({'group_ids': [(4, self.env.ref('meli_optimization.group_styling_worker').id)]})
        claim = self.api._styling_rpc('claim', {})
        request = {k: claim[k] for k in ('kind', 'id', 'lease_token', 'lease_epoch')}
        scenes = [dict(target_id=t.payload['target_artifact_id'], display='person', role=1,
                       panel=0, focus='outfit', framing='full', slots={}) for t in self.images]
        self.api._styling_rpc('complete', dict(request, result=dict(product={}, scenes=scenes)))
        self.assertEqual(self.job.state, 'ready')

    def test_reviewed_approval_preserves_legacy_digests(self):
        job = self.job
        job._set(dict(state='reviewed', group_report={'items': {'1': 'pass'}}, review_ids=['1']))
        digest = bounded([job.look_digest, job.candidates, job.group_report, job.state, job.review_revision, job.accepted])
        look = job.look
        legacy = dict(mode=look['effective_mode'], requested='coordinate', state='reviewed',
                      switch_reason=look.get('switch_reason'), look=look.get('look', {}),
                      votes=look.get('votes', {}), reasons=look.get('reasons', []), checks={'1': 'pass'},
                      anchor_id=False, diagnostic=False, accepted=[], review_ids=['1'], digest=digest)
        self.assertEqual(self.api._styling_summary(self.plan)['digest'], digest)
        result = dict(state='review', slots=[], skipped=[], failed=[])
        with patch.object(type(self.api), '_patrol_collect', return_value=result), patch.object(
                type(self.api), '_patrol_order_manifest', side_effect=lambda line, manifest, *a, **kw: manifest):
            def signed():
                return self.api._patrol_manifest(self.line, self.usage, {}, self.line.revision)['styling_digest']
            self.assertEqual(signed(), bounded(legacy))
            job._set(dict(lease_epoch=job.lease_epoch + 1, attempt=3, batch_kind='checking'))
            self.assertEqual(signed(), bounded(legacy))
            job._set(dict(review_revision=job.review_revision + 1))
            self.assertNotEqual(signed(), bounded(legacy))

    def test_partial_handoff_reviews_only_remaining_candidates(self):
        order = []
        for i, task in enumerate(self.images[:-1]):
            claim = task.claim(['image.generate'], styling_version=1)
            result = self.garment_response(task, self.plan, 82 + i)
            report = result['visual_qc']['report']
            report['usage']['styling'] = {k: claim['styling_context'][k] for k in STYLING_USAGE}
            report['quality_binding']['input_digest'] = bounded(dict(usage=report['usage'], plan_digest=self.plan.digest))
            report['styling_checks'] = [dict(panel=0, name=name, status='pass', reason='ok') for name in STYLING_CHECKS]
            task.complete(claim['lease_token'], claim['lease_epoch'], 'ok', result)
            order.append(str(result['image']['artifact_id']))
        pending = self.images[-1]
        claim = pending.claim(['image.generate'], styling_version=1)
        pending.checkpoint(claim['lease_token'], claim['lease_epoch'], 'intent', dict(request_id='fixture', state='unknown'))
        pending._set(dict(status_detail=dict(code='host_review_required'),
                          lease_expires_at=fields.Datetime.now() - timedelta(minutes=2)))
        requests = pending._unresolved_requests()
        self.assertTrue(requests)
        self.job._advance(self.api)
        self.assertEqual(self.job.state, 'ready')
        self.api.workbench_patrol_prepare_review(self.line.id, self.plan.id, self.line.snapshot_id.id, order, [pending.id])
        decision = self.line.decision
        stale = dict(decision['partial_review'], plan_id=self.plan.id + 1)
        self.line._set(dict(decision=dict(decision, partial_review=stale)))
        self.job._advance(self.api)
        self.assertEqual(self.job.state, 'ready')
        self.line._set(dict(decision=decision))
        self.job._advance(self.api)
        self.assertEqual(self.job.state, 'checking')
        self.assertEqual(self.job.review_ids, order)
        self.assertEqual([row['task_id'] for row in self.job.candidates], self.images[:-1].ids)
        self.assertEqual(pending.state, 'running')
        self.assertEqual(pending._unresolved_requests(), requests)
        self.assertEqual(pending.status_detail['code'], 'host_review_required')
        self.send.assert_not_called()

    def test_failed_task_resume_requires_an_open_plan(self):
        task = self.images[0]
        for task_state in ('failed', 'waiting'):
            task._set(dict(state=task_state))
            for state in ('reviewed', 'abandoned', 'needs_review', 'checking', 'comparing'):
                with self.subTest(state=state, task_state=task_state):
                    self.job._set(dict(state=state))
                    with self.assertRaisesRegex(ValidationError, '整组重做|重新核对'):
                        self.api.workbench_control(self.line.case_id.id, task.id, 'resume')
                    self.assertEqual(task.state, task_state)
                    self.assertEqual(self.job.state, state)
        self.job._set(dict(state='ready'))
        self.api.workbench_control(self.line.case_id.id, task.id, 'resume')
        self.assertEqual(task.state, 'queued')
        self.assertTrue(task.claim(['image.generate'], styling_version=1))
