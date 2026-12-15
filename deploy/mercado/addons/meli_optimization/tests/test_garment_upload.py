import base64
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import uuid
import zlib

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .garment_common import GarmentCase
from ..models import optimization
from ..models.optimization import PREFIX


@tagged('post_install', '-at_install')
class TestGarmentUpload(GarmentCase):
    def setUp(self):
        super().setUp()
        self.enable_cos()
        location = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(optimization.media_store, 'BASE', Path(location)))
        self.enterContext(patch.object(optimization, '_image_mode', return_value='cos_direct'))
        self.old = self.collect((1, 2))
        self.garment = self.old.garment_id
        self.editor_ui = self.ui.with_user(self.editor)

    def upload(self, raw, key=None, mime='image/png', ui=None):
        return (ui if ui is not None else self.editor_ui).workbench_garment_upload(
            self.garment.id, self.old.id, key or str(uuid.uuid4()), base64.b64encode(raw).decode(), mime)

    def test_upload_bytes_and_scope(self):
        # Pad with a valid private ancillary chunk immediately before IEND.
        png = self.png(3)
        size = 8 * 1024 * 1024 - len(png) - 12
        chunk = b'paDd' + bytes(size)
        raw = png[:-12] + size.to_bytes(4, 'big') + chunk + zlib.crc32(chunk).to_bytes(4, 'big') + png[-12:]
        self.assertEqual(len(raw), 8 * 1024 * 1024)
        result = self.upload(raw)
        staged = self.env[PREFIX + 'garment.upload'].browse(result['id'])
        self.assertEqual(staged.digest, hashlib.sha256(raw).hexdigest())
        self.assertEqual(staged.thumb_digest, staged.thumb_id.digest)
        self.assertEqual(staged.uploader_id, self.editor)
        self.assertEqual(staged.submitted_version_id, self.old)
        self.assertTrue(staged.next_check_at)
        self.env.cr.execute("""SELECT count(*), count(a.data) FROM meli_optimization_artifact a
            JOIN mercado_cos_queue q ON q.artifact_id = a.id WHERE a.case_id = %s""",
            [self.garment.upload_case_id.id])
        self.assertEqual(self.env.cr.fetchone(), (2, 0))
        with self.assertRaises(ValidationError):
            self.upload(raw + b'x')
        with self.assertRaises(ValidationError):
            self.upload(png, mime='image/jpeg')
        with self.assertRaises(ValidationError):
            self.upload(png[:30])
        with self.assertRaises(ValidationError):
            self.upload(png, key='invalid')
        with self.assertRaises(ValidationError):
            self.editor_ui.workbench_garment_upload(self.garment.id, self.old.id, str(uuid.uuid4()),
                                                      base64.b64encode(png).decode() + '!', 'image/png')
        with patch.object(optimization, '_image_mode', return_value='dual'), self.assertRaises(AccessError):
            self.upload(png)
        for ui in (self.ui.with_user(self.reader), self.ui.with_company(self.other)):
            with self.assertRaises(AccessError):
                self.upload(png, ui=ui)
            with self.assertRaises(AccessError):
                ui.workbench_garment_remove(self.garment.id, self.old.id, self.old.line_ids.ids)
        self.assertEqual(staged.search_count([('garment_id', '=', self.garment.id)]), 1)

    def test_partial_upload_and_remove_all(self):
        key = str(uuid.uuid4())
        first = self.upload(self.png(3), key)
        with self.assertRaises(ValidationError):
            self.upload(b'broken')
        second = self.upload(self.png(4))
        self.assertEqual(first['state'], 'waiting_cos')
        self.assertEqual(second['state'], 'waiting_cos')
        uploads = self.env[PREFIX + 'garment.upload'].search([('garment_id', '=', self.garment.id)])
        self.assertEqual(uploads.ids, [first['id'], second['id']])
        staged = uploads[0]
        self.assertEqual(staged.artifact_id.case_id, self.garment.upload_case_id)
        self.assertEqual(staged.thumb_id.case_id, self.garment.upload_case_id)
        self.assertNotEqual(staged.artifact_id.case_id, self.old.job_id.case_id)
        self.assertEqual(self.garment.current_version_id, self.old)
        self.assertEqual(len(self.old.line_ids), 2)
        with self.assertRaises(ValidationError):
            self.upload(self.png(4), key)
        with self.assertRaises(ValidationError):
            self.upload(self.png(3), key, 'image/jpeg')
        remove = self.editor_ui.workbench_garment_remove
        line = self.old.line_ids[0]
        for lines in ([], [True], [line.id, line.id], [0], ['1'], None):
            with self.assertRaises(ValidationError):
                remove(self.garment.id, self.old.id, lines)
        self.env.cr.execute("""INSERT INTO mercado_cos_object
            (company_id, digest, public, bucket, object_key, size_bytes, variants)
            VALUES (1, %s, false, %s, 'test/original', %s, '{}')""",
            [line.digest, optimization.media_store.BUCKET, len(self.png(1))])
        self.env.cr.execute('INSERT INTO mercado_cos_link VALUES (%s, 1, %s, false)',
                            [line.artifact_id.id, line.digest])

        def remove_locally(version_id, line_ids):
            # The COS integration can use either a helper process or an HTTP request.
            with patch('subprocess.Popen') as helper, patch('requests.Session.request') as request:
                result = remove(self.garment.id, version_id, line_ids)
            helper.assert_not_called()
            request.assert_not_called()
            return result

        new_id = remove_locally(self.old.id, [line.id])
        with self.assertRaises(ValidationError):
            remove(self.garment.id, self.old.id, self.old.line_ids.ids)
        with self.assertRaises(ValidationError):
            remove(self.garment.id, new_id, [line.id])
        with self.assertRaises(ValidationError):
            self.upload(self.png(5))
        self.assertEqual(first, self.upload(self.png(3), key))
        self.assertEqual(self.env[PREFIX + 'artifact'].search_count([
            ('case_id', '=', self.garment.upload_case_id.id)]), 4)
        current = self.garment.current_version_id
        self.assertEqual(len(current.line_ids), 1)
        empty_id = remove_locally(new_id, current.line_ids.ids)
        empty = self.garment.current_version_id
        self.assertEqual(empty.id, empty_id)
        self.assertFalse(empty.line_ids)
        self.assertEqual(len(self.old.line_ids.exists()), 2)
        self.assertEqual(base64.b64decode(line.artifact_id.data), self.png(1))
        self.assertEqual(optimization.media_store.linked(self.env.cr, line.artifact_id.id, 1, line.digest),
                         ('test/original',))

    def test_upload_actions_after_switch_off(self):
        result = self.upload(self.png(4))
        upload = self.env[PREFIX + 'garment.upload'].browse(result['id'])
        self.env['ir.config_parameter'].set_param('garment.enabled', '0')
        with self.assertRaises(AccessError):
            self.upload(self.png(5))
        with self.assertRaises(AccessError):
            upload.with_user(self.editor).write({'state': 'done'})
        with self.assertRaises(AccessError):
            self.ui.with_user(self.reader).workbench_garment_upload_action(upload.id, 'cancel')
        with self.assertRaises(ValidationError):
            self.ui.with_company(self.other).workbench_garment_upload_action(upload.id, 'cancel')
        action = self.editor_ui.workbench_garment_upload_action
        with self.assertRaises(ValidationError):
            action(True, 'cancel')
        with self.assertRaises(ValidationError):
            action(upload.id, 'done')
        upload._set(dict(state='failed', error_code='timeout', next_check_at=False))
        self.assertTrue(action(upload.id, 'retry'))
        self.assertEqual(upload.state, 'waiting_cos')
        self.assertTrue(upload.next_check_at)
        self.assertFalse(upload.error_code)
        self.assertTrue(action(upload.id, 'cancel'))
        self.assertEqual(upload.state, 'cancelled')
        self.assertFalse(upload.next_check_at)
        with self.assertRaises(ValidationError):
            action(upload.id, 'retry')
        self.assertEqual(self.garment.current_version_id, self.old)
