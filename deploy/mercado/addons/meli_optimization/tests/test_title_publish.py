from unittest.mock import patch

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

            with patch.object(type(self.env.cr), 'commit', lambda cr: boundaries.append(row.state)), \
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
