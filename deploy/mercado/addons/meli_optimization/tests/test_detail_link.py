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
    def test_shein_mx_links_and_keyword_gallery(self):
        ui = self.env['meli.optimization.case']
        jobs = self.env['meli.optimization.detail.link']
        url = 'https://www.shein.com.mx/SHEIN-PETITE-Chaleco-p-2345.html?src_module=search&color_id=7'
        us = url.replace('www.shein.com.mx', 'us.shein.com')
        for bad in ('www.shein.com.mx.example.org', 'www.shein.com.mx:8443', 'user@www.shein.com.mx'):
            with self.assertRaises(ValueError):
                parse_detail_link(url.replace('www.shein.com.mx', bad))
        mx_job, us_job = (jobs.browse(ui.workbench_detail_link_submit(link, str(uuid.uuid4())))
                          for link in (url, us))
        self.assertEqual(mx_job.target, dict(platform='shein-mx', item='2345', listing='',
                                             selectors=[['color_id', '7']]))
        config = dict(platform='shein-mx', query='chaleco de algodón', min_sold=500)
        parent = jobs.browse(ui.workbench_keyword_submit(config, str(uuid.uuid4())))
        self.assertEqual(parent.url, 'https://www.shein.com.mx/pdsearch/chaleco%20de%20algod%C3%B3n/')
        card = dict(product_id='2345', title='Chaleco de algodón', sales_text='500+ vendidos', url=url)
        parent._keyword_page('popular', [card, dict(card, url=us, sales_text='5k+ sold')])
        parent._keyword_page('rated', [dict(card, sales_text='1,2 mil+ vendidos')])
        row = ui.workbench_keyword_jobs()[0]
        self.assertEqual(row['duplicates'], 1)
        self.assertEqual(len(row['items']), 1)
        self.assertEqual(row['items'][0]['sort'], 'rated')
        child = jobs.browse(parent.observed_metadata['ids'][0])
        self.assertEqual(child.target, mx_job.target)
        self.assertEqual(child.snapshot_id.payload['keyword_card']['sold'], 1200)
        stream = io.BytesIO()
        Image.new('RGB', (20, 20)).save(stream, 'PNG')
        raw = stream.getvalue()
        for job in (mx_job, us_job, child):
            artifact = ui.workbench_upload_garment(job.case_id.id, base64.b64encode(raw).decode(), 'image/png')
            job.images = [dict(image_id='2345:0', order=0, role='primary', artifact_id=str(artifact),
                               source='https://img.sheincdn.com/one.png', width=20, height=20,
                               mime_type='image/png', sha256=hashlib.sha256(raw).hexdigest(), evidence_ids=['detail'])]
            job._finish({'scope':'product'}, {'title':'Chaleco'}, '2026-12-23T10:00:00+00:00')
        self.assertNotEqual(mx_job.library_id, us_job.library_id)
        self.assertEqual(mx_job.library_id, child.library_id)
        self.assertEqual(child.library_id.payload['research_candidate']['platform'], 'shein-mx')

    def test_keyword_home_rounds_and_recovery(self):
        ui = self.env['meli.optimization.case']
        config = dict(platform='shein-us', query='  lace   dress ', result_limit=1, min_sold=500,
                      garment='蕾丝', search_audience='women')
        key = str(uuid.uuid4())
        job_id = ui.workbench_keyword_submit(config, key)
        self.assertEqual(ui.workbench_keyword_submit(config, key), job_id)
        parent = self.env['meli.optimization.detail.link'].browse(job_id)
        self.assertEqual(parent.url, 'https://us.shein.com/pdsearch/lace%20dress/')
        with self.assertRaises(ValidationError):
            ui.workbench_keyword_submit(dict(config, min_sold=100), key)
        def card(i, sales, title="Women's Lace Dress"):
            return dict(product_id=str(i), url=f'https://us.shein.com/Dress-p-{i}.html',
                        title=title, sales_text=sales, is_ad=False)
        popular = [card(11, '500+ sold'), card(12, '499 sold'), card(13, None),
                   card(14, '1k+ sold', "Men's Lace Shirt"), card(15, '2k+ sold', "Women's Shirt")]
        with self.assertRaises(ValidationError):
            parent._keyword_page('rated', popular)
        parent._keyword_page('popular', popular)
        self.assertFalse(ui.workbench_keyword_jobs()[0]['items'])
        parent.write({'state':'failed'})
        ui.workbench_keyword_action(job_id, 'retry')
        self.assertEqual(parent._keyword_next(), 'rated')
        parent._keyword_page('rated', [card(11, '500+ sold'),card(16, '1.3k+ sold')])
        row = ui.workbench_keyword_jobs()[0]
        self.assertEqual([r['target']['item'] for r in row['items']], ['11','16'])
        self.assertEqual(row['counts'], {'popular':5, 'rated':2})
        self.assertEqual(row['duplicates'], 1)
        self.assertEqual(row['state'], 'running')
        self.assertEqual(ui.workbench_detail_link_jobs(), [])
        ui.workbench_keyword_action(job_id, 'cancel')
        self.assertTrue(all(x['state']=='cancelled' for x in ui.workbench_keyword_jobs()[0]['items']))

    def test_keyword_mx_all_and_validation(self):
        ui = self.env['meli.optimization.case']
        config = dict(platform='mercado-libre-mx', query='vestido azul')
        for change in [dict(query=' '),dict(query='a/b'),dict(platform='temu'),dict(min_sold=-1),
                       dict(min_sold=True),dict(result_limit=0),dict(search_audience='invalid'), dict(search_audience=False)]:
            with self.assertRaises(ValidationError):
                ui.workbench_keyword_submit(dict(config, **change), str(uuid.uuid4()))
        job_id = ui.workbench_keyword_submit(config, str(uuid.uuid4()))
        parent = self.env['meli.optimization.detail.link'].browse(job_id)
        self.assertEqual(parent.url,'https://listado.mercadolibre.com.mx/vestido-azul')
        def card(i):
            return dict(product_id=f'MLM{i}', url=f'https://articulo.mercadolibre.com.mx/MLM-{i}-azul-_JM',
                        title='Vestido azul', sales_text='+1,000 vendidos', is_ad=False)
        parent._keyword_page('default', [card(i) for i in range(101,122)]+[dict(card(124),sales_text=None)])
        row = ui.workbench_keyword_jobs()[0]
        self.assertEqual(len(row['items']),21)
        child = parent.browse(row['items'][0]['id'])
        self.assertEqual(child.snapshot_id.payload['keyword_card']['sales_text'], '+1,000 vendidos')
        self.assertEqual(child.destination, 'keyword_item')
        child.write({'state':'waiting'})
        self.assertEqual(ui.workbench_keyword_jobs()[0]['state'], 'waiting')
        other_job_id = ui.workbench_keyword_submit(dict(platform='shein-us', query='dress'), str(uuid.uuid4()))
        self.assertEqual(parent._next_collectable().id, other_job_id)
        ui.workbench_keyword_action(other_job_id, 'cancel')
        self.assertFalse(parent._next_collectable())
        ui.workbench_keyword_action(child.id,'retry')
        self.assertEqual(parent._next_collectable(), child)
        self.assertEqual(child.state,'queued')
        other = self.env['res.company'].create({'name':'Other keyword company'})
        self.assertFalse(ui.with_company(other).workbench_keyword_jobs())
        with self.assertRaises(ValidationError):
            ui.with_company(other).workbench_keyword_action(child.id,'cancel')

    def test_keyword_retry_failed_only_in_this_batch(self):
        ui = self.env['meli.optimization.case']
        jobs = self.env['meli.optimization.detail.link']
        config = dict(platform='shein-us', query='lace dress', min_sold=0)
        cards = [dict(product_id=str(i), title='Lace dress', sales_text=None,
                      url=f'https://us.shein.com/Dress-p-{i}.html') for i in range(100, 107)]
        parent = jobs.browse(ui.workbench_keyword_submit(config, str(uuid.uuid4())))
        with self.assertRaises(ValidationError):
            ui.workbench_keyword_action(parent.id, 'retry_failed')
        parent._keyword_page('popular', cards)
        parent._keyword_page('rated', cards)
        children = jobs.browse(parent.observed_metadata['ids'])
        states = ['failed', 'running', 'done', 'failed', 'queued', 'cancelled', 'waiting']
        self.assertEqual(len(children), len(states))
        for child, state in zip(children, states):
            child.write(dict(state=state, message=state))
        other = jobs.browse(ui.workbench_keyword_submit(config, str(uuid.uuid4())))
        other._keyword_page('popular', cards[:1])
        other._keyword_page('rated', cards[:1])
        unrelated = jobs.browse(other.observed_metadata['ids'])
        unrelated.write({'state': 'failed'})
        def summary():
            return next(row for row in ui.workbench_keyword_jobs() if row['id'] == parent.id)
        self.assertEqual(summary()['state'], 'waiting')
        self.assertEqual(summary()['failed_count'], 2)
        with self.assertRaises(ValidationError):
            ui.workbench_keyword_action(children[0].id, 'retry_failed')
        company = self.env['res.company'].create({'name': 'Other keyword retry company'})
        with self.assertRaises(ValidationError):
            ui.with_company(company).workbench_keyword_action(parent.id, 'retry_failed')
        with self.assertRaises(AccessError):
            ui.with_user(self.env.ref('base.public_user')).workbench_keyword_action(parent.id, 'retry_failed')
        self.assertEqual(ui.workbench_keyword_action(parent.id, 'retry_failed'), 2)
        self.assertEqual(ui.workbench_keyword_action(parent.id, 'retry_failed'), 0)
        self.assertEqual(summary()['failed_count'], 0)
        self.assertEqual(parent.state, 'done')
        self.assertEqual(unrelated.state, 'failed')
        for child, state in zip(children, states):
            expected = ('queued', '等待重试') if state == 'failed' else (state, state)
            self.assertEqual((child.state, child.message), expected)
        self.assertFalse(parent._next_collectable())
        children[-1].write({'state': 'failed'})
        self.assertEqual(summary()['state'], 'running')
        self.assertEqual(ui.workbench_keyword_action(parent.id, 'retry_failed'), 1)
        self.assertEqual(parent._next_collectable(), children[0])

    def test_keyword_gallery_and_cross_batch_reuse(self):
        ui = self.env['meli.optimization.case']
        jobs = self.env['meli.optimization.detail.link']
        config = dict(platform='shein-us', query='midi dress', min_sold=0)
        card = dict(product_id='2345', title='Midi dress', sales_text=None, url='https://us.shein.com/Midi-p-2345.html')
        raw = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGgAAACEAIHJde6SAAAAAElFTkSuQmCC')
        refs = []
        for _ in range(2):
            parent = jobs.browse(ui.workbench_keyword_submit(config,str(uuid.uuid4())))
            parent._keyword_page('popular', [card])
            parent._keyword_page('rated', [dict(card,sales_text='2k+ sold')])
            child = jobs.browse(parent.observed_metadata['ids'][0])
            artifact = ui.workbench_upload_garment(child.case_id.id,base64.b64encode(raw).decode(),'image/png')
            child.images = [dict(image_id='2345:0',order=0,role='primary',artifact_id=str(artifact),
                source='https://img.sheincdn.com/one.png',width=1,height=1,mime_type='image/png',
                sha256=hashlib.sha256(raw).hexdigest(),evidence_ids=['detail'])]
            child._finish({'scope':'product'},{'title':'Midi dress'},'2026-12-23T10:00:00+00:00')
            row = ui.workbench_keyword_jobs()[0]
            self.assertEqual(row['state'],'done')
            self.assertEqual(row['items'][0]['sales_text'],'2k+ sold')
            self.assertEqual(row['items'][0]['sort'],'rated')
            refs.append(row['items'][0]['library_id'])
            self.assertEqual(child.library_id.payload['research_candidate']['sold_display'],'2k+ sold')
        self.assertEqual(refs[0],refs[1])

    def test_keyword_empty_and_missing_sales(self):
        ui = self.env['meli.optimization.case']
        config = dict(platform='mercado-libre-mx', query='vestido', min_sold=0)
        card = dict(product_id='MLM2345', title='Vestido', sales_text=None,
                    url='https://articulo.mercadolibre.com.mx/MLM-2345-vestido-_JM')
        for cards, size in [([],0),([card],1),([dict(card,product_id='MLM100')],0)]:
            parent = self.env['meli.optimization.detail.link'].browse(
                ui.workbench_keyword_submit(config,str(uuid.uuid4())))
            parent._keyword_page('default', cards)
            row = ui.workbench_keyword_jobs()[0]
            self.assertEqual(len(row['items']),size)
            if not size:
                self.assertEqual(row['state'],'done')
            with self.assertRaises(ValidationError):
                parent._keyword_page('default',cards)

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
