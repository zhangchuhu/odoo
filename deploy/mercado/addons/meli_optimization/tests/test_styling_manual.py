from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from ..models import optimization
from ..models.optimization import PREFIX, bounded
from .test_garment_generation import GarmentResultMixin
from .test_garment_selection import GarmentSelectionCase


@tagged('post_install', '-at_install')
class TestManualStylingRevision(GarmentResultMixin, GarmentSelectionCase):
    def setUp(self):
        super().setUp()
        self.enable_cos()
        location = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(optimization.media_store, 'BASE', Path(location)))
        self.enterContext(patch.object(optimization, '_image_mode', return_value='cos_direct'))
        self.api = self.ui.with_user(self.editor)
        self.enterContext(patch.object(type(self.api), '_styling_modes',
                                       return_value=['strict', 'coordinate', 'restyle']))
        version = self.collect([3, 4])
        selection = self.selection(version, snapshot_ids=[], anchor_ref=f'garment:{version.line_ids[0].id}')
        result = self.api.workbench_garment_generate(selection, str(uuid4()))
        self.plan = self.env[PREFIX + 'artifact'].browse(result['generation_plan_id'])
        self.tasks = self.env[PREFIX + 'task'].browse(result['task_ids'])
        self.args = (self.case.id, self.plan.id, self.case.revision, 'coordinate', str(uuid4()))

    def finish(self):
        for i, task in enumerate(self.tasks):
            claim = task.claim(['image.generate'])
            result = self.garment_response(task, self.plan, 201 + i)
            report = result['visual_qc']['report']
            anchor = self.plan.payload['anchor_artifact_id']
            report['usage'].update(anchor_artifact_id=anchor, roles={anchor: 'color_anchor'})
            report['quality_binding']['input_digest'] = bounded(dict(usage=report['usage'], plan_digest=self.plan.digest))
            task.complete(claim['lease_token'], claim['lease_epoch'], 'ok', result)

    def test_manual_restyle_explicit_fallback(self):
        self.finish()
        receipt = self.api.workbench_restyle_plan(*self.args, allow_fallback=True)
        child = self.plan.browse(receipt['generation_plan_id'])
        self.assertTrue(child.payload['allow_fallback'])
        self.assertEqual(receipt, self.api.workbench_restyle_plan(*self.args, allow_fallback=True))
        for flag in (False, 1):
            with self.assertRaises(ValidationError):
                self.api.workbench_restyle_plan(*self.args, allow_fallback=flag)

    def test_replay_and_stale_proposal(self):
        with self.assertRaises(ValidationError):
            self.api.workbench_restyle_plan(*self.args)
        self.finish()
        proposal = self.api.workbench_image_plan_propose(self.case.id, self.plan.id, self.tasks.ids)
        receipt = self.api.workbench_restyle_plan(*self.args)
        self.assertEqual(self.api.workbench_restyle_plan(*self.args), receipt)
        child = self.plan.browse(receipt['generation_plan_id'])
        self.assertEqual(child.payload['selected_indices'], self.plan.payload['selected_indices'])
        self.assertEqual(child.payload['styling_mode'], 'coordinate')
        self.assertFalse(child.payload['allow_restyle'])
        self.assertFalse(child.payload['allow_fallback'])
        for key in ('origins', 'digest', 'ref'):
            self.assertEqual([r[key] for r in child.payload['source_manifest']],
                             [r[key] for r in self.plan.payload['source_manifest']])
        self.assertEqual(child.payload['anchor_artifact_id'], child.payload['source_manifest'][0]['artifact_id'])
        with self.assertRaises(ValidationError):
            self.api.workbench_image_plan_propose(self.case.id, self.plan.id, self.tasks.ids)
        with self.assertRaises(ValidationError):
            self.api.workbench_restyle_plan(*self.args[:3], 'restyle', self.args[-1])
        versions = self.case.with_user(self.editor)._manual_styling_versions()
        current = versions[str(child.id)]
        self.assertTrue(current['active'])
        select = self.api.workbench_select_styling_version
        with self.assertRaises(ValidationError):
            select(self.plan.id, self.plan.id, current['revision'], current['digest'], str(uuid4()))
        self.tasks.browse(receipt['task_ids'])._set(dict(state='failed'))
        versions = self.case.with_user(self.editor)._manual_styling_versions()
        self.assertTrue(versions[str(self.plan.id)]['active'])
        with self.assertRaises(ValidationError):
            self.api.workbench_confirm(self.case.id, proposal['id'], proposal['digest'])
        self.api.workbench_image_plan_propose(self.case.id, self.plan.id, self.tasks.ids)

    def test_confirmed_cannot_restyle(self):
        self.finish()
        proposal = self.api.workbench_image_plan_propose(self.case.id, self.plan.id, self.tasks.ids)
        self.api.workbench_confirm(self.case.id, proposal['id'], proposal['digest'])
        with self.assertRaises(ValidationError):
            self.api.workbench_restyle_plan(*self.args)

    def test_changed_snapshot_cannot_restyle(self):
        self.finish()
        self.snapshot(title='Changed')
        with self.assertRaises(ValidationError):
            self.api.workbench_restyle_plan(*self.args)

    def test_select_whole_original_after_completed_child(self):
        self.finish()
        receipt = self.api.workbench_restyle_plan(*self.args)
        child = self.plan.browse(receipt['generation_plan_id'])
        for i, task in enumerate(self.tasks.browse(receipt['task_ids'])):
            task._set(dict(state='succeeded', result=self.garment_response(task, child, 207 + i)))
        self.api._styling_job(child)._set(dict(state='reviewed'))
        versions = self.case.with_user(self.editor)._manual_styling_versions()
        info = versions[str(child.id)]
        select = self.api.workbench_select_styling_version
        args = (self.plan.id, self.plan.id, info['revision'], info['digest'], str(uuid4()))
        response = select(*args)
        self.assertEqual(response, select(*args))
        with self.assertRaises(ValidationError):
            select(*args[:-1], str(uuid4()))
        proposal = self.api.workbench_image_plan_propose(self.case.id, self.plan.id, self.tasks.ids)
        self.assertTrue(proposal['payload']['styling_revision'])
        with self.assertRaises(ValidationError):
            self.api.workbench_image_plan_propose(self.case.id, self.plan.id, [receipt['task_ids'][0]])

    def test_smart_single_task_never_bypasses_group_review(self):
        editor = self.env[PREFIX + 'proposal'].with_user(self.editor)
        for mode in ('coordinate', 'restyle'):
            result = self.api.workbench_garment_generate(self.selection(styling_mode=mode), str(uuid4()))
            task = self.tasks.browse(result['task_ids'][0])
            plan = self.plan.browse(result['generation_plan_id'])
            self.assertEqual(self.case._manual_version_stamp(plan.id), {})
            payload = dict(action='images', task_id=task.id, generation_plan_id=self.plan.id)
            with self.assertRaisesRegex(ValidationError, '整组'):
                editor.create(dict(case_id=self.case.id, payload=payload))
            # A stale single-task proposal created before deployment cannot be signed.
            old = editor.sudo()._append(dict(case_id=self.case.id, company_id=self.company.id, payload=payload,
                                             input_revision=self.case.revision, digest=bounded(payload)))
            with self.assertRaisesRegex(ValidationError, '整组'):
                old.with_user(self.editor).confirm(old.digest)
