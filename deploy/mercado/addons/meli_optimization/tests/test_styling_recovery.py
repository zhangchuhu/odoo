from unittest.mock import patch
from uuid import uuid4

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from . import test_garment_generation as base
from ..domain.contracts import validate_styling_context
from ..models.optimization import PREFIX


@tagged('post_install', '-at_install')
class TestStylingRecovery(base.GarmentSelectionCase):
    fixture = base.TestGarmentGeneration
    styling_worker = fixture.styling_worker

    def prepare(self, fallback=False):
        self.fixture.cos(self)
        self.ui_edit = self.ui.with_user(self.editor)
        self.enterContext(patch.object(type(self.ui), '_styling_modes', return_value=['strict', 'coordinate', 'restyle']))
        result = self.ui_edit.workbench_garment_generate(
            self.selection(styling_mode='restyle', allow_restyle=False, allow_fallback=fallback), str(uuid4()))
        self.plan = self.env[PREFIX + 'artifact'].browse(result['generation_plan_id'])
        self.job = self.case._styling_job(self.plan)
        self.tasks = self.env[PREFIX + 'task'].browse(result['task_ids'])
        self.rpc = self.styling_worker._styling_rpc
        self.claim = self.rpc('claim', {})
        self.lease = {k: self.claim[k] for k in ('kind', 'id', 'lease_token', 'lease_epoch')}

    def test_retry_and_stale_actions(self):
        self.prepare()
        self.rpc('heartbeat', dict(self.lease, progress='retry_wait', batch_kind='product', attempt=2, diagnostic='network'))
        report = self.case._styling_summary(self.plan)
        self.assertEqual(report['issue'], 'retry_wait')
        self.assertTrue(report['next_at'])
        self.assertFalse(report['can_switch'])
        for attempt, batch in ((2, 'product'), (1, 'scene')):
            running = dict(self.lease, progress='running', batch_kind=batch, attempt=attempt)
            with self.assertRaises(ValidationError):
                self.rpc('heartbeat', dict(running, diagnostic='untrusted'))
            self.rpc('heartbeat', running)
            report = self.case._styling_summary(self.plan)
            self.assertFalse(report['issue'] or report['diagnostic'] or report['next_at'])
            self.assertEqual((report['attempt'], report['batch_kind']), (attempt, batch))
            if attempt == 2:
                self.rpc('heartbeat', dict(self.lease, progress='correcting', batch_kind='product',
                                           attempt=3, diagnostic='product_invalid'))
        self.rpc('fail', dict(self.lease, exhausted=True, diagnostic='product_invalid'))
        report = self.case._styling_summary(self.plan)
        self.assertEqual(report['state'], 'needs_review')
        self.assertFalse(report['can_switch'])
        args = self.case.id, self.plan.id, report['digest']
        with self.assertRaises(ValidationError):
            self.ui_edit.workbench_styling_switch(*args, 'strict')
        self.ui_edit.workbench_styling_review(*args)
        self.assertEqual(self.job.state, 'pending')
        self.assertFalse(self.job.next_at)
        with self.assertRaises(ValidationError):
            self.ui_edit.workbench_styling_review(*args)
        with self.assertRaises(AccessError):
            self.rpc('fail', self.lease)

    def test_explicit_switch_only(self):
        self.prepare()
        self.rpc('fail', dict(self.lease, exhausted=True, diagnostic='scene_invalid'))
        report = self.case._styling_summary(self.plan)
        self.assertTrue(report['can_switch'])
        self.assertEqual(report['state'], 'needs_review')
        args = self.case.id, self.plan.id, report['digest']
        self.ui_edit.workbench_styling_switch(*args, 'strict')
        self.assertEqual(self.job.state, 'ready')
        self.assertEqual(self.plan.payload['styling_mode'], 'restyle')
        self.assertEqual(self.job.look['switch_reason'], 'manual_strict')
        self.validate_strict()

    def validate_strict(self):
        task = self.tasks[0]
        ctx = task.claim(['image.generate'], 1)['styling_context']
        self.assertEqual(ctx['allowed'], [])
        self.assertEqual(ctx['mode'], 'strict')
        validate_styling_context(task._garment_selection(), task.payload['target_artifact_id'], ctx)

    def test_opt_in_scene_failure(self):
        self.prepare(True)
        self.rpc('fail', dict(self.lease, exhausted=True, diagnostic='scene_invalid'))
        self.assertEqual(self.job.look['switch_reason'], 'fallback_strict')
        self.validate_strict()

    def test_opt_in_cannot_bypass_invalid_sources(self):
        self.prepare(True)
        self.rpc('fail', dict(self.lease, exhausted=True, diagnostic='inputs'))
        self.assertEqual(self.job.state, 'needs_review')
        self.assertEqual(self.job.failures, 1)
        self.assertFalse(self.tasks[0].claim(['image.generate'], 1))

    def test_no_anchor_with_consent(self):
        self.prepare(True)
        result = self.fixture.styling_result(self.claim)
        for scene in result['scenes']:
            scene['clear_front'] = False
        self.rpc('complete', dict(self.lease, result=result))
        self.assertEqual(self.job.look['switch_reason'], 'fallback_coordinate')
        self.assertEqual(self.job.look['effective_mode'], 'coordinate')

    def test_manual_coordinate_is_not_an_upgrade(self):
        self.prepare()
        self.rpc('fail', dict(self.lease, exhausted=True, diagnostic='scene_invalid'))
        args = self.case.id, self.plan.id, self.case._styling_summary(self.plan)['digest']
        with self.assertRaises(ValidationError):
            self.ui_edit.workbench_styling_switch(*args, 'restyle')
        self.ui_edit.workbench_styling_switch(*args, 'coordinate')
        claim = self.rpc('claim', {})
        self.assertEqual(claim['mode'], 'coordinate')
        self.assertFalse(claim['allow_restyle'])
        lease = {k: claim[k] for k in self.lease}
        self.rpc('complete', dict(lease, result=self.fixture.styling_result(claim)))
        self.assertEqual(self.job.look['switch_reason'], 'manual_coordinate')
        task = self.tasks[0]
        ctx = task.claim(['image.generate'], 1)['styling_context']
        self.assertNotIn('model', ctx['allowed'])
        validate_styling_context(task._garment_selection(), task.payload['target_artifact_id'], ctx)

    def test_started_task_forbids_change(self):
        self.prepare(True)
        self.tasks[0]._transition('cancelled')
        self.rpc('fail', dict(self.lease, exhausted=True, diagnostic='scene_invalid'))
        report = self.case._styling_summary(self.plan)
        self.assertFalse(report['can_switch'])
        self.assertEqual(self.job.state, 'needs_review')
        with self.assertRaises(ValidationError):
            self.ui_edit.workbench_styling_switch(self.case.id, self.plan.id, report['digest'], 'strict')

    def test_legacy_failures_are_bounded(self):
        self.prepare()
        self.rpc('fail', self.lease)
        self.assertFalse(self.job.next_at)
        claim = self.rpc('claim', {})
        self.rpc('fail', {k: claim[k] for k in self.lease})
        self.assertTrue(self.job.next_at)
        self.assertFalse(self.rpc('claim', {}))
        report = self.case._styling_summary(self.plan)
        self.ui_edit.workbench_styling_review(self.case.id, self.plan.id, report['digest'])
        self.assertEqual(self.rpc('claim', {})['id'], self.job.id)
