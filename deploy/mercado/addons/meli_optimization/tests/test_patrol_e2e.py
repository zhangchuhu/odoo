"""Offline acceptance with real claims, local PNGs and synthetic platform receipts."""
from collections import Counter
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests import tagged

from ..models.optimization import PREFIX, bounded
from ..models.patrol_run import LINE, RUN
from ..models.patrol_usage import USAGE
from .test_patrol_publish import PatrolPublishCase
from .test_patrol_scan import advance_scan, page
from .test_patrol_schedule import key, shop_vals


@tagged('post_install', '-at_install')
class TestPatrolE2E(PatrolPublishCase):
    def setUp(self):
        super().setUp()
        self.clock = self.enterContext(patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now()))
        self.catalogs = {}
        self.products = {}
        self.platform.side_effect = lambda shop, item: self.products[shop.id, item]
        self.enterContext(patch.object(type(self.api), '_screen_reader', side_effect=self.read_catalog))
        self.enterContext(patch.object(type(self.api), '_patrol_scan_reader', side_effect=self.read_catalog))

    def read_catalog(self, shop):
        seller = int(shop.seller_id)
        site = int(shop.marketplace_seller_id)
        catalog = self.catalogs[shop.id]

        def read(path, query=()):
            if path == '/users/me':
                return dict(id=seller)
            if path == f'/marketplace/users/{seller}':
                return dict(user_id=seller, marketplaces=[
                    dict(user_id=site, site_id='MLM', logistic_type='fulfillment')])
            if path == f'/marketplace/users/{site}/items/search':
                offset = int(dict(query)['offset'])
                return dict(page(catalog[offset:offset + 50], len(catalog), offset), seller_id=site)
            return self.reads[path]
        return read

    def bind(self, destinations):
        self.identity = dict(self.identity, color_name='Blue')
        garment = self.collect([55, 56]).garment_id
        rows = []
        for index, shop in enumerate(destinations):
            if index == 0:
                item, parent, scope = self.item, self.parent, self.scope
            else:
                item, parent, scope = deepcopy(self.platform.return_value)
                identifier, cbt = f'MLM{900000 + index}', f'CBT{800000 + index}'
                item.update(id=identifier, cbt_item_id=cbt, seller_id=int(shop.marketplace_seller_id))
                parent.update(id=cbt, seller_id=int(shop.seller_id))
                parent['marketplace_items'][0].update(item_id=identifier, parent_id=cbt,
                    user_id=item['seller_id'], parent_user_id=parent['seller_id'])
                scope.update(item_id=identifier, parent_id=cbt, target_id=cbt)
                scope['affected_sites'][0].update(item_id=identifier)
                self.reads['/marketplace/items/' + identifier] = item
                self.reads['/marketplace/items/' + cbt] = self.reads['/items/' + cbt] = parent
            self.products[shop.id, item['id']] = item, parent, scope
            self.catalogs.setdefault(shop.id, []).append(item['id'])
            target, = self.api._patrol_targets(shop.id, item['id'])
            rows.append(dict(shop_id=shop.id, item_id=item['id'], variant_key=target['target']['variant_key']))
        preview = self.api.workbench_garment_binding_preview(garment.id, rows)
        result = self.api.workbench_garment_binding_apply(garment.id, rows, preview['digest'], key())
        return self.env[PREFIX + 'garment.binding'].browse(result['binding_ids'])

    def scan(self, shop):
        saved = self.api.workbench_patrol_save(dict(shop_id=shop.id, name='Acceptance'), 0, key())
        active = self.api.workbench_patrol_resume(saved['id'], saved['rev'], key())
        receipt = self.api.workbench_patrol_run(saved['id'], active['rev'], key())
        run = self.env[RUN].browse(receipt['run_id'])
        self.drain()
        self.assertEqual(run.state, 'complete', run.diagnostics)
        return run

    def drain(self):
        for _ in range(1500):
            claim = self.ui._patrol_claim('scan', fields.Datetime.now())
            if not claim:
                return
            if claim[0] == 'run':
                advance_scan(self.ui, claim)
            else:
                self.ui._patrol_advance(*claim)
                line = self.env[LINE].browse(claim[1])
                if line.state == 'ready' and line.next_retry_at:
                    facts = self.tasks.browse(line.decision['category']['task_ids'])
                    facts._set(dict(state='succeeded', result=dict(facts=[dict(name='服装类别', value='连衣裙')])))
                if line.state == 'generating':
                    usage = self.api._patrol_current_usage(line)
                    for task in self.tasks.browse(usage.task_ids):
                        self.succeed(task, usage.plan_id, 1000 + task.id)
                self.clock.return_value += timedelta(seconds=31)
        self.fail('scan worker did not drain')

    def test_two_shops_close_browser_and_repeat(self):
        other = self.env['meli.independent.store'].create(shop_vals(491))
        bindings = self.bind([self.shop, self.shop, other])
        self.assertEqual((len(bindings), len(bindings.garment_id)), (3, 1))
        first = self.scan(self.shop)
        second = self.scan(other)
        lines = (first | second).line_ids
        self.assertEqual(Counter(lines.mapped('state')), {'review': 3})
        self.assertEqual({line.decision['reference']['binding_id'] for line in lines}, set(bindings.ids))
        line, = lines.filtered(lambda row: row.item_id == self.item['id'])
        self.send.assert_not_called()
        self.approve(line)
        self.send.assert_not_called()
        # No more workbench calls. Resume each step from the worker's durable state.
        self.finish(line)
        self.assertFalse(self.ui._patrol_claim('publish', fields.Datetime.now()))
        self.assertEqual(self.uploaded, ['new0', 'new1'])
        self.assertEqual(self.item['variations'][0]['picture_ids'], self.uploaded)
        self.assertEqual((lines - line).mapped('state'), ['review', 'review'])
        self.assertEqual(lines.publication_id.ids, [line.publication_id.id])
        writes = self.send.call_count
        self.clock.return_value += timedelta(days=1)
        self.assertEqual(first.policy_id._cron_patrol_due(fields.Datetime.now()), 2)
        self.drain()
        scheduled = self.env[RUN].search([('mode', '=', 'scheduled'), ('policy_id', 'in', (first | second).policy_id.ids)])
        self.assertEqual(scheduled.mapped('state'), ['complete', 'complete'])
        repeat, = scheduled.line_ids.filtered(lambda row: row.item_id == line.item_id)
        self.assertEqual((repeat.state, repeat.reasons), ('missed', ['days_gt']))
        self.assertEqual(repeat.last_verified_at, line.last_verified_at)
        self.assertFalse(repeat.decision['eligible'])
        self.assertFalse(self.env[USAGE].search_count([('line_id', 'in', scheduled.line_ids.ids)]))
        self.assertEqual(self.env[USAGE].search_count([('line_id', 'in', lines.ids)]), 3)
        self.assertEqual(self.send.call_count, writes)

    def test_hundred_variants_thirty_groups(self):
        for index in range(29):
            image = self.pair(self.library.case_id, 200 + index)
            candidate = dict(self.library.payload['research_candidate'], item_id=str(850000 + index))
            payload = dict(research_candidate=candidate, images=[dict(artifact_id=str(image['artifact_id']),
                sha256=image['digest'], mime_type='image/png', width=24, height=24)])
            values = self.library.copy_data()[0]
            values.update(payload=payload, result_hash=bounded(payload))
            self.library._append(values)
        self.bind([self.shop] * 100)
        run = self.scan(self.shop)
        self.assertEqual((run.counts['matched_variants'], len(run.line_ids.filtered(
            lambda line: line.state == 'review'))), (100, 100), Counter(run.line_ids.mapped('state')))
        usages = self.env[USAGE].search([('line_id', 'in', run.line_ids.ids), ('state', '=', 'used')])
        self.assertEqual(len(usages.line_id), 100)
        self.assertEqual(sorted(Counter(usages.mapped('group_key')).values()), [3] * 20 + [4] * 10)
        self.send.assert_not_called()
        chosen, = run.line_ids.filtered(lambda row: row.item_id == self.item['id'])
        detail = self.api.workbench_patrol_review(chosen.id)
        self.api.workbench_patrol_approve(chosen.id, detail['digest'], False, chosen.revision, key())
        self.send.assert_not_called()
        self.finish(chosen)
        self.assertFalse(self.ui._patrol_claim('publish', fields.Datetime.now()))
        self.assertEqual(Counter(run.line_ids.mapped('state')), {'published': 1, 'review': 99})
        self.assertEqual(self.upload_digests, [slot['digest'] for slot in detail['slots']])

    def test_progress_during_partial_page(self):
        receipt = self.api.workbench_patrol_preview(dict(shop_id=self.shop.id, name='Preview'), key())
        run = self.env[RUN].browse(receipt['run_id'])
        run._set(dict(state='scanning', started_at=self.clock.return_value, checkpoint=dict(
            stage='orders', offset=0, groups_done=0, groups_total=109, order_restarts=1,
            last_progress_at='2026-12-30 01:45:12', details={str(n): 'private' for n in range(5)}),
            diagnostics=dict(code='db_conflict', db_deferrals=1)))
        row = self.api.workbench_patrol_runs()['rows'][0]
        self.assertEqual(row.get('progress'), dict(stage='orders', groups_done=0, groups_total=109,
            page_details_done=5, order_restarts=1, db_deferrals=1, last_progress_at='2026-12-30 01:45:12'))
        self.assertNotIn('private', str(row))

    def test_read_step_returns_detached_result(self):
        from ..models import patrol_scan
        self.catalogs[self.shop.id] = ['MLM34']
        receipt = self.api.workbench_patrol_preview(dict(shop_id=self.shop.id, name='Preview'), key())
        run = self.env[RUN].browse(receipt['run_id'])
        self.api._patrol_scan_step(run)
        self.assertEqual(run.checkpoint.get('version'), 2)
        snapshot, read = self.api._patrol_scan_snapshot(run)
        self.assertNotIn('token', snapshot)
        result = patrol_scan.read_scan_step(snapshot, read)
        self.assertEqual(result['checkpoint']['stage'], 'observe')
        self.assertEqual(run.checkpoint['stage'], 'catalog')
        self.assertEqual(snapshot['checkpoint']['stage'], 'catalog')
        self.assertEqual(result['checkpoint']['items'], ['MLM34'])
