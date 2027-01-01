import base64
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from optimization_worker import styling_service as service
from optimization_worker import styling_observer as vision
from test_replica_styling import PRODUCT, scene, observation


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
        self.assertEqual(self.calls[-1], ('fail', dict(self.lease, diagnostic='inputs', exhausted=True)))

    def test_read_only_no_credentials_leaked(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {
                'OPTIMIZATION_CODEX_HOME': home, 'ODOO_API_KEY': 'test-secret'}):
            def run(cmd, **kw):
                self.assertIn('read-only', cmd)
                schema = json.loads(Path(cmd[cmd.index('--output-schema') + 1]).read_text())
                self.assertEqual(schema, vision._PRODUCT_SCHEMA)
                self.assertEqual(schema['properties']['locked']['items']['enum'], list(vision.rules.SLOTS))
                self.assertNotIn('ODOO_API_KEY', kw['env'])
                answer = Path(cmd[cmd.index('--output-last-message') + 1])
                answer.write_text('{"items":{"1":"pass"}}')
                return Mock(returncode=0)
            result = vision.read_batch([dict(self.ref, raw=self.raw)], 'Test', runner=run, schema=vision._PRODUCT_SCHEMA)
            self.assertEqual(result['items']['1'], 'pass')

    def test_invalid_analysis_fails_once(self):
        self.claim.update(kind='analysis', sources=[dict(self.ref, id='2')])
        self.client.artifact.return_value.pop('id')
        reader = Mock(return_value={'product': {'instructions': 'untrusted'}})
        with patch('builtins.print') as log:
            service.run_one(self.client, reader=reader)
        self.assertEqual(reader.call_count, 3)
        lease = dict(self.lease, kind='analysis')
        self.assertEqual(self.calls[1:3], [
            ('heartbeat', dict(lease, diagnostic='product_invalid', progress='correcting',
                               batch_kind='product', attempt=n)) for n in (2, 3)])
        self.assertEqual(self.calls[3:], [('fail', dict(lease, diagnostic='product_invalid', exhausted=True))])
        for value in (str(log.call_args_list), str(self.calls), str(reader.call_args_list)):
            self.assertNotIn('untrusted', value)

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
            self.assertEqual(self.calls[-1], ('fail', dict(self.lease, diagnostic='observation_invalid', exhausted=True)))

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
        results = iter([dict(PRODUCT, locked=['bag']), observation(scene())])
        service.run_one(self.client, reader=lambda *args: next(results))
        self.assertEqual(self.calls[-1][1]['result']['product'], dict(PRODUCT, locked=['bag']))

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
        self.assertEqual(self.calls[-1], ('fail', dict(self.lease, diagnostic='inputs', exhausted=True)))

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

    def test_scene_exhaustion_after_confirmed_source(self):
        self.claim.update(kind='analysis', sources=[dict(self.ref, id='2')])
        self.client.artifact.return_value.pop('id')
        reader = Mock(side_effect=[dict(PRODUCT, locked=[]), {}, {}, {}])
        service.run_one(self.client, reader=reader)
        self.assertEqual(reader.call_count, 4)
        self.assertEqual(self.calls[-1], ('fail', dict(self.lease, kind='analysis',
                                                       diagnostic='scene_invalid', exhausted=True)))

    def test_progress_clears_on_resume_and_next_batch_only(self):
        self.claim.update(kind='analysis', sources=[dict(self.ref, id='2')])
        self.client.artifact.return_value.pop('id')
        lease = dict(self.lease, kind='analysis')
        events = []
        responses = iter([{'unexpected': True}, dict(PRODUCT, locked=[]), observation(scene())])

        def read(batch, prompt):
            events.append(self.calls[-1])
            if len(events) == 1:
                raise TimeoutError()
            return next(responses)

        with patch.object(vision.time, 'sleep') as delay:
            service.run_one(self.client, reader=read)
        delay.assert_called_once_with(30)
        self.assertEqual(self.calls[1:-1], [
            ('heartbeat', dict(lease, batch_kind='product', diagnostic='network', progress='retry_wait', attempt=2)),
            ('heartbeat', dict(lease, batch_kind='product', progress='running', attempt=2)),
            ('heartbeat', dict(lease, batch_kind='product', diagnostic='product_invalid', progress='correcting', attempt=3)),
            ('heartbeat', dict(lease, batch_kind='scene', progress='running', attempt=1))])
        self.assertEqual(events, [self.calls[i] for i in (0, 2, 3, 4)])
        self.assertEqual(self.calls[-1][0], 'complete')

    def test_review_resets_correcting_once_across_later_batches(self):
        self.claim.update(kind='checking', targets=[dict(self.ref, id=str(i)) for i in range(1, 11)])
        self.client.artifact.return_value.pop('id')
        lease = dict(self.lease, kind='checking')

        def read(batch, prompt):
            if len(self.calls) == 1:
                return {}
            return {'items': {row['id']: 'pass' for row in batch}}

        service.run_one(self.client, reader=read)
        self.assertEqual(self.calls[1:-1], [
            ('heartbeat', dict(lease, batch_kind='checking', diagnostic='checking_failed',
                               progress='correcting', attempt=2)),
            ('heartbeat', dict(lease, batch_kind='checking', progress='running', attempt=1))])
        self.assertEqual(self.calls[-1][0], 'complete')

    def test_progress_outage_and_mixed_retry_budget(self):
        post = self.client.request.side_effect

        def request(method, path, body):
            result = post(method, path, body)
            if body.get('progress') == 'retry_wait':
                raise service.APIError(503)
            return result

        self.client.request.side_effect = request
        reader = Mock(side_effect=[TimeoutError(), {}, observation(scene())])
        with patch.object(vision.time, 'sleep') as delay:
            service.run_one(self.client, reader=reader)
        delay.assert_called_once_with(30)
        self.assertEqual(reader.call_count, 3)
        self.assertEqual(self.calls[1:3], [
            ('heartbeat', dict(self.lease, batch_kind='scene', diagnostic='network',
                               progress='retry_wait', attempt=2)),
            ('heartbeat', dict(self.lease, batch_kind='scene', diagnostic='observation_invalid',
                               progress='correcting', attempt=3))])
        self.assertEqual(self.calls[-1], ('complete', dict(self.lease, result=observation(scene()))))

    def test_reference_error_short_circuits_all_batches(self):
        self.claim['targets'] = [self.ref, dict(self.ref, id='2', digest='bad')]
        reader = Mock()
        service.run_one(self.client, reader=reader)
        self.client.artifact.assert_not_called()
        reader.assert_not_called()
        self.assertEqual(self.calls[-1], ('fail', dict(self.lease, diagnostic='inputs', exhausted=True)))

    def test_network_budget_covers_download_and_model(self):
        self.claim['kind'] = 'checking'
        self.client.artifact.side_effect = [service.APIError(503), self.client.artifact.return_value,
                                            self.client.artifact.return_value]
        reader = Mock(side_effect=TimeoutError())
        with patch.object(vision.time, 'sleep') as delay:
            service.run_one(self.client, reader=reader)
        self.assertEqual(delay.call_count, 2)
        self.assertEqual(reader.call_count, 2)
        self.assertEqual(self.calls[-1], ('fail', dict(self.lease, kind='checking',
                                                       diagnostic='network', exhausted=True)))

    def test_definitive_progress_rejection_fences_retry(self):
        post = self.client.request.side_effect

        def request(method, path, body):
            if path.endswith('heartbeat'):
                raise service.APIError(403)
            return post(method, path, body)

        self.client.request.side_effect = request
        reader = Mock(return_value={})
        service.run_one(self.client, reader=reader)
        self.assertEqual(self.calls, [('claim', {})])
        self.assertEqual(reader.call_count, 1)

    def test_checking_invalid_never_silently_passes(self):
        self.claim['kind'] = 'checking'
        reader = Mock(return_value={'items': {'2': 'pass'}})
        service.run_one(self.client, reader=reader)
        self.assertEqual(reader.call_count, 3)
        self.assertEqual(self.calls[-1], ('fail', dict(self.lease, kind='checking',
                                                       diagnostic='checking_failed', exhausted=True)))
