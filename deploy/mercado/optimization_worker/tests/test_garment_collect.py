import hashlib
import io
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from optimization_worker import detail_link_worker as worker


class GarmentCollectionTests(unittest.TestCase):
    url = 'https://www.temu.com/dress-g-98.html'
    sources = ['https://img.kwcdn.com/product/front.jpg', 'https://img.kwcdn.com/product/back.jpg']

    def setUp(self):
        self.job = SimpleNamespace(id=24, target=worker.parse_detail_link(self.url), destination='garment',
                                   requested_garment_id=False, manifest=False, images=[], env=Mock(),
                                   case_id=Mock(), _finish=Mock())
        self.job.write = lambda values: vars(self.job).update(values)
        data = io.BytesIO()
        Image.new('RGB', (24, 24)).save(data, 'JPEG')
        self.raw = data.getvalue()
        self.digest = hashlib.sha256(self.raw).hexdigest()
        self.job.case_id._garment_stage.return_value = dict(
            artifact_id=11, digest=self.digest, thumb_id=12, thumb_digest='b' * 64)

    def receipt(self, color='7', sources=None):
        sources = sources or self.sources
        evidence = dict(item='98', listing='', selected_name='Black', selected_id=color,
                        options=[dict(id=color, name='Black', sku_ids=[], spec_ids=[])],
                        matched_selectors=[], images=sources)
        return dict(href=self.url, metadata={'title': 'Dress'}, listing='', color_evidence=evidence,
                    observation=dict(item='98', selectors=[], images=sources))

    def test_missing_color_and_legacy_receipt(self):
        data = self.receipt()
        del data['color_evidence']
        with patch.object(worker, 'capture', return_value=data):
            with patch.object(worker, 'checkpoint'), patch.object(worker, 'fetch_verified_source', return_value=self.raw):
                worker.collect(self.job, None)
            self.assertEqual([i['source'] for i in self.job.images], self.sources)
            self.assertEqual(self.job.case_id._garment_stage.call_count, 2)
            self.assertNotIn('garment', self.job._finish.call_args.args[1])
            self.job.case_id._garment_stage.reset_mock()
            self.job.images = []
            self.job.manifest = False
            self.job.destination = 'bestseller'
            with patch.object(worker, 'checkpoint'), patch.object(worker, 'fetch_verified_source', return_value=self.raw):
                worker.collect(self.job, None)
        self.job.case_id._garment_stage.assert_not_called()
        self.assertEqual(self.job.case_id.workbench_upload_garment.call_count, 2)
        self.assertNotIn('thumb_id', self.job.images[0])

    def test_product_and_gallery_must_still_match(self):
        for fault in ('item', 'selectors', 'redirect'):
            data = self.receipt()
            del data['color_evidence']
            if fault == 'redirect':
                data['href'] += '?spec_id=99'
            else:
                data['observation'][fault] = 'changed'
            with self.subTest(fault=fault), patch.object(worker, 'capture', return_value=data):
                with self.assertRaises(ValueError):
                    worker.observe(self.job, None)

    def test_recollect_does_not_require_color(self):
        self.job.requested_garment_id = Mock()
        self.job.requested_garment_id._identity_values.return_value = dict(
            platform='temu', item_key='98', color_key='id:7')
        with patch.object(worker, 'capture', return_value=self.receipt('8')):
            self.assertEqual(worker.observe(self.job, None)[0], self.sources)

    def test_resume_manifest_changed(self):
        def collect(data):
            with patch.object(worker, 'capture', return_value=data), patch.object(worker, 'checkpoint'), \
                    patch.object(worker, 'fetch_verified_source', return_value=self.raw) as fetch:
                worker.collect(self.job, None)
            return [call.args[0] for call in fetch.call_args_list]

        self.assertEqual(collect(self.receipt()), self.sources)
        self.job.images = self.job.images[:1]
        self.assertEqual(collect(self.receipt()), self.sources[1:])
        self.assertEqual(collect(self.receipt('8')), [])
        self.assertEqual(collect(self.receipt('8', self.sources[::-1])), self.sources[::-1])
        self.assertEqual(self.job.images[0]['sha256'], self.digest)
        self.assertEqual(self.job.images[0]['digest'], self.digest)
        self.assertEqual(self.job.images[0]['thumb_id'], '12')
        self.assertNotIn('garment', self.job._finish.call_args.args[1])
        self.job.case_id.workbench_upload_garment.assert_not_called()

    def test_refocus_once_after_missing_native_receipt(self):
        missing = worker.WindowUnavailable('no window')
        with patch.object(worker, 'capture', side_effect=[missing, self.receipt()]) as capture, \
                patch.object(worker, 'checkpoint') as checkpoint:
            self.assertEqual(worker.observe(self.job, None)[0], self.sources)
            self.assertEqual(capture.call_count, 2)
            checkpoint.assert_called_once_with(self.job)
        with patch.object(worker, 'capture', side_effect=missing) as capture, \
                patch.object(worker, 'checkpoint'), self.assertRaises(worker.WindowUnavailable):
            worker.observe(self.job, None)
        self.assertEqual(capture.call_count, 2)

    def test_release_waiting_cos_tab(self):
        jobs = Mock()
        jobs.browse.return_value.exists.return_value = [self.job]
        self.job.state = 'waiting_cos'
        with patch.object(worker.tabs, 'tracked', return_value=[self.job.id]), \
                patch.object(worker.tabs, 'row', return_value={'command': 'focus', 'result': ''}), \
                patch.object(worker.tabs, 'request') as request:
            worker.reconcile_tabs(jobs, None)
        request.assert_called_once_with(None, self.job, 'close')
