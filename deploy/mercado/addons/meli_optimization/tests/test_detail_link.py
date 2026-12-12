import base64
import hashlib
import io
import uuid
from PIL import Image
from odoo.tests import TransactionCase, tagged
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
