from unittest.mock import patch

from odoo import fields
from odoo.tests import TransactionCase, tagged
from odoo.exceptions import ValidationError

from ..domain import canonical_hash


@tagged('post_install', '-at_install')
class TitlePublicationTest(TransactionCase):
    def setUp(self):
        super().setUp()
        self.ui = self.env['meli.optimization.case']
        detail = self.ui.workbench_create({'shop': 'Test', 'item_id': 'MLM1', 'title': 'Old'})
        self.case = self.ui.browse(detail['id'])
        task = self.env['meli.optimization.task'].create({
            'case_id': self.case.id, 'snapshot_id': detail['snapshot']['id'],
            'task_type': 'product.facts', 'payload': {'schema_version': '1',
            'product_snapshot_id': str(detail['snapshot']['id'])}})
        task._set({'task_type': 'title.generate'})
        claim = task.claim(['title.generate'])
        result = {'schema_version': '1', 'evidence': [{'id': 'e', 'source': 'test',
            'observed_at': '2026-11-15T00:00:00Z'}], 'candidates': [
            {'text': 'Candidate %s' % i, 'evidence_ids': ['e']} for i in range(10)]}
        task.complete(claim['lease_token'], claim['lease_epoch'], 'done', result)
        proposal = self.ui.workbench_propose(self.case.id, task.id, canonical_hash(result), 'title', [0])
        self.args = (self.case.id, proposal['id'], proposal['digest'])
        self.remote = dict(status='ready', reason='', shop_id=42, item_id='MLM1', site_id='MLM',
                           current_title='Old', desired_title='Candidate 0')

    def test_confirmation_and_idempotent_start(self):
        with patch.object(type(self.case), '_title_publish_preview_data', return_value=self.remote):
            with self.assertRaises(ValidationError):
                self.ui.workbench_title_publish_preview(*self.args)
            self.ui.workbench_confirm(*self.args)
            preview = self.ui.workbench_title_publish_preview(*self.args)
            with self.assertRaises(ValidationError):
                self.ui.workbench_title_publish_start(*self.args, 'stale')
            job = self.ui.workbench_title_publish_start(*self.args, preview['preview_digest'])
            again = self.ui.workbench_title_publish_start(*self.args, preview['preview_digest'])
            self.assertEqual((job['id'], job['state']), (again['id'], 'queued'))

    def test_reconcile_only_reads_after_uncertain_send(self):
        self.ui.workbench_confirm(*self.args)
        with patch.object(type(self.case), '_title_publish_preview_data', return_value=self.remote):
            preview = self.ui.workbench_title_publish_preview(*self.args)
            job = self.ui.workbench_title_publish_start(*self.args, preview['preview_digest'])
        row = self.env['meli.optimization.title.publication'].browse(job['id'])
        row._set({'state': 'pending'})
        with patch.object(type(self.case), '_title_publish_readback', side_effect=['Old', 'Candidate 0']), \
             patch.object(type(self.case), '_title_publish_write') as write:
            for expected in ('pending', 'published'):
                result = self.ui.workbench_title_publish_reconcile(self.case.id, row.id)
                self.assertEqual(result['state'], expected)
            write.assert_not_called()

    def test_uncertain_dispatch_is_durable_and_never_repeated(self):
        self.ui.workbench_confirm(*self.args)
        with patch.object(type(self.case), '_title_publish_preview_data', return_value=self.remote):
            preview = self.ui.workbench_title_publish_preview(*self.args)
            job = self.ui.workbench_title_publish_start(*self.args, preview['preview_digest'])
            row = self.env['meli.optimization.title.publication'].browse(job['id'])
            boundaries = []

            def dispatch(case, preview):
                self.assertEqual(boundaries, ['sending'])
                raise TimeoutError()

            with patch.object(self.env.cr, 'commit', lambda: boundaries.append(row.state)), \
                 patch.object(type(self.case), '_title_publish_write', dispatch):
                row._process_queued()
            self.assertEqual(row.state, 'pending')
            self.assertTrue(row.next_check)
        with patch.object(type(self.case), '_title_publish_readback', return_value='Old'), \
             patch.object(type(self.case), '_title_publish_write') as write:
            for unused in range(4):
                row._reconcile(self.case)
            self.assertFalse(row.next_check)
            self.assertEqual(row.state, 'pending')
            write.assert_not_called()

    def _start_job(self):
        preview = self.ui.workbench_title_publish_preview(*self.args)
        job = self.ui.workbench_title_publish_start(*self.args, preview['preview_digest'])
        return preview, self.env['meli.optimization.title.publication'].browse(job['id'])

    def test_cron_publishes_after_delayed_read(self):
        self.ui.workbench_confirm(*self.args)
        with patch.object(type(self.case), '_title_publish_preview_data', return_value=self.remote), \
             patch.object(type(self.case), '_title_publish_write', return_value=dict(status='accepted', reason='OK')) as write, \
             patch.object(type(self.case), '_title_publish_readback', return_value='Candidate 0') as read, \
             patch.object(self.env.cr, 'commit', self.env.flush_all):
            _, row = self._start_job()
            row._cron_process()
            self.assertEqual(row.state, 'pending')
            read.assert_not_called()
            row._set({'next_check': fields.Datetime.now()})
            row._cron_process()
            self.assertEqual(row.state, 'published')
            detail = self.ui.workbench_detail(self.case.id)
            self.assertEqual(detail['current_title'], 'Candidate 0')
            self.assertEqual(detail['snapshot']['payload']['title'], 'Old')
            write.assert_called_once()
            read.assert_called_once()

    def test_platform_drift_fails_before_put(self):
        self.ui.workbench_confirm(*self.args)
        with patch.object(type(self.case), '_title_publish_preview_data', return_value=self.remote), \
             patch.object(type(self.case), '_title_publish_write') as write, \
             patch.object(self.env.cr, 'commit', self.env.flush_all):
            _, row = self._start_job()
            self.remote.update(status='conflict', current_title='Edited externally')
            row._cron_process()
            self.assertEqual(row.state, 'conflict')
            write.assert_not_called()

    def test_definite_rejection_requires_fresh_operator_preview(self):
        self.ui.workbench_confirm(*self.args)
        with patch.object(type(self.case), '_title_publish_preview_data', return_value=self.remote), \
             patch.object(type(self.case), '_title_publish_write', side_effect=[
                 dict(status='rejected', reason='HTTP 403'), dict(status='accepted', reason='OK')]) as write, \
             patch.object(self.env.cr, 'commit', self.env.flush_all):
            preview, row = self._start_job()
            row._cron_process()
            self.assertEqual((row.state, row.reason), ('failed', 'HTTP 403'))
            row._cron_process()
            write.assert_called_once()
            replay = self.ui.workbench_title_publish_start(*self.args, preview['preview_digest'])
            self.assertEqual(replay['id'], row.id)
            fresh, second = self._start_job()
            self.assertNotEqual(fresh['preview_digest'], preview['preview_digest'])
            self.assertNotEqual(second.id, row.id)
            second._cron_process()
            self.assertEqual((row.state, second.state, write.call_count), ('failed', 'pending', 2))
