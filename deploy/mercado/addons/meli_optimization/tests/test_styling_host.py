"""Smart visual review, including an expired host and manual attempts."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from ..domain.contracts import STYLING_CHECKS, STYLING_USAGE
from ..models import optimization
from ..models.optimization import PREFIX, bounded
from .test_garment_generation import GarmentResultMixin
from .test_garment_selection import GarmentSelectionCase


@tagged('post_install', '-at_install')
class TestStylingHost(GarmentResultMixin, GarmentSelectionCase):
    def setUp(self):
        super().setUp()
        self.enable_cos()
        location = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(optimization.media_store, 'BASE', Path(location)))
        self.enterContext(patch.object(optimization, '_image_mode', return_value='cos_direct'))
        self.editor.write({'group_ids': [(4, self.env.ref('meli_optimization.group_styling_worker').id)]})
        self.api = self.ui.with_user(self.editor)
        with patch.object(type(self.api), '_styling_modes', return_value=['strict', 'coordinate', 'restyle']):
            result = self.api.workbench_garment_generate(
                self.selection(indices=[0], styling_mode='coordinate'), str(uuid4()))
        self.plan = self.env[PREFIX + 'artifact'].browse(result['generation_plan_id'])
        self.task = self.env[PREFIX + 'task'].browse(result['task_ids'])
        claim = self.api._styling_rpc('claim', {})
        request = {k: claim[k] for k in ('kind', 'id', 'lease_token', 'lease_epoch')}
        scene = dict(target_id=self.task.payload['target_artifact_id'], display='person', role=1,
                     panel=0, focus='outfit', framing='full', slots={})
        self.api._styling_rpc('complete', dict(request, result=dict(product={}, scenes=[scene])))
        image_claim = self.task.claim(['image.generate'], styling_version=1)
        self.token, self.epoch = image_claim['lease_token'], image_claim['lease_epoch']
        self.scope = image_claim['styling_context']

    def _pending(self, attempt=1, *, best=False, defect=None):
        response = self.garment_response(self.task, self.plan, 22)
        image = response['image']
        report = response['visual_qc']['report']
        report['usage']['styling'] = {k: self.scope[k] for k in STYLING_USAGE}
        report['quality_binding']['input_digest'] = bounded(dict(usage=report['usage'], plan_digest=self.plan.digest))
        report['skill_report']['candidate'] = f'candidate_{attempt}'
        report['styling_checks'] = [dict(panel=0, name=name, status='pass', reason='ok') for name in STYLING_CHECKS]
        if defect:
            if defect == 'accessory_changed':
                next(c for c in report['checks'] if c['name'] == 'accessories').update(
                    status='failed', evidence='The target gold necklace with dangling charms across the chest is absent.')
                next(c for c in report['styling_checks'] if c['name'] == 'accessories').update(
                    status='fail', reason=defect)
            else:
                report['checks'][3]['status'] = 'failed'
            report['skill_report'].update(critical_defects=[defect], primary_defect=defect, decision='reject')
        self.task.checkpoint(self.token, self.epoch, 'intent', dict(request_id='fixture', state='unknown'))
        candidate = dict(candidate_artifact_id=int(image['artifact_id']), candidate_sha256=image['sha256'],
                         candidate_attempt_id='a'*32, candidate_attempt_number=attempt)
        self.task.host_progress(self.token, self.epoch, 'fixture', 'review_required', review_seq=1,
                                **(dict(candidate, review_kind='best_of_budget') if best else {}))
        self.task.host_review_evidence(self.token, self.epoch, dict(
            request_id='fixture', review_seq=1, report=report, **candidate))
        return image, report

    def _decide(self, action, image, report):
        return self.api.workbench_image_review_decide(
            self.case.id, self.task.id, action, 1, image['sha256'], bounded(report), '', uuid4().hex)

    def test_identity_difference_requires_explicit_operator_acceptance(self):
        image, report = self._pending(defect='identity_changed')
        receipt = self._decide('manual_accept', image, report)
        self.assertTrue(receipt['event_id'])
        self.assertEqual(self.task.status_detail['code'], 'image_decision_requested')
        report['checks'][3]['status'] = 'passed'
        report['skill_report'].update(critical_defects=[], primary_defect=None, decision='accept')
        with self.assertRaises(ValidationError):
            self.task._check_garment_report(report, image['artifact_id'], image['sha256'], 'fixture', 'passed')

    def test_saved_accessory_issue_is_advisory_and_original_report_is_retained(self):
        image, report = self._pending(defect='accessory_changed')
        self.task._set(dict(lease_expires_at=fields.Datetime.now() - timedelta(days=1)))
        receipt = self._decide('manual_accept', image, report)
        self.assertEqual(self.task.state, 'succeeded')
        self.assertEqual(self.task.result['visual_qc'], dict(status='manual_accepted', report=report,
                         decision_event_id=receipt['event_id'], candidate_sha256=image['sha256']))
        self.case._require_passed_image_qc(self.task, [self.task.result['image']], snapshot=self.task.snapshot_id)
        job = self.case._styling_job(self.plan)
        job._advance(self.api)
        self.assertEqual(self.case._styling_summary(self.plan)['checks'], {image['artifact_id']: 'pass'})

    def test_review_issues_are_chinese_and_do_not_change_the_decision_hash(self):
        _, report = self._pending(defect='accessory_changed')
        row = self.api._patrol_image_review(self.task, 1, {self.case.id: self.task.snapshot_id.id}, fields.Datetime.now())
        detail = self.api.workbench_detail(self.case.id)
        task = next(t for t in detail['tasks'] if t['id'] == self.task.id)
        self.assertEqual(task['review_issues'], row['checks'])
        self.assertEqual(row['hash'], bounded(report))
        self.assertEqual(len(row['checks']), 1)
        self.assertIn('项链', row['checks'][0]['evidence'])
        self.assertNotRegex(row['checks'][0]['evidence'], '[a-zA-Z]')

    def test_third_attempt_exhausts_budget(self):
        image, report = self._pending(attempt=3)
        with self.assertRaises(ValidationError):
            self._decide('regenerate', image, report)
        self.assertEqual(self.task.status_detail['code'], 'host_review_required')

    def test_best_of_budget_is_final_even_when_first_candidate_selected(self):
        image, report = self._pending(best=True)
        with self.assertRaises(ValidationError):
            self._decide('regenerate', image, report)

    def test_expired_second_candidate_has_only_one_remaining_attempt(self):
        image, report = self._pending(attempt=2)
        self.task._set(dict(lease_expires_at=fields.Datetime.now() - timedelta(days=1)))
        self._decide('regenerate', image, report)
        claim = self.task.claim(['image.generate'], styling_version=1)
        self.assertEqual(claim['styling_prior_attempts'], 2)
        self.assertEqual(claim['styling_context'], self.scope)
