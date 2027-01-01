"""Offline rollout drills. External gallery, object store and image host are fixtures."""
import base64
from copy import deepcopy
import logging
from pathlib import Path
import sys
from unittest.mock import patch
import uuid

from odoo import api, sql_db, SUPERUSER_ID
from odoo.exceptions import AccessError
from odoo.tests import tagged

from . import test_garment_finalize
from .garment_common import GarmentCase
from .test_garment_selection import GarmentSelectionCase
from ..domain import media_store
from ..models.garment_finalize import finalize_transaction
from ..models.optimization import PREFIX, bounded


_logger = logging.getLogger(__name__)
_ROOT = Path(__file__).resolve().parents[3]


class FlowCase(test_garment_finalize.FinalizeCase):
    def _receive(self, job, number):
        # The isolated Odoo runner deliberately replaces PYTHONPATH.
        with patch.object(sys, 'path', [str(_ROOT), *sys.path]):
            from optimization_worker import detail_link_worker as worker
        item = job.target['item']
        sources = [f'https://img.kwcdn.com/product/{number}.png']
        receipt = dict(href=job.url, metadata={'title': 'Dress', 'color_name': 'Black'}, listing='',
                       observation=dict(item=item, selectors=[], images=sources))
        raw = self.png(number)
        # Keep worker checkpoints in the caller's fixture transaction.
        with patch.object(job.env.cr, 'commit', job.env.flush_all), \
                patch.object(worker, 'capture', return_value=receipt), \
                patch.object(worker, 'fetch_verified_source', return_value=raw):
            worker.collect(job, None)
        self.assertEqual(job.state, 'waiting_cos')
        artifacts = self.artifacts(job)
        self.assertEqual(len(artifacts), 2)
        for art in artifacts:
            media_store.atomic(media_store.cache(1, art.digest), base64.b64decode(art.data))
        self.acknowledge(artifacts)


@tagged('post_install', '-at_install')
class TestGarmentRollout(FlowCase):
    def test_rollout_disabled_mid_collection(self):
        if self.env.cr.dbname != 'odoo_opt_test':
            self.skipTest('Requires disposable cluster')
        db = sql_db.db_connect(self.env.cr.dbname)
        item = str(uuid.uuid4().int)
        url = f'https://www.temu.com/dress-g-{item}.html'
        with db.cursor() as cr:
            cr.execute("SET LOCAL lock_timeout='5s'")
            cr.execute('CREATE SCHEMA test_garment_restart')
            cr.execute('SET LOCAL search_path TO test_garment_restart, public')
            cr.execute((_ROOT / 'scripts/cos/schema.sql').read_text())
            env = api.Environment(cr, SUPERUSER_ID, {})
            ui = env[PREFIX + 'case']
            params = env['ir.config_parameter']
            previous = params.get_param('garment.enabled')
            params.set_param('garment.enabled', '1')
            job_id = ui.workbench_garment_collect(url, str(uuid.uuid4()))
            self._receive(env[PREFIX + 'detail.link'].browse(job_id), 3)
            # Deliberately leave the finalizer stopped even after both links exist.
            params.set_param('garment.enabled', '0')
            cr.commit()
        self.addCleanup(self._cleanup, db, job_id, item, previous)
        with db.cursor() as cr:
            cr.execute('SET LOCAL search_path TO test_garment_restart, public')
            env = api.Environment(cr, SUPERUSER_ID, {})
            ui = env[PREFIX + 'case']
            self.assertFalse(ui.workbench_garment_capabilities()['enabled'])
            with self.assertRaises(AccessError):
                ui.workbench_garment_collect(url, str(uuid.uuid4()))
            waiting = env[PREFIX + 'detail.link'].browse(job_id)
            self.assertTrue(waiting.case_id._garment_ready(waiting.images, 1))
            self.assertFalse(waiting.garment_id)
            self.assertEqual(waiting.state, 'waiting_cos')
            _logger.info('Garment finalizer stopped, gate off, acknowledged batch state=%s', waiting.state)
        # Restart the same consumer used by launchd. Both polls commit independently.
        for expected in (True, False):
            with db.cursor() as cr:
                cr.execute('SET LOCAL search_path TO test_garment_restart, public')
                ui = api.Environment(cr, SUPERUSER_ID, {})[PREFIX + 'case']
                self.assertIs(finalize_transaction(ui, 'collect'), expected)
        with db.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            finished = env[PREFIX + 'detail.link'].browse(job_id)
            self.assertEqual(finished.state, 'done')
            self.assertTrue(finished.garment_id)
            self.assertFalse(finished.library_id)
            versions = env[PREFIX + 'garment.version'].search([('job_id', '=', job_id)])
            self.assertEqual(versions, finished.garment_id.current_version_id)
            self.assertEqual(len(versions), 1)
            self.assertFalse(env[PREFIX + 'case'].workbench_garment_capabilities()['enabled'])
            _logger.info('Garment finalizer resumed, state=%s versions=%d', finished.state, len(versions))

    @staticmethod
    def _cleanup(db, job_id, item, previous):
        with db.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            env['ir.config_parameter'].set_param('garment.enabled', previous)
            cr.commit()
        test_garment_finalize.TestGarmentRestart._cleanup(db, [job_id], item)


@tagged('post_install', '-at_install')
class TestGarmentHistory(FlowCase, GarmentSelectionCase):
    def test_history_survives_replacement(self):
        self.enable_cos()
        ui = self.ui.with_user(self.editor)
        url = 'https://www.temu.com/dress-g-98.html'
        jobs = self.env[PREFIX + 'detail.link']
        library = self.env[PREFIX + 'library']
        before = library.search_count([])
        first = jobs.browse(ui.workbench_garment_collect(url, str(uuid.uuid4())))
        self._receive(first, 3)
        self.assertTrue(self.ui._garment_finalize_one('collect'))
        garment = first.garment_id
        old = garment.current_version_id
        selection = self.selection(old, snapshot_ids=self.originals[:1], indices=[0])
        self.assertFalse(ui.workbench_garment_preview(selection)['blockers'])
        key = str(uuid.uuid4())
        receipt = ui.workbench_garment_generate(selection, key)
        old_plan = self.env[PREFIX + 'artifact'].browse(receipt['generation_plan_id'])
        old_task = self.env[PREFIX + 'task'].browse(receipt['task_ids'])
        saved_digest, frozen_payload = old_plan.digest, deepcopy(old_task.payload)
        replacement = jobs.browse(ui.workbench_garment_collect(url, str(uuid.uuid4()), garment.id, old.id))
        self._receive(replacement, 4)
        self.env['ir.config_parameter'].set_param('garment.enabled', '0')
        self.assertTrue(self.ui._garment_finalize_one('collect'))
        self.env.invalidate_all()
        current = ui.workbench_garment_detail(garment.id)
        self.assertNotEqual(current['version_id'], old.id)
        self.assertEqual(current['lines'][0]['digest'], replacement.images[0]['digest'])
        self.assertNotEqual(current['lines'][0]['digest'], old.line_ids.digest)
        self.assertEqual(library.search_count([]), before)
        self.assertEqual(ui.workbench_garment_generate(selection, key), receipt)
        with self.assertRaises(AccessError):
            ui.workbench_garment_generate(self.selection(indices=[0]), str(uuid.uuid4()))
        self.assertEqual(old_plan.digest, saved_digest)
        self.assertEqual(bounded(old_plan.payload), saved_digest)
        self.assertEqual(old_task.payload, frozen_payload)
        frozen = self.env[PREFIX + 'artifact'].browse(int(frozen_payload['source_artifact_ids'][1]))
        self.assertEqual(base64.b64decode(frozen.data), self.png(3))
        claim = old_task.claim(['image.generate'])
        result = self._review(old_plan, old_task)
        old_task.complete(claim['lease_token'], claim['lease_epoch'], 'flow', result)
        detail = ui.workbench_detail(self.case.id)
        task = next(t for t in detail['tasks'] if t['id'] == old_task.id)
        self.assertEqual(task['usage'], result['visual_qc']['report']['usage'])
        self.assertEqual(old_task.state, 'succeeded')
        self.assertEqual(task['generation_plan_id'], str(old_plan.id))
        self.assertEqual(next(a['digest'] for a in detail['artifacts'] if a['id'] == old_plan.id), saved_digest)
        self.assertFalse(self.env[PREFIX + 'image.publication'].search_count([('case_id', '=', self.case.id)]))

    def _review(self, plan, task):
        candidate = self.pair(self.case, 22)
        aid, digest = str(candidate['artifact_id']), candidate['digest']
        sources = task.payload['source_artifact_ids']
        target = task.payload['target_artifact_id']
        digests = {row['artifact_id']: row['digest'] for row in plan.payload['source_manifest']}
        usage = dict(length_lock={'dress': dict(source_id=sources[0], hem='lower_calf')},
                     generation_plan_id=str(plan.id), target_artifact_id=target, selected_reference_ids=sources,
                     digests=digests, excluded={}, roles={sources[0]:'same_color', sources[1]:'color_anchor'},
                     anchor_artifact_id=sources[1], target_color='black', color_evidence=dict.fromkeys(sources, 'black'))
        names = ('garment_construction', 'color_material', 'garment_details', 'identity_pose', 'accessories',
                 'scene_lighting_framing', 'text_layout')
        checks = [dict(name=n, status='passed', evidence='visible', observed_color='black') for n in names]
        binding = dict(request_id='flow', candidate_sha256=digest, plan_digest='a'*64,
                       input_digest=bounded(dict(usage=usage, plan_digest=plan.digest)))
        skill = dict(candidate='candidate_1', decision='accept', critical_defects=[], primary_defect=None,
                     confidence=.9, scores=dict(garment_construction=90, color_material=90, garment_details=90,
                                                target_preservation=90, text_layout=None))
        report = dict(length_status='passed',
                      length_checks={'dress': dict(hem='lower_calf', match=True, evidence='ankles visible')},
                      usage=usage, review_image_ids=[target, *sources, aid], skill_report=skill, checks=checks,
                      quality_binding=binding, review_binding=dict(attempt_id='a'*32, review_seq=0, intent_id=None),
                      viewed_digests=dict(digests, target=plan.payload['target_digests'][target], candidate=digest))
        return dict(schema_version='1', request_id='flow',
                    evidence=[dict(id='e', source='fixture', observed_at='2026-11-15T00:00:00Z')],
                    image=dict(image_id='candidate', order=0, role='front', artifact_id=aid, sha256=digest,
                               mime_type='image/png', width=24, height=24, source='fixture', evidence_ids=['e']),
                    visual_qc=dict(status='passed', candidate_sha256=digest, report=report))


@tagged('post_install', '-at_install')
class TestGarmentSearch(GarmentCase):
    def test_literal_wildcards(self):
        match = self.collect(title=r'cotton 50% A_B C\D').garment_id
        self.identity = dict(self.identity, item_key='419690884')
        self.collect(title='cotton 500 AXB CD')
        reader = self.ui.with_user(self.reader)
        for query in ('50%', 'A_B', r'C\D'):
            with self.subTest(query=query):
                rows = reader.workbench_garments({'query': query})['rows']
                self.assertEqual([row['id'] for row in rows], [match.id])
