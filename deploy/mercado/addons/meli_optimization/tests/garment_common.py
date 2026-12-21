"""Synthetic, company-scoped fixtures for the garment gallery."""
import base64
import hashlib
from io import BytesIO
from pathlib import Path
import uuid

from PIL import Image

from odoo.tests import TransactionCase
from odoo.tests.common import new_test_user

from ..models.optimization import PREFIX


class GarmentCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.garments = cls.env[PREFIX + 'garment']
        cls.ui = cls.env[PREFIX + 'case']
        cls.company = cls.env.company
        cls.other = cls.env['res.company'].create({'name': 'Other garment company'})
        cls.reader = new_test_user(cls.env, 'garment_reader', 'meli_optimization.group_worker',
                                   company_id=cls.company.id)
        cls.editor = new_test_user(cls.env, 'garment_editor', 'meli_optimization.group_editor',
                                   company_id=cls.company.id)
        cls.identity = dict(platform='shein-us', item_key='419690883', color_key='id:7',
                            color_name='Black', sku='SKU-7')

    def enable_cos(self):
        schema = Path(__file__).resolve().parents[3] / 'scripts/cos/schema.sql'
        self.env.cr.execute(schema.read_text())
        self.env['ir.config_parameter'].set_param('garment.enabled', '1')

    @staticmethod
    def job(ui, item='419690883'):
        url = f'https://us.shein.com/Test-p-{item}.html?color_id=7'
        job_id = ui.workbench_detail_link_submit(url, str(uuid.uuid4()))
        return ui.env[PREFIX + 'detail.link'].browse(job_id)

    @staticmethod
    def png(number, size=24):
        stream = BytesIO()
        Image.new('RGB', (size, size), number).save(stream, 'PNG')
        return stream.getvalue()

    @classmethod
    def pair(cls, case, number):
        def store(size):
            raw = cls.png(number, size)
            return case.env[PREFIX + 'artifact'].create(dict(
                case_id=case.id, mime_type='image/png', data=base64.b64encode(raw),
                digest=hashlib.sha256(raw).hexdigest()))
        original, thumb = store(24), store(12)
        return dict(artifact_id=original.id, digest=original.digest, thumb_id=thumb.id,
                    thumb_digest=thumb.digest)

    def collect(self, numbers=(1,), **metadata):
        job = self.job(self.ui)
        images = [dict(self.pair(job.case_id, n), origin='collect', job_id=job.id) for n in numbers]
        version_id = self.ui._garment_apply(self.identity, 'collect', images, self.editor.id,
                                            job_id=job.id, metadata=metadata)
        return self.env[PREFIX + 'garment.version'].browse(version_id)

    def manual(self, garment, number, seq):
        return dict(self.pair(garment.upload_case_id, number), origin='upload',
                    uploader_id=self.editor.id, upload_seq=seq)
