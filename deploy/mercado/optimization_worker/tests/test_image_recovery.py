import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from PIL import Image

from optimization_worker.domain import canonical_hash
from optimization_worker.host_session import SessionStore
from optimization_worker.journal import Journal
from optimization_worker.image_recovery import resume_image


class ImageRecoveryTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.host = SessionStore(root/'host.db', 'test')
        self.journal = Journal(root/'worker.db', 'test')
        self.addCleanup(lambda: self.journal and self.journal.close())
        self.context = {'snapshot':{'snapshot_id':12,'case_id':3},'artifacts':{}}
        payload = {'target_artifact_id':'8'}
        self.claim = dict(id=81, task_type='image.generate', company_id=1, snapshot_id=12,
                          payload=payload, input_hash=canonical_hash(payload), lease_epoch=1, lease_token='old', heartbeat_seconds=30)
        self.run = dict(claim=self.claim, request_id='orig', sequence=1, context=self.context,
                        phase='host_pending', done=True, outcome='lease_lost')
        self.journal.save(self.run)
        self.host.enqueue('orig','image.generate',payload,self.context)
        self.host.synchronize([])
        self.client = Mock()
        self.client.image_recovery_queue.return_value = [81]
        self.client.recover_lease.return_value = dict(self.claim,lease_epoch=2,lease_token='new')
        buf = io.BytesIO()
        Image.new('RGB',(32,32),'green').save(buf,'PNG')
        self.path = self.host._file(buf.getvalue())
        self.digest = hashlib.sha256(buf.getvalue()).hexdigest()

    def update(self, **values):
        with self.host._db() as db:
            r = self.host._get(db,'orig')
            self.host._put(db,dict(r, **values))

    def recover(self):
        return resume_image(self.client, self.journal, self.host)

    def test_planning_resumes_under_new_lease_only_once(self):
        self.assertTrue(self.recover())
        run, = self.journal.active()
        self.assertEqual(run['claim']['lease_epoch'],2)
        self.assertEqual(run['request_id'],'orig')
        self.assertFalse(self.host.inspect('orig').get('retired'))
        self.assertFalse(self.recover())
        self.client.recover_lease.assert_called_once()

    def test_qc_never_dispatches_again(self):
        self.update(state='qc_pending',candidate_path=self.path,
                    uploads={'candidate':dict(path=self.path,sha256=self.digest,artifact_id='9')})
        self.assertTrue(self.recover())
        self.assertEqual(self.host.inspect('orig')['state'],'qc_pending')
        self.client.create_artifact.assert_not_called()

    def test_late_result_becomes_saved_image(self):
        self.update(state='dispatched',late_results={'legacy':dict(path=self.path,sha256=self.digest)},
                    capabilities=dict(runtime='codex',vision='view_image',generation='image_gen.imagegen',provenance='test'))
        self.assertTrue(self.recover())
        h=self.host.inspect('orig')
        self.assertEqual(h['state'],'image_result_ready')
        self.assertEqual(h['image_result_digest'],self.digest)

    def test_success_and_wrong_binding_are_never_recovered(self):
        self.journal.save(dict(self.run,outcome='succeeded'))
        self.assertFalse(self.recover())
        self.journal.save(self.run)
        self.update(binding='invalid')
        self.assertFalse(self.recover())
        self.client.recover_lease.assert_not_called()

    def test_interrupted_empty_dispatch_uses_existing_unknown_retry_flow(self):
        self.update(state='dispatched')
        self.assertTrue(self.recover())
        self.assertEqual(self.host.inspect('orig')['state'],'unknown')

    def test_damaged_file_cannot_be_replaced_by_a_new_generation(self):
        self.update(state='dispatched',late_results={'legacy':dict(path=self.path,sha256='0'*64)})
        self.assertFalse(self.recover())
        self.client.recover_lease.assert_not_called()

    def test_startup_before_expiry_preserves_interrupted_upload(self):
        self.update(retired=False,state='upload_unknown',image_result_path=self.path,
                    image_result_digest=self.digest,uploads={'candidate':dict(path=self.path,sha256=self.digest)})
        self.host.mark_interrupted_text({'image.generate'})
        self.assertEqual(self.host.inspect('orig')['state'],'image_result_ready')

    def test_host_exit_preserves_interrupted_upload(self):
        self.update(retired=False, state='upload_unknown', image_result_path=self.path,
                    image_result_digest=self.digest, uploads={'candidate': dict(path=self.path, sha256=self.digest)})
        self.host.mark_unfinished_image_call('orig')
        self.assertEqual(self.host.inspect('orig')['state'], 'image_result_ready')

    def test_bad_checkpoint_does_not_abort_lane_startup(self):
        self.update(retired=False, state='dispatched', late_results={'legacy': dict(path=self.path, sha256='0'*64)})
        self.host.mark_interrupted_text({'image.generate'})
        record = self.host.inspect('orig')
        self.assertEqual(record['state'], 'waiting')
        self.assertEqual(record['reason'], 'image_checkpoint_invalid')

    def test_late_candidate_supersedes_uncommitted_requeue(self):
        self.update(state='unknown', late_results={'legacy': dict(path=self.path, sha256=self.digest)},
                    capabilities=dict(runtime='codex', vision='view_image', generation='image_gen.imagegen', provenance='test'))
        pending = dict(operation='wait', envelope={'body': {'code': 'image_result_unknown'}})
        self.journal.save(dict(self.run, phase='calling', pending=pending))
        self.assertEqual(self.service().once(), 'host_pending')
        self.assertEqual(self.host.inspect('orig')['state'], 'image_result_ready')
        self.client.submit.assert_not_called()

    def test_startup_rechecks_late_candidate_after_interrupted_dispatch(self):
        self.update(retired=False, state='unknown', late_results={'legacy': dict(path=self.path, sha256=self.digest)},
                    capabilities=dict(runtime='codex', vision='view_image', generation='image_gen.imagegen', provenance='test'))
        self.host.mark_interrupted_text({'image.generate'})
        self.assertEqual(self.host.inspect('orig')['state'], 'image_result_ready')

    def test_interruption_during_host_poll_keeps_existing_qc(self):
        self.update(state='qc_pending', candidate_path=self.path,
                    uploads={'candidate': dict(path=self.path, sha256=self.digest, artifact_id='9')})
        self.journal.save(dict(self.run, phase='calling'))
        self.assertEqual(self.service().once(), 'host_pending')
        self.assertEqual(self.host.inspect('orig')['state'], 'qc_pending')
        self.client.submit.assert_not_called()
        self.client.claim.assert_not_called()

    def service(self):
        from optimization_worker.image_service import build_worker
        self.client.identity = 'test'
        self.client.timeout = 2
        self.client.claim.return_value=False
        self.journal.close()
        self.journal = None
        return build_worker(self.client, self.host.path.parent/'worker.db', self.host.path)

    def test_service_automatically_resumes_before_claiming_other_work(self):
        worker = self.service()
        self.assertEqual(worker.once(),'host_pending')
        self.client.claim.assert_not_called()
        self.assertEqual(self.client.heartbeat.call_args.args[0]['lease_epoch'],2)

    def test_lost_recovery_reply_reuses_intent(self):
        self.client.recover_lease.side_effect=[OSError(),self.client.recover_lease.return_value]
        self.assertFalse(self.recover())
        self.assertTrue(self.recover())
        calls=self.client.recover_lease.call_args_list
        self.assertEqual(calls[0].args[-1],calls[1].args[-1])

    def test_database_outage_is_not_a_lease_revocation(self):
        from optimization_worker.client import Client, APIError
        client=Client('http://localhost','test')
        client.request=Mock(side_effect=[APIError(404),APIError(404)])
        with self.assertRaises(APIError) as caught:
            client.heartbeat(self.claim)
        self.assertTrue(caught.exception.transient)
        client.request=Mock(side_effect=[APIError(404),{'task_ids':[]},APIError(409)])
        with self.assertRaises(APIError) as caught:
            client.heartbeat(self.claim)
        self.assertEqual(caught.exception.status,409)
