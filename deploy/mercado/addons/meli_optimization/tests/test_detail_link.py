import base64
import hashlib
import io
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from PIL import Image
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged

from .garment_common import GarmentCase
from ..models import optimization
from ..domain.detail_link import parse_detail_link


@tagged('post_install', '-at_install')
class DetailLinkCase(TransactionCase):
    def test_temu_link(self):
        url = 'https://www.temu.com/mx-en/dress-g-601099848512931.html?spec_id=2001&spec_gallery_id=26281&spec_ids=2001'
        ui = self.env['meli.optimization.case']
        job_id = ui.workbench_detail_link_submit(url+'&_x_sessn_id=discard&search_key=test',str(uuid.uuid4()))
        job = self.env['meli.optimization.detail.link'].browse(job_id)
        self.assertNotIn('discard',job.url)
        self.assertNotIn('search_key',str(job.snapshot_id.payload))
        self.assertEqual(job.target,parse_detail_link(url))
        self.assertEqual(job.target['item'],'601099848512931')
        self.assertEqual(parse_detail_link('https://www.temu.com/goods.html?goods_id=123')['item'],'123')
        for invalid in (url+'&goods_id=1',url+'&spec_id=2',url.replace('www.temu.com','www.temu.com.example.org')):
            with self.assertRaises(ValueError):
                parse_detail_link(invalid)

    def test_listing_and_product_are_separate(self):
        url = 'https://www.mercadolibre.com.mx/test/up/MLMU6100402959?pdp_filters=item_id%3AMLM3892034031#wid=MLM3892034031'
        result = parse_detail_link(url)
        self.assertEqual((result['item'],result['listing']), ('MLMU6100402959','MLM3892034031'))
        with self.assertRaises(ValueError):
            parse_detail_link(url.replace('#wid=MLM3892034031','#wid=MLM2'))
        with self.assertRaises(ValueError):
            parse_detail_link('https://example.org/x-p-419690883.html')

    def test_submit_complete_and_replay(self):
        ui = self.env['meli.optimization.case']
        url = 'https://us.shein.com/Test-p-419690883.html?src_module=search'
        key = str(uuid.uuid4())
        job_id = ui.workbench_detail_link_submit(url,key)
        self.assertEqual(job_id,ui.workbench_detail_link_submit(url,key))
        job = self.env['meli.optimization.detail.link'].browse(job_id)
        stream = io.BytesIO()
        Image.new('RGB',(20,20)).save(stream,'PNG')
        raw=stream.getvalue()
        artifact = ui.workbench_upload_garment(job.case_id.id,base64.b64encode(raw).decode(),'image/png')
        image = dict(image_id='419690883:0',order=0,role='primary',artifact_id=str(artifact),
                     source='https://img.sheincdn.com/one.png',width=20,height=20,mime_type='image/png',
                     sha256=hashlib.sha256(raw).hexdigest(),evidence_ids=['detail'])
        job.images=[image]
        job._finish({'scope':'product'}, {'title':'测试套装'}, '2026-12-12T00:00:00+00:00')
        entry=job.library_id
        self.assertEqual(entry.payload['images'][0]['artifact_id'],str(artifact))
        job._finish({'scope':'product'}, {'title':'测试套装'}, '2026-12-12T00:00:01+00:00')
        self.assertEqual(job.library_id,entry)
        self.assertEqual(job.state,'done')
        self.assertIn('复用图库记录', job.message)
        self.assertIn('颜色未知', job.message)
        second = self.env['meli.optimization.detail.link'].browse(
            ui.workbench_detail_link_submit(url+'&color=Azul&size=L', str(uuid.uuid4())))
        artifact = ui.workbench_upload_garment(second.case_id.id,base64.b64encode(raw).decode(),'image/png')
        second.images = [dict(image, artifact_id=str(artifact))]
        second._finish(dict(scope='variant',options=['Color: Rosa','Size: L'],listing=''),
                       dict(title='测试套装',color_name='Rosa',color_status='mismatch'), '2026-12-12T00:00:02+00:00')
        self.assertEqual(second.library_id, entry)
        self.assertEqual(entry.payload['selected_variant'], dict(scope='product',options=[],listing=''))
        self.assertIn('已按页面采集', second.message)
        self.assertEqual(second.observed_metadata['color_name'], 'Rosa')
        self.assertEqual(second._previous_detail_gallery('', [image['sha256']]), entry)
        self.assertFalse(second._previous_detail_gallery('MLM1', [image['sha256']]))
        self.assertFalse(second._previous_detail_gallery('', ['0'*64]))


@tagged('post_install', '-at_install')
class GarmentDetailLinkCase(GarmentCase):
    url = 'https://us.shein.com/Test-p-419690883.html?color_id=7'
    source = 'https://img.sheincdn.com/one.png'
    observed = '2026-12-12T00:00:00+00:00'

    def setUp(self):
        super().setUp()
        self.enable_cos()
        location = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(optimization.media_store, 'BASE', Path(location)))
        self.enterContext(patch.object(optimization, '_image_mode', return_value='cos_direct'))
        self.editor_ui = self.ui.with_user(self.editor)
        self.jobs = self.env['meli.optimization.detail.link']

    def submit(self, *args):
        return self.editor_ui.workbench_garment_collect(self.url, *args)

    def staged(self, job):
        raw = self.png(2)
        pair = job.case_id._garment_stage(raw, 'image/png')
        self.assertTrue(pair['thumb_id'])
        self.assertEqual(pair['digest'], hashlib.sha256(raw).hexdigest())
        job.images = [dict(pair, artifact_id=str(pair['artifact_id']), thumb_id=str(pair['thumb_id']),
                           image_id='419690883:0', order=0, role='primary', source=self.source,
                           width=24, height=24, mime_type='image/png', sha256=pair['digest'],
                           evidence_ids=['detail'])]
        return dict(title='Black dress', garment=dict(self.identity, images=[self.source],
                                                      evidence={'selected_id': '7', 'images': [self.source]}))

    def test_garment_progress_keeps_actionable_jobs_outside_history(self):
        first = self.jobs.browse(self.submit(str(uuid.uuid4())))
        states = ['waiting', 'running', 'waiting_cos', 'queued', 'failed']
        jobs = self.jobs.create([
            dict(company_id=first.company_id.id, request_key=str(uuid.uuid4()), url=first.url,
                 target=first.target, destination='garment', case_id=first.case_id.id,
                 snapshot_id=first.snapshot_id.id, state=state)
            for state in states[1:] + ['done'] * 51])
        first.state = states[0]
        rows = self.editor_ui.workbench_garment_jobs()
        self.assertEqual([r['id'] for r in rows if r['state'] != 'done'], jobs.ids[:4][::-1] + [first.id])
        self.assertEqual([r['id'] for r in rows if r['state'] == 'done'], jobs.ids[-50:][::-1])
        self.editor_ui.workbench_garment_action(first.id, 'focus')
        self.assertEqual(first.message, '请求打开验证页')

    def test_destination_isolation(self):
        ui = self.editor_ui
        key = str(uuid.uuid4())
        old = self.job(ui).sudo()
        self.assertEqual(old.destination, 'bestseller')
        job = self.jobs.browse(self.submit(key))
        self.assertEqual(job.id, self.submit(key))
        with self.assertRaises(ValidationError):
            ui.workbench_garment_collect(self.url.replace('color_id=7', 'color_id=8'), key)
        self.assertEqual(job.submitted_by, self.editor)
        self.assertTrue(job.case_id.collection_list_hidden)
        with self.assertRaises(ValidationError):
            ui.workbench_detail_link_submit(self.url, key)
        with self.assertRaises(ValidationError):
            self.submit(old.request_key)
        self.assertNotIn(job.id, [row['id'] for row in ui.workbench_detail_link_jobs()])
        self.assertNotIn(old.id, [row['id'] for row in ui.workbench_garment_jobs()])
        for action in ('retry', 'focus', 'cancel'):
            with self.assertRaises(ValidationError):
                ui.workbench_detail_link_action(job.id, action)
            with self.assertRaises(ValidationError):
                ui.workbench_garment_action(old.id, action)
        library = self.env['meli.optimization.library']
        before = library.search_count([])
        metadata = self.staged(job)
        job._finish({'scope': 'variant'}, metadata, self.observed)
        self.assertEqual(job.state, 'waiting_cos')
        self.assertEqual(job.expected_count, 1)
        self.assertTrue(job.next_check_at)
        self.assertFalse(job.library_id)
        self.assertEqual(library.search_count([]), before)
        self.assertFalse(job.color_evidence)
        self.assertNotIn('garment', job.observed_metadata)
        self.env['ir.config_parameter'].set_param('garment.enabled', '0')
        progress = self.ui.with_user(self.reader).workbench_garment_jobs()[0]
        self.assertEqual(progress['id'], job.id)
        self.assertEqual(progress['thumb_id'], int(job.images[0]['thumb_id']))
        with self.assertRaises(AccessError):
            self.ui.with_user(self.reader).workbench_garment_action(job.id, 'cancel')
        self.assertFalse(self.ui.with_company(self.other).workbench_garment_jobs())
        with self.assertRaises(ValidationError):
            self.ui.with_company(self.other).workbench_garment_action(job.id, 'cancel')
        with self.assertRaises(ValidationError):
            ui.workbench_garment_action(job.id, 'retry')
        ui.workbench_garment_action(job.id, 'cancel')
        with self.assertRaises(ValidationError):
            ui.workbench_garment_action(job.id, 'retry')
        with self.assertRaises(ValidationError):
            job._finish({'scope': 'variant'}, metadata, self.observed)
        self.assertEqual(job.state, 'cancelled')

    def test_history_actions_after_switch_off(self):
        job = self.jobs.browse(self.submit(str(uuid.uuid4())))
        self.env['ir.config_parameter'].set_param('garment.enabled', '0')
        with self.assertRaises(AccessError):
            self.submit(str(uuid.uuid4()))
        action = self.editor_ui.workbench_garment_action
        with self.assertRaises(ValidationError):
            action(True, 'cancel')
        with self.assertRaises(ValidationError):
            action(job.id, 'focus')
        job.state = 'waiting'
        action(job.id, 'focus')
        self.assertEqual(job.message, '请求打开验证页')
        action(job.id, 'retry')
        self.assertEqual(job.state, 'queued')
        action(job.id, 'cancel')
        self.assertEqual(job.state, 'cancelled')

    def test_recollect_ignores_color_but_requires_record_version(self):
        version = self.collect()
        garment = version.garment_id
        key = str(uuid.uuid4())
        job = self.jobs.browse(self.submit(key, garment.id, version.id))
        self.assertEqual(job.requested_garment_id, garment)
        self.assertEqual(job.garment_id, garment)
        self.ui._garment_apply(self.identity, 'upload', [self.manual(garment, 3, 1)], self.editor.id)
        self.assertEqual(job.id, self.submit(key, garment.id, version.id))
        with self.assertRaises(ValidationError):
            self.submit(key)
        for gid, vid in ((True, version.id), (garment.id, True), (garment.id, None),
                         (garment.id, version.id), (None, version.id)):
            with self.assertRaises(ValidationError):
                self.submit(str(uuid.uuid4()), gid, vid)
        metadata = self.staged(job)
        wrong = dict(metadata, garment=dict(metadata['garment'], color_key='id:8'))
        job._finish({'scope': 'variant', 'listing': ''}, wrong, self.observed)
        self.assertFalse(job.color_evidence)
        self.assertEqual(job.requested_garment_id, garment)
        self.assertEqual(job.state, 'waiting_cos')
        self.assertEqual(garment.current_version_id.operation, 'upload')

    def test_thumbnail_orientation(self):
        stream = io.BytesIO()
        exif = Image.Exif()
        exif[274] = 6
        Image.new('RGB', (600, 400)).save(stream, 'JPEG', exif=exif)
        case = self.job(self.ui).case_id
        pair = case._garment_stage(stream.getvalue(), 'image/jpeg')
        thumb = self.env['meli.optimization.artifact'].browse(pair['thumb_id'])
        self.assertEqual(thumb.case_id, case)
        self.assertEqual(thumb.digest, pair['thumb_digest'])
        with Image.open(io.BytesIO(base64.b64decode(thumb.data))) as image:
            self.assertEqual(image.format, 'WEBP')
            self.assertEqual(image.size, (200, 300))
