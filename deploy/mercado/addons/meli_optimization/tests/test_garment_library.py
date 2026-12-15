from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
import uuid

from odoo import api, sql_db, SUPERUSER_ID
from odoo.exceptions import AccessError, ConcurrencyError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .garment_common import GarmentCase
from ..models import optimization
from ..models.optimization import PREFIX


@tagged('post_install', '-at_install')
class TestGarmentLibrary(GarmentCase):
    def test_replace_preserves_manual_and_restores_removed(self):
        old = self.collect(range(8), title='Old')
        garment = old.garment_id
        hidden = garment.upload_case_id
        self.assertNotEqual(hidden, old.job_id.case_id)
        self.assertTrue(hidden.collection and hidden.collection_list_hidden)
        self.assertNotIn(hidden.id, [row['id'] for row in self.ui.workbench_collections()])
        self.assertFalse(self.ui.workbench_overview(batch_id=hidden.batch_id.id)['total'])
        removed = self.ui._garment_apply(self.identity, 'remove',
            [dict(line_id=line.id) for line in old.line_ids[:2]], self.editor.id, expected_version=old.id)
        self.assertEqual(len(garment.current_version_id.line_ids), 6)
        manual = [self.manual(garment, n, n) for n in (11, 9, 10)]
        added = self.ui._garment_apply(self.identity, 'upload', manual, self.editor.id, expected_version=removed)
        self.assertEqual(garment.title, 'Old')
        self.assertEqual(garment.last_collect_id, old.job_id)
        version = self.collect(range(8), title='New', listed_at='2026-12-14', sales=0, visual_features='蕾丝')
        self.assertEqual(garment.current_version_id, version)
        self.assertEqual(garment.last_collect_id, version.job_id)
        self.assertEqual(version.previous_id.id, added)
        self.assertEqual(len(version.line_ids), 11)
        self.assertEqual(len(old.line_ids), 8)
        self.assertEqual(version.line_ids.mapped('origin'), ['collect'] * 8 + ['upload'] * 3)
        self.assertEqual(version.line_ids[:8].mapped('digest'), old.line_ids.mapped('digest'))
        self.assertEqual(version.line_ids[8:].mapped('upload_seq'), [9, 10, 11])
        self.assertEqual(version.line_ids[8:].uploader_id, self.editor)
        self.assertEqual(garment.metadata['sales'], 0)
        self.assertEqual(str(garment.listed_on), '2026-12-14')
        for keyword in ('419690883', 'SKU-7', 'New', version.job_id.url, 'Black', '蕾丝'):
            self.assertIn(keyword, garment.search_text)
        self.assertEqual(old.metadata['title'], 'Old')
        with self.assertRaises(AccessError):
            version.unlink()

    def test_manual_digest_priority(self):
        old = self.collect([1, 2, 2])
        garment = old.garment_id
        self.assertEqual(len(old.line_ids), 2)
        upload = self.manual(garment, 1, 2)
        added = self.ui._garment_apply(self.identity, 'upload', [upload], self.editor.id)
        self.assertEqual(garment.current_version_id.line_ids.mapped('origin'), ['collect', 'upload'])
        self.assertEqual(added, self.ui._garment_apply(self.identity, 'upload',
            [self.manual(garment, 1, 3)], self.editor.id))
        current = self.collect([1, 3])
        self.assertEqual(len(current.line_ids), 2)
        self.assertNotIn(old.line_ids[1].digest, current.line_ids.mapped('digest'))
        self.assertEqual(current.line_ids[-1].artifact_id.id, upload['artifact_id'])
        self.ui._garment_apply(self.identity, 'remove', [dict(line_id=i) for i in current.line_ids.ids],
                               self.editor.id, expected_version=current.id)
        self.assertFalse(garment.current_version_id.line_ids)
        self.assertTrue(current.line_ids.exists())

    def test_stale_or_foreign_write(self):
        old = self.collect()
        current = self.collect([2])
        garment = current.garment_id
        for line, expected in ((current.line_ids.id, old.id), (old.line_ids.id, current.id),
                               (True, current.id), (current.line_ids.id, True)):
            with self.assertRaises(ValidationError):
                self.ui._garment_apply(self.identity, 'remove', [dict(line_id=line)],
                                       self.editor.id, expected_version=expected)
        with self.assertRaises(AccessError):
            self.ui.with_company(self.other)._garment_apply(self.identity, 'remove',
                [dict(line_id=current.line_ids.id)], self.editor.id, expected_version=current.id)
        with self.assertRaises(ValidationError):
            self.ui._garment_apply(self.identity, 'upload', [dict(self.pair(old.job_id.case_id, 8),
                origin='upload', uploader_id=self.editor.id, upload_seq=1)], self.editor.id)
        self.assertEqual(garment.current_version_id, current)
        for record in (garment, current, current.line_ids):
            record.with_user(self.reader).check_access('read')
            with self.assertRaises(AccessError):
                record.with_user(self.editor).create({})
            with self.assertRaises(AccessError):
                record.with_user(self.editor).write({'company_id': self.other.id})
            with self.assertRaises(AccessError):
                record.with_user(self.reader).with_context(allowed_company_ids=self.other.ids).check_access('read')

    def test_access_switch_and_storage(self):
        editor = self.ui.with_user(self.editor)
        reader = self.ui.with_user(self.reader)
        reader._garment_access()
        with self.assertRaises(AccessError):
            editor._garment_access(write=True)
        self.env['ir.config_parameter'].set_param('garment.enabled', '1')
        with patch.object(optimization, '_image_mode', return_value='cos_direct'):
            with self.assertRaises(AccessError):
                editor._garment_access(write=True)
            self.enable_cos()
            editor._garment_access(write=True)
            with self.assertRaises(AccessError):
                reader._garment_access(write=True)
            with self.assertRaises(AccessError):
                self.ui.with_company(self.other)._garment_access(write=True)
        with self.assertRaises(AccessError):
            editor._garment_access(write=True)

    @mute_logger('odoo.sql_db')
    def test_two_first_writers(self):
        if self.env.cr.dbname != 'odoo_opt_test':
            self.skipTest('Requires disposable cluster')
        db = sql_db.db_connect(self.env.cr.dbname)
        identity = dict(self.identity, item_key=str(uuid.uuid4().int))
        barrier = Barrier(2)
        with db.cursor() as setup:
            ui = api.Environment(setup, SUPERUSER_ID, {})[PREFIX + 'case']
            jobs = [self.job(ui, identity['item_key']) for _ in range(2)]
            inputs = [(job.id, dict(self.pair(job.case_id, i), origin='collect', job_id=job.id))
                      for i, job in enumerate(jobs)]
            setup.commit()
        self.addCleanup(self._cleanup_race, db, [j.id for j in jobs], identity['item_key'])

        def apply(ui, pair):
            job_id, image = pair
            ui._garment_apply(identity, 'collect', [image], SUPERUSER_ID, job_id=job_id)

        def write(ui, pair):
            cr = ui.env.cr
            cr.execute("SET LOCAL lock_timeout='5s'")
            cr.execute('SELECT 1')
            barrier.wait(timeout=5)
            try:
                apply(ui, pair)
                cr.commit()
            except ConcurrencyError:
                cr.rollback()
                return pair

        # The post-install test runner owns the registry lock. Construct each
        # independent cursor's Environment before dispatching the two writers.
        with db.cursor() as first, db.cursor() as second:
            writers = [api.Environment(cr, SUPERUSER_ID, {})[PREFIX + 'case'] for cr in (first, second)]
            with ThreadPoolExecutor(max_workers=2) as pool:
                retries = list(filter(None, pool.map(write, writers, inputs)))
        self.assertEqual(len(retries), 1)
        with db.cursor() as retry:
            apply(api.Environment(retry, SUPERUSER_ID, {})[PREFIX + 'case'], retries[0])
        with db.cursor() as check:
            env = api.Environment(check, SUPERUSER_ID, {})
            same_identity = env[PREFIX + 'garment'].search([('item_key', '=', identity['item_key'])])
            self.assertEqual(len(same_identity), 1)
            self.assertEqual(same_identity.last_collect_id.id, jobs[-1].id)
            self.assertEqual(same_identity.current_version_id.line_ids.job_id.id, jobs[-1].id)

    @staticmethod
    def _cleanup_race(db, job_ids, item):
        with db.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, {})
            record = env[PREFIX + 'garment'].search([('item_key', '=', item)])
            cases = env[PREFIX + 'detail.link'].browse(job_ids).case_id | record.upload_case_id
            batches = cases.batch_id.ids
            cr.execute('UPDATE meli_optimization_garment SET current_version_id=NULL WHERE id=ANY(%s)', [record.ids])
            cr.execute('DELETE FROM meli_optimization_garment_line WHERE job_id=ANY(%s)', [job_ids])
            cr.execute('DELETE FROM meli_optimization_garment_version WHERE garment_id=ANY(%s)', [record.ids])
            cr.execute('DELETE FROM meli_optimization_garment WHERE id=ANY(%s)', [record.ids])
            cr.execute('DELETE FROM meli_optimization_detail_link WHERE id=ANY(%s)', [job_ids])
            cr.execute('DELETE FROM meli_optimization_artifact WHERE case_id=ANY(%s)', [cases.ids])
            cr.execute('DELETE FROM meli_optimization_snapshot WHERE case_id=ANY(%s)', [cases.ids])
            cr.execute('DELETE FROM meli_optimization_case WHERE id=ANY(%s)', [cases.ids])
            cr.execute('DELETE FROM meli_optimization_batch WHERE id=ANY(%s)', [batches])
            cr.commit()
