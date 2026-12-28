import json
import logging
from pathlib import Path
from unittest.mock import patch
import uuid

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import HttpCase, tagged
from odoo.tests.common import new_test_user

from .garment_common import GarmentCase
from ..domain import media_store
from ..models import optimization
from ..models.optimization import PREFIX


@tagged('post_install', '-at_install')
class TestGarmentRead(GarmentCase):
    def test_public_product_inventory(self):
        inventory = Path(__file__).resolve().parents[3] / 'scripts/cos/inventory.sql'
        version = self.collect([1])
        garment = version.garment_id
        manual = self.manual(garment, 2, 1)
        self.ui._garment_apply(self.identity, 'upload', [manual], self.editor.id)
        gallery = {a.id for line in garment.current_version_id.line_ids
                   for a in (line.artifact_id, line.thumb_id)}
        self.assertEqual(len(gallery), 4)
        unused = self.pair(garment.upload_case_id, 2)
        self.env.flush_all()

        def visible():
            self.cr.execute(inventory.read_text())
            return {r[0] for r in self.cr.fetchall() if r[4]}

        self.assertTrue(gallery <= visible())
        self.assertNotIn(unused['artifact_id'], visible())
        garment.upload_case_id._set({'collection_archived': True})
        self.env.flush_all()
        self.assertFalse(gallery & visible())

    def test_snapshot_and_generation_allow_only_exact_product_refs(self):
        inventory = Path(__file__).resolve().parents[3] / 'scripts/cos/inventory.sql'
        # Shadow only this transaction's tables, retaining the real column types.
        for name in ('case', 'artifact', 'snapshot', 'task', 'library', 'event', 'image_publication',
                     'garment', 'garment_line', 'detail_link'):
            table = 'meli_optimization_' + name
            self.cr.execute(f'CREATE TEMP TABLE {table} ON COMMIT DROP AS SELECT * FROM {table} WITH NO DATA')
        self.cr.execute("""INSERT INTO meli_optimization_case(id, company_id, collection, collection_archived)
            VALUES (1,1,false,false), (2,1,false,false), (3,1,true,false);
            INSERT INTO meli_optimization_artifact(id,company_id,case_id,mime_type,digest)
            SELECT n,1,CASE WHEN n=4 THEN 2 ELSE 1 END,'image/png',
                   repeat(CASE WHEN n=2 THEN '1' ELSE n::text END,64) FROM generate_series(1,9) n""")
        for case, ids in [(1,[1,4,5]), (3,[9])]:
            self.cr.execute("""INSERT INTO meli_optimization_snapshot(company_id,case_id,payload)
                VALUES (1,%s,%s)""", [case, json.dumps({'source_image_artifact_ids':ids})])
        for aid, state in [(3,'succeeded'), (6,'failed'), (7,'succeeded')]:
            image = dict(artifact_id=aid, sha256=('a' if aid==7 else str(aid))*64, mime_type='image/png')
            self.cr.execute("""INSERT INTO meli_optimization_task(company_id,case_id,task_type,state,result)
                VALUES (1,1,'image.generate',%s,%s)""", [state, json.dumps({'image':image})])
        self.cr.execute("""INSERT INTO meli_optimization_event(receipt) VALUES ('{"screenshot_artifact_id":5}')""")
        self.cr.execute("""INSERT INTO meli_optimization_library(company_id,case_id,payload)
            VALUES (1,1,%s)""", [json.dumps({'images':[dict(artifact_id=8,sha256='8'*64,
                                                         source='https://http2.mlstatic.com/test.png')]})])
        self.cr.execute(inventory.read_text())
        self.assertEqual({r[0] for r in self.cr.fetchall() if r[4]}, {1,3,8})

    def test_direct_urls_require_verified_public_product_keys(self):
        self.enable_cos()
        version = self.collect([1])
        thumb = version.line_ids.thumb_id
        digest = thumb.digest
        prefix = 'production/companies/1/'
        key = f'{prefix}originals/{digest[:2]}/{digest}.png'
        small = f'{prefix}thumbnails/v1/300/{digest[:2]}/{digest}.webp'
        variants = {'300':{'key':small}, 'original':{'key':key}, '800':{'key':key.replace('originals','private')}}
        self.cr.execute("""INSERT INTO mercado_cos_object(company_id,digest,public,bucket,object_key,size_bytes,variants)
            VALUES (1,%s,true,%s,%s,123,%s)""", [digest,media_store.BUCKET,key,json.dumps(variants)])
        self.cr.execute("INSERT INTO mercado_cos_link VALUES (%s,1,%s,true)", [thumb.id,digest])
        reader = self.ui.with_user(self.reader)
        expected = {thumb.id: {'300': f'https://{media_store.BUCKET}.cos.ap-guangzhou.myqcloud.com/{small}'}}
        self.assertEqual(reader.workbench_garments({})['media'], expected)
        self.assertEqual(reader.workbench_garment_detail(version.garment_id.id)['media'], expected)
        self.assertNotIn('800', media_store.public_urls(self.cr, 1, [thumb.id])[thumb.id])
        self.assertFalse(media_store.public_urls(self.cr, 2, [thumb.id]))

    def test_page_bounds_and_query_count(self):
        reader = self.ui.with_user(self.reader)
        counts = {}

        def measure(total, page=0):
            reader.workbench_garments({}, page)
            self.env.invalidate_all()
            before = self.cr.sql_log_count
            result = reader.workbench_garments({}, page)
            counts[total] = self.cr.sql_log_count - before
            self.assertEqual((result['limit'], result['total']), (20, total))
            return result

        def add_until(total):
            for index in range(len(ids), total):
                self.identity = dict(self.identity, item_key=str(419690883 + index))
                version = self.collect([1, 2])
                record = version.garment_id
                version.job_id.write(dict(destination='garment', garment_id=record.id, state='done'))
                record._set(dict(changed_at='2026-12-14 00:00:00'))
                ids.append(record.id)

        ids = []
        with patch.object(media_store, 'read', side_effect=AssertionError('COS fetch')) as cos_reads:
            empty = measure(0, 999)
            self.assertEqual((empty['page'], empty['rows']), (0, []))
            for size in (1, 20):
                add_until(size)
                with patch.object(optimization, '_image_mode', return_value='cos_direct'):
                    rows = measure(size)['rows']
                self.assertEqual([r['id'] for r in rows], ids[::-1])
                self.assertTrue(all(r['count'] == 2 and r['state'] == 'done' and r['cover_id'] for r in rows))
            self.assertLessEqual(counts[20] - counts[1], 3)
            add_until(21)
            last = measure(21, 999)
            self.assertEqual((last['page'], [r['id'] for r in last['rows']]), (1, ids[:1]))
            add_until(365)
            last = measure(365, 999)
            self.assertEqual((last['page'], last['total'], len(last['rows'])), (18, 365, 5))
            self.assertEqual([r['id'] for r in last['rows']], ids[4::-1])
            self.garments.browse(ids[0])._set(dict(changed_at='2026-12-15 00:00:00'))
            self.assertEqual(reader.workbench_garments({})['rows'][0]['id'], ids[0])
            self.assertEqual(cos_reads.call_count, 0)
        logging.getLogger(__name__).info('Garment page SQL counts %s', counts)

    def test_filters_preview_and_hidden_cases(self):
        version = self.collect([1, 2, 2], title='Seamless', listed_at='2026-12-14', visual_features='蕾丝',
                               sales=0, review_count=0, price_display='USD 9.90', currency='USD')
        garment = version.garment_id
        version.job_id.write(dict(destination='garment', garment_id=garment.id, state='done'))
        failed = self.job(self.ui)
        failed.write(dict(destination='garment', garment_id=garment.id, state='failed'))
        self.job(self.ui).write(dict(garment_id=garment.id, state='cancelled'))
        manual = self.manual(garment, 1, 1)
        current = self.ui._garment_apply(self.identity, 'upload', [manual], self.editor.id)
        reader = self.ui.with_user(self.reader)
        filters = dict(platform='shein-us', dateFrom='2026-12-14', dateTo='2026-12-14')
        for query in ('419690883', 'sku-7', 'seamless', 'color_id=7', 'Black', '蕾丝'):
            row, = reader.workbench_garments(dict(filters, query=query))['rows']
            self.assertEqual((row['id'], row['version_id']), (garment.id, current))
        for values in (dict(query='Blue'), dict(platform='temu'), dict(dateFrom='2026-12-15'),
                       dict(dateTo='2026-12-13')):
            self.assertEqual(reader.workbench_garments(values)['total'], 0)
        line = garment.current_version_id.line_ids[0]
        self.assertEqual((row['count'], row['manual_count'], row['state']), (2, 1, 'failed'))
        self.assertEqual((row['collect_cover_id'], row['cover_id']), (line.thumb_id.id, line.thumb_id.id))
        self.assertNotEqual(row['cover_id'], line.artifact_id.id)
        self.assertEqual((row['sales'], row['reviews'], row['rating']), (0, 0, None))
        self.assertIsNot(row['sales'], False)
        self.assertEqual((row['price'], row['currency'], row['listed_on']), ('USD 9.90', 'USD', '2026-12-14'))
        self.assertEqual((row['item_key'], row['sku'], row['color_name']), ('419690883', 'SKU-7', 'Black'))
        self.assertEqual((row['title'], row['visual_features'], row['url']), ('Seamless', '蕾丝', version.job_id.url))
        self.assertNotIn('lines', row)
        self.assertNotIn('artifact_id', row)
        self.assertNotIn(garment.upload_case_id.id, [r['id'] for r in reader.workbench_collections()])

        uploads = self.env[PREFIX + 'garment.upload']._append([
            dict(self.pair(garment.upload_case_id, i), garment_id=garment.id, submitted_version_id=current,
                 request_key=str(uuid.uuid4()), uploader_id=self.editor.id, state=state)
            for i, state in enumerate(('waiting_cos', 'cancelled', 'failed', 'done'))])
        detail = reader.workbench_garment_detail(garment.id)
        self.assertEqual((detail['version_id'], detail['color_name']), (current, 'Black'))
        self.assertEqual(detail['lines'][0], dict(id=line.id, origin='collect', position=1, digest=line.digest,
                                                artifact_id=line.artifact_id.id, thumb_id=line.thumb_id.id))
        self.assertEqual(detail['lines'][1]['origin'], 'upload')
        self.assertEqual([u['id'] for u in detail['uploads']], [uploads[0].id, uploads[2].id])
        current = self.ui._garment_apply(self.identity, 'remove', [dict(line_id=line.id)], self.editor.id,
                                          expected_version=current)
        row, = reader.workbench_garments({})['rows']
        self.assertEqual((row['collect_cover_id'], row['cover_id']), (None, manual['thumb_id']))
        self.ui._garment_apply(self.identity, 'remove', [dict(line_id=garment.current_version_id.line_ids.id)],
                               self.editor.id, expected_version=current)
        row, = reader.workbench_garments({})['rows']
        self.assertEqual((row['count'], row['manual_count'], row['cover_id']), (0, 0, None))
        self.assertEqual(reader.workbench_garment_detail(garment.id)['lines'], [])

    def test_archived_upload_case_only_retires_its_garment_and_keeps_history(self):
        version = self.collect([1, 2])
        garment = version.garment_id
        case = garment.upload_case_id
        self.identity = dict(self.identity, color_key='id:8', color_name='Blue')
        sibling = self.collect([3]).garment_id
        editor = self.ui.with_user(self.editor)
        reader = self.ui.with_user(self.reader)
        editor.workbench_collection_archive(case.id, True, case.revision)
        for filters in ({}, {'query': garment.item_key}):
            page = reader.workbench_garments(filters)
            self.assertEqual((page['total'], page['rows'][0]['id']), (1, sibling.id))
        with self.assertRaises(ValidationError):
            reader.workbench_garment_detail(garment.id)
        with self.assertRaises(ValidationError):
            editor._garment_for_edit(garment.id)
        self.assertEqual(garment.current_version_id, version)
        self.assertEqual(len(version.line_ids), 2)
        editor.workbench_collection_archive(case.id, False, case.revision)
        self.assertEqual(reader.workbench_garments({})['total'], 2)
        self.assertEqual(reader.workbench_garment_detail(garment.id)['version_id'], version.id)

    def test_current_company_and_capabilities(self):
        version = self.collect()
        self.reader.write(dict(company_ids=[Command.link(self.other.id)]))
        reader = self.ui.with_user(self.reader).with_context(allowed_company_ids=[self.company.id, self.other.id])
        other = reader.with_company(self.other)
        editor = self.ui.with_user(self.editor)
        self.assertEqual(editor.workbench_garment_capabilities(), dict(enabled=False, can_edit=False))
        self.assertEqual(reader.workbench_garments({})['total'], 1)
        self.assertEqual(other.workbench_garments({})['total'], 0)
        with self.assertRaises(ValidationError):
            other.workbench_garment_detail(version.garment_id.id)
        for record in (version.garment_id, version, version.line_ids):
            record.with_env(reader.env).check_access('read')
            with self.assertRaises(AccessError):
                record.with_env(other.env).check_access('read')
        self.enable_cos()
        self.assertFalse(editor.workbench_garment_capabilities()['can_edit'])
        with patch.object(optimization, '_image_mode', return_value='cos_direct'):
            self.assertEqual(reader.workbench_garment_capabilities(), dict(enabled=True, can_edit=False))
            self.assertEqual(editor.workbench_garment_capabilities(), dict(enabled=True, can_edit=True))
            self.assertEqual(other.workbench_garment_capabilities(), dict(enabled=False, can_edit=False))
        ordinary = self.ui.with_user(new_test_user(self.env, 'ordinary'))
        for method, args in (('workbench_garment_capabilities', ()), ('workbench_garments', ({},)),
                             ('workbench_garment_detail', (version.garment_id.id,))):
            with self.assertRaises(AccessError):
                getattr(ordinary, method)(*args)

    def test_image_bytes_follow_current_company_with_both_allowed(self):
        version = self.collect()
        version.job_id.destination = 'garment'
        manual = self.manual(version.garment_id, 3, 1)
        old = self.pair(self.job(self.ui).case_id, 4)
        self.reader.write(dict(company_ids=[Command.link(self.other.id)]))
        artifacts = self.env[PREFIX + 'artifact'].with_user(self.reader)
        active = artifacts.with_context(allowed_company_ids=[self.company.id, self.other.id])
        switched = artifacts.with_context(allowed_company_ids=[self.other.id, self.company.id])
        for artifact_id in (version.line_ids.artifact_id.id, manual['artifact_id']):
            self.assertTrue(active.browse(artifact_id).data)
            with self.assertRaises(AccessError):
                switched.browse(artifact_id).read(['data'])
            with self.assertRaises(AccessError):
                _ = switched.browse(artifact_id).data
        self.assertEqual(active.browse(old['artifact_id']).data, switched.browse(old['artifact_id']).data)

    def test_invalid_filters_and_ids(self):
        for filters in (None, [], dict(company_id=1), dict(platform='unknown'), dict(query=True),
                        dict(dateFrom='20261214'), dict(dateTo='2026-02-30'), dict(dateFrom=False),
                        dict(dateFrom='2026-12-14', dateTo='2026-12-13')):
            with self.assertRaises(ValidationError):
                self.ui.workbench_garments(filters)
        for value in (True, '1', -1):
            with self.assertRaises(ValidationError):
                self.ui.workbench_garment_detail(value)
            with self.assertRaises(ValidationError):
                self.ui.workbench_garments({}, value)

    def test_unusable_thumbnail_never_exposes_original(self):
        version = self.collect()
        line = version.line_ids
        line._set(dict(thumb_id=line.artifact_id.id))
        with self.assertLogs('odoo.addons.meli_optimization.models.garment_read', level='WARNING'):
            row, = self.ui.workbench_garments({})['rows']
            self.assertIsNone(row['cover_id'])
            self.assertIsNone(row['collect_cover_id'])
            detail = self.ui.workbench_garment_detail(version.garment_id.id)
            self.assertIsNone(detail['lines'][0]['thumb_id'])


@tagged('post_install', '-at_install', 'optimization_http')
class TestGarmentMedia(GarmentCase, HttpCase):
    def test_media_follows_company_switch_for_garment_only(self):
        version = self.collect()
        version.job_id.write(dict(destination='garment', garment_id=version.garment_id.id))
        manual = self.manual(version.garment_id, 3, 1)
        old = self.pair(self.job(self.ui).case_id, 4)
        self.reader.write(dict(company_ids=[Command.link(self.other.id)]))
        self.authenticate(self.reader.login, self.reader.login)
        active = f'{self.company.id}-{self.other.id}'
        switched = f'{self.other.id}-{self.company.id}'
        collected = version.line_ids.thumb_id.id
        for thumb, number in ((collected, 1), (manual['thumb_id'], 3), (old['thumb_id'], 4)):
            expected = self.png(number, 12)
            for url in (f'/optimization/media/{thumb}/300', f'/web/image/{PREFIX}artifact/{thumb}/data',
                        f'/web/content/{PREFIX}artifact/{thumb}/data'):
                with self.subTest(url=url):
                    self.assertEqual(self.url_open(url, cookies={'cids': active}).content, expected)
                    response = self.url_open(url, cookies={'cids': switched})
                    if thumb == old['thumb_id']:
                        self.assertEqual(response.content, expected)
                    else:
                        self.assertNotEqual(response.content, expected)
                        if url.startswith('/optimization/'):
                            self.assertEqual(response.status_code, 404)
        limited = new_test_user(self.env, 'other_reader', 'meli_optimization.group_worker', company_id=self.other.id)
        self.authenticate(limited.login, limited.login)
        self.assertIn(self.url_open(f'/optimization/media/{collected}/300',
                                    cookies={'cids': active}).status_code, (403, 404))
        for route in ('image', 'content'):
            url = f'/web/{route}/{PREFIX}artifact/{collected}/data'
            self.assertNotEqual(self.url_open(url, cookies={'cids': active}).content, self.png(1, 12))
