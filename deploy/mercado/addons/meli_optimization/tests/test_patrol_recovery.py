from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from ..models.image_publish import _PATROL_PUBLISH
from ..models.optimization import PREFIX
from .test_patrol_publish import PatrolPublishCase
from .test_patrol_schedule import key


@tagged('post_install', '-at_install')
class TestPatrolRecovery(PatrolPublishCase):
    def stage(self, count):
        line = self.approve(self.generated()[0])
        for _ in range(count):
            self.turn(line)
        return line

    def revoke(self):
        self.editor.write({'group_ids': [(3, self.writer.id),
                          (3, self.env.ref('meli_oerp.group_mercadolibre_manager').id)]})
        self.assertFalse(self.editor.has_group('meli_bff.group_writer'))

    def operator(self, admin=False):
        groups = 'meli_optimization.group_editor,meli_bff.group_writer,meli_oerp.group_mercadolibre_manager'
        user = new_test_user(self.env, 'recovery_' + str(admin), groups + (',base.group_system' if admin else ''),
                             context={'no_reset_password': True})
        return self.api.with_user(user)

    def marker(self, line):
        # Commit only the dispatch marker. Simulate process death before receipt.
        row = line.publication_id
        claim = self.ui._patrol_claim('publish', fields.Datetime.now())
        worker = self.ui._patrol_actor(line.run_id, self.editor)
        with self.enter_registry_test_mode():
            worker.with_context(_patrol_publish=_PATROL_PUBLISH, _patrol_token=claim[2])._image_publish_fence(
                row.id, row.progress['nonce'])
        line._set(dict(lease_until=fields.Datetime.now() - timedelta(seconds=1)))
        row.invalidate_recordset()
        return fields.Datetime.to_datetime(row.progress['dispatched_at'])

    def age(self, line, seconds=180):
        row = line.publication_id
        sent = fields.Datetime.now() - timedelta(seconds=seconds)
        row._set(dict(progress=dict(row.progress, dispatched_at=fields.Datetime.to_string(sent))))

    def resolve(self, ui, line, action='verify'):
        return ui.workbench_patrol_resolve(line.id, action, '人工核对平台记录', line.revision, key())

    def test_crash_after_dispatch_never_resends(self):
        line = self.stage(8)
        row = line.publication_id
        self.assertEqual(row.progress['operation'], 'update')
        sent = self.marker(line)
        # The last PUT succeeded, but the worker never stored its result.
        step = row.progress['batch']['plan'][1]
        for item in (self.parent, self.item):
            item['pictures'] = [dict(id=p, secure_url=f'https://http2.mlstatic.com/{p}.jpg') for p in step['root']]
            item['variations'][0]['picture_ids'] = self.uploaded
        self.enabled(False)
        self.send.reset_mock()
        get = self.api._image_publish_read
        get.reset_mock()
        with patch.object(fields.Datetime, 'now', return_value=sent + timedelta(seconds=179)):
            self.assertEqual(self.turn(line)['state'], 'unknown')
            self.assertEqual(get.call_count, 0)
            self.assertEqual(line.next_retry_at, sent + timedelta(seconds=180))
        with patch.object(fields.Datetime, 'now', return_value=sent + timedelta(seconds=180)):
            self.assertEqual(self.turn(line)['state'], 'published')
        self.assertEqual(sum(c.args[1] == '/marketplace/items/CBT456' for c in get.call_args_list), 1)
        self.assertEqual(row.actor_id, self.editor)
        self.assertEqual(line.last_verified_at, sent + timedelta(seconds=180))
        self.send.assert_not_called()

    def test_restart_before_after_reserve_and_after_receipt(self):
        line = self.stage(1)
        for _ in range(2):
            self.assertTrue(self.ui._patrol_claim('publish', fields.Datetime.now()))
            line._set(dict(lease_until=fields.Datetime.now() - timedelta(seconds=1)))
            self.turn(line)
        self.assertEqual(self.uploaded, ['new0'])
        self.finish(line)
        # Receipt committed independently, line transaction rolled back.
        line._set(dict(state='publishing', last_verified_at=False))
        self.enabled(False)
        self.assertEqual(self.turn(line)['state'], 'published')
        self.assertEqual(self.send.call_count, 4)
        self.assertEqual(self.env[PREFIX + 'effect.observation'].search_count([
            ('publication_id', '=', line.publication_id.id)]), 1)

    def test_unknown_upload_must_be_abandoned_by_original_actor(self):
        line = self.stage(2)
        row = line.publication_id
        self.send.side_effect = TimeoutError
        self.turn(line)
        self.assertEqual(line.state, 'unknown')
        with self.assertRaises(ValidationError):
            self.resolve(self.api, line, 'close_unapplied')
        self.age(line)
        self.assertEqual(self.turn(line)['code'], 'upload_outcome_unknown')
        self.assertEqual(self.api.workbench_patrol_review(line.id)['recovery']['can_close'], True)
        with self.assertRaises(AccessError):
            self.resolve(self.operator(), line, 'close_unapplied')
        with self.assertRaises(AccessError):
            self.api.with_context(_patrol_recovery=True).workbench_image_publish_abandon(line.case_id.id, row.id)
        self.revoke()
        with self.assertRaises(AccessError):
            self.resolve(self.operator(admin=True), line, 'close_unapplied')
        self.editor.write({'group_ids': [(4, self.writer.id),
                           (4, self.env.ref('meli_oerp.group_mercadolibre_manager').id)]})
        self.assertEqual(self.resolve(self.api, line, 'close_unapplied')['state'], 'review')
        self.assertEqual(row.progress['code'], 'unknown_upload_abandoned')
        self.assertEqual(self.send.call_count, 1)

    def test_revoked_approval_closed_and_approved_again(self):
        line = self.stage(2)
        row, confirmation = line.publication_id, line.confirmation_id
        self.revoke()
        self.assertEqual(self.turn(line)['state'], 'unknown')
        admin = self.operator(admin=True)
        with self.assertRaises(AccessError):
            self.resolve(self.api, line)
        with self.assertRaises(AccessError):
            self.resolve(admin.with_context(optimization_scope_v2=True, meli_store_selection='choose'), line)
        self.assertTrue(admin.workbench_patrol_review(line.id)['recovery']['can_close'])
        args = line.id, 'close_unapplied', '撤销未发送的审批', line.revision, key()
        result = admin.workbench_patrol_resolve(*args)
        self.assertEqual(result['state'], 'review')
        self.assertEqual(admin.workbench_patrol_resolve(*args), result)
        with self.assertRaises(ValidationError):
            admin.workbench_patrol_resolve(line.id, 'verify', *args[2:])
        self.assertFalse(line.publication_id or line.confirmation_id or line.approved_by)
        self.assertEqual(row.actor_id, self.editor)
        self.assertEqual(row.state, 'failed')
        self.assertFalse(confirmation.with_env(self.api.env).is_valid())
        self.assertIsNone(self.ui._patrol_claim('publish', fields.Datetime.now()))
        detail = admin.workbench_patrol_review(line.id)
        admin.workbench_patrol_approve(line.id, detail['digest'], False, line.revision, key())
        self.assertNotEqual(line.confirmation_id, confirmation)
        self.assertEqual(line.approved_by.id, admin.env.uid)
        self.assertEqual(line.recovery_log[-1]['operator_id'], admin.env.uid)
        self.assertEqual(line.recovery_log[-1]['confirmation_id'], confirmation.id)
        self.send.assert_not_called()

    def test_lost_partial_receipt_keeps_parent_locked_after_admin_verification(self):
        line = self.stage(6)
        row = line.publication_id

        def timeout(*args, **kwargs):
            self.marketplace(*args, **kwargs)
            raise TimeoutError

        self.send.side_effect = timeout
        self.turn(line)
        self.age(line)
        self.revoke()
        admin = self.operator(admin=True)
        self.assertEqual(self.resolve(admin, line)['state'], 'unknown')
        self.assertEqual(row.progress['batch']['index'], 1)
        self.assertEqual(row.actor_id, self.editor)
        self.assertEqual(line.recovery_log[-1]['operator_id'], admin.env.uid)
        self.assertEqual(line.recovery_log[-1]['reason'], '人工核对平台记录')
        self.assertEqual(line.recovery_log[-1]['readback']['variants']['1'], ['blue', 'new0'])
        self.assertTrue(admin.workbench_patrol_review(line.id)['recovery']['can_verify'])
        self.parent['pictures'].reverse()
        self.assertEqual(self.resolve(admin, line)['state'], 'unknown')
        self.assertEqual(line.recovery_log[-1]['readback']['root'], ['new0', 'pink', 'blue'])
        self.assertEqual(line.recovery_log[-1]['operator_id'], admin.env.uid)
        self.parent['pictures'].reverse()
        self.assertEqual(self.resolve(admin, line)['code'], 'partial_hold')
        with self.assertRaises(ValidationError):
            self.resolve(admin, line, 'close_unapplied')
        self.assertTrue(self.api._image_publish_parent_busy(line.run_id.seller_id, line.parent_id))
        self.editor.write({'group_ids': [(4, self.writer.id),
                           (4, self.env.ref('meli_oerp.group_mercadolibre_manager').id)]})
        self.turn(line)
        self.assertEqual(line.state, 'unknown')
        self.assertEqual(self.send.call_count, 3)

    def test_held_group_can_verify_manual_completion_after_partial_receipt(self):
        line = self.stage(7)
        row = line.publication_id
        self.revoke()
        self.assertEqual(self.turn(line)['state'], 'unknown')
        admin = self.operator(admin=True)
        self.enabled(False)
        self.assertEqual(self.resolve(admin, line)['code'], 'partial_hold')
        # The platform was corrected manually. Require every site binding as
        # well as the exact approved final gallery before releasing the lock.
        for obj in (self.parent, self.item):
            obj['pictures'] = [dict(id=p, secure_url=f'https://http2.mlstatic.com/{p}.jpg')
                               for p in ('new0', 'new1', 'pink')]
            obj['variations'][0]['picture_ids'] = ['new0', 'new1']
        self.item['variations'][0]['id'] = 999
        self.assertEqual(self.resolve(admin, line)['state'], 'unknown')
        self.assertTrue(self.api._image_publish_parent_busy(line.run_id.seller_id, line.parent_id))
        self.item['variations'][0]['id'] = 101
        self.assertEqual(self.resolve(admin, line)['state'], 'published')
        self.assertEqual(row.state, 'published')
        self.assertEqual(row.progress['batch']['index'], 2)
        self.assertEqual(row.actor_id, self.editor)
        self.assertTrue(line.last_verified_at)
        self.assertEqual(self.send.call_count, 3)
        self.assertFalse(self.api._image_publish_parent_busy(line.run_id.seller_id, line.parent_id))

    def test_reserved_first_upload_closes_without_requiring_an_unchanged_gallery(self):
        line = self.stage(2)
        row, confirmation = line.publication_id, line.confirmation_id
        self.assertFalse(row.progress.get('dispatched'))
        self.revoke()
        self.turn(line)
        self.parent['pictures'].reverse()
        self.api._image_publish_read.reset_mock()
        admin = self.operator(admin=True)
        self.assertEqual(self.resolve(admin, line, 'close_unapplied')['state'], 'review')
        self.api._image_publish_read.assert_not_called()
        self.assertTrue(confirmation.patrol_retired)
        self.assertEqual(row.state, 'failed')
        self.assertEqual(line.recovery_log[-1]['proof'], 'never_dispatched')
        self.send.assert_not_called()

    def test_reserved_next_update_keeps_earlier_partial_locked(self):
        line = self.stage(8)
        self.revoke()
        self.turn(line)
        admin = self.operator(admin=True)
        with self.assertRaises(ValidationError):
            self.resolve(admin, line, 'close_unapplied')
        self.assertTrue(self.api._image_publish_parent_busy(line.run_id.seller_id, line.parent_id))
        self.assertEqual(self.send.call_count, 3)

    def test_lost_final_receipt_checks_site_membership_and_preserves_actor(self):
        line = self.stage(8)
        row = line.publication_id

        def timeout(*args, **kwargs):
            self.marketplace(*args, **kwargs)
            raise TimeoutError

        self.send.side_effect = timeout
        self.turn(line)
        self.age(line)
        self.revoke()
        admin = self.operator(admin=True)
        self.item['variations'][0]['id'] = 999
        self.assertEqual(self.resolve(admin, line)['state'], 'unknown')
        self.assertFalse(line.last_verified_at)
        self.item['variations'][0]['id'] = 101
        self.assertEqual(self.resolve(admin, line)['state'], 'published')
        self.assertEqual(row.actor_id, self.editor)
        self.assertTrue(line.last_verified_at)
        self.assertEqual(self.send.call_count, 4)

    def test_prestart_reapproval_and_skip_retire_old_proposal(self):
        line = self.stage(0)
        proposal = line.proposal_id
        admin = self.operator(admin=True)
        with self.assertRaises(AccessError):
            self.resolve(admin, line, 'close_unapplied')
        self.editor.active = False
        self.assertEqual(self.turn(line)['state'], 'unknown')
        self.assertEqual(self.resolve(admin, line, 'close_unapplied')['state'], 'review')
        with self.assertRaises(AccessError):
            admin.workbench_image_publish_start(line.case_id.id, proposal.id, proposal.digest, '')
        admin.workbench_patrol_skip(line.id, line.revision, key())
        self.assertIsNone(admin._patrol_obstruction(
            line, dict(conflict=False, members=[], site_members=[], case_ids=line.case_id.ids), []))
        self.send.assert_not_called()

    def test_plain_link_recovery_has_no_duplicate_or_stale_completion(self):
        self.item.update(variations=[], attributes=[dict(id='COLOR', value_name='Blue')])
        self.parent.update(variations=[])
        line = self.stage(6)

        def timeout(*args, **kwargs):
            self.marketplace(*args, **kwargs)
            raise TimeoutError

        self.send.side_effect = timeout
        self.turn(line)
        self.age(line)
        self.enabled(False)
        self.assertEqual(self.turn(line)['state'], 'publishing')
        self.assertEqual(line.publication_id.progress['linked'], ['new0'])
        self.send.side_effect = self.marketplace
        self.enabled(True)
        now = fields.Datetime.now() + timedelta(minutes=5)
        with patch.object(fields.Datetime, 'now', return_value=now):
            self.finish(line)
        self.assertEqual(line.last_verified_at, now)
        self.assertEqual(self.send.call_count, 5)

    def test_verify_before_any_request_does_not_stall_active_publication(self):
        line = self.stage(2)
        with self.assertRaises(ValidationError):
            self.resolve(self.api, line)
        self.assertEqual(line.state, 'publishing')
        self.finish(line)

    def test_close_failed_put_only_with_original_gallery_evidence(self):
        line = self.stage(6)
        self.send.side_effect = TimeoutError
        self.turn(line)
        self.age(line)
        self.assertEqual(self.turn(line)['state'], 'unknown')
        row = line.publication_id
        self.parent['pictures'].reverse()
        with self.assertRaises(ValidationError):
            self.resolve(self.api, line, 'close_unapplied')
        self.parent['pictures'].reverse()
        self.assertEqual(self.resolve(self.api, line, 'close_unapplied')['state'], 'review')
        self.assertEqual(line.recovery_log[-1]['readback']['root'], row.preview['target']['picture_ids'])
        self.assertEqual(row.state, 'failed')
        self.assertEqual(self.send.call_count, 3)

    def test_stop_after_reserve_does_not_revoke_approval(self):
        line = self.stage(2)
        with patch.object(type(self.shop), '_token', side_effect=self.stop_at_marker):
            self.assertEqual(self.turn(line)['code'], 'publish_disabled')
        self.enabled(True)
        self.finish(line)

    def stop_at_marker(self):
        self.env.cr.execute("UPDATE ir_config_parameter SET value='0' WHERE key=%s",
                            ['meli_optimization.patrol_publish_enabled'])
        return 'fixture'
