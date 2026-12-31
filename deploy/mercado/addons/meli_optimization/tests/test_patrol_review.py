from datetime import timedelta, timezone
from unittest.mock import patch

from odoo import fields
from odoo.addons.meli_platform_adapter import transport
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from ..domain.screening import ScreeningCheckError
from ..models.optimization import PREFIX, bounded
from ..models.patrol_usage import USAGE
from .test_patrol_allocation import lines
from .test_patrol_generation import PatrolGenerationCase
from .test_patrol_scan import page
from .test_patrol_schedule import key


class PatrolReviewCase(PatrolGenerationCase):
    def setUp(self):
        super().setUp()
        self.writer = self.env.ref('meli_bff.group_writer')
        self.editor.write({'group_ids': [(4, self.writer.id)]})
        item, parent, _ = self.platform.return_value
        mapping = dict(item_id=item['id'], site_id='MLM', user_id=482, parent_id='CBT456',
                       parent_user_id=481, logistic_type='fulfillment')
        parent.update(category_id='CBT99', marketplace_items=[mapping])
        self.settings = dict(max_pictures_per_item=10, max_pictures_per_item_var=5)
        self.reads = {
            '/users/me': dict(id=481),
            '/marketplace/users/481': dict(user_id=481, marketplaces=[mapping]),
            '/marketplace/items/' + item['id']: item,
            '/marketplace/items/CBT456': parent, '/items/CBT456': parent,
            '/categories/CBT99': dict(id='CBT99', settings=self.settings),
            '/categories/CBT99/attributes': [dict(id='COLOR', tags=dict(defines_picture=True))],
            '/marketplace/orders/search': page([]),
        }
        self.enterContext(patch.object(type(self.api), '_image_publish_read',
                                       side_effect=lambda shop, path: self.reads[path]))
        self.enterContext(patch.object(type(self.api), '_screen_reader',
                                       return_value=lambda path, *args: self.reads[path]))
        self.send = self.enterContext(patch.object(transport, 'send', side_effect=AssertionError))

    def sync_first_gallery(self, line):
        from ..models.variant_workbench import _VARIANT_SNAPSHOT_GUARD
        case, old = line.case_id, line.snapshot_id
        pictures = old.payload['variant_scope']['picture_ids']
        images = [str(self.pair(case, 100 + i)['artifact_id']) for i in range(len(pictures))]
        payload = dict(old.payload, pictures=[dict(id=i) for i in pictures], source_image_artifact_ids=images,
                       site_gallery=dict(source='site_variations', item_id=line.item_id,
                                         site_variant_ids=line.site_members, picture_ids=pictures))
        return self.env[PREFIX+'snapshot'].with_context(_variant_snapshot_guard=_VARIANT_SNAPSHOT_GUARD).create(
            dict(case_id=case.id, payload=payload))

    def generated(self, partial=False):
        line, usage = self.reserve()
        self.api._patrol_generate_step(line)
        for number, task in enumerate(self.tasks.browse(usage.task_ids), 81):
            if partial and number == 84:
                task._set(dict(state='failed'))
            else:
                self.succeed(task, usage.plan_id, number)
        self.assertEqual(self.api._patrol_collect(line)['state'], 'review')
        return line, usage


@tagged('post_install', '-at_install')
class TestPatrolReview(PatrolReviewCase):
    def test_first_gallery_sync_can_preview_and_handoff_only_completed_images(self):
        line, usage = self.reserve()
        self.api._patrol_generate_step(line)
        tasks = self.tasks.browse(usage.task_ids)
        for i, task in enumerate(tasks[:-1]):
            self.succeed(task, usage.plan_id, 81 + i)
        pending = tasks[-1]
        pending.claim(['image.generate'])
        pending._set(dict(status_detail=dict(code='host_review_required')))
        self.assertEqual(self.api._patrol_collect(line)['state'], 'generating')
        case, old = line.case_id, line.snapshot_id
        snap = self.sync_first_gallery(line)
        plan = usage.plan_id.id
        info = self.api.workbench_detail(case.id)['image_plan_routes'][str(plan)]
        self.assertEqual(info['line_id'], line.id)
        self.assertEqual(info['snapshot_id'], old.id)
        self.assertFalse(line.proposal_id)
        self.assertEqual(line.state, 'generating')
        ids = [t.result['image']['artifact_id'] for t in tasks[:-1]][::-1]
        move = self.api.workbench_patrol_prepare_review
        args = (line.id, plan, snap.id, ids, [pending.id])
        with self.assertRaises(ValidationError):
            move(*args)
        pending._set(dict(lease_expires_at=fields.Datetime.now() - timedelta(minutes=2)))
        for bad in ((line.id, plan, snap.id, ids, []), (line.id, plan, old.id, ids, [pending.id]),
                    (line.id, plan, snap.id, ['0'], [pending.id])):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                move(*bad)
        self.assertEqual(line.state, 'generating')
        move(*args)
        self.assertEqual(line.state, 'review')
        self.assertFalse(line.proposal_id)
        self.assertEqual(pending.state, 'running')
        detail = self.api.workbench_patrol_review(line.id)
        self.assertEqual([slot['artifact_id'] for slot in detail['slots']], ids)
        self.assertEqual(detail['skipped'], [usage.indices[-1]])
        self.assertTrue(detail['can_approve'])
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_approve(line.id, detail['digest'], False, line.revision, key())
        self.api.workbench_patrol_approve(line.id, detail['digest'], True, line.revision, key())
        self.assertEqual(line.proposal_id.payload['snapshot_id'], snap.id)
        self.assertEqual(line.proposal_id.payload['source_snapshot_id'], old.id)
        self.assertEqual(line.proposal_id.payload['task_ids'], tasks[:-1].ids[::-1])
        self.assertFalse(line.publication_id)
        self.send.assert_not_called()

    def test_final_sequence_is_the_confirmed_proposal(self):
        line, usage = self.generated()
        detail = self.api.workbench_patrol_review(line.id)
        a, b, c, d, chart = detail['slots']
        self.assertEqual(detail['manual_reviews'], {})
        self.assertEqual(detail['scope']['selected_group_variant_ids'], line.members)
        self.assertEqual(detail['scope']['variant_picture_limit'], 5)
        self.assertEqual(detail['revision'], line.revision)
        self.assertFalse(line.proposal_id)
        draft = self.api.workbench_patrol_save_draft(line.id, [c, a], detail['digest'], line.revision, key())
        self.assertEqual(self.api.workbench_patrol_review(line.id)['digest'], draft['digest'])
        args = (line.id, draft['digest'], False, draft['revision'], key())
        receipt = self.api.workbench_patrol_approve(*args)
        self.assertEqual(self.api.workbench_patrol_approve(*args), receipt)
        self.assertEqual(receipt['state'], 'approved')
        self.assertFalse(receipt['publish_enabled'])
        self.assertEqual(line.approved_by, self.editor)
        self.assertEqual(receipt['confirmation_id'], usage.confirmation_id.id)
        self.assertEqual(line.confirmation_id.proposal_id, line.proposal_id)
        self.assertEqual(line.confirmation_id.user_id, self.editor)
        self.assertEqual(line.manifest['slots'], [c, a])
        self.assertEqual(line.manifest['digest'], draft['digest'])
        payload = line.proposal_id.payload
        self.assertEqual(payload['task_ids'], [c['task_id'], a['task_id']])
        self.assertEqual(payload['desired_value'], [self.tasks.browse(s['task_id']).result['image'] for s in (c, a)])
        self.assertEqual(self.env[PREFIX + 'confirmation'].search_count([('proposal_id', '=', line.proposal_id.id)]), 1)
        self.assertFalse(line.publication_id)
        self.send.assert_not_called()

    def test_partial_confirmation_and_chart_position(self):
        line, usage = self.generated(partial=True)
        detail = self.api.workbench_patrol_review(line.id)
        a, b, c, chart = detail['slots']
        self.assertEqual(detail['failed'], [3])
        draft = self.api.workbench_patrol_save_draft(line.id, [c, chart, b], detail['digest'], line.revision, key())
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_approve(line.id, draft['digest'], False, line.revision, key())
        self.api.workbench_patrol_approve(line.id, draft['digest'], True, line.revision, key())
        self.assertEqual(line.proposal_id.payload['task_ids'], [c['task_id'], b['task_id']])
        self.assertEqual(line.proposal_id.payload['quality_resolutions'][1], 'source_chart')
        self.assertTrue(usage.decision['accept_partial'])

    def test_reject_stale_and_untrusted_slots(self):
        line, usage = self.generated()
        detail = self.api.workbench_patrol_review(line.id)
        a, b, c, d, chart = detail['slots']
        for slots in ([], [chart], [chart, a], [a, a], [dict(a, url='external')],
                      [dict(a, task_id=True)], [dict(a, artifact_id=b['artifact_id'])]):
            with self.assertRaises(ValidationError):
                self.api.workbench_patrol_save_draft(line.id, slots, detail['digest'], line.revision, key())
        args = (line.id, [b], detail['digest'], line.revision, key())
        draft = self.api.workbench_patrol_save_draft(*args)
        self.assertEqual(self.api.workbench_patrol_save_draft(*args), draft)
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_save_draft(line.id, [c], detail['digest'], line.revision, args[-1])
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_approve(line.id, detail['digest'], False, detail['revision'], key())
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_approve(line.id, detail['digest'], False, draft['revision'], key())
        self.tasks.browse(b['task_id'])._set(dict(state='failed'))
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_approve(line.id, draft['digest'], True, line.revision, key())
        self.assertFalse(line.proposal_id)

    def test_edited_subset_requires_the_displayed_capacity_and_qc(self):
        line, usage = self.generated(partial=True)
        detail = self.api.workbench_patrol_review(line.id)
        a, b, c, chart = detail['slots']
        for change in ('capacity', 'unselected_qc'):
            with self.subTest(change=change):
                self.settings['max_pictures_per_item_var'] = 6 if change == 'capacity' else 5
                if change == 'unselected_qc':
                    self.tasks.browse(b['task_id'])._set(dict(state='failed'))
                with self.assertRaises(ValidationError):
                    self.api.workbench_patrol_save_draft(line.id, [c, a], detail['digest'], detail['revision'], key())
                self.assertEqual(line.revision, detail['revision'])
                self.assertFalse(line.manifest)
                self.assertFalse(usage.confirmation_id)

    def test_binding_change_keeps_original_images_in_approval_queue(self):
        line, usage = self.reserve()
        self.api._patrol_generate_step(line)
        for number, task in enumerate(self.tasks.browse(usage.task_ids), 81):
            self.succeed(task, usage.plan_id, number)
        ref = usage.reference
        self.api.workbench_garment_binding_unbind(ref['binding_id'], ref['binding_rev'], key())
        self.assertEqual(self.api._patrol_collect(line)['state'], 'review')
        row, = self.api.workbench_patrol_lines(filters={'state': 'review'})['rows']
        self.assertFalse(row['confirmation_id'])
        self.assertEqual(row['reasons'], ['binding_changed'])
        detail = self.api.workbench_patrol_review(line.id)
        self.assertTrue(detail['binding_change'])
        self.assertTrue(detail['can_approve'])
        self.assertEqual(detail['reference'], ref)
        self.assertEqual(detail['reference_artifact_ids'], usage.plan_id.payload['source_artifact_ids'])
        approved = self.api.workbench_patrol_approve(line.id, detail['digest'], False, line.revision, key())
        self.assertEqual(approved['state'], 'approved')
        self.assertFalse(line.publication_id)

    def test_first_binding_after_snapshot_generation_keeps_frozen_reference(self):
        line = self.ready(lines(self.api, self.shop))
        line._set(dict(state='preparing'))
        self.api._patrol_reference_step(line)
        usage = self.env[USAGE].browse(self.api._patrol_reserve(line))
        self.api._patrol_generate_step(line)
        for number, task in enumerate(self.tasks.browse(usage.task_ids), 81):
            self.succeed(task, usage.plan_id, number)
        self.identity = dict(self.identity, color_name='Blue', color_key='id:65')
        version = self.collect([65])
        gid = version.garment_id.id
        rows = [dict(shop_id=line.shop_id.id, item_id=line.item_id, variant_key=line.variant_key)]
        preview = self.api.workbench_garment_binding_preview(gid, rows)
        receipt = self.api.workbench_garment_binding_apply(gid, rows, preview['digest'], key())
        self.assertEqual(self.api._patrol_collect(line)['state'], 'review')
        detail = self.api.workbench_patrol_review(line.id)
        self.assertEqual(detail['reference']['kind'], 'snapshot')
        self.assertEqual(detail['binding_change']['binding_id'], receipt['binding_ids'][0])
        self.assertEqual(detail['reference_artifact_ids'], list(map(str, self.originals)))
        draft = self.api.workbench_patrol_save_draft(line.id, detail['slots'], detail['digest'], line.revision, key())
        approved = self.api.workbench_patrol_approve(line.id, draft['digest'], False, draft['revision'], key())
        self.assertEqual(approved['state'], 'approved')
        self.assertFalse(line.publication_id)

    def test_new_snapshot_allows_review_without_changing_the_publication_target(self):
        line, usage = self.generated()
        old = line.snapshot_id
        payload = dict(old.payload, title='Different listing facts')
        self.env[PREFIX + 'snapshot']._append(dict(case_id=line.case_id.id, company_id=line.company_id.id,
                                                 payload=payload, digest=bounded(payload)))
        self.assertEqual(self.api._patrol_collect(line)['state'], 'review')
        detail = self.api.workbench_patrol_review(line.id)
        self.assertEqual(detail['snapshot_id'], old.id)
        self.assertTrue(detail['snapshot_changed'])
        self.assertTrue(detail['slots'])
        self.assertFalse(detail['can_approve'])
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_approve(line.id, detail['digest'], False, line.revision, key())
        self.assertFalse(line.proposal_id)

    def test_old_workbench_cannot_confirm_or_dispatch(self):
        line, usage = self.generated()
        ui = self.api.with_context(_patrol_approval=True, _patrol_publish=True)
        with self.assertRaises(AccessError):
            ui.workbench_image_plan_propose(line.case_id.id, usage.plan_id.id, usage.task_ids)
        task = self.tasks.browse(usage.task_ids[0])
        with self.assertRaises(AccessError):
            ui.workbench_propose(line.case_id.id, task.id, bounded(task.result), 'images', [0])
        detail = ui.workbench_patrol_review(line.id)
        ui.workbench_patrol_approve(line.id, detail['digest'], False, line.revision, key())
        proposal = line.proposal_id.with_env(ui.env)
        with self.assertRaises(AccessError):
            ui.workbench_confirm(line.case_id.id, proposal.id, proposal.digest)
        with self.assertRaises(AccessError):
            proposal.confirm(proposal.digest)
        with self.assertRaises(AccessError):
            proposal.create(dict(case_id=line.case_id.id, payload=proposal.payload))
        for switch in ('0', '1'):
            self.env['ir.config_parameter'].set_param('meli_optimization.patrol_publish_enabled', switch)
            with self.assertRaises(AccessError):
                ui.workbench_image_publish_start(line.case_id.id, proposal.id, proposal.digest, '', line.members[0], True)
        self.assertFalse(line.publication_id)
        publication = self.env[PREFIX + 'image.publication']._append(dict(
            case_id=line.case_id.id, company_id=self.company.id, actor_id=self.editor.id, proposal_id=proposal.id,
            preview_digest='blocked', preview={}, progress=dict(phase='ready', uploaded=[], total=5)))
        for state in ('approved', 'publishing', 'unknown'):
            line._set(dict(publication_id=publication.id, state=state))
            with self.assertRaises(AccessError):
                ui.workbench_image_publish_reserve(line.case_id.id, publication.id)
            with self.assertRaises(AccessError):
                ui.workbench_image_publish_dispatch(line.case_id.id, publication.id, 'forged')
        self.send.assert_not_called()

    def test_check_live_scope_binding_and_writer(self):
        line, usage = self.generated()
        detail = self.api.workbench_patrol_review(line.id)
        approve = self.api.workbench_patrol_approve
        args = (line.id, detail['digest'], False, line.revision, key())
        with self.assertRaises(AccessError):
            self.ui.workbench_patrol_approve(*args)
        with self.assertRaises(AccessError):
            self.api.with_context(optimization_scope_v2=True, meli_store_selection='choose').workbench_patrol_approve(*args)
        manager = self.env.ref('meli_oerp.group_mercadolibre_manager')
        self.editor.write({'group_ids': [(3, self.writer.id), (3, manager.id)]})
        self.assertFalse(self.editor.has_group('meli_bff.group_writer'))
        with self.assertRaises(AccessError):
            approve(*args)
        self.editor.write({'group_ids': [(4, self.writer.id), (4, manager.id)]})
        mapping = self.reads['/items/CBT456']['marketplace_items']
        mapping.append(dict(site_id='MLA', item_id='MLA45'))
        with self.assertRaises(ValidationError):
            approve(*args)
        mapping.pop()
        self.settings['max_pictures_per_item_var'] = 6
        with self.assertRaises(ValidationError):
            approve(*args)
        self.settings['max_pictures_per_item_var'] = 3
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_save_draft(line.id, detail['slots'], detail['digest'], line.revision, key())
        self.settings['max_pictures_per_item_var'] = 5
        self.collect([57])
        updated = self.api.workbench_patrol_review(line.id)
        self.assertTrue(updated['version_changed'])
        self.assertEqual(updated['reference'], usage.reference)
        self.assertEqual(updated['digest'], detail['digest'])
        self.api.workbench_garment_binding_unbind(usage.reference['binding_id'], usage.reference['binding_rev'], key())
        with self.assertRaises(ValidationError):
            approve(*args)
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_save_draft(line.id, detail['slots'], detail['digest'], line.revision, key())
        self.assertFalse(line.proposal_id)
        self.assertFalse(usage.confirmation_id)

    def advance_redo(self, line):
        claim = self.ui._patrol_claim('scan', fields.Datetime.now())
        self.assertEqual(claim[:2], ('line', line.id))
        self.ui._patrol_advance(*claim)
        self.env.invalidate_all()

    def paid_group(self, item_id, oid):
        created = (fields.Datetime.now().replace(tzinfo=timezone.utc) - timedelta(hours=1)).isoformat()
        return dict(config=dict(items=[dict(id=item_id)]),
                    orders=[dict(id=oid, status='paid', seller=dict(id=482), date_created=created)])

    def test_redo_checks_latest_stock_after_order_pages(self):
        line, usage = self.generated()
        self.api.workbench_patrol_redo(line.id, line.revision, key())
        self.advance_redo(line)
        self.platform.return_value[0]['variations'][0]['available_quantity'] = 1
        self.advance_redo(line)
        self.assertEqual((line.state, line.reasons), ('missed', ['stock_gt']))
        self.assertEqual(usage.state, 'used')

    def test_redo_checks_new_paid_orders(self):
        line, usage = self.generated()
        self.reads['/marketplace/orders/search'] = page([self.paid_group(line.item_id, i) for i in (9, 10, 11)])
        self.api.workbench_patrol_redo(line.id, line.revision, key())
        self.advance_redo(line)
        self.advance_redo(line)
        self.assertEqual((line.state, line.reasons), ('missed', ['orders_lt']))
        self.assertEqual(line.decision['redo']['orders'], 3)
        self.assertEqual(line.orders, 0)
        self.assertEqual(line.attempt, usage.attempt)

    def test_redo_preserves_page_and_exclusion_across_rate_limit(self):
        line, usage = self.generated()
        reads = []
        first = [self.paid_group(line.item_id if oid == 1 else 'MLM14', oid) for oid in range(1, 51)]

        def read(path, query=()):
            if path != '/marketplace/orders/search':
                return self.reads[path]
            args = dict(query)
            reads.append((int(args['offset']), args['date_created.from'], args['date_created.to']))
            if len(reads) == 2:
                raise ScreeningCheckError('order_search', 'platform_http_error', 'slow',
                                          dict(http_status=429, retry_after=75))
            if args['offset'] == '0':
                return page(first, 51)
            return page([self.paid_group(line.item_id, 51)], 51, 50)

        with patch.object(type(self.api), '_screen_reader', return_value=read), \
                patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now()) as clock:
            args = (line.id, line.revision, key())
            receipt = self.api.workbench_patrol_redo(*args)
            self.assertFalse(reads)
            self.advance_redo(line)
            self.assertEqual(len(reads), 1)
            self.assertEqual(line.redo_checkpoint['offset'], 50)
            self.assertEqual(line.state, 'preparing')
            self.assertFalse(line.decision['eligible'])
            self.assertEqual(self.api._patrol_prepare(lines(self.api, self.shop))['code'], 'patrol_active')
            with self.assertRaises(ValidationError):
                self.api._patrol_reserve(line)
            with self.assertRaises(ValidationError):
                self.api._patrol_guard_manual(line.case_id)
            self.advance_redo(line)
            self.assertEqual(line.next_retry_at, clock.return_value + timedelta(seconds=75))
            self.assertEqual(line.redo_checkpoint['offset'], 50)
            self.assertEqual(self.api.workbench_patrol_redo(*args), receipt)
            self.assertIsNone(self.ui._patrol_claim('scan', clock.return_value))
            clock.return_value = line.next_retry_at
            self.advance_redo(line)
            self.assertEqual([r[0] for r in reads], [0, 50, 50])
            self.assertEqual(len(set(r[1:] for r in reads)), 1)
            self.assertFalse(line.decision['eligible'])
            self.advance_redo(line)
            self.assertFalse(line.redo_checkpoint)
            self.assertTrue(line.decision['eligible'])
            self.assertEqual(line.decision['redo']['orders'], 2)
            self.assertEqual(line.attempt, usage.attempt)
            self.assertEqual(line.state, 'preparing')

    def test_redo_exhausted_retries_stop_before_allocation(self):
        line, usage = self.generated()
        self.api.workbench_patrol_redo(line.id, line.revision, key())
        error = ScreeningCheckError('order_search', 'platform_http_error', 'slow', dict(http_status=503))
        with patch.object(type(self.api), '_screen_reader', side_effect=error), \
                patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now()) as clock:
            for delay in (5, 10):
                self.advance_redo(line)
                self.assertEqual(line.next_retry_at, clock.return_value + timedelta(seconds=delay))
                clock.return_value = line.next_retry_at
            self.advance_redo(line)
        self.assertEqual(line.state, 'check')
        self.assertFalse(line.redo_checkpoint)
        self.assertFalse(line.decision['eligible'])
        self.assertEqual(usage.state, 'used')
        self.assertEqual(line.attempt, usage.attempt)

    def test_redo_uses_new_group(self):
        line, usage = self.generated()
        image = self.pair(self.library.case_id, 93)
        payload = dict(images=[dict(artifact_id=str(image['artifact_id']), mime_type='image/png', sha256=image['digest'])],
                       research_candidate=dict(platform='shein-us', item_id='93', visual_category='dress', sold_display='10'))
        other = self.library._append(dict(case_id=self.library.case_id.id, snapshot_id=self.library.snapshot_id.id,
                                          name='Another', site_id='USA', payload=payload, result_hash=bounded(payload)))
        args = (line.id, line.revision, key())
        receipt = self.api.workbench_patrol_redo(*args)
        self.assertEqual(self.api.workbench_patrol_redo(*args), receipt)
        self.assertEqual(line.state, 'preparing')
        self.assertEqual(usage.decision['action'], 'redo')
        self.assertEqual(usage.state, 'used')
        self.assertFalse(line.manifest)
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_review(line.id)
        self.advance_redo(line)
        self.advance_redo(line)
        self.advance_redo(line)
        self.assertEqual(line.state, 'ready')
        self.assertTrue(self.api._patrol_reserve(line))
        self.assertEqual(line.attempt, 2)
        self.assertEqual(self.api._patrol_current_usage(line).library_id, other)

    def test_skip_releases_only_this_round(self):
        line, usage = self.generated()
        args = (line.id, line.revision, key())
        receipt = self.api.workbench_patrol_skip(*args)
        self.assertEqual(self.api.workbench_patrol_skip(*args), receipt)
        self.assertEqual(line.state, 'skipped')
        self.assertEqual(usage.decision['action'], 'skip')
        self.assertEqual(usage.state, 'used')
        self.assertFalse(line.confirmation_id)
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_redo(line.id, line.revision, key())
        self.assertEqual(self.api.workbench_patrol_lines(filters={'state': 'review'})['total'], 0)
        self.assertEqual(self.api.workbench_patrol_lines(filters={'state': 'skipped'})['rows'][0]['id'], line.id)

    def test_plain_listing_capacity_and_history_after_approval(self):
        item, parent, _ = self.platform.return_value
        item.update(variations=[], attributes=[dict(id='COLOR', value_name='Blue')])
        parent.update(variations=[])
        self.settings.update(max_pictures_per_item=5)
        line, usage = self.generated()
        detail = self.api.workbench_patrol_review(line.id)
        self.assertEqual(line.members, [])
        self.assertEqual(detail['limit_code'], 'temporary_picture_limit')
        with self.assertRaises(ValidationError):
            self.api.workbench_patrol_approve(line.id, detail['digest'], False, line.revision, key())
        ordered = [detail['slots'][2], detail['slots'][0]]
        draft = self.api.workbench_patrol_save_draft(line.id, ordered, detail['digest'], line.revision, key())
        self.api.workbench_patrol_approve(line.id, draft['digest'], False, line.revision, key())
        item.update(status='paused')
        history = self.api.workbench_patrol_review(line.id)
        self.assertFalse(history['can_approve'])
        self.assertEqual(history['state'], 'approved')
        self.assertEqual(history['slots'], ordered)
        self.assertEqual(usage.decision['manifest']['slots'], ordered)
