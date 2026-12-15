import base64
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import uuid

from odoo import api, fields, sql_db, SUPERUSER_ID
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from . import test_garment_library
from .garment_common import GarmentCase
from ..models import garment_finalize, optimization
from ..models.optimization import PREFIX
from ..domain import canonical_hash, media_store


class FinalizeCase(GarmentCase):
    def setUp(self):
        super().setUp()
        location = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(media_store, 'BASE', Path(location)))
        self.enterContext(patch.object(optimization, '_image_mode', return_value='cos_direct'))

    def batch(self, numbers=(2,), ui=None, item='419690883', evidence_changes=None, review=False, requested=None, url=None):
        ui = self.ui if ui is None else ui
        if url:
            job_id = ui.workbench_garment_collect(url, str(uuid.uuid4()))
            job = ui.env[PREFIX + 'detail.link'].sudo().browse(job_id)
            item = job.target['item']
        else:
            job = self.job(ui, item)
            job.destination = 'garment'
        images = []
        for index, number in enumerate(numbers):
            pair = job.case_id._garment_stage(self.png(number), 'image/png')
            images.append(dict(pair, artifact_id=str(pair['artifact_id']), thumb_id=str(pair['thumb_id']),
                image_id=f'{item}:{index}', order=index, role='primary' if not index else 'gallery',
                source=f'https://img.ltwebstatic.com/image/{number}.png', width=24, height=24,
                mime_type='image/png', sha256=pair['digest'], evidence_ids=['detail']))
        if job.target['platform'] == 'temu':
            for image in images:
                image['source'] = f"https://img.kwcdn.com/product/{image['order']}.png"
        sources = [i['source'] for i in images]
        evidence = dict(item=item, listing='', matched_selectors=[['color_id', '7']],
                        selected_id='7', selected_name='Black', images=sources,
                        options=[dict(id='7', name='Black', sku_ids=[], spec_ids=[])])
        evidence.update(evidence_changes or {})
        selected = dict(self.identity, item_key=item, sku='', images=sources, evidence=evidence)
        variant = dict(scope='variant', listing='', options=['Color: Black'])
        if requested:
            job.write(dict(requested_garment_id=requested.id, garment_id=requested.id))
        if review:
            variant['options'] = []
            job.write(dict(images=images, manifest=canonical_hash([variant, sources])))
            job._finish(variant, {'title':'Dress'}, '2026-12-12T00:00:00+00:00')
            return job
        job.write(dict(images=images, manifest=canonical_hash([variant, sources, ['shein-us', item, 'id:7']])))
        job._finish(variant, {'garment': selected}, '2026-12-12T00:00:00+00:00')
        return job

    def acknowledge(self, artifacts, public=False):
        cr = artifacts.env.cr
        for art in artifacts:
            cr.execute('DELETE FROM mercado_cos_queue WHERE artifact_id=%s RETURNING token', [art.id])
            token, = cr.fetchone()
            path = media_store.BASE / 'pending' / token
            prefix = 'originals' if public else 'private'
            ext = 'webp' if art.mime_type == 'image/webp' else 'png'
            key = f'production/companies/1/{prefix}/{art.digest[:2]}/{art.digest}.{ext}'
            cr.execute("""INSERT INTO mercado_cos_object
                (company_id, digest, public, bucket, object_key, size_bytes, variants)
                VALUES (1, %s, %s, %s, %s, %s, '{}') ON CONFLICT DO NOTHING""",
                [art.digest, public, media_store.BUCKET, key, path.stat().st_size])
            cr.execute('INSERT INTO mercado_cos_link VALUES (%s, 1, %s, %s)', [art.id, art.digest, public])
            path.unlink()

    @staticmethod
    def artifacts(job):
        return job.env[PREFIX + 'artifact'].search([('case_id', '=', job.case_id.id)], order='id')


@tagged('post_install', '-at_install')
class TestGarmentFinalize(FinalizeCase):
    def setUp(self):
        super().setUp()
        self.enable_cos()
        self.editor_ui = self.ui.with_user(self.editor)

    def upload(self, garment, number):
        result = self.editor_ui.workbench_garment_upload(
            garment.id, garment.current_version_id.id, str(uuid.uuid4()),
            base64.b64encode(self.png(number)).decode(), 'image/png')
        return self.env[PREFIX + 'garment.upload'].browse(result['id'])

    def test_color_review_reuses_verified_photos(self):
        job = self.batch((1, 2), review=True)
        self.assertEqual(job.state, 'waiting_cos')
        self.assertFalse(job.garment_id)
        self.acknowledge(self.artifacts(job))
        self.assertTrue(self.ui._garment_finalize_one('collect'))
        self.assertEqual(job.state, 'waiting_color')
        self.assertFalse(job.garment_id)
        row = self.editor_ui.workbench_garment_jobs()[0]
        self.assertEqual(row['review_thumbs'], [int(i['thumb_id']) for i in job.images])
        confirm = self.editor_ui.workbench_garment_confirm_color
        args = [job.id, row['review_key'], ' Black ']
        with self.assertRaises(AccessError):
            self.ui.with_user(self.reader).workbench_garment_confirm_color(*args)
        for token, color in [('stale','Black'), (row['review_key'],'  '), (row['review_key'],'x'*81)]:
            with self.assertRaises(ValidationError):
                confirm(job.id, token, color)
        with self.assertRaises(ValidationError):
            self.editor_ui.workbench_garment_action(job.id, 'retry')
        confirm(*args)
        self.assertEqual(job.state, 'done')
        self.assertEqual(job.garment_id.color_name, 'Black')
        self.assertEqual(job.color_evidence['confirmed_by'], self.editor.id)
        self.assertEqual(job.garment_id.current_version_id.actor_id, self.editor)
        self.assertFalse(job.library_id)
        self.assertEqual(len(self.artifacts(job)), 4)
        with self.assertRaises(ValidationError):
            confirm(*args)

    def test_temu_review_preserves_uploads_and_separates_colors(self):
        url = 'https://www.temu.com/goods.html?goods_id=123456'
        def review(number, name):
            job = self.batch((number,), ui=self.editor_ui, review=True, url=url)
            self.acknowledge(self.artifacts(job))
            self.ui._garment_finalize_one('collect')
            self.assertEqual(job.state, 'waiting_color')
            self.editor_ui.workbench_garment_confirm_color(job.id, job.cos_manifest_hash, name)
            return job.garment_id

        original = review(1, 'Apricot')
        upload = self.upload(original, 2)
        self.acknowledge(upload.artifact_id | upload.thumb_id)
        self.ui._garment_finalize_one('upload')
        self.assertEqual(upload.state, 'done')
        self.assertNotEqual(review(3, 'Blue'), original)
        self.assertEqual(review(4, 'Apricot'), original)
        self.assertCountEqual(original.current_version_id.line_ids.mapped('origin'), ['collect', 'upload'])

    def test_color_review_cancel_and_recollect(self):
        previous = self.collect().garment_id
        for cancel in (True, False):
            job = self.batch((3 + int(cancel),), review=True, requested=previous)
            self.acknowledge(self.artifacts(job))
            self.ui._garment_finalize_one('collect')
            row = self.editor_ui.workbench_garment_jobs()[0]
            confirm = self.editor_ui.workbench_garment_confirm_color
            with self.assertRaises(ValidationError):
                confirm(job.id, row['review_key'], 'White')
            if cancel:
                self.editor_ui.workbench_garment_action(job.id, 'cancel')
                with self.assertRaises(ValidationError):
                    confirm(job.id, row['review_key'], 'Black')
            else:
                confirm(job.id, row['review_key'], 'Black')
                self.assertEqual(previous.last_collect_id, job)

    def test_verified_link_not_queue_absence(self):
        job = self.batch((1, 2))
        ready = job.case_id._garment_ready
        self.assertFalse(ready([], 1))
        self.assertFalse(ready(job.images, 1))
        artifacts = self.artifacts(job)
        self.acknowledge(artifacts[:-1])
        self.assertFalse(ready(job.images, 1))
        self.acknowledge(artifacts[-1], public=True)
        self.assertTrue(ready(job.images, 1))
        self.assertFalse(ready(job.images, self.other.id))
        self.assertFalse(self.job(self.ui).case_id._garment_ready(job.images, 1))
        self.assertFalse(ready([dict(job.images[0], digest='0'*64)], 1))
        cr = self.env.cr
        for sql in ("UPDATE mercado_cos_object SET bucket='wrong'",
                    "UPDATE mercado_cos_object SET size_bytes=0",
                    "UPDATE mercado_cos_object SET object_key=replace(object_key,'private','originals')",
                    "DELETE FROM mercado_cos_link"):
            with self.subTest(sql=sql), cr.savepoint() as sp:
                cr.execute(sql)
                self.assertFalse(ready(job.images, 1))
                sp.rollback()
        cr.execute("UPDATE mercado_cos_link SET digest=%s WHERE artifact_id=%s",
                   [artifacts[2].digest, artifacts[0].id])
        self.assertFalse(ready(job.images, 1))
        self.assertTrue(self.ui._garment_finalize_one('collect'))
        self.assertEqual(job.state, 'failed')
        self.assertFalse(job.garment_id)

    def test_reject_manifest_and_nested_selection_conflicts(self):
        previous = self.collect()
        for changes in (dict(selected_id='8'), dict(item='123'), dict(matched_selectors=[]),
                        dict(selected_name='Red'), dict(options=[])):
            job = self.batch(evidence_changes=changes)
            self.acknowledge(self.artifacts(job))
            self.assertTrue(self.ui._garment_finalize_one('collect'))
            self.assertEqual(job.state, 'failed')
        for field in ('expected_count', 'order', 'artifact_id', 'thumb_digest', 'color_evidence'):
            job = self.batch()
            self.acknowledge(self.artifacts(job))
            if field == 'expected_count':
                job.expected_count = 2
            elif field == 'color_evidence':
                job.color_evidence = dict(job.color_evidence, selected_id='8')
            else:
                job.images = [dict(job.images[0], **{field: True})]
            self.assertTrue(self.ui._garment_finalize_one('collect'))
            self.assertEqual(job.state, 'failed')
        self.assertEqual(previous.garment_id.current_version_id, previous)

    def test_cancel_before_ack_and_reboot(self):
        previous = self.collect()
        job = self.batch()
        upload = self.upload(previous.garment_id, 8)
        self.editor_ui.workbench_garment_action(job.id, 'cancel')
        self.editor_ui.workbench_garment_upload_action(upload.id, 'cancel')
        self.acknowledge(self.artifacts(job) | upload.artifact_id | upload.thumb_id)
        self.env.invalidate_all()
        for kind in ('collect', 'upload'):
            self.assertFalse(self.ui._garment_finalize_one(kind))
        self.assertEqual(previous.garment_id.current_version_id, previous)
        self.assertEqual((job.state, upload.state), ('cancelled', 'cancelled'))

    def test_interleaved_manual_edit_and_old_completion(self):
        garment = self.collect().garment_id
        older, newer = self.batch((3,)), self.batch((4,))
        first, second = self.upload(garment, 5), self.upload(garment, 6)
        self.acknowledge(second.artifact_id | second.thumb_id)
        self.assertTrue(self.ui._garment_finalize_one('upload'))
        self.assertTrue(self.ui._garment_finalize_one('upload'))
        self.assertEqual(first.state, 'waiting_cos')
        self.assertEqual(second.completed_version_id, garment.current_version_id)
        self.acknowledge(first.artifact_id | first.thumb_id)
        first._set(dict(next_check_at=fields.Datetime.now()))
        self.assertTrue(self.ui._garment_finalize_one('upload'))
        current = garment.current_version_id
        self.assertEqual(current.line_ids[1:].mapped('upload_seq'), [first.id, second.id])
        self.editor_ui.workbench_garment_remove(garment.id, current.id, [current.line_ids[-1].id])
        self.acknowledge(self.artifacts(newer))
        self.assertTrue(self.ui._garment_finalize_one('collect'))
        self.assertTrue(self.ui._garment_finalize_one('collect'))
        self.assertEqual(newer.state, 'done')
        self.assertEqual(newer.garment_id, garment)
        self.acknowledge(self.artifacts(older))
        older.next_check_at = fields.Datetime.now()
        self.assertTrue(self.ui._garment_finalize_one('collect'))
        self.assertEqual(older.state, 'superseded')
        self.assertEqual(garment.last_collect_id, newer)
        self.assertFalse(self.ui._garment_finalize_one('collect'))
        self.assertFalse(self.ui._garment_finalize_one('upload'))
        with self.assertRaises(ValidationError):
            self.editor_ui.workbench_garment_upload_action(second.id, 'retry')
        lines = garment.current_version_id.line_ids
        self.assertEqual(lines.mapped('digest'), [newer.images[0]['digest'], first.digest])
        self.assertEqual(lines.mapped('origin'), ['collect', 'upload'])

    @mute_logger('odoo.sql_db', 'odoo.addons.meli_optimization.models.garment_finalize')
    def test_database_failure_rolls_back_switch_without_starvation(self):
        previous = self.collect()
        bad, good = self.batch((2,)), self.batch((3,))
        self.acknowledge(self.artifacts(bad) | self.artifacts(good))
        apply = type(self.ui)._garment_apply

        def fail_after_apply(ui, *args, **kwargs):
            apply(ui, *args, **kwargs)
            ui.env.cr.execute('SELECT 1 / 0')

        with patch.object(type(self.ui), '_garment_apply', fail_after_apply):
            self.assertTrue(self.ui._garment_finalize_one('collect'))
        self.assertEqual(bad.state, 'failed')
        self.assertEqual(previous.garment_id.current_version_id, previous)
        self.assertFalse(previous.search([('job_id', '=', bad.id)]))
        self.assertTrue(self.ui._garment_finalize_one('collect'))
        self.assertEqual(good.state, 'done')
        self.assertEqual(previous.garment_id.last_collect_id, good)

    def test_commit_failure_logs_claimed_task_and_sqlstate(self):
        class FailedCommit(Exception):
            pgcode = '40001'

        job = self.batch()
        self.acknowledge(self.artifacts(job))
        cr = self.env.cr
        # Keep fixture setup outside the simulated worker transaction.
        with cr.savepoint() as transaction, patch.object(cr, 'rollback', transaction.rollback), \
                patch.object(cr, 'commit', side_effect=FailedCommit('private detail')), \
                self.assertLogs(garment_finalize.__name__, level='WARNING') as log:
            self.assertFalse(garment_finalize.finalize_transaction(self.ui, 'collect'))
        self.assertTrue(any(f'collect {job.id} ' in line and '40001' in line for line in log.output))
        self.assertNotIn('private detail', str(log.output))
        self.assertEqual(job.state, 'waiting_cos')
        self.assertFalse(job.garment_id)
        self.assertTrue(self.ui._garment_finalize_one('collect'))
        self.assertEqual(job.state, 'done')

    def test_recapture_after_upload_failure(self):
        previous = self.collect()
        job = self.batch()
        now = fields.Datetime.now()
        with patch.object(fields.Datetime, 'now', return_value=now):
            for delay in (5, 10, 20, 40, 60, 60):
                job.next_check_at = now
                self.assertTrue(self.ui._garment_finalize_one('collect'))
                self.assertEqual(job.next_check_at, now + timedelta(seconds=delay))
                self.assertFalse(self.ui._garment_finalize_one('collect'))
        expired = now - timedelta(minutes=31)
        job.write(dict(cos_started_at=expired, next_check_at=now))
        self.assertTrue(self.ui._garment_finalize_one('collect'))
        self.assertEqual(job.state, 'failed')
        images = job.images
        retry = self.editor_ui.workbench_garment_action
        retry(job.id, 'retry')
        self.assertEqual(job.state, 'waiting_cos')
        self.assertEqual(job.images, images)
        job.cos_started_at = expired
        self.assertTrue(self.ui._garment_finalize_one('collect'))
        upload = self.upload(previous.garment_id, 5)
        upload._set(dict(cos_started_at=expired))
        self.assertTrue(self.ui._garment_finalize_one('upload'))
        self.assertEqual(upload.state, 'failed')
        for path in (media_store.BASE / 'pending').iterdir():
            path.unlink()
        with self.assertRaisesRegex(ValidationError, '重新选择'):
            self.editor_ui.workbench_garment_upload_action(upload.id, 'retry')
        retry(job.id, 'retry')
        self.assertEqual(job.state, 'queued')
        self.assertFalse(job.images or job.manifest or job.color_evidence)
        self.assertEqual(previous.garment_id.current_version_id, previous)

    def test_expired_ack_requires_explicit_retry(self):
        job = self.batch()
        job.cos_started_at = fields.Datetime.now() - timedelta(minutes=30)
        self.acknowledge(self.artifacts(job))
        self.assertTrue(self.ui._garment_finalize_one('collect'))
        self.assertEqual(job.state, 'failed')
        self.assertFalse(job.garment_id)
        self.env['ir.config_parameter'].set_param('garment.enabled', '0')
        self.editor_ui.workbench_garment_action(job.id, 'retry')
        self.assertEqual(job.state, 'waiting_cos')
        self.assertTrue(self.ui._garment_finalize_one('collect'))
        self.assertEqual(job.state, 'done')
        self.assertEqual(job.garment_id.current_version_id.line_ids.digest, job.images[0]['digest'])


@tagged('post_install', '-at_install')
class TestGarmentRestart(FinalizeCase):
    @mute_logger('odoo.sql_db', 'odoo.addons.meli_optimization.models.garment_finalize')
    def test_skip_locked_restart(self):
        if self.env.cr.dbname != 'odoo_opt_test':
            self.skipTest('Requires disposable cluster')
        db = sql_db.db_connect(self.env.cr.dbname)
        item = str(uuid.uuid4().int)
        schema = Path(__file__).resolve().parents[3] / 'scripts/cos/schema.sql'
        with db.cursor() as cr:
            cr.execute('CREATE SCHEMA test_garment_restart')
            cr.execute('SET LOCAL search_path TO test_garment_restart, public')
            cr.execute(schema.read_text())
            ui = api.Environment(cr, SUPERUSER_ID, {})[PREFIX + 'case']
            jobs = [self.batch((number,), ui, item) for number in (1, 2)]
            for job in jobs:
                self.acknowledge(self.artifacts(job))
            ids = [job.id for job in jobs]
            cr.commit()
        self.addCleanup(self._cleanup, db, ids, item)
        # An unrelated edit can already hold the business key. A bounded
        # lock wait must let a later job advance in the next transaction.
        with db.cursor() as edit, db.cursor() as worker:
            api.Environment(edit, SUPERUSER_ID, {})[PREFIX + 'case']._garment_lock(
                dict(self.identity, item_key=item))
            worker.execute("SET LOCAL lock_timeout='100ms'")
            worker.execute('SET LOCAL search_path TO test_garment_restart, public')
            env = api.Environment(worker, SUPERUSER_ID, {})
            self.assertTrue(env[PREFIX + 'case']._garment_finalize_one('collect'))
            busy = env[PREFIX + 'detail.link'].browse(ids[0])
            self.assertEqual(busy.state, 'waiting_cos')
            self.assertGreater(busy.next_check_at, fields.Datetime.now())
            worker.rollback()
            edit.rollback()
        with db.cursor() as first, db.cursor() as second:
            first.execute('SELECT id FROM meli_optimization_detail_link WHERE id=%s FOR UPDATE', [ids[0]])
            second.execute("SET LOCAL lock_timeout='2s'")
            second.execute('SET LOCAL search_path TO test_garment_restart, public')
            ui = api.Environment(second, SUPERUSER_ID, {})[PREFIX + 'case']
            self.assertTrue(ui._garment_finalize_one('collect'))
            second.commit()
            first.rollback()
        with db.cursor() as cr:
            cr.execute('SET LOCAL search_path TO test_garment_restart, public')
            env = api.Environment(cr, SUPERUSER_ID, {})
            self.assertTrue(env[PREFIX + 'case']._garment_finalize_one('collect'))
            batch = env[PREFIX + 'detail.link'].browse(ids)
            self.assertEqual(batch.mapped('state'), ['superseded', 'done'])
            self.assertEqual(batch[1].garment_id.last_collect_id, batch[1])
            cr.commit()

    @staticmethod
    def _cleanup(db, ids, item):
        with db.cursor() as cr:
            cr.execute('DROP SCHEMA test_garment_restart CASCADE')
            cr.execute('UPDATE meli_optimization_detail_link SET garment_id=NULL WHERE id=ANY(%s)', [ids])
            cr.commit()
        test_garment_library.TestGarmentLibrary._cleanup_race(db, ids, item)
