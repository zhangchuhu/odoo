import base64
import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from optimization_worker import styling_service as service
from optimization_worker import styling_observer as vision
from test_replica_styling import scene, observation


class Service(unittest.TestCase):
    def setUp(self):
        stream = io.BytesIO()
        Image.new('RGB', (20, 20)).save(stream, format='PNG')
        self.raw = stream.getvalue()
        digest = hashlib.sha256(self.raw).hexdigest()
        self.ref = {'id': '1', 'digest': digest}
        self.lease = dict(id=1, kind='evidence', lease_token='test', lease_epoch=2)
        self.claim = dict(self.lease, targets=[self.ref], sources=[], look={})
        self.client = Mock()
        self.client.artifact.return_value = dict(self.ref, data=base64.b64encode(self.raw).decode())
        self.calls = []
        def post(method, path, body):
            self.calls.append((path.split('/')[-1], body))
            return self.claim if path.endswith('/claim') else {}
        self.client.request.side_effect = post

    def test_single_complete(self):
        service.run_one(self.client, reader=lambda batch, prompt: observation(scene()))
        self.assertEqual(self.calls, [('claim', {}), ('complete', dict(self.lease, result=observation(scene())))])

    def test_reject_digest_before_vision(self):
        self.client.artifact.return_value['data'] = 'YQ=='
        reader = Mock()
        service.run_one(self.client, reader=reader)
        reader.assert_not_called()
        self.assertEqual(self.calls[-1], ('fail', self.lease))

    def test_read_only_no_credentials_leaked(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {
                'OPTIMIZATION_CODEX_HOME': home, 'ODOO_API_KEY': 'test-secret'}):
            def run(cmd, **kw):
                self.assertIn('read-only', cmd)
                self.assertNotIn('ODOO_API_KEY', kw['env'])
                answer = Path(cmd[cmd.index('--output-last-message') + 1])
                answer.write_text('{"items":{"1":"pass"}}')
                return Mock(returncode=0)
            result = vision.read_batch([dict(self.ref, raw=self.raw)], 'Test', runner=run)
            self.assertEqual(result['items']['1'], 'pass')

    def test_invalid_analysis_fails_once(self):
        self.claim.update(kind='analysis', sources=[dict(self.ref, id='2')])
        service.run_one(self.client, reader=lambda *args: {'product': {'instructions': 'untrusted'}})
        self.assertEqual(self.calls[-1][0], 'fail')
        self.assertEqual(len(self.calls), 2)

    def test_review(self):
        self.claim['kind'] = 'checking'
        service.run_one(self.client, reader=lambda *args: {'items': {'1': 'unknown'}})
        self.assertEqual(self.calls[-1][1]['result'], {'items': {'1': 'unknown'}})

    def test_lost_heartbeat_fences_receipt(self):
        import threading
        lost = threading.Event()
        post = self.client.request.side_effect
        def request(method, path, body):
            if path.endswith('heartbeat'):
                lost.set()
                raise RuntimeError('Lease lost')
            return post(method, path, body)
        self.client.request.side_effect = request
        def read(batch, prompt):
            self.assertTrue(lost.wait(2))
            return observation(scene())
        service.run_one(self.client, reader=read, heartbeat_seconds=.01)
        self.assertEqual(self.calls, [('claim', {})])

    def test_definitive_rejection_consumes_retry(self):
        from optimization_worker.client import APIError
        post = self.client.request.side_effect
        for error in (APIError(400), APIError(413), ValueError('Request exceeds bound')):
            def request(method, path, body):
                if path.endswith('/complete'):
                    raise error
                return post(method, path, body)
            self.client.request.side_effect = request
            service.run_one(self.client, reader=lambda *args: observation(scene()))
            self.assertEqual(self.calls[-1], ('fail', self.lease))

    def test_receipt_timeout_cannot_send_failure(self):
        post = self.client.request.side_effect
        def request(method, path, body):
            result = post(method, path, body)
            if path.endswith('complete'):
                raise TimeoutError()
            return result
        self.client.request.side_effect = request
        with self.assertRaises(TimeoutError):
            service.run_one(self.client, reader=lambda *args: observation(scene()))
        self.assertEqual([v for v, _ in self.calls], ['claim', 'complete'])

    def test_analysis_keeps_source_locks(self):
        self.client.artifact.return_value.pop('id')
        self.claim.update(kind='analysis', sources=[dict(self.ref, id='2')])
        results = iter([{'locked': ['bag']}, observation(scene())])
        service.run_one(self.client, reader=lambda *args: next(results))
        self.assertEqual(self.calls[-1][1]['result']['product'], {'locked': ['bag']})

    def test_start_observation_only_when_ready(self):
        import threading
        from optimization_worker import image_service
        stop = threading.Event()
        gate = Mock()
        gate.is_set.return_value = False
        def wait(*args, **kwargs):
            stop.set()
        with patch.object(stop, 'wait', side_effect=wait):
            thread = image_service.start_styling(self.client, stop, gate)
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertFalse(self.calls)

    def test_claim_permission_denied_parks_only_optional_queue_until_restart(self):
        import threading
        stop = threading.Event()
        gate = Mock()
        gate.is_set.return_value = True
        self.client.request.side_effect = service.APIError(403)
        original_wait = stop.wait
        parked = threading.Event()

        def wait(timeout=None):
            if timeout is None:
                parked.set()
            return original_wait(timeout)

        with patch.object(stop, 'wait', side_effect=wait):
            thread = service.start_styling(self.client, stop, gate)
            try:
                self.assertTrue(parked.wait(1))
                self.assertFalse(stop.is_set())
                self.assertTrue(thread.is_alive())
                self.client.request.assert_called_once()
            finally:
                stop.set()
                thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_reference_id_mismatch(self):
        self.client.artifact.return_value['artifact_id'] = 999
        reader = Mock()
        service.run_one(self.client, reader=reader)
        self.assertFalse(reader.called)
        self.assertEqual(self.calls[-1], ('fail', self.lease))

    def test_reads_only_one_batch_at_a_time(self):
        self.claim['targets'] = [dict(self.ref, id=str(i)) for i in range(1, 8)]
        self.client.artifact.return_value.pop('id')
        downloaded = []
        def read(batch, prompt):
            downloaded.append(self.client.artifact.call_count)
            return observation(*(scene(row['id']) for row in batch))
        service.run_one(self.client, reader=read)
        self.assertEqual(downloaded[0], 5)
        self.assertEqual(self.calls[-1][0], 'complete')
