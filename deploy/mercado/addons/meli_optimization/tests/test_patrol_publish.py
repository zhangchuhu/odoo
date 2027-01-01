from datetime import timedelta
import hashlib
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import tagged

from ..domain.variant_groups import traditional_groups
from ..models import optimization
from ..models.optimization import PREFIX
from .test_patrol_allocation import lines
from .test_patrol_review import PatrolReviewCase
from .test_patrol_scan import variation
from .test_patrol_schedule import key


class PatrolPublishCase(PatrolReviewCase):
    def setUp(self):
        super().setUp()
        self.item, self.parent, self.scope = self.platform.return_value
        self.params = self.env['ir.config_parameter']
        self.enabled(True)
        self.enterContext(patch.object(type(self.shop), '_token', return_value='fixture'))
        self.uploaded = []
        self.upload_digests = []
        self.send.side_effect = self.marketplace

    def enabled(self, enabled):
        self.params.set_param('meli_optimization.patrol_publish_enabled', str(int(enabled)))

    def marketplace(self, method, path, **kwargs):
        if (method, path) == ('POST', '/pictures/items/upload'):
            ref = f'new{len(self.uploaded)}'
            self.uploaded.append(ref)
            raw = kwargs['body'].split(b'\r\n\r\n', 1)[1].rsplit(b'\r\n--', 1)[0]
            self.upload_digests.append(hashlib.sha256(raw).hexdigest())
            data = dict(id=ref)
        else:
            data = json.loads(kwargs['body'])
            if (method, path) == ('POST', '/items/CBT456/pictures'):
                self.assertEqual(set(data), {'id'})
                refs = self.scope['picture_ids'] + [data['id']]
            else:
                self.assertEqual((method, path), ('PUT', '/global/items/CBT456'))
                self.assertEqual(set(data) - {'pictures', 'variations'}, set())
                refs = [p['id'] for p in data['pictures']]
                for v in data.get('variations', []):
                    self.assertEqual(set(v), {'id', 'picture_ids'})
                    for obj, offset in ((self.parent, 0), (self.item, 100)):
                        row, = [r for r in obj['variations'] if r['id'] == int(v['id']) + offset]
                        row.update(picture_ids=v['picture_ids'])
            for obj in (self.parent, self.item):
                obj.update(pictures=[dict(id=p, secure_url=f'https://http2.mlstatic.com/{p}.jpg') for p in refs])
            self.scope.update(picture_ids=refs, picture_groups=traditional_groups(self.parent))
        return SimpleNamespace(status=200, json=lambda: data)

    def approve(self, line):
        detail = self.api.workbench_patrol_review(line.id)
        slots = [detail['slots'][2], detail['slots'][0]]
        draft = self.api.workbench_patrol_save_draft(line.id, slots, detail['digest'], line.revision, key())
        self.api.workbench_patrol_approve(line.id, draft['digest'], False, line.revision, key())
        self.params.set_param('meli_optimization.effects.case_id', str(line.case_id.id))
        return line

    def turn(self, line):
        now = fields.Datetime.now()
        self.publish_now = max(now, getattr(self, 'publish_now', now), line.next_retry_at or now)
        with patch.object(fields.Datetime, 'now', return_value=self.publish_now):
            claim = self.ui._patrol_claim('publish', self.publish_now)
            self.assertTrue(claim)
            self.assertEqual(claim[:2], ('line', line.id))
            with self.enter_registry_test_mode():
                return self.ui._patrol_advance(*claim)

    def finish(self, line):
        for _ in range(14):
            if line.state == 'published':
                break
            result = self.turn(line)
            self.assertIn(result['state'], ('publishing', 'published'), result)
            self.assertFalse(line.reasons)
        self.assertEqual(line.state, 'published')
        self.assertTrue(line.last_verified_at)
        self.assertEqual(line.publication_id.state, 'published')
        self.assertEqual(line.publication_id.actor_id, line.approved_by)
        ordered = [s['digest'] for s in line.manifest['slots']]
        self.assertEqual([i['sha256'] for i in line.publication_id.preview['desired_value']], ordered)
        self.assertEqual(self.upload_digests[-len(ordered):], ordered)


@tagged('post_install', '-at_install')
class TestPatrolPublish(PatrolPublishCase):
    def track_media_reads(self):
        reads = []
        get_data = optimization.ImageBinary.__get__

        def read(field, record, owner=None):
            if record:
                reads.append(record.id)
            return get_data(field, record, owner)

        self.enterContext(patch.object(optimization.ImageBinary, '__get__', read))
        return reads

    def test_reads_only_live_gallery_between_publication_checks(self):
        line = self.approve(self.generated()[0])
        reader = self.api._image_publish_read
        live = ['/marketplace/items/' + line.item_id, '/marketplace/items/CBT456', '/items/CBT456']
        full = live + ['/users/me', '/marketplace/users/481', '/categories/CBT99', '/categories/CBT99/attributes']
        reads = []
        media = self.track_media_reads()
        for _ in range(9):
            reader.reset_mock()
            self.turn(line)
            reads.append(sorted(c.args[1] for c in reader.call_args_list))
        self.assertEqual(line.state, 'published')
        self.assertEqual([len(paths) for paths in reads], [7, 0, 3, 0, 0, 0, 6, 0, 10])
        self.assertEqual(reads, list(map(sorted, [full, [], live, [], [], [], live * 2, [], live + full])))
        selected = [int(s['artifact_id']) for s in line.manifest['slots']]
        self.assertEqual(media, selected * 2)

    def test_manual_six_images_keep_all_update_readbacks(self):
        from ..domain import canonical_hash
        self.settings['max_pictures_per_item_var'] = 6
        detail = self.ui.workbench_create(dict(shop='Test', item_id=self.item['id'], title='Test'))
        case = self.ui.browse(detail['id'])
        images = [self.pair(case, i) for i in range(1, 7)]
        refs = [str(i['artifact_id']) for i in images]
        payload = dict(operation='garment_swap', case_id=case.id, snapshot_id=detail['snapshot']['id'],
                       source_artifact_ids=refs[:1], target_artifact_ids=refs, selected_indices=list(range(6)))
        plan = self.env[PREFIX + 'artifact'].create(dict(case_id=case.id, payload=payload, digest=canonical_hash(payload)))
        tasks = []
        for i, ref in enumerate(refs):
            task = self.tasks.create(dict(case_id=case.id, snapshot_id=payload['snapshot_id'], task_type='image.generate',
                payload=dict(schema_version='1', source_artifact_ids=refs[:1], target_artifact_id=ref,
                             generation_plan_id=str(plan.id))))
            digest = images[i]['digest']
            image = dict(image_id=f'generated{i}', order=0, role='front', artifact_id=ref, source='fixture',
                         evidence_ids=['e'], mime_type='image/png', width=24, height=24, sha256=digest)
            result = dict(schema_version='1', request_id=f'fixture{i}', image=image,
                          evidence=[dict(id='e', source='fixture', observed_at='2026-11-15T00:00:00Z')],
                          visual_qc=dict(status='passed', candidate_sha256=digest, report=dict(decision='accept')))
            claim = task.claim(['image.generate'])
            task.complete(claim['lease_token'], claim['lease_epoch'], f'upload{i}', result)
            tasks.append(task.id)
        proposal = self.ui.workbench_image_plan_propose(case.id, plan.id, tasks)
        args = case.id, proposal['id'], proposal['digest']
        self.ui.workbench_confirm(*args)
        reader = self.ui._image_publish_read
        reader.reset_mock()
        media = self.track_media_reads()
        variant = str(self.parent['variations'][0]['id'])
        with patch.object(type(self.ui), '_gallery_shop', return_value=self.shop), self.enter_registry_test_mode():
            preview = self.ui.workbench_image_publish_preview(*args, variant)
            job = self.ui.workbench_image_publish_start(*args, preview['digest'], variant, True)
            self.assertEqual(reader.call_count, 14)
            for expected in [0] * 6 + [6] * 5 + [10]:
                reader.reset_mock()
                step = self.ui.workbench_image_publish_reserve(case.id, job['id'])
                self.env.flush_all()
                result = self.ui.workbench_image_publish_dispatch(case.id, job['id'], step['nonce'])
                self.env[PREFIX + 'image.publication'].invalidate_model()
                self.assertEqual(reader.call_count, expected)
        self.assertEqual(result['state'], 'published')
        self.assertEqual(self.send.call_count, 12)
        self.assertEqual(media, [int(r) for r in refs] * 3)
        self.assertEqual(self.parent['variations'][0]['picture_ids'], self.uploaded)
        self.assertEqual(self.upload_digests, [i['digest'] for i in images])

    def test_gallery_change_after_uploads_blocks_first_update(self):
        line = self.approve(self.generated()[0])
        for _ in range(6):
            self.turn(line)
        self.assertEqual(len(self.uploaded), 2)
        self.parent['pictures'].reverse()
        self.turn(line)
        self.assertEqual(self.send.call_count, 2)
        self.assertFalse(line.last_verified_at)

    def test_expired_publication_checks_revalidate_identity_before_upload(self):
        line = self.approve(self.generated()[0])
        for _ in range(4):
            self.turn(line)
        self.assertEqual(len(self.uploaded), 1)
        self.publish_now += timedelta(hours=25)
        self.reads['/users/me'] = dict(id=999)
        reader = self.api._image_publish_read
        reader.reset_mock()
        self.turn(line)
        self.assertIn('/users/me', [call.args[1] for call in reader.call_args_list])
        self.assertEqual(len(self.uploaded), 1)

    def test_old_publication_without_checks_keeps_full_preflight(self):
        line = self.approve(self.generated()[0])
        for _ in range(4):
            self.turn(line)
        row = line.publication_id
        progress = dict(row.progress)
        progress.pop('checks')
        row._set(dict(progress=progress))
        reader = self.api._image_publish_read
        reader.reset_mock()
        self.turn(line)
        self.assertEqual(reader.call_count, 7)
        self.assertEqual(len(self.uploaded), 2)

    def test_wrong_account_on_final_readback_never_marks_published(self):
        line = self.approve(self.generated()[0])
        for _ in range(8):
            self.turn(line)
        self.reads['/users/me'] = dict(id=999)
        self.turn(line)
        self.assertEqual(self.send.call_count, 4)
        self.assertEqual(line.publication_id.state, 'reconciliation_required')
        self.assertFalse(line.last_verified_at)

    def test_synced_gallery_keeps_original_qc_and_publishes_only_approved_images(self):
        line, usage = self.reserve()
        self.api._patrol_generate_step(line)
        tasks = self.tasks.browse(usage.task_ids)
        for i, task in enumerate(tasks[:-1]):
            self.succeed(task, usage.plan_id, 81 + i)
        pending = tasks[-1]
        pending.claim(['image.generate'])
        pending._set(dict(status_detail=dict(code='host_review_required'),
                          lease_expires_at=fields.Datetime.now() - timedelta(minutes=2)))
        self.api._patrol_collect(line)
        sync = self.sync_first_gallery(line)
        order = [t.result['image']['artifact_id'] for t in tasks[:2]][::-1]
        self.api.workbench_patrol_prepare_review(line.id, usage.plan_id.id, sync.id, order, [pending.id])
        detail = self.api.workbench_patrol_review(line.id)
        self.api.workbench_patrol_approve(line.id, detail['digest'], True, line.revision, key())
        self.assertFalse(self.uploaded)
        self.finish(line)
        self.assertEqual(line.publication_id.preview['snapshot_id'], sync.id)
        self.assertEqual([s['artifact_id'] for s in line.manifest['slots']], order)
        self.assertEqual(len(self.uploaded), 2)

    def approved_siblings(self):
        for obj, offset in ((self.parent, 0), (self.item, 100)):
            obj['variations'].extend([variation(offset + 2, 'blue', 23), variation(offset + 3, 'pink', 24)])
            obj.update(price=99, video_id='keep', marketing=['promo'])
        self.scope.update(picture_groups=traditional_groups(self.parent))
        blue, pink = lines(self.api, self.shop).sorted('id')
        for line, color, number in ((blue, 'Blue', 55), (pink, 'Pink', 65)):
            self.identity = dict(self.identity, color_name=color, color_key=f'id:{number}')
            gid = self.collect([number, number + 1]).garment_id.id
            rows = [dict(shop_id=self.shop.id, item_id=line.item_id, variant_key=line.variant_key)]
            with patch.object(optimization, '_image_mode', return_value='cos_direct'):
                preview = self.api.workbench_garment_binding_preview(gid, rows)
                self.api.workbench_garment_binding_apply(gid, rows, preview['digest'], key())
            self.api._patrol_prepare(line)
            self.api._patrol_reference_step(line)
            self.api._patrol_reserve(line)
            task = self.tasks.browse(line.decision['category']['task_ids'])
            task._set(dict(state='succeeded', result=dict(facts=[dict(name='服装类别', value='连衣裙')])))
            self.api._patrol_reserve(line)
            self.api._patrol_generate_step(line)
            usage = self.api._patrol_current_usage(line)
            for n, task in enumerate(self.tasks.browse(usage.task_ids), number + 30):
                self.succeed(task, usage.plan_id, n)
            self.api._patrol_collect(line)
            self.approve(line)
        return blue, pink

    def test_missing_sibling_site_sku_after_final_put_keeps_parent_locked(self):
        blue, pink = self.approved_siblings()

        def remove_pink(method, path, **kwargs):
            response = self.marketplace(method, path, **kwargs)
            if method == 'PUT' and self.parent['variations'][0]['picture_ids'] == self.uploaded:
                self.item['variations'].pop()
            return response

        self.send.side_effect = remove_pink
        self.turn(blue)
        self.assertEqual(self.turn(pink)['code'], 'parent_busy')
        for _ in range(8):
            self.turn(blue)
        self.assertEqual(self.parent['variations'][-1]['picture_ids'], ['pink'])
        self.assertEqual([v['id'] for v in self.item['variations']], [101, 102])
        self.assertEqual(blue.state, 'unknown')
        self.assertEqual(blue.publication_id.state, 'reconciliation_required')
        self.assertFalse(blue.last_verified_at)
        self.assertFalse(self.env[PREFIX + 'effect.observation'].search_count([
            ('publication_id', '=', blue.publication_id.id)]))
        self.assertEqual(self.turn(pink)['code'], 'parent_busy')
        self.assertFalse(pink.publication_id)

    def test_sibling_site_sku_replaced_before_dispatch(self):
        blue, pink = self.approved_siblings()
        self.turn(blue)
        self.turn(pink)
        self.turn(blue)
        self.item['variations'][-1].update(id=999)
        self.turn(blue)
        self.send.assert_not_called()
        self.assertEqual(blue.state, 'unknown')

    def test_siblings_serialize_and_preserve_other_skus(self):
        blue, pink = self.approved_siblings()
        before = deepcopy(self.parent)
        self.assertEqual(self.turn(blue)['state'], 'publishing')
        self.assertFalse(blue.last_verified_at)
        self.assertEqual(self.turn(pink)['code'], 'parent_busy')
        self.assertFalse(pink.publication_id)
        self.send.assert_not_called()
        self.finish(blue)
        self.assertEqual(self.uploaded, ['new0', 'new1'])
        self.assertEqual(self.turn(pink)['state'], 'publishing')
        self.assertEqual(pink.publication_id.preview['capacity']['retained_count'], 2)
        self.finish(pink)
        self.assertEqual([v['picture_ids'] for v in self.parent['variations']],
                         [['new0', 'new1'], ['new0', 'new1'], ['new2', 'new3']])
        for obj in (self.parent, before):
            obj.pop('pictures')
            for v in obj['variations']:
                v.pop('picture_ids')
        self.assertEqual(self.parent, before)
        self.assertEqual(self.env[PREFIX + 'effect.observation'].search_count([
            ('publication_id', 'in', (blue + pink).publication_id.ids)]), 2)

    def test_plain_listing_reorders_and_deletes_without_browser(self):
        self.item.update(variations=[], attributes=[dict(id='COLOR', value_name='Blue')])
        self.parent.update(variations=[])
        line = self.approve(self.generated()[0])
        self.finish(line)
        self.assertEqual([p['id'] for p in self.parent['pictures']], ['new0', 'new1'])
        self.assertEqual(self.send.call_count, 5)

    def test_stop_switch_and_stale_scope_prevent_writes(self):
        line = self.approve(self.generated()[0])
        self.enabled(False)
        self.assertEqual(self.turn(line)['code'], 'publish_disabled')
        self.assertFalse(line.publication_id)
        due = line.next_retry_at
        self.assertTrue(due)
        self.assertFalse(self.ui._patrol_claim('publish', fields.Datetime.now()))
        self.enabled(True)
        with patch.object(type(self.ui), '_patrol_claim', wraps=self.ui._patrol_claim) as claim:
            self.turn(line)
            self.assertGreaterEqual(claim.call_args.args[1], due)
        self.assertEqual(line.publication_id.progress['phase'], 'ready')
        self.turn(line)
        nonce = line.publication_id.progress['nonce']
        with self.assertRaises(AccessError):
            self.api.with_context(_patrol_publish=True).workbench_image_publish_dispatch(
                line.case_id.id, line.publication_id.id, nonce)
        self.enabled(False)
        self.assertEqual(self.turn(line)['code'], 'publish_disabled')
        self.enabled(True)
        self.item['status'] = 'paused'
        self.turn(line)
        self.send.assert_not_called()
        self.assertFalse(line.last_verified_at)

    def test_foreign_change_before_start(self):
        line = self.approve(self.generated()[0])
        self.parent['pictures'].reverse()
        self.turn(line)
        self.assertFalse(line.publication_id)
        self.send.assert_not_called()

    def test_emergency_stop_while_preparing_request(self):
        line = self.approve(self.generated()[0])
        self.turn(line)
        self.turn(line)
        # The ORM parameter cache can lag a different process. Change the stored
        # value after the first check, just before the independent marker cursor.
        def stop():
            self.env.cr.execute("UPDATE ir_config_parameter SET value='0' WHERE key=%s",
                                ['meli_optimization.patrol_publish_enabled'])
            return 'fixture'

        with patch.object(type(self.shop), '_token', side_effect=stop):
            self.turn(line)
        self.send.assert_not_called()
        self.assertFalse(line.publication_id.progress.get('dispatched'))

    def test_unverified_site_members_after_write_keep_parent_locked(self):
        line = self.approve(self.generated()[0])

        def changed(method, path, **kwargs):
            response = self.marketplace(method, path, **kwargs)
            if method == 'PUT' and self.parent['variations'][0]['picture_ids'] == self.uploaded:
                self.item['variations'][0].update(id=999)
            return response

        self.send.side_effect = changed
        for _ in range(9):
            self.turn(line)
        self.assertEqual(line.state, 'unknown')
        self.assertEqual(line.publication_id.state, 'reconciliation_required')
        self.assertFalse(line.last_verified_at)
        self.assertFalse(self.env[PREFIX + 'effect.observation'].search_count([
            ('publication_id', '=', line.publication_id.id)]))

    def test_cross_site_capacity_and_old_proposal(self):
        line = self.approve(self.generated()[0])
        self.parent['marketplace_items'].append(dict(site_id='MLA', item_id='MLA123'))
        self.turn(line)
        self.assertFalse(line.publication_id)
        self.parent['marketplace_items'].pop()
        line._set(dict(state='approved'))
        self.settings.update(max_pictures_per_item_var=1)
        self.turn(line)
        self.assertFalse(line.publication_id)
        proposal = line.proposal_id
        line._set(dict(proposal_id=False))
        with self.assertRaises(AccessError):
            self.api.with_context(_patrol_publish=True).workbench_image_publish_start(
                line.case_id.id, proposal.id, proposal.digest, '', line.members[0], True)
        self.send.assert_not_called()

    def test_revoked_writer_and_superseded_approval(self):
        line = self.approve(self.generated()[0])
        self.turn(line)
        self.turn(line)
        manager = self.env.ref('meli_oerp.group_mercadolibre_manager')
        self.editor.write({'group_ids': [(3, self.writer.id), (3, manager.id)]})
        self.assertFalse(self.editor.has_group('meli_bff.group_writer'))
        self.assertEqual(self.turn(line)['code'], 'authorization_or_identity')
        self.editor.write({'group_ids': [(4, self.writer.id), (4, manager.id)]})
        line._set(dict(manifest_revision=line.manifest_revision + 1))
        self.turn(line)
        self.send.assert_not_called()
        self.assertFalse(line.last_verified_at)
